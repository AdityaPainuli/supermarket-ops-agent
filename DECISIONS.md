# Architecture decisions

Short records of the non-obvious choices and why. Companion to the README's
"hard parts" section — that says *what*, this says *why this way and not the other way*.

## 1. Session lifecycle: one SDK client per chat, evicted when idle

Each chat gets its own `ClaudeSDKClient` — a live subprocess with the full
conversation context. That's the right isolation model, but a subprocess per
stranger is a real cost with an open allowlist (demo mode). So: a reaper
disconnects clients idle for 30 min (`CLIENT_IDLE_TTL`), and `MAX_CLIENTS`
(default 50) is a hard cap with LRU eviction.

Eviction is free because the session id is persisted in SQLite and passed as
`resume` on reconnect: the next message from an evicted chat picks the
conversation up where it left off. The owner never notices. This is also the
crash-recovery path — a client that dies mid-turn is dropped and rebuilt the
same way.

## 2. Artifact delivery: per-chat outbox dict, deliberately NOT a ContextVar

Tempting simplification that must not happen: "just set an outbox ContextVar
per turn." It doesn't work. The SDK spawns its message-reader task once at
`connect()`; `loop.create_task` snapshots contextvars at creation, and every
tool handler inherits that snapshot. A per-turn `outbox.set(...)` from the
transport reaches handlers only on the client's first turn — after that, PDFs
generate on disk but never reach Telegram, while the agent says "sent".

Hence `src/tools/context.py`: tools push to a module-level dict keyed by
chat_id; the transport drains it after each turn. `current_chat_id` stays a
ContextVar only because it's constant for a client's whole life, so the stale
snapshot is always correct. Regression test:
`test_artifact_from_stale_task_context_still_delivered`.

## 3. Money vs sales: khata settlements are money, not sales

A credit sale and its settlement are two events, possibly days apart:

- credit bill → a **sale** (stock moves, GST liability arises), zero money in
- khata payment later → **money in**, not a sale (no stock, no GST event)

So the day close reports both views separately: `payment_split` is sales by
mode (credit included — it *is* revenue), and `money_received` is drawer truth
per mode = non-credit bill payments + khata collections that day. Tax stays
sale-based because GST liability arises at the point of sale, not settlement.
Without this split, the owner's evening drawer count never matches the report,
which is the main thing a daily close is *for*.

## 4. GST: assignment-era slabs, integer paise, back-out from MRP

- Slabs are the assignment doc's convention (0 / 5 / 12 / 18 / 28 — loose
  staples 0%, packaged staples 5%, FMCG 12–18%), enforced by a CHECK
  constraint. India's Sept-2025 "GST 2.0" collapsed most of this to 5/18; we
  deliberately match the doc's rubric, not the current tariff. One real-world
  correction kept: fresh eggs (HSN 0407) are exempt, seeded at 0%.
- All money is INTEGER paise end-to-end; `Decimal` only at the edges. Sell
  prices are GST-inclusive (kirana MRP convention), so tax is backed out per
  line (`taxable = total × 100/(100+rate)`), CGST/SGST split so parts always
  sum exactly, grand total rounded to the rupee with an explicit round-off
  line. No floats touch the books.

## 5. Stock is append-only in spirit: up via receive, down via finalize

No delete tool, no qty edit. `update_product` deliberately excludes `qty`.
An inflated count can't be silently corrected away — that's the guardrail
itself, not a missing feature. Miscounted stock-in → receive the difference;
wrong sale → visible in the books. A proper shrinkage/wastage flow would be an
audited `adjust_stock(reason)` tool; consciously out of scope.

Unit integrality lives at the same layer: loose items and kg/g/litre/ml sell
fractional, packet/piece/dozen only whole — enforced in `add_bill_item` /
`update_bill_item` / `receive_stock`, not the prompt.

Known edge we chose to keep: eggs are stocked by the `dozen`, so "give me 6
eggs" (0.5 dozen) is refused by the whole-unit guard and the agent has to
offer a full dozen or relay the refusal. That's the stocking unit telling the
truth — the shop buys and counts eggs by the dozen. A store that sells single
eggs should carry them as `piece` (one `update_product` away); we prefer that
explicit re-unit over letting fractional "dozens" blur what the guard means
for every other packaged item.

## 6. Idempotency: at-most-once transport + idempotent finalize

Telegram redelivers updates. Two independent layers:

1. Transport: every `update_id` is `INSERT OR IGNORE`d **before** processing.
   A crash mid-turn therefore drops that message rather than replaying it —
   we chose "owner retypes one message" over "owner double-charges a customer".
2. Data: finalize is a status transition (`WHERE status='draft'`); a retried
   finalize returns the stored bill and never touches stock twice.

## 7. Slow artifact rendering runs off the event loop

reportlab + matplotlib take seconds; inline they froze every chat (single
event loop). Artifact tools run via `asyncio.to_thread` (contextvars
propagate; the DB layer is thread-local so connections are safe), serialized
by a render lock because pyplot's global state is not thread-safe. One chat
building a deck no longer blocks another chat's billing.

## 8. Where the model may touch numbers (and where it may not)

Audited explicitly: the prompt does no book-keeping math. Every figure the
owner sees — totals, GST breakup, round-off, balances, velocity — is read
from a tool result, and the prompt forbids stating any it hasn't just read.
The one numeric act in the prompt (warning early when a proposed price is
below the cost from `search_products`) is a UX duplicate; the enforcing check
lives in the tools and survives without the prompt.

What the model legitimately computes is *argument construction* — turning
language into tool inputs: "250g" → 0.25 kg (units), "10% off" → an absolute
price for `set_item_price`, "last month" → a date range. That translation is
the irreducible job of an agent; the invariant we defend is that nothing
model-computed becomes ledger truth without passing a tool-side guard
(oversell, below-cost floor, whole-unit, overpayment, status transitions).

## 9. Vocabulary is learned, never hardcoded

No alias dictionary in code — that's the intent-router trap the brief warns
about. The model translates Hindi/Hinglish natively; store-specific slang
("meetha-toast" = Good Day) is taught once by the owner, written by the agent
to the `product_aliases` table via `add_product_alias`, and surfaces in every
future `search_products` result as `known_as` — including in a `/new` chat.
