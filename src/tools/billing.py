"""Billing: draft bills built over multiple turns, atomic finalize.

The hard guarantees live here, not in the prompt:

- Oversell guard: finalize decrements stock with
  `UPDATE products SET qty = qty - :q WHERE id = :id AND qty >= :q`
  inside one BEGIN IMMEDIATE transaction; any rowcount of 0 rolls the whole
  bill back and reports exact shortages.
- Idempotency: finalize is a status transition draft -> final. A retried
  finalize sees status 'final' and returns the stored bill unchanged — stock
  is never decremented twice.
- Below-cost guard: price overrides under cost need confirm_below_cost=true.
- Draft edits never touch stock; only finalize does.
"""

import sqlite3
from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from ..store.db import get_db, txn
from ..store.gst import LineTax, bill_totals, line_breakup, rate_wise_breakup, to_paise
from .errors import ToolError
from .inventory import _get_product

IST = ZoneInfo("Asia/Kolkata")
PAYMENT_MODES = ("cash", "upi", "card", "credit")


def _get_bill_row(bill_id: int, conn=None) -> sqlite3.Row:
    conn = conn or get_db()
    row = conn.execute("SELECT * FROM bills WHERE id = ?", (bill_id,)).fetchone()
    if row is None:
        raise ToolError(f"No bill with id {bill_id}. Use list_draft_bills to find open drafts.")
    return row


def _require_draft(bill_id: int, conn) -> sqlite3.Row:
    row = _get_bill_row(bill_id, conn)
    if row["status"] != "draft":
        raise ToolError(f"Bill {bill_id} is {row['status']} — it can no longer be edited.")
    return row


def _line_taxes(items: list[sqlite3.Row]) -> list[LineTax]:
    return [
        LineTax(
            line_total=i["line_total"], taxable=i["taxable_value"],
            cgst=i["cgst"], sgst=i["sgst"], gst_rate=Decimal(str(i["gst_rate"])),
        )
        for i in items
    ]


def _recompute_totals(bill_id: int, conn) -> None:
    items = conn.execute("SELECT * FROM bill_items WHERE bill_id = ?", (bill_id,)).fetchall()
    t = bill_totals(_line_taxes(items)) if items else None
    conn.execute(
        "UPDATE bills SET subtotal = ?, cgst = ?, sgst = ?, round_off = ?, total = ? WHERE id = ?",
        (t.subtotal, t.cgst, t.sgst, t.round_off, t.total, bill_id) if t
        else (None, None, None, None, None, bill_id),
    )


def _bill_dict(bill_id: int, conn=None) -> dict:
    conn = conn or get_db()
    bill = _get_bill_row(bill_id, conn)
    items = conn.execute(
        "SELECT * FROM bill_items WHERE bill_id = ? ORDER BY id", (bill_id,)
    ).fetchall()
    breakup = rate_wise_breakup(_line_taxes(items))
    return {
        "bill_id": bill["id"],
        "bill_no": bill["bill_no"],
        "status": bill["status"],
        "customer": bill["customer_name"],
        "customer_id": bill["customer_id"],
        "payment_mode": bill["payment_mode"],
        "payment_ref": bill["payment_ref"],
        "items": [
            {
                "product_id": i["product_id"],
                "name": i["name_snapshot"],
                "hsn": i["hsn"],
                "qty": i["qty"],
                "unit": i["unit"],
                "unit_price": i["unit_price"] / 100,
                "gst_rate": i["gst_rate"],
                "line_total": i["line_total"] / 100,
            }
            for i in items
        ],
        "tax_breakup": [
            {"gst_rate": float(b["gst_rate"]), "taxable": b["taxable"] / 100,
             "cgst": b["cgst"] / 100, "sgst": b["sgst"] / 100}
            for b in breakup
        ],
        "subtotal": (bill["subtotal"] or 0) / 100,
        "cgst": (bill["cgst"] or 0) / 100,
        "sgst": (bill["sgst"] or 0) / 100,
        "round_off": (bill["round_off"] or 0) / 100,
        "total": (bill["total"] or 0) / 100,
        "created_at": bill["created_at"],
        "finalized_at": bill["finalized_at"],
    }


def _snapshot_item(conn, bill_id: int, product: sqlite3.Row, qty: float,
                   unit_price_paise: int | None = None) -> None:
    price = unit_price_paise if unit_price_paise is not None else product["sell_price"]
    tax = line_breakup(Decimal(str(qty)), price, Decimal(str(product["gst_rate"])))
    conn.execute(
        """INSERT INTO bill_items (bill_id, product_id, name_snapshot, hsn, unit, qty,
               unit_price, gst_rate, taxable_value, cgst, sgst, line_total)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT (bill_id, product_id) DO UPDATE SET
               qty = excluded.qty, unit_price = excluded.unit_price,
               taxable_value = excluded.taxable_value, cgst = excluded.cgst,
               sgst = excluded.sgst, line_total = excluded.line_total""",
        (bill_id, product["id"],
         " ".join(filter(None, (product["brand"], product["name"], product["variant"]))),
         product["hsn"], product["unit"], qty, price, product["gst_rate"],
         tax.taxable, tax.cgst, tax.sgst, tax.line_total),
    )


