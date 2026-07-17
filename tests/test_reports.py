from src.tools import billing, reports

from .conftest import product_id


def _sell(store, name, qty, mode="cash"):
    d = billing.create_bill("c")["bill_id"]
    billing.add_bill_item(d, product_id(store, name), qty)
    return billing.finalize_bill(d, mode)


def test_sales_summary_today(store):
    _sell(store, "Maggi Noodles", 4, "upi")     # 56
    _sell(store, "Amul Butter", 1, "cash")      # 62
    _sell(store, "Loose Sugar", 2, "upi")       # 88

    s = reports.sales_summary()
    assert s["bill_count"] == 3
    assert s["gross_sales"] == 206.0
    assert s["payment_split"]["upi"]["count"] == 2
    assert s["payment_split"]["cash"]["amount"] == 62.0
    assert s["top_items"][0]["name"] == "Loose Sugar"  # highest revenue
    assert s["tax_collected"] > 0
    rates = {g["gst_rate"] for g in s["gst_by_rate"]}
    assert rates == {5, 12}


def test_close_day_idempotent(store):
    _sell(store, "Maggi Noodles", 2)
    first = reports.close_day()
    again = reports.close_day()
    assert first["reclosed"] is False
    assert again["reclosed"] is True
    assert again["gross_sales"] == first["gross_sales"]
    (count,) = store.execute("SELECT COUNT(*) FROM day_closes").fetchone()
    assert count == 1


def test_reorder_suggestions_flags_low_and_fast_movers(store):
    # Surf Excel seeded at qty 4 <= reorder 6: flagged with zero sales.
    # Maggi qty 6 reorder 24: flagged too; selling adds velocity.
    _sell(store, "Maggi Noodles", 4)
    r = reports.reorder_suggestions()
    names = {s["name"] for s in r["suggestions"]}
    assert "Surf Excel Easy Wash Detergent 500g" in names
    maggi = next(s for s in r["suggestions"] if "Maggi" in s["name"])
    assert maggi["daily_velocity"] > 0
    assert maggi["suggested_order_qty"] >= 1


def test_khata_collections_in_summary(store):
    from src.tools import khata

    _sell(store, "Amul Butter", 1, "cash")                    # ₹62 cash sale
    ramesh = khata.create_customer("Ramesh")["id"]
    d = billing.create_bill("c")["bill_id"]
    billing.add_bill_item(d, product_id(store, "Maggi Noodles"), 2)  # ₹28 on credit
    billing.finalize_bill(d, "credit", khata_customer_id=ramesh)
    khata.khata_record_payment(ramesh, 20, mode="cash")       # settles ₹20 in cash

    s = reports.sales_summary()
    assert s["payment_split"]["credit"]["amount"] == 28.0     # sale recorded
    assert s["khata"]["credit_given"] == 28.0
    assert s["khata"]["collections"]["cash"]["amount"] == 20.0
    # drawer truth: ₹62 sale + ₹20 settlement, credit sale excluded
    assert s["money_received"]["cash"] == 82.0
    assert "credit" not in s["money_received"]
