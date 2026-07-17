# Supermarket Ops Agent

A conversational agent that runs an Indian kirana store end-to-end from Telegram: stock-in,
billing, khata, daily close, GST invoices as PDF, analysis decks as PPTX. The chat is the
product — no panel, no forms, no intent router.

**Bot:** [@Sharma_kirana_bot](https://t.me/Sharma_kirana_bot) (live during review)
**Demo video (4–5 min):** [demo/demo.mp4](demo/demo.mp4) — stock-in → multi-turn bill with edit →
oversell guard → khata cycle → PDF invoice → analysis deck → preference surviving `/new`

## Harness: Claude Agent SDK (Python)

The SDK provides exactly the control loop this task needs — observe → reason → act → feed
result back — with in-process custom tools (`@tool` + `create_sdk_mcp_server`), one
`ClaudeSDKClient` session per Telegram chat, and session resume across restarts. Natural
language goes straight to the model with 27 store tools; the model plans and chains calls
(resolve product → add to bill → show running total) within a turn. There is zero
intent-matching code in the repo.

## Skill / tool surface

Thin, safe tools over SQLite — `src/tools/`:

- **inventory** — `search_products` (fuzzy, ranked candidates: the grounding entry point),
  `add_product`, `add_product_alias` (the agent teaches the store this owner's vocabulary —
  "meetha-toast = Good Day" — saved to DB, grounds forever after, even in a /new chat),
  `receive_stock`, `get_stock`, `low_stock_report`, `update_product`
- **billing** — `create_bill`, `add/update/remove_bill_item`, `set_item_price`, `get_bill`,
  `finalize_bill`, `cancel_bill`, `list_draft_bills`, `list_recent_bills`
- **khata** — `find_customer`, `create_customer`, `khata_add_credit`,
  `khata_record_payment`, `khata_balance`
- **reports** — `sales_summary`, `close_day`, `reorder_suggestions` (14-day sales velocity)
- **artifacts** — `generate_invoice_pdf` (reportlab), `generate_analysis_deck`
  (python-pptx + matplotlib)
- **memory** — `get_preferences` / `set_preference`

Ambiguity is resolved by the model, not code: search tools return candidate lists, and the
system prompt tells the agent to ask ("Which atta — loose or Aashirvaad 5kg?") when more
than one plausibly matches.

## The hard parts

- **Grounding** — every price/stock/GST figure comes from tool results; products enter only
  via `add_product`/seed. The prompt forbids inventing figures; the tools make it unnecessary.
- **Oversell guard** — at the data layer: finalize decrements with
  `UPDATE products SET qty = qty - :q WHERE id = :id AND qty >= :q` inside one
  `BEGIN IMMEDIATE` transaction; any miss rolls the whole bill back with exact shortages.
  `CHECK (qty >= 0)` backstops it.
- **GST correctness** — integer-paise `Decimal` math (`src/store/gst.py`): GST-inclusive MRP,
  per-line back-out `taxable = total × 100/(100+rate)`, CGST/SGST split that always sums
  exactly, rate-wise breakup, grand total rounded to the rupee with an explicit round-off line.
- **Multi-turn bills** — drafts live in the DB, edited across any number of messages; stock
  moves only at finalize.
- **Idempotency** — two layers: every Telegram `update_id` is `INSERT OR IGNORE`d at the
  transport (redeliveries never reach the agent), and finalize is a status transition
  (`WHERE status='draft'`) — a retried finalize returns the stored bill, never double-bills.
- **Concurrency** — per-chat FIFO queue serializes a chat; cross-chat writes are serialized
  by `BEGIN IMMEDIATE` + atomic conditional updates. `tests/test_concurrency.py` proves
  stock is conserved under competing finalizes and stock-ins from real threads.
- **Guardrails** — below-cost sales and khata overpayments refuse until the owner explicitly
  confirms (the confirm flag is a tool parameter the model may only set after asking); khata
  entries require an existing customer; there is **no delete tool** — products deactivate;
  `OWNER_CHAT_IDS` allowlists who can operate the store.
- **Memory across sessions** — preferences (default payment mode, brand defaults, shop
  name/GSTIN for invoices) live in a DB table and are injected into the system prompt at
  session start. `/new` drops the conversation, never the store.

Business rules live where the data changes — in tools and SQL, not in the prompt.
The why behind the non-obvious choices (session eviction, artifact outbox, khata
money-vs-sales, GST slab convention, append-only stock) is in [DECISIONS.md](DECISIONS.md).

## Known trade-offs (deliberate)

- **Stock only moves up via `receive_stock` and down via sales.** There is no
  qty-edit or delete: an inflated count can't be silently "corrected" away, which is
  exactly the guardrail the brief asks for. The escape hatches are honest ones — a
  miscounted stock-in is fixed by receiving the difference; a wrong sale is visible in
  the books rather than erased. Shrinkage/wastage tracking would need an audited
  `adjust_stock(reason)` tool; out of scope here.
- **At-most-once message processing.** An update is marked processed before the turn
  runs, so a crash mid-turn drops that message instead of risking a double-billing on
  Telegram's redelivery. Finalize is idempotent anyway; we chose "owner retypes one
  message" over "owner double-charges a customer".
- **One store, shared books.** Bills, khata and reports are store-global, not
  per-chat. In demo mode (empty `OWNER_CHAT_IDS`) every chat operates the same shop —
  by design, so a reviewer sees a coherent store. Idle agent sessions are evicted
  after 30 min (`CLIENT_IDLE_TTL`), capped at `MAX_CLIENTS`; conversations resume
  transparently.
- **Draft bills persist until finalized or cancelled.** Abandoned drafts never touch
  stock and cost nothing; `list_draft_bills` recovers them.
- **First message of a session is slower** — the SDK loads tool schemas on demand
  before the first tool call.
- **Deploy note:** the container runs as root — Railway volumes mount root-owned and a
  non-root user cannot open SQLite on `/data` (verified: first boot failed exactly there).
  Fine for a single-service demo container.

## Run it

```bash
pip install claude-agent-sdk python-telegram-bot reportlab python-pptx matplotlib
cp .env.example .env   # ANTHROPIC_API_KEY, TELEGRAM_BOT_TOKEN — loaded automatically at startup
python -m src.main     # Telegram bot (long polling)
python -m src.cli      # local REPL, no Telegram needed
pytest                 # 61 unit tests: GST, oversell, idempotency, concurrency, guardrails
```

Deploy: Dockerfile + `railway.toml`; attach a volume at `/data` (SQLite, session
transcripts, artifacts survive restarts and redeploys).

Evals: `evals/` contains a scenario dataset covering every capability plus the failure
modes (ambiguity, oversell, retries, Hinglish, khata edges) with a runner that asserts on
tool calls, DB end-state and judge-scored replies.
