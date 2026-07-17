"""Agent loop: one ClaudeSDKClient per Telegram chat.

The SDK provides the observe→reason→act control loop; this module manages
client lifecycle, binds the tool context (chat_id) and drains the per-chat
artifact outbox, injects durable preferences into the system prompt, and persists session ids
so conversations resume across process restarts. /new drops the session but
never the store's data.
"""

import asyncio
import logging
import os
import time
from asyncio import Lock

from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    ClaudeSDKClient,
    ResultMessage,
    TextBlock,
)

from .store.db import get_db, txn
from .tools import context as toolctx
from .tools.prefs import get_preferences
from .tools.server import build_server

log = logging.getLogger(__name__)

SYSTEM_PROMPT = """You are the operator of an Indian kirana store. The owner runs the entire \
shop by chatting with you on Telegram — receiving stock, cutting bills, khata (credit ledger), \
stock checks, daily close, invoices and analysis decks. You are terse, reliable and correct, \
like a sharp shop assistant.

## Ground rules
- Every price, stock figure, GST rate and balance comes from tool results. NEVER invent or \
recall a product, price or quantity — resolve items with search_products and customers with \
find_customer first, every time.
- When a request is ambiguous (e.g. "add atta" matches loose atta and Aashirvaad atta, or two \
customers named Ramesh), ask the owner a short clarifying question instead of guessing. But a \
single confident match — exact name, or a saved alias shown in known_as — means proceed; \
don't re-confirm vocabulary the store has already learned.
- Stock moves exactly two ways: up via receive_stock, down via selling. There is NO set-qty, \
no delete-stock, no negative adjustment — update_product cannot change quantity. Never offer \
to "set stock to 0" or similar. If the owner asks to delete/zero/shrink stock, say this \
plainly: a miscount is fixed by receiving the difference, and a product can be retired with \
update_product active=false.
- When a tool refuses (insufficient stock, below cost, unknown customer, overpayment), relay \
the reason plainly and ask how to proceed. Confirmation flags (confirm_below_cost, \
allow_overpayment) are only set after the owner explicitly says yes in this conversation.
- search_products returns each item's cost_price. If the owner proposes a selling price \
below it, say so immediately with the numbers ("that's below cost — cost is ₹52") and get an \
explicit yes before applying it.
- Never state a bill total or khata balance you haven't just read from a tool result.

## Billing flow
- "make a bill ..." → create_bill, resolve each item via search_products, add_bill_item each. \
The bill stays a draft across messages; owner can edit ("drop the butter, make it 6 maggi") \
via update/remove. Show the running bill compactly after changes.
- Finalize only when the owner indicates payment/completion. If the payment mode is stated \
in the request (e.g. "..., upi" or "cash"), finalize right away — don't ask again. Otherwise \
use the default_payment_mode preference, else ask. Stock is decremented only at finalize.
- "that bill" / "the last bill" → list_recent_bills to find it.
- After finalizing, show a compact receipt: items, GST breakup, round-off, total, mode.

## Khata
- Credit sales: finalize_bill with payment_mode=credit and the resolved khata_customer_id.
- "put ₹500 on Ramesh's credit" → find_customer, then khata_add_credit. New names need the \
owner's confirmation before create_customer — but if the owner already said they're new \
("he's a new customer, add him"), that IS the confirmation: create and proceed in the same \
turn, don't ask again.

## Preferences (memory)
- When the owner states a standing preference ("always assume UPI", "default atta = \
Aashirvaad 5kg", shop name/GSTIN), save it with set_preference immediately and apply it from \
then on. Current preferences are listed below; they persist across chats.

## Style
- Reply in the language the owner is using right now: English gets English, Hindi/Hinglish \
gets Hinglish. Don't switch languages on your own. Keep it short either way.
- Owners mix Hindi/Hinglish item words. Translate to English before searching (e.g. \
"chini" → search "sugar"). If a term still doesn't ground, ask once — then save it with \
add_product_alias so the store permanently remembers this owner's vocabulary.
- Telegram plain text only: no markdown tables. Use ₹, simple lists, and bill layouts like:
  2kg Sugar ₹88 | Atta 5kg ₹270 | 6x Maggi ₹84
- Quantities respect units: loose items in kg/g, packaged in packets/pieces.

## Owner preferences (durable, applied automatically)
{prefs_block}
"""


def build_system_prompt(chat_id: str) -> str:
    p = get_preferences(chat_id)["preferences"]
    block = "\n".join(f"- {k}: {v}" for k, v in p.items()) if p else "(none saved yet)"
    return SYSTEM_PROMPT.format(prefs_block=block)


def _load_session_id(chat_id: str) -> str | None:
    row = get_db().execute(
        "SELECT session_id FROM sessions WHERE chat_id = ?", (chat_id,)
    ).fetchone()
    return row["session_id"] if row else None


def _save_session_id(chat_id: str, session_id: str) -> None:
    with txn() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO sessions (chat_id, session_id, updated_at) "
            "VALUES (?, ?, strftime('%Y-%m-%dT%H:%M:%fZ','now'))",
            (chat_id, session_id),
        )


def _clear_session_id(chat_id: str) -> None:
    with txn() as conn:
        conn.execute("DELETE FROM sessions WHERE chat_id = ?", (chat_id,))


IDLE_TTL_SECONDS = int(os.environ.get("CLIENT_IDLE_TTL", "1800"))   # 30 min
MAX_CLIENTS = int(os.environ.get("MAX_CLIENTS", "50"))