FRACTIONAL_UNITS = ("kg", "g", "litre", "ml")


def _check_unit_qty(product: sqlite3.Row, qty: float) -> None:
    """Loose / weight-volume items sell fractional; packets, pieces and
    dozens only sell whole."""
    if product["is_loose"] or product["unit"] in FRACTIONAL_UNITS:
        return
    if qty != int(qty):
        raise ToolError(
            f"{product['name']} sells by the {product['unit']} — quantity must be "
            f"a whole number, got {qty:g}."
        )


def _check_stock(product: sqlite3.Row, qty: float) -> None:
    if qty > product["qty"]:
        raise ToolError(
            f"Only {product['qty']:g} {product['unit']} of {product['name']} in stock — "
            f"cannot bill {qty:g}. Offer the available quantity or receive stock first."
        )


def create_bill(chat_id: str, customer_name: str | None = None) -> dict:
    with txn() as conn:
        cur = conn.execute(
            "INSERT INTO bills (chat_id, customer_name) VALUES (?, ?)",
            (chat_id, customer_name),
        )
        return _bill_dict(cur.lastrowid, conn)


def list_recent_bills(chat_id: str, limit: int = 5) -> dict:
    rows = get_db().execute(
        "SELECT id FROM bills WHERE chat_id = ? AND status = 'final' "
        "ORDER BY finalized_at DESC, id DESC LIMIT ?",
        (chat_id, max(1, min(limit, 20))),
    ).fetchall()
    return {"recent_bills": [_bill_dict(r["id"]) for r in rows]}


def list_draft_bills(chat_id: str) -> dict:
    rows = get_db().execute(
        "SELECT id FROM bills WHERE chat_id = ? AND status = 'draft' ORDER BY id", (chat_id,)
    ).fetchall()
    return {"drafts": [_bill_dict(r["id"]) for r in rows]}


def add_bill_item(bill_id: int, product_id: int, qty: float) -> dict:
    if qty <= 0:
        raise ToolError("qty must be positive.")
    with txn() as conn:
        _require_draft(bill_id, conn)
        product = _get_product(product_id, conn)
        if not product["active"]:
            raise ToolError(f"{product['name']} is inactive — reactivate via update_product first.")
        existing = conn.execute(
            "SELECT qty FROM bill_items WHERE bill_id = ? AND product_id = ?",
            (bill_id, product_id),
        ).fetchone()
        if existing:
            raise ToolError(
                f"{product['name']} is already on the bill with qty {existing['qty']:g}. "
                "Use update_bill_item with the new total quantity."
            )
        _check_unit_qty(product, qty)
        _check_stock(product, qty)
        _snapshot_item(conn, bill_id, product, qty)
        _recompute_totals(bill_id, conn)
        return _bill_dict(bill_id, conn)


def update_bill_item(bill_id: int, product_id: int, qty: float) -> dict:
    if qty <= 0:
        raise ToolError("qty must be positive — use remove_bill_item to drop an item.")
    with txn() as conn:
        _require_draft(bill_id, conn)
        product = _get_product(product_id, conn)
        row = conn.execute(
            "SELECT unit_price FROM bill_items WHERE bill_id = ? AND product_id = ?",
            (bill_id, product_id),
        ).fetchone()
        if row is None:
            raise ToolError(f"{product['name']} is not on bill {bill_id}.")
        _check_unit_qty(product, qty)
        _check_stock(product, qty)
        _snapshot_item(conn, bill_id, product, qty, unit_price_paise=row["unit_price"])
        _recompute_totals(bill_id, conn)
        return _bill_dict(bill_id, conn)


def remove_bill_item(bill_id: int, product_id: int) -> dict:
    with txn() as conn:
        _require_draft(bill_id, conn)
        cur = conn.execute(
            "DELETE FROM bill_items WHERE bill_id = ? AND product_id = ?",
            (bill_id, product_id),
        )
        if cur.rowcount == 0:
            raise ToolError(f"Product {product_id} is not on bill {bill_id}.")
        _recompute_totals(bill_id, conn)
        return _bill_dict(bill_id, conn)


