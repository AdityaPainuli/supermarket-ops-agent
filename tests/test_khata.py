from src.tools import khata


def test_khata_cycle(store):
    # "put ₹500 on Ramesh's credit" -> "Ramesh paid ₹300" -> "Ramesh's balance?"
    ramesh = khata.create_customer("Ramesh", phone="98xxxxxx01")["id"]
    assert khata.khata_add_credit(ramesh, 500, note="groceries")["balance"] == 500.0
    assert khata.khata_record_payment(ramesh, 300, mode="upi")["balance"] == 200.0

    detail = khata.khata_balance(ramesh)
    assert detail["balance"] == 200.0
    assert [e["kind"] for e in detail["recent_entries"]] == ["payment", "credit"]


def test_find_customer_fuzzy(store):
    khata.create_customer("Ramesh Kumar")
    khata.create_customer("Suresh Yadav")
    matches = khata.find_customer("ramesh")["matches"]
    assert [m["name"] for m in matches] == ["Ramesh Kumar"]
    assert khata.find_customer("xyz")["matches"] == []


def test_all_outstanding_view(store):
    r = khata.create_customer("Ramesh")["id"]
    s = khata.create_customer("Suresh")["id"]
    khata.create_customer("Settled Singh")
    khata.khata_add_credit(r, 500)
    khata.khata_add_credit(s, 150)

    view = khata.khata_balance()
    assert view["total_outstanding"] == 650.0
    assert {a["name"] for a in view["outstanding_accounts"]} == {"Ramesh", "Suresh"}
