"""Khata (customer credit ledger). Balance is derived from the entry log —
credits minus payments — so the ledger is always auditable and can't drift.

Guardrails: entries need an existing customer id (no silent creation), and a
payment larger than the outstanding balance needs explicit confirmation.
"""

import sqlite3

from ..store.db import get_db, txn
from ..store.gst import to_paise
from .errors import ToolError

PAYMENT_MODES = ("cash", "upi", "card")


def _balance_paise(customer_id: int, conn=None) -> int:
    conn = conn or get_db()
    (bal,) = conn.execute(
        """SELECT COALESCE(SUM(CASE kind WHEN 'credit' THEN amount ELSE -amount END), 0)
           FROM khata_entries WHERE customer_id = ?""",
        (customer_id,),
    ).fetchone()
    return bal


def _get_customer(customer_id: int, conn=None) -> sqlite3.Row:
    conn = conn or get_db()
    row = conn.execute("SELECT * FROM customers WHERE id = ?", (customer_id,)).fetchone()
    if row is None:
        raise ToolError(
            f"No customer with id {customer_id}. Use find_customer; "
            "if they're new, confirm with the owner and use create_customer."
        )
    return row


def _customer_dict(row: sqlite3.Row, conn=None) -> dict:
    return {
        "id": row["id"],
        "name": row["name"],
        "phone": row["phone"],
        "balance": _balance_paise(row["id"], conn) / 100,
    }


def find_customer(query: str) -> dict:
    tokens = [t for t in query.lower().split() if t]
    if not tokens:
        raise ToolError("Empty customer search.")
    rows = get_db().execute("SELECT * FROM customers").fetchall()
    matches = [r for r in rows if all(t in r["name"].lower() for t in tokens)] \
        or [r for r in rows if any(t in r["name"].lower() for t in tokens)]
    return {
        "query": query,
        "matches": [_customer_dict(r) for r in matches[:8]],
        "note": None if matches else
                "No such customer. Confirm with owner before create_customer.",
    }


def create_customer(name: str, phone: str | None = None) -> dict:
    if not name.strip():
        raise ToolError("Customer name required.")
    try:
        with txn() as conn:
            cur = conn.execute(
                "INSERT INTO customers (name, phone) VALUES (?, ?)", (name.strip(), phone)
            )
            return _customer_dict(_get_customer(cur.lastrowid, conn), conn)
    except sqlite3.IntegrityError:
        existing = get_db().execute(
            "SELECT * FROM customers WHERE name = ? COLLATE NOCASE", (name.strip(),)
        ).fetchone()
        raise ToolError(f"Customer '{name}' already exists (id {existing['id']}).")


def khata_add_credit(customer_id: int, amount: float, note: str | None = None) -> dict:
    amount_p = to_paise(amount)
    if amount_p <= 0:
        raise ToolError("Credit amount must be positive.")
    with txn() as conn:
        customer = _get_customer(customer_id, conn)
        conn.execute(
            "INSERT INTO khata_entries (customer_id, kind, amount, note) "
            "VALUES (?, 'credit', ?, ?)",
            (customer_id, amount_p, note),
        )
        return _customer_dict(customer, conn)


def khata_record_payment(customer_id: int, amount: float, mode: str = "cash",
                         allow_overpayment: bool = False) -> dict:
    if mode not in PAYMENT_MODES:
        raise ToolError(f"mode must be one of {PAYMENT_MODES}")
    amount_p = to_paise(amount)
    if amount_p <= 0:
        raise ToolError("Payment amount must be positive.")
    with txn() as conn:
        customer = _get_customer(customer_id, conn)
        balance = _balance_paise(customer_id, conn)
        if amount_p > balance and not allow_overpayment:
            raise ToolError(
                f"{customer['name']} owes ₹{balance / 100}, payment of ₹{amount} exceeds it. "
                "Confirm with the owner, then retry with allow_overpayment=true "
                "(the extra becomes an advance)."
            )
        conn.execute(
            "INSERT INTO khata_entries (customer_id, kind, amount, mode) "
            "VALUES (?, 'payment', ?, ?)",
            (customer_id, amount_p, mode),
        )
        return _customer_dict(customer, conn)


def khata_balance(customer_id: int | None = None) -> dict:
    conn = get_db()
    if customer_id is not None:
        customer = _get_customer(customer_id, conn)
        entries = conn.execute(
            "SELECT kind, amount, mode, note, created_at FROM khata_entries "
            "WHERE customer_id = ? ORDER BY id DESC LIMIT 10",
            (customer_id,),
        ).fetchall()
        return _customer_dict(customer, conn) | {
            "recent_entries": [
                {"kind": e["kind"], "amount": e["amount"] / 100, "mode": e["mode"],
                 "note": e["note"], "at": e["created_at"]}
                for e in entries
            ]
        }
    rows = conn.execute("SELECT * FROM customers ORDER BY name").fetchall()
    accounts = [_customer_dict(r, conn) for r in rows]
    outstanding = [a for a in accounts if a["balance"] > 0]
    return {
        "outstanding_accounts": outstanding,
        "total_outstanding": round(sum(a["balance"] for a in outstanding), 2),
    }