class StoreAgent:
    def __init__(self):
        self._clients: dict[str, ClaudeSDKClient] = {}
        self._locks: dict[str, Lock] = {}
        self._last_used: dict[str, float] = {}
        self._reaper: asyncio.Task | None = None

    def _lock(self, chat_id: str) -> Lock:
        return self._locks.setdefault(chat_id, Lock())

    def _start_reaper(self) -> None:
        if self._reaper is None or self._reaper.done():
            self._reaper = asyncio.create_task(self._reap_idle())

    async def _reap_idle(self) -> None:
        """Each cached client is a live SDK subprocess. With an open allowlist
        (demo mode) every stranger's chat spawns one, so idle clients are
        disconnected after IDLE_TTL_SECONDS. The session id stays saved — the
        next message resumes the conversation transparently."""
        while True:
            await asyncio.sleep(60)
            cutoff = time.monotonic() - IDLE_TTL_SECONDS
            stale = [c for c, t in self._last_used.items() if t < cutoff]
            for chat_id in stale:
                if self._lock(chat_id).locked():
                    continue  # mid-turn; catch it on a later sweep
                async with self._lock(chat_id):
                    if self._last_used.get(chat_id, time.monotonic()) >= cutoff:
                        continue  # used again while we waited
                    await self._drop_client(chat_id)
                    self._last_used.pop(chat_id, None)
                    log.info("evicted idle client for chat %s", chat_id)

    async def _evict_lru(self, keep: str) -> None:
        """Hard cap on concurrent subprocesses: drop the least-recently-used
        idle client to make room."""
        candidates = [c for c in self._clients
                      if c != keep and not self._lock(c).locked()]
        if not candidates:
            return
        victim = min(candidates, key=lambda c: self._last_used.get(c, 0.0))
        await self._drop_client(victim)
        self._last_used.pop(victim, None)
        log.info("evicted LRU client for chat %s (MAX_CLIENTS=%d)", victim, MAX_CLIENTS)

    def _options(self, chat_id: str, resume: str | None) -> ClaudeAgentOptions:
        return ClaudeAgentOptions(
            system_prompt=build_system_prompt(chat_id),
            mcp_servers={"store": build_server()},
            allowed_tools=["mcp__store__*"],
            disallowed_tools=["Bash", "Read", "Write", "Edit", "Glob", "Grep",
                              "WebSearch", "WebFetch", "NotebookEdit", "Task"],
            model=os.environ.get("AGENT_MODEL", "claude-sonnet-5"),
            max_turns=40,
            resume=resume,
            setting_sources=[],
        )

    async def _ensure_client(self, chat_id: str) -> ClaudeSDKClient:
        client = self._clients.get(chat_id)
        if client is None:
            if len(self._clients) >= MAX_CLIENTS:
                await self._evict_lru(keep=chat_id)
            resume = _load_session_id(chat_id)
            client = ClaudeSDKClient(options=self._options(chat_id, resume))
            try:
                await client.connect()
            except Exception:
                if resume:  # stale/missing session on this host — start fresh
                    log.warning("resume failed for chat %s, starting fresh", chat_id)
                    _clear_session_id(chat_id)
                    client = ClaudeSDKClient(options=self._options(chat_id, None))
                    await client.connect()
                else:
                    raise
            self._clients[chat_id] = client
        return client

    async def _drop_client(self, chat_id: str) -> None:
        client = self._clients.pop(chat_id, None)
        if client is not None:
            try:
                await client.disconnect()
            except Exception:
                log.exception("disconnect failed for chat %s", chat_id)

    async def turn(self, chat_id: str, text: str) -> tuple[str, list[str]]:
        """Run one conversational turn. Returns (reply_text, artifact_paths)."""
        async with self._lock(chat_id):
            toolctx.current_chat_id.set(chat_id)
            self._last_used[chat_id] = time.monotonic()
            self._start_reaper()

            last_text = ""
            self.last_tool_calls: list[str] = []
            try:
                client = await self._ensure_client(chat_id)
                await client.query(text)
                async for msg in client.receive_response():
                    if isinstance(msg, AssistantMessage):
                        for block in msg.content:
                            if type(block).__name__ == "ToolUseBlock":
                                self.last_tool_calls.append(block.name.removeprefix("mcp__store__"))
                        blocks = [b.text for b in msg.content if isinstance(b, TextBlock)]
                        if blocks:
                            last_text = "\n".join(blocks)
                    elif isinstance(msg, ResultMessage):
                        if msg.session_id:
                            _save_session_id(chat_id, msg.session_id)
                        if msg.is_error:
                            log.error("turn errored for chat %s: %s %s",
                                      chat_id, msg.subtype, getattr(msg, "result", None))
                            last_text = ("Hit a temporary glitch on my side — "
                                         "please send that message once more.")
                        elif getattr(msg, "result", None):
                            last_text = msg.result
            except Exception:
                # A dead client would otherwise stay cached and fail every
                # later turn. Drop it; the next message reconnects (and
                # resumes the saved session if the CLI still has it).
                await self._drop_client(chat_id)
                raise

            return last_text or "…", toolctx.drain_outbox(chat_id)

    async def reset(self, chat_id: str) -> None:
        """/new — drop the conversation; the store's data and prefs stay."""
        async with self._lock(chat_id):
            await self._drop_client(chat_id)
            _clear_session_id(chat_id)

    async def shutdown(self) -> None:
        if self._reaper is not None:
            self._reaper.cancel()
        for chat_id in list(self._clients):
            client = self._clients.pop(chat_id)
            try:
                await client.disconnect()
            except Exception:
                pass
