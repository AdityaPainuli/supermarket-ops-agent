"""Inventory: search (the grounding entry point), add, receive, stock queries.

There is deliberately no delete — products are deactivated, never removed,
so stock history and old bills always resolve.
"""

import sqlite3

from ..store.db import get_db, txn
from ..store.gst import to_paise
from .errors import ToolError

VALID_UNITS = ("kg", "g", "litre", "ml", "packet", "dozen", "piece")
VALID_RATES = (0, 5, 12, 18, 28)


def _product_dict(row: sqlite3.Row) -> dict:
    return {
        "id": row["id"],
        "name": row["name"],
        "brand": row["brand"],
        "variant": row["variant"],
        "unit": row["unit"],
        "is_loose": bool(row["is_loose"]),
        "hsn": row["hsn"],
        "gst_rate": row["gst_rate"],
        "cost_price": row["cost_price"] / 100,
        "sell_price": row["sell_price"] / 100,
        "qty": row["qty"],
        "reorder_level": row["reorder_level"],
        "active": bool(row["active"]),
    }


def _get_product(product_id: int, conn=None) -> sqlite3.Row:
    conn = conn or get_db()
    row = conn.execute("SELECT * FROM products WHERE id = ?", (product_id,)).fetchone()
    if row is None:
        raise ToolError(f"No product with id {product_id}. Use search_products to find the right item.")
    return row


def search_products(query: str, include_inactive: bool = False) -> dict:
    """Token match over name/brand/variant plus learned aliases. Returns ranked
    candidates — the model disambiguates with the owner when more than one
    plausibly matches, and teaches new vocabulary via add_product_alias."""
    tokens = [t for t in query.lower().split() if t]
    if not tokens:
        raise ToolError("Empty search query.")
    conn = get_db()
    rows = conn.execute(
        "SELECT * FROM products" + ("" if include_inactive else " WHERE active = 1")
    ).fetchall()
    aliases: dict[int, list[str]] = {}
    for a in conn.execute("SELECT product_id, alias FROM product_aliases").fetchall():
        aliases.setdefault(a["product_id"], []).append(a["alias"].lower())
    scored = []
    for row in rows:
        hay = " ".join(
            filter(None, (row["name"], row["brand"], row["variant"],
                          *aliases.get(row["id"], ())))
        ).lower()
        hits = sum(1 for t in tokens if t in hay)
        if hits:
            scored.append((hits, row["name"], row))
    scored.sort(key=lambda s: (-s[0], s[1]))
    return {
        "query": query,
        "matches": [
            _product_dict(r) | ({"known_as": aliases[r["id"]]} if r["id"] in aliases else {})
            for _, _, r in scored[:8]
        ],
        "note": "No matches — try the English name; if it's local vocabulary for an "
                "existing item, save it with add_product_alias once resolved."
                if not scored else None,
    }


def add_product_alias(product_id: int, alias: str) -> dict:
    alias = alias.strip().lower()
    if not alias:
        raise ToolError("Alias required.")
    with txn() as conn:
        product = _get_product(product_id, conn)
        try:
            conn.execute(
                "INSERT INTO product_aliases (product_id, alias) VALUES (?, ?)",
                (product_id, alias),
            )
        except sqlite3.IntegrityError:
            existing = conn.execute(
                "SELECT product_id FROM product_aliases WHERE alias = ? COLLATE NOCASE",
                (alias,),
            ).fetchone()
            raise ToolError(
                f"'{alias}' is already an alias for product id {existing['product_id']}."
            )
        saved = [r["alias"] for r in conn.execute(
            "SELECT alias FROM product_aliases WHERE product_id = ?", (product_id,)
        ).fetchall()]
    return {"product": _product_dict(product), "aliases": saved}


