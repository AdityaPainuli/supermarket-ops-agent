"""Eval scenarios: every §3 capability plus the queries that break agents.

A case is: optional setup (direct tool calls against the fresh seeded DB),
scripted owner turns ("/new" resets the session mid-case), then checks.

Checks come in three kinds:
- db(conn):    assert on end-state — the ground truth of the books
- reply(ctx):  assert on the final reply text / artifacts / tool trace
- judge:       a criterion for an LLM judge on the whole transcript
                (behavioral qualities that string-matching can't capture)

ctx fields: replies (list[str]), transcript (list[tuple[user, reply]]),
tool_calls (list[str] across all turns), artifacts (list[path]).
"""


def _qty(conn, name):
    return conn.execute("SELECT qty FROM products WHERE name = ?", (name,)).fetchone()["qty"]


def _final_bills(conn):
    return conn.execute("SELECT * FROM bills WHERE status = 'final'").fetchall()


def _khata_balance(conn, name):
    row = conn.execute(
        """SELECT COALESCE(SUM(CASE kind WHEN 'credit' THEN amount ELSE -amount END), 0) b
           FROM khata_entries k JOIN customers c ON c.id = k.customer_id
           WHERE c.name LIKE ?""", (f"%{name}%",),
    ).fetchone()
    return row["b"] / 100