def set_item_price(bill_id: int, product_id: int, unit_price: float,
                   confirm_below_cost: bool = False) -> dict:
    price_p = to_paise(unit_price)
    with txn() as conn:
        _require_draft(bill_id, conn)
        product = _get_product(product_id, conn)
        row = conn.execute(
            "SELECT qty FROM bill_items WHERE bill_id = ? AND product_id = ?",
            (bill_id, product_id),
        ).fetchone()
        if row is None:
            raise ToolError(f"{product['name']} is not on bill {bill_id}.")
        if price_p < product["cost_price"] and not confirm_below_cost:
            raise ToolError(
                f"₹{unit_price} is below cost ₹{product['cost_price'] / 100} for "
                f"{product['name']}. Confirm with the owner, then retry with "
                "confirm_below_cost=true."
            )
        _snapshot_item(conn, bill_id, product, row["qty"], unit_price_paise=price_p)
        _recompute_totals(bill_id, conn)
        return _bill_dict(bill_id, conn)


def get_bill(bill_id: int) -> dict:
    return _bill_dict(bill_id)


def cancel_bill(bill_id: int) -> dict:
    with txn() as conn:
        _require_draft(bill_id, conn)
        conn.execute("UPDATE bills SET status = 'cancelled' WHERE id = ?", (bill_id,))
        return _bill_dict(bill_id, conn)


def _next_bill_no(conn) -> str:
    today = datetime.now(IST).strftime("%Y%m%d")
    prefix = f"INV-{today}-"
    (count,) = conn.execute(
        "SELECT COUNT(*) FROM bills WHERE bill_no LIKE ?", (prefix + "%",)
    ).fetchone()
    return f"{prefix}{count + 1:03d}"


def finalize_bill(bill_id: int, payment_mode: str, payment_ref: str | None = None,
                  khata_customer_id: int | None = None) -> dict:
    if payment_mode not in PAYMENT_MODES:
        raise ToolError(f"payment_mode must be one of {PAYMENT_MODES}")
    with txn() as conn:
        bill = _get_bill_row(bill_id, conn)

        if bill["status"] == "final":
            # Idempotent retry: return the stored bill, touch nothing.
            return _bill_dict(bill_id, conn) | {"already_finalized": True}
        if bill["status"] == "cancelled":
            raise ToolError(f"Bill {bill_id} was cancelled and cannot be finalized.")

        items = conn.execute(
            "SELECT * FROM bill_items WHERE bill_id = ?", (bill_id,)
        ).fetchall()
        if not items:
            raise ToolError(f"Bill {bill_id} has no items.")

        customer_id = bill["customer_id"]
        if payment_mode == "credit":
            customer_id = khata_customer_id or customer_id
            if customer_id is None:
                raise ToolError(
                    "Credit sale needs a khata customer. Resolve one with find_customer "
                    "(or create_customer) and pass khata_customer_id."
                )
            if conn.execute("SELECT 1 FROM customers WHERE id = ?", (customer_id,)).fetchone() is None:
                raise ToolError(f"No customer with id {customer_id}.")

        # Oversell guard: conditional decrement per item, all-or-nothing.
        shortages = []
        for item in items:
            cur = conn.execute(
                "UPDATE products SET qty = qty - ? WHERE id = ? AND qty >= ?",
                (item["qty"], item["product_id"], item["qty"]),
            )
            if cur.rowcount == 0:
                available = conn.execute(
                    "SELECT qty FROM products WHERE id = ?", (item["product_id"],)
                ).fetchone()
                shortages.append(
                    f"{item['name_snapshot']}: need {item['qty']:g}, "
                    f"have {available['qty'] if available else 0:g}"
                )
        if shortages:
            raise ToolError("Insufficient stock — bill not finalized. " + "; ".join(shortages))
        # (raising rolls back every decrement above)

        _recompute_totals(bill_id, conn)
        total = conn.execute("SELECT total FROM bills WHERE id = ?", (bill_id,)).fetchone()["total"]

        cur = conn.execute(
            """UPDATE bills SET status = 'final', bill_no = ?, payment_mode = ?,
                   payment_ref = ?, customer_id = ?,
                   finalized_at = strftime('%Y-%m-%dT%H:%M:%fZ','now')
               WHERE id = ? AND status = 'draft'""",
            (_next_bill_no(conn), payment_mode, payment_ref, customer_id, bill_id),
        )
        if cur.rowcount != 1:  # unreachable inside the txn, kept as a hard backstop
            raise ToolError(f"Bill {bill_id} state changed mid-finalize; retry.")

        if payment_mode == "credit":
            conn.execute(
                "INSERT INTO khata_entries (customer_id, kind, amount, bill_id, note) "
                "VALUES (?, 'credit', ?, ?, ?)",
                (customer_id, total, bill_id, f"Bill {bill_id} on credit"),
            )

        return _bill_dict(bill_id, conn)
