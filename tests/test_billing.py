import pytest

from src.tools import billing
from src.tools.errors import ToolError

from .conftest import product_id


@pytest.fixture
def draft(store):
    return billing.create_bill("chat1")["bill_id"]


def test_bill_builds_over_multiple_calls(store, draft):
    atta = product_id(store, "Aashirvaad Atta")
    sugar = product_id(store, "Loose Sugar")
    maggi = product_id(store, "Maggi Noodles")

    billing.add_bill_item(draft, sugar, 2)
    billing.add_bill_item(draft, atta, 1)
    bill = billing.add_bill_item(draft, maggi, 4)

    assert len(bill["items"]) == 3
    # 2kg sugar @44 + 1 atta @270 + 4 maggi @14 = 88 + 270 + 56 = 414
    assert bill["total"] == 414.0
    assert bill["status"] == "draft"


def test_edit_and_remove_items(store, draft):
    maggi = product_id(store, "Maggi Noodles")
    butter = product_id(store, "Amul Butter")

    billing.add_bill_item(draft, maggi, 4)
    billing.add_bill_item(draft, butter, 1)
    # "drop the butter, make it 6 maggi"
    billing.remove_bill_item(draft, butter)
    bill = billing.update_bill_item(draft, maggi, 6)

    assert [i["name"] for i in bill["items"]] == ["Nestlé Maggi Noodles 70g"]
    assert bill["items"][0]["qty"] == 6
    assert bill["total"] == 84.0


def test_draft_never_touches_stock(store, draft):
    maggi = product_id(store, "Maggi Noodles")
    before = store.execute("SELECT qty FROM products WHERE id = ?", (maggi,)).fetchone()["qty"]
    billing.add_bill_item(draft, maggi, 4)
    billing.update_bill_item(draft, maggi, 6)
    after = store.execute("SELECT qty FROM products WHERE id = ?", (maggi,)).fetchone()["qty"]
    assert before == after


def test_finalize_decrements_stock_and_numbers_bill(store, draft):
    maggi = product_id(store, "Maggi Noodles")
    billing.add_bill_item(draft, maggi, 4)
    bill = billing.finalize_bill(draft, "upi", payment_ref="UPI-123")

    assert bill["status"] == "final"
    assert bill["bill_no"].startswith("INV-")
    assert bill["payment_mode"] == "upi"
    qty = store.execute("SELECT qty FROM products WHERE id = ?", (maggi,)).fetchone()["qty"]
    assert qty == 2  # seeded 6, sold 4


def test_finalized_bill_rejects_edits(store, draft):
    maggi = product_id(store, "Maggi Noodles")
    billing.add_bill_item(draft, maggi, 2)
    billing.finalize_bill(draft, "cash")
    with pytest.raises(ToolError, match="final"):
        billing.add_bill_item(draft, product_id(store, "Amul Butter"), 1)


def test_add_duplicate_item_directs_to_update(store, draft):
    maggi = product_id(store, "Maggi Noodles")
    billing.add_bill_item(draft, maggi, 2)
    with pytest.raises(ToolError, match="update_bill_item"):
        billing.add_bill_item(draft, maggi, 2)


def test_price_override_snapshot_survives_qty_update(store, draft):
    maggi = product_id(store, "Maggi Noodles")
    billing.add_bill_item(draft, maggi, 2)
    billing.set_item_price(draft, maggi, 13)
    bill = billing.update_bill_item(draft, maggi, 3)
    assert bill["items"][0]["unit_price"] == 13.0
    assert bill["items"][0]["line_total"] == 39.0


def test_cancel_draft(store, draft):
    bill = billing.cancel_bill(draft)
    assert bill["status"] == "cancelled"
    with pytest.raises(ToolError, match="cancelled"):
        billing.finalize_bill(draft, "cash")


def test_empty_bill_cannot_finalize(store, draft):
    with pytest.raises(ToolError, match="no items"):
        billing.finalize_bill(draft, "cash")


def test_list_recent_bills_newest_first(store, draft):
    maggi = product_id(store, "Maggi Noodles")
    billing.add_bill_item(draft, maggi, 1)
    first = billing.finalize_bill(draft, "cash")
    d2 = billing.create_bill("chat1")["bill_id"]
    billing.add_bill_item(d2, maggi, 1)
    second = billing.finalize_bill(d2, "upi")

    recent = billing.list_recent_bills("chat1")["recent_bills"]
    assert [b["bill_no"] for b in recent] == [second["bill_no"], first["bill_no"]]
    assert billing.list_recent_bills("other")["recent_bills"] == []


def test_list_draft_bills_scoped_to_chat(store, draft):
    billing.create_bill("other-chat")
    drafts = billing.list_draft_bills("chat1")["drafts"]
    assert [d["bill_id"] for d in drafts] == [draft]


def test_credit_finalize_writes_khata_entry(store, draft):
    from src.tools import khata

    ramesh = khata.create_customer("Ramesh")["id"]
    maggi = product_id(store, "Maggi Noodles")
    billing.add_bill_item(draft, maggi, 2)
    bill = billing.finalize_bill(draft, "credit", khata_customer_id=ramesh)
    assert bill["total"] == 28.0
    assert khata.khata_balance(ramesh)["balance"] == 28.0


def test_credit_finalize_requires_customer(store, draft):
    billing.add_bill_item(draft, product_id(store, "Maggi Noodles"), 1)
    with pytest.raises(ToolError, match="khata customer"):
        billing.finalize_bill(draft, "credit")
    with pytest.raises(ToolError, match="No customer"):
        billing.finalize_bill(draft, "credit", khata_customer_id=999)
