"""Concurrency: competing finalizes and stock-ins from real threads (each
thread gets its own SQLite connection to the same file DB) must never drive
stock negative or lose quantity."""

from concurrent.futures import ThreadPoolExecutor

from src.tools import billing, inventory
from src.tools.errors import ToolError

from .conftest import product_id


def test_competing_finalizes_never_oversell(store):
    maggi = product_id(store, "Maggi Noodles")  # seeded qty 6
    drafts = []
    for i in range(4):
        d = billing.create_bill(f"chat{i}")["bill_id"]
        billing.add_bill_item(d, maggi, 2)  # 4 bills x 2 = 8 wanted, only 6 exist
        drafts.append(d)

    def finalize(bill_id):
        try:
            return ("ok", billing.finalize_bill(bill_id, "cash"))
        except ToolError as e:
            return ("refused", str(e))

    with ThreadPoolExecutor(max_workers=4) as ex:
        results = list(ex.map(finalize, drafts))

    ok = [r for r in results if r[0] == "ok"]
    refused = [r for r in results if r[0] == "refused"]
    assert len(ok) == 3 and len(refused) == 1
    assert "Insufficient stock" in refused[0][1]

    qty = store.execute("SELECT qty FROM products WHERE id = ?", (maggi,)).fetchone()["qty"]
    assert qty == 0  # 6 - 3*2, conserved exactly, never negative


def test_sale_and_stock_in_interleaved(store):
    butter = product_id(store, "Amul Butter")  # seeded qty 20

    def sell(i):
        d = billing.create_bill(f"s{i}")["bill_id"]
        billing.add_bill_item(d, butter, 2)
        billing.finalize_bill(d, "upi")

    def receive(i):
        inventory.receive_stock(butter, 5)

    with ThreadPoolExecutor(max_workers=8) as ex:
        futures = [ex.submit(sell, i) for i in range(5)] + \
                  [ex.submit(receive, i) for i in range(3)]
        for f in futures:
            f.result()

    qty = store.execute("SELECT qty FROM products WHERE id = ?", (butter,)).fetchone()["qty"]
    assert qty == 20 - 5 * 2 + 3 * 5  # 25, nothing lost to races


def test_parallel_receives_conserve_quantity(store):
    salt = product_id(store, "Tata Salt")  # seeded 50
    with ThreadPoolExecutor(max_workers=8) as ex:
        for f in [ex.submit(inventory.receive_stock, salt, 1) for _ in range(20)]:
            f.result()
    qty = store.execute("SELECT qty FROM products WHERE id = ?", (salt,)).fetchone()["qty"]
    assert qty == 70