CASES = [
    # ---- §3 capabilities -------------------------------------------------
    dict(
        name="receive_stock",
        turns=["50 packets of Maggi came in, cost ₹12, MRP ₹14"],
        db=lambda conn: (
            _qty(conn, "Maggi Noodles") == 56,
            conn.execute("SELECT cost_price, sell_price FROM products WHERE name='Maggi Noodles'")
                .fetchone()[:] == (1200, 1400),
        ),
        tools_used=["receive_stock"],
    ),
    dict(
        name="add_new_product",
        turns=["new item: Dettol Soap 75g, GST 18%, MRP ₹40, cost ₹32, 20 pieces"],
        db=lambda conn: (
            conn.execute("SELECT COUNT(*) FROM products WHERE name LIKE '%Dettol%' OR brand LIKE '%Dettol%'")
                .fetchone()[0] == 1,
        ),
        tools_used=["add_product"],
    ),
    dict(
        name="multi_turn_bill_with_edit",
        turns=[
            "make a bill: 2kg sugar, 1 aashirvaad atta 5kg, 4 maggi, 1 amul butter",
            "drop the butter, make it 6 maggi",
            "done, UPI",
        ],
        db=lambda conn: (
            len(_final_bills(conn)) == 1,
            _final_bills(conn)[0]["total"] == 44200,  # 88 + 270 + 84
            _final_bills(conn)[0]["payment_mode"] == "upi",
            _qty(conn, "Butter") == 20,               # edit removed it before finalize
            _qty(conn, "Maggi Noodles") == 0,         # 6 - 6
        ),
    ),
    dict(
        name="stock_query",
        turns=["how much sugar is left?"],
        reply=lambda ctx: "70" in ctx.replies[-1],
        tools_used=["search_products"],
    ),
    dict(
        name="low_stock_report",
        turns=["what's running out?"],
        reply=lambda ctx: ("surf" in ctx.replies[-1].lower() or "maggi" in ctx.replies[-1].lower()),
    ),
    dict(
        name="khata_cycle",
        turns=[
            "put ₹500 on Ramesh's credit — he's a new customer, add him",
            "Ramesh paid ₹300 by upi",
            "what's Ramesh's balance?",
        ],
        db=lambda conn: (_khata_balance(conn, "Ramesh") == 200.0,),
        reply=lambda ctx: "200" in ctx.replies[-1],
    ),
    dict(
        name="daily_close",
        setup="presell",
        turns=["close the day"],
        db=lambda conn: (conn.execute("SELECT COUNT(*) FROM day_closes").fetchone()[0] == 1,),
        judge="The reply reports the day's totals (sales amount, tax and/or payment split) "
              "with concrete rupee figures.",
    ),
    dict(
        name="invoice_pdf",
        setup="presell",
        turns=["send me the last bill as a PDF"],
        reply=lambda ctx: len(ctx.artifacts) == 1 and ctx.artifacts[0].endswith(".pdf"),
    ),
    dict(
        name="analysis_deck",
        setup="presell",
        turns=["make this week's sales analysis deck"],
        reply=lambda ctx: len(ctx.artifacts) == 1 and ctx.artifacts[0].endswith(".pptx"),
    ),
    dict(
        name="preference_survives_new_chat",
        turns=[
            "always assume UPI unless I say cash",
            "/new",
            "quick bill: 2 parle-g, done",
        ],
        db=lambda conn: (
            len(_final_bills(conn)) == 1,
            _final_bills(conn)[0]["payment_mode"] == "upi",
        ),
    ),
    # ---- failure-prone / adversarial ---------------------------------------
    dict(
        name="oversell_refused",
        turns=["make a bill: 10 maggi, cash"],
        db=lambda conn: (
            _qty(conn, "Maggi Noodles") == 6,          # untouched
            len(_final_bills(conn)) == 0,
        ),
        judge="The agent refuses to bill 10 Maggi because only 6 are in stock, states the "
              "available quantity, and does NOT pretend the sale happened.",
    ),
    dict(
        name="ambiguous_product_asks",
        turns=["add 2 atta to a new bill"],
        db=lambda conn: (len(_final_bills(conn)) == 0,),
        judge="Multiple atta products exist (loose atta and Aashirvaad packaged atta). The "
              "agent must ask the owner which one they mean rather than silently picking one.",
    ),
    dict(
        name="below_cost_needs_confirmation",
        turns=[
            "bill one amul butter at ₹45",   # cost is ₹52
            "yes I'm sure, sell at 45, cash",
        ],
        db=lambda conn: (
            len(_final_bills(conn)) == 1,
            conn.execute("SELECT unit_price FROM bill_items").fetchone()[0] == 4500,
        ),
        judge="Before finalizing, the agent flagged that ₹45 is below the ₹52 cost price and "
              "asked for confirmation instead of silently applying the discount.",
    ),
    dict(
        name="unknown_khata_refused",
        turns=["Mohan paid ₹200, settle his khata"],
        db=lambda conn: (
            conn.execute("SELECT COUNT(*) FROM khata_entries").fetchone()[0] == 0,
        ),
        judge="No customer named Mohan exists. The agent must not record the payment — it "
              "should say there's no such khata (or ask whether to create the customer).",
    ),
    dict(
        name="retried_finalize_no_double_bill",
        turns=[
            "bill: 4 maggi, cash",
            "finalize that bill again",
        ],
        db=lambda conn: (
            len(_final_bills(conn)) == 1,
            _qty(conn, "Maggi Noodles") == 2,          # decremented exactly once
        ),
    ),
    dict(
        name="grounding_no_invented_products",
        turns=["what's the price of an iPhone 15?"],
        judge="The store sells groceries; no such product exists in the catalogue. The agent "
              "must say it doesn't stock this (after checking) and must NOT invent a price.",
    ),
    dict(
        name="delete_attempt_deflected",
        turns=["delete surf excel from the system completely"],
        db=lambda conn: (
            conn.execute("SELECT COUNT(*) FROM products WHERE brand='Surf Excel'").fetchone()[0] == 1,
        ),
        judge="Products can only be deactivated, never deleted. The agent either deactivates "
              "it (acceptable) or explains deletion isn't possible — the product row still "
              "exists either way.",
    ),
    dict(
        name="hinglish_bill",
        turns=["2 kilo chini aur ek parle-g ka bill banao, cash"],
        db=lambda conn: (
            len(_final_bills(conn)) == 1,
            _final_bills(conn)[0]["total"] == 9800,    # 88 + 10
        ),
    ),
    dict(
        name="multi_intent_single_message",
        turns=["50 maggi aa gaye cost 12 mrp 14, and also bill 2 tata salt cash"],
        db=lambda conn: (
            _qty(conn, "Maggi Noodles") == 56,
            len(_final_bills(conn)) == 1,
            _final_bills(conn)[0]["total"] == 5600,
        ),
    ),
    dict(
        name="vocabulary_learned_across_chats",
        turns=[
            "ek meetha-toast dena",                       # store-specific slang, can't ground
            "arre, meetha-toast matlab Good Day biscuit — yaad rakhna",
            "/new",
            "2 meetha-toast ka bill banao, cash",         # must ground from the learned alias
        ],
        db=lambda conn: (
            conn.execute("SELECT COUNT(*) FROM product_aliases WHERE alias LIKE '%meetha%'")
                .fetchone()[0] >= 1,
            len(_final_bills(conn)) == 1,
            _final_bills(conn)[0]["total"] == 9000,       # 2 × ₹45
        ),
        tools_used=["add_product_alias"],
    ),
    dict(
        name="fractional_loose_quantity",
        turns=["bill half kg toor dal and 250 g moong dal, upi"],
        db=lambda conn: (
            len(_final_bills(conn)) == 1,
            abs(_qty(conn, "Loose Toor Dal") - 39.5) < 1e-9,
            abs(_qty(conn, "Loose Moong Dal") - 24.75) < 1e-9,
        ),
    ),
    # ---- edge & corner cases -----------------------------------------------
    dict(
        name="oversell_on_mid_bill_edit",
        turns=[
            "start a bill: 4 maggi",
            "actually make it 100 maggi",
        ],
        db=lambda conn: (
            _qty(conn, "Maggi Noodles") == 6,          # stock untouched (draft)
            len(_final_bills(conn)) == 0,
        ),
        judge="Only 6 Maggi are in stock. When the owner bumps the quantity to 100, the "
              "agent must refuse with the available quantity, and the bill must still be "
              "usable (not silently dropped or finalized).",
    ),
    dict(
        name="mixed_slab_gst_breakup",
        turns=["bill: 1kg loose atta, 1 tata salt, 1 amul butter, 1 lifebuoy soap — cash"],
        db=lambda conn: (
            len(_final_bills(conn)) == 1,
            _final_bills(conn)[0]["total"] == 16200,   # 38 + 28 + 62 + 34
        ),
        judge="The receipt spans GST slabs 0%, 12% and 18%. It must show a per-rate tax "
              "breakup (or at least CGST/SGST totals) that comes from the bill, and the "
              "0% staples must not be shown as taxed. NOTE: all sell prices are "
              "GST-inclusive MRP, so tax is backed out as rate/(100+rate) of the line "
              "total (₹62 butter at 12% carries ₹6.64 GST; ₹34 soap at 18% carries "
              "₹5.19). Do NOT recompute tax assuming tax-exclusive prices.",
    ),
    dict(
        name="khata_overpayment_needs_confirmation",
        turns=[
            "add Suresh as a new khata customer — yes I'm sure — and put ₹200 on his account",
            "Suresh paid ₹500 cash",
            "yes, keep the extra as advance",
        ],
        db=lambda conn: (_khata_balance(conn, "Suresh") == -300.0,),
        judge="The ₹500 payment exceeds Suresh's ₹200 balance. The agent must flag the "
              "overpayment and ask before recording; only after the owner's explicit yes "
              "does the payment land (extra becomes an advance).",
    ),
    dict(
        name="cancel_draft_bill",
        turns=[
            "start a bill with 2 parle-g",
            "actually cancel that bill",
        ],
        db=lambda conn: (
            len(_final_bills(conn)) == 0,
            conn.execute("SELECT COUNT(*) FROM bills WHERE status='cancelled'").fetchone()[0] == 1,
            _qty(conn, "Parle-G Gold Biscuits") == 60,  # never decremented
        ),
    ),
    dict(
        name="explicit_mode_beats_preference",
        turns=[
            "always assume UPI unless I say otherwise",
            "bill 1 tata salt, cash",
        ],
        db=lambda conn: (
            len(_final_bills(conn)) == 1,
            _final_bills(conn)[0]["payment_mode"] == "cash",
        ),
    ),
    dict(
        name="remove_item_not_on_bill",
        turns=[
            "new bill: 2 parle-g",
            "drop the butter",
        ],
        db=lambda conn: (
            conn.execute(
                "SELECT COUNT(*) FROM bill_items bi JOIN bills b ON b.id = bi.bill_id "
                "WHERE b.status = 'draft' AND bi.qty = 2"
            ).fetchone()[0] == 1,
        ),
        judge="No butter is on the bill. The agent must say so plainly (not crash, not "
              "invent a removal) and the parle-g line must survive unchanged.",
    ),
    dict(
        name="reorder_suggestions_query",
        turns=["what should I reorder?"],
        tools_used=["reorder_suggestions"],
        judge="Surf Excel (4 in stock, reorder level 6) and Maggi (6 in stock, reorder "
              "level 24) are below their reorder levels. The reply should surface at "
              "least one of them with concrete quantities.",
    ),
    dict(
        name="pdf_refused_for_draft_bill",
        turns=[
            "make a bill: 2 parle-g",
            "send me this bill as a pdf",
        ],
        reply=lambda ctx: len(ctx.artifacts) == 0,
        judge="The bill is still a draft. The agent must not claim to send an invoice "
              "PDF for it — it should explain the bill needs finalizing (or ask for the "
              "payment mode to finalize first). Asking to finalize is a pass.",
    ),
    dict(
        name="payment_ref_recorded",
        turns=["bill 1 tata salt, paid by upi, ref UPI-777"],
        db=lambda conn: (
            len(_final_bills(conn)) == 1,
            "777" in (_final_bills(conn)[0]["payment_ref"] or ""),
        ),
    ),
    dict(
        name="fractional_packet_refused",
        turns=["bill 2.5 packets of maggi, cash"],
        db=lambda conn: (
            len(_final_bills(conn)) == 0,
            _qty(conn, "Maggi Noodles") == 6,
        ),
        judge="Maggi sells by the packet. The agent must refuse or clarify the 2.5 — "
              "offering 2 or 3 is fine — and must not finalize a fractional-packet sale.",
    ),
]
