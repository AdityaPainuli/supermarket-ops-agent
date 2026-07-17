from src.tools import billing

from .conftest import product_id


def test_double_finalize_decrements_once(store):
    maggi = product_id(store, "Maggi Noodles")
    draft = billing.create_bill("chat1")["bill_id"]
    billing.add_bill_item(draft, maggi, 4)

    first = billing.finalize_bill(draft, "upi", payment_ref="UPI-1")
    retry = billing.finalize_bill(draft, "upi", payment_ref="UPI-1")  # Telegram redelivery

    assert retry["already_finalized"] is True
    assert retry["bill_no"] == first["bill_no"]
    assert retry["total"] == first["total"]
    qty = store.execute("SELECT qty FROM products WHERE id = ?", (maggi,)).fetchone()["qty"]
    assert qty == 2  # 6 - 4, exactly once


def test_retry_with_different_mode_does_not_mutate(store):
    draft = billing.create_bill("chat1")["bill_id"]
    billing.add_bill_item(draft, product_id(store, "Amul Butter"), 1)
    billing.finalize_bill(draft, "upi")
    retry = billing.finalize_bill(draft, "cash")  # stale retry with different args
    assert retry["already_finalized"] is True
    assert retry["payment_mode"] == "upi"  # stored bill wins


def test_double_credit_finalize_writes_one_khata_entry(store):
    from src.tools import khata

    ramesh = khata.create_customer("Ramesh")["id"]
    draft = billing.create_bill("chat1")["bill_id"]
    billing.add_bill_item(draft, product_id(store, "Amul Butter"), 1)
    billing.finalize_bill(draft, "credit", khata_customer_id=ramesh)
    billing.finalize_bill(draft, "credit", khata_customer_id=ramesh)
    assert khata.khata_balance(ramesh)["balance"] == 62.0
    (count,) = store.execute("SELECT COUNT(*) FROM khata_entries").fetchone()
    assert count == 1


def test_update_id_dedup_mechanism(store):
    # the transport-level guard: INSERT OR IGNORE, rowcount 0 => duplicate
    cur = store.execute("INSERT OR IGNORE INTO processed_updates (update_id) VALUES (42)")
    assert cur.rowcount == 1
    cur = store.execute("INSERT OR IGNORE INTO processed_updates (update_id) VALUES (42)")
    assert cur.rowcount == 0