def add_product(
    name: str,
    unit: str,
    gst_rate: float,
    cost_price: float,
    sell_price: float,
    is_loose: bool = False,
    brand: str | None = None,
    variant: str | None = None,
    hsn: str = "",
    reorder_level: float = 0,
    opening_qty: float = 0,
    confirm_below_cost: bool = False,
) -> dict:
    if unit not in VALID_UNITS:
        raise ToolError(f"unit must be one of {VALID_UNITS}")
    if gst_rate not in VALID_RATES:
        raise ToolError(f"gst_rate must be one of {VALID_RATES}")
    cost_p, sell_p = to_paise(cost_price), to_paise(sell_price)
    if sell_p < cost_p and not confirm_below_cost:
        raise ToolError(
            f"Sell price ₹{sell_price} is below cost ₹{cost_price}. "
            "Confirm with the owner, then retry with confirm_below_cost=true."
        )
    if opening_qty < 0 or reorder_level < 0:
        raise ToolError("opening_qty and reorder_level must be non-negative.")
    try:
        with txn() as conn:
            cur = conn.execute(
                """INSERT INTO products (name, brand, variant, unit, is_loose, hsn,
                       gst_rate, cost_price, sell_price, qty, reorder_level)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (name, brand, variant, unit, int(is_loose), hsn,
                 gst_rate, cost_p, sell_p, opening_qty, reorder_level),
            )
            product_id = cur.lastrowid
    except sqlite3.IntegrityError:
        existing = get_db().execute(
            """SELECT id FROM products WHERE name = ? COLLATE NOCASE
               AND IFNULL(brand,'') = IFNULL(?,'') COLLATE NOCASE
               AND IFNULL(variant,'') = IFNULL(?,'') COLLATE NOCASE""",
            (name, brand, variant),
        ).fetchone()
        raise ToolError(
            f"'{name}' ({variant or 'no variant'}) already exists"
            + (f" as product id {existing['id']}" if existing else "")
            + ". Use receive_stock or update_product instead."
        )
    return _product_dict(_get_product(product_id))


def receive_stock(
    product_id: int,
    qty: float,
    cost_price: float | None = None,
    sell_price: float | None = None,
) -> dict:
    if qty <= 0:
        raise ToolError("qty must be positive.")
    with txn() as conn:
        row = _get_product(product_id, conn)
        if not row["is_loose"] and row["unit"] not in ("kg", "g", "litre", "ml") \
                and qty != int(qty):
            raise ToolError(
                f"{row['name']} is stocked by the {row['unit']} — received quantity "
                f"must be a whole number, got {qty:g}."
            )
        cost_p = to_paise(cost_price) if cost_price is not None else row["cost_price"]
        sell_p = to_paise(sell_price) if sell_price is not None else row["sell_price"]
        conn.execute(
            "UPDATE products SET qty = qty + ?, cost_price = ?, sell_price = ?, active = 1 "
            "WHERE id = ?",
            (qty, cost_p, sell_p, product_id),
        )
        updated = _product_dict(_get_product(product_id, conn))
    if sell_p < cost_p:
        updated["warning"] = "Sell price is now below cost — flag this to the owner."
    return updated


def get_stock(product_id: int) -> dict:
    return _product_dict(_get_product(product_id))


def low_stock_report() -> dict:
    rows = get_db().execute(
        "SELECT * FROM products WHERE active = 1 AND qty <= reorder_level ORDER BY qty / MAX(reorder_level, 0.0001)"
    ).fetchall()
    return {"low_stock": [_product_dict(r) | {"shortfall": r["reorder_level"] - r["qty"]} for r in rows]}


def update_product(product_id: int, confirm_below_cost: bool = False, **fields) -> dict:
    allowed = {"name", "brand", "variant", "unit", "hsn", "gst_rate",
               "cost_price", "sell_price", "reorder_level", "active"}
    updates = {k: v for k, v in fields.items() if v is not None and k in allowed}
    if not updates:
        raise ToolError(f"Nothing to update. Updatable fields: {sorted(allowed)}")
    if "unit" in updates and updates["unit"] not in VALID_UNITS:
        raise ToolError(f"unit must be one of {VALID_UNITS}")
    if "gst_rate" in updates and updates["gst_rate"] not in VALID_RATES:
        raise ToolError(f"gst_rate must be one of {VALID_RATES}")
    for money_field in ("cost_price", "sell_price"):
        if money_field in updates:
            updates[money_field] = to_paise(updates[money_field])
    if "active" in updates:
        updates["active"] = int(bool(updates["active"]))
    with txn() as conn:
        row = _get_product(product_id, conn)
        new_cost = updates.get("cost_price", row["cost_price"])
        new_sell = updates.get("sell_price", row["sell_price"])
        if new_sell < new_cost and not confirm_below_cost:
            raise ToolError(
                f"This would set sell price below cost ({new_sell / 100} < {new_cost / 100}). "
                "Confirm with the owner, then retry with confirm_below_cost=true."
            )
        sets = ", ".join(f"{k} = ?" for k in updates)
        conn.execute(f"UPDATE products SET {sets} WHERE id = ?", (*updates.values(), product_id))
        return _product_dict(_get_product(product_id, conn))
