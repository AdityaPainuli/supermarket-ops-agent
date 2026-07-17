"""Telegram transport.

Responsibilities (and nothing else — no business logic lives here):
- long polling via python-telegram-bot
- idempotency at the edge: every update_id is recorded with INSERT OR IGNORE;
  redelivered updates are dropped before they reach the agent
- per-chat FIFO queue: messages arriving while a turn runs are processed in
  order, one turn at a time per chat, chats in parallel
- owner allowlist (OWNER_CHAT_IDS)
- sends the agent's reply, plus any artifacts (PDF/PPTX) the tools queued in
  the per-turn outbox, and a typing indicator while the agent thinks
- /start and /new commands
"""

import asyncio
import logging
import os
from pathlib import Path

from telegram import Update
from telegram.constants import ChatAction
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from .agent import StoreAgent
from .store.db import get_db, txn

log = logging.getLogger(__name__)

WELCOME = (
    "Namaste! I run your kirana store.\n\n"
    "Try:\n"
    "• 50 packets of Maggi came in, cost ₹12, MRP ₹14\n"
    "• make a bill: 2kg sugar, 1 aashirvaad atta, 4 maggi, UPI\n"
    "• how much sugar is left? / what's running out?\n"
    "• put ₹500 on Ramesh's credit · Ramesh paid ₹300\n"
    "• today's sales? / close the day\n"
    "• send me that bill as a PDF · make this week's analysis deck\n"
    "• always assume UPI unless I say cash\n\n"
    "/new starts a fresh chat — the store's books and your preferences stay."
)


def _allowed_chats() -> set[str]:
    raw = os.environ.get("OWNER_CHAT_IDS", "").strip()
    return {c.strip() for c in raw.split(",") if c.strip()}


class Transport:
    def __init__(self, agent: StoreAgent):
        self.agent = agent
        self.queues: dict[str, asyncio.Queue] = {}
        self.workers: dict[str, asyncio.Task] = {}
        self.allowed = _allowed_chats()

    # -- idempotency ------------------------------------------------------
    @staticmethod
    def _first_delivery(update_id: int) -> bool:
        with txn() as conn:
            cur = conn.execute(
                "INSERT OR IGNORE INTO processed_updates (update_id) VALUES (?)",
                (update_id,),
            )
            return cur.rowcount == 1

    def _authorized(self, chat_id: str) -> bool:
        return not self.allowed or chat_id in self.allowed

    # -- per-chat serialization --------------------------------------------
    def _enqueue(self, chat_id: str, coro_factory) -> None:
        queue = self.queues.setdefault(chat_id, asyncio.Queue())
        queue.put_nowait(coro_factory)
        if chat_id not in self.workers or self.workers[chat_id].done():
            self.workers[chat_id] = asyncio.create_task(self._drain(chat_id))

    async def _drain(self, chat_id: str) -> None:
        queue = self.queues[chat_id]
        while not queue.empty():
            coro_factory = await queue.get()
            try:
                await coro_factory()
            except Exception:
                log.exception("turn failed for chat %s", chat_id)

    # -- handlers ----------------------------------------------------------
    async def on_message(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if update.message is None or not update.message.text:
            return
        if not self._first_delivery(update.update_id):
            log.info("duplicate update %s dropped", update.update_id)
            return
        chat_id = str(update.message.chat_id)
        if not self._authorized(chat_id):
            await update.message.reply_text(
                "This store's books are private. Ask the owner to add your chat id: "
                f"{chat_id}"
            )
            return
        text = update.message.text
        self._enqueue(chat_id, lambda: self._run_turn(update, ctx, chat_id, text))

    async def _run_turn(self, update, ctx, chat_id: str, text: str) -> None:
        typing = asyncio.create_task(self._keep_typing(ctx, update.message.chat_id))
        try:
            reply, artifacts = await self.agent.turn(chat_id, text)
        except Exception:
            log.exception("agent turn crashed")
            reply, artifacts = "Something went wrong on my side — try that again.", []
        finally:
            typing.cancel()
        await update.message.reply_text(reply[:4096])
        for path in artifacts:
            p = Path(path)
            if p.exists():
                await update.message.reply_document(document=p.open("rb"), filename=p.name)
            else:
                log.error("artifact missing: %s", path)

    @staticmethod
    async def _keep_typing(ctx, chat_id) -> None:
        try:
            while True:
                await ctx.bot.send_chat_action(chat_id=chat_id, action=ChatAction.TYPING)
                await asyncio.sleep(5)
        except asyncio.CancelledError:
            pass

    async def on_non_text(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        """Voice notes, photos, stickers... — say so instead of looking dead."""
        if update.message is None or not self._first_delivery(update.update_id):
            return
        if not self._authorized(str(update.message.chat_id)):
            return
        await update.message.reply_text(
            "I can only read text right now — type it out and I'm on it. "
            "(Voice notes and photos are on the roadmap.)"
        )

    async def on_start(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if update.message and self._first_delivery(update.update_id):
            await update.message.reply_text(WELCOME)

    async def on_new(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if update.message is None or not self._first_delivery(update.update_id):
            return
        chat_id = str(update.message.chat_id)
        if not self._authorized(chat_id):
            return
        await self.agent.reset(chat_id)
        await update.message.reply_text(
            "Fresh chat. Stock, bills, khata and your preferences are all still here."
        )


def build_application(agent: StoreAgent) -> Application:
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    if not token:
        raise SystemExit("TELEGRAM_BOT_TOKEN is not set")
    transport = Transport(agent)
    app = Application.builder().token(token).build()
    app.add_handler(CommandHandler("start", transport.on_start))
    app.add_handler(CommandHandler("new", transport.on_new))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, transport.on_message))
    app.add_handler(MessageHandler(~filters.TEXT & ~filters.COMMAND, transport.on_non_text))
    return app
