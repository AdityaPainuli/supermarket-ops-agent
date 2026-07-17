import sqlite3

import pytest

from src.store.db import connect, txn
from src.store.seed import SEED_PRODUCTS, seed_if_empty


@pytest.fixture
def conn():
    c = connect(":memory:")
    yield c
    c.close()


def test_schema_loads_and_seeds(conn):
    assert seed_if_empty(conn) == len(SEED_PRODUCTS)
    (count,) = conn.execute("SELECT COUNT(*) FROM products").fetchone()
    assert count == len(SEED_PRODUCTS)


def test_seed_is_idempotent(conn):
    seed_if_empty(conn)
    assert seed_if_empty(conn) == 0


def test_negative_stock_rejected_by_check(conn):
    seed_if_empty(conn)
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE products SET qty = -1 WHERE id = 1")


def test_txn_rolls_back_on_error(conn):
    seed_if_empty(conn)
    (before,) = conn.execute("SELECT qty FROM products WHERE id = 1").fetchone()
    with pytest.raises(RuntimeError):
        with txn(conn):
            conn.execute("UPDATE products SET qty = qty - 1 WHERE id = 1")
            raise RuntimeError("boom")
    (after,) = conn.execute("SELECT qty FROM products WHERE id = 1").fetchone()
    assert after == before


def test_conditional_decrement_guard(conn):
    # the oversell mechanism: UPDATE .. WHERE qty >= :q, check rowcount
    seed_if_empty(conn)
    row = conn.execute("SELECT id, qty FROM products WHERE name = 'Maggi Noodles'").fetchone()
    cur = conn.execute(
        "UPDATE products SET qty = qty - ? WHERE id = ? AND qty >= ?",
        (row["qty"] + 1, row["id"], row["qty"] + 1),
    )
    assert cur.rowcount == 0  # refused, no change
    cur = conn.execute(
        "UPDATE products SET qty = qty - ? WHERE id = ? AND qty >= ?",
        (2, row["id"], 2),
    )
    assert cur.rowcount == 1


def test_duplicate_bill_item_rejected(conn):
    seed_if_empty(conn)
    conn.execute("INSERT INTO bills (chat_id) VALUES ('c1')")
    bill_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    item = (bill_id, 1, "x", "1101", "kg", 1, 100, 0, 100, 0, 0, 100)
    sql = """INSERT INTO bill_items
             (bill_id, product_id, name_snapshot, hsn, unit, qty, unit_price,
              gst_rate, taxable_value, cgst, sgst, line_total)
             VALUES (?,?,?,?,?,?,?,?,?,?,?,?)"""
    conn.execute(sql, item)
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(sql, item)
