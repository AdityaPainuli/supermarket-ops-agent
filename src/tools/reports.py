"""Reports: sales summaries, daily close, reorder suggestions.

Business dates are IST (Asia/Kolkata); timestamps in the DB are UTC, so date
ranges convert IST midnight bounds to UTC before comparing.
"""

import json
import math
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from ..store.db import get_db, txn
from .errors import ToolError

IST = ZoneInfo("Asia/Kolkata")
UTC = ZoneInfo("UTC")


def _today_ist() -> str:
    return datetime.now(IST).date().isoformat()


def _utc_bounds(from_date: str, to_date: str) -> tuple[str, str]:
    try:
        start_d, end_d = date.fromisoformat(from_date), date.fromisoformat(to_date)
    except ValueError:
        raise ToolError("Dates must be YYYY-MM-DD.")
    if end_d < start_d:
        raise ToolError("to_date is before from_date.")
    fmt = "%Y-%m-%dT%H:%M:%S.000Z"
    start = datetime.combine(start_d, time.min, IST).astimezone(UTC).strftime(fmt)
    end = datetime.combine(end_d + timedelta(days=1), time.min, IST).astimezone(UTC).strftime(fmt)
    return start, end


def sales_summary(from_date: str | None = None, to_date: str | None = None) -> dict:
    from_date = from_date or _today_ist()
    to_date = to_date or from_date
    start, end = _utc_bounds(from_date, to_date)
    conn = get_db()

    bills = conn.execute(
        "SELECT * FROM bills WHERE status = 'final' AND finalized_at >= ? AND finalized_at < ?",
        (start, end),
    ).fetchall()

    by_mode: dict[str, dict] = {}
    for b in bills:
        row = by_mode.setdefault(b["payment_mode"], {"count": 0, "amount": 0})
        row["count"] += 1
        row["amount"] += b["total"]

    top_items = conn.execute(
        """SELECT bi.name_snapshot AS name, SUM(bi.qty) AS qty_sold,
                  SUM(bi.line_total) AS revenue, bi.unit
           FROM bill_items bi JOIN bills b ON b.id = bi.bill_id
           WHERE b.status = 'final' AND b.finalized_at >= ? AND b.finalized_at < ?
           GROUP BY bi.product_id ORDER BY revenue DESC LIMIT 10""",
        (start, end),
    ).fetchall()

    # Khata money movement. A credit bill is a sale with no money in; the
    # settlement days later is money in with no sale. Without this, the
    # day-close "cash vs UPI" never matches the cash actually in the drawer.
    khata_collections = conn.execute(
        """SELECT mode, COUNT(*) AS n, SUM(amount) AS amt FROM khata_entries
           WHERE kind = 'payment' AND created_at >= ? AND created_at < ?
           GROUP BY mode ORDER BY mode""",
        (start, end),
    ).fetchall()
    (khata_credit_given,) = conn.execute(
        """SELECT COALESCE(SUM(amount), 0) FROM khata_entries
           WHERE kind = 'credit' AND created_at >= ? AND created_at < ?""",
        (start, end),
    ).fetchone()

    gst_by_rate = conn.execute(
        """SELECT bi.gst_rate, SUM(bi.taxable_value) AS taxable,
                  SUM(bi.cgst) AS cgst, SUM(bi.sgst) AS sgst
           FROM bill_items bi JOIN bills b ON b.id = bi.bill_id
           WHERE b.status = 'final' AND b.finalized_at >= ? AND b.finalized_at < ?
           GROUP BY bi.gst_rate ORDER BY bi.gst_rate""",
        (start, end),
    ).fetchall()

    # Actual money received per mode = bill payments (credit sales excluded —
    # no money changed hands) + khata settlements collected today.
    money_received: dict[str, int] = {}
    for mode, v in by_mode.items():
        if mode != "credit":
            money_received[mode] = money_received.get(mode, 0) + v["amount"]
    for r in khata_collections:
        money_received[r["mode"]] = money_received.get(r["mode"], 0) + r["amt"]

    return {
        "from_date": from_date,
        "to_date": to_date,
        "bill_count": len(bills),
        "gross_sales": sum(b["total"] for b in bills) / 100,
        "tax_collected": sum((b["cgst"] or 0) + (b["sgst"] or 0) for b in bills) / 100,
        "payment_split": {
            mode: {"count": v["count"], "amount": v["amount"] / 100}
            for mode, v in sorted(by_mode.items())
        },
        "khata": {
            "collections": {
                r["mode"]: {"count": r["n"], "amount": r["amt"] / 100}
                for r in khata_collections
            },
            "total_collected": sum(r["amt"] for r in khata_collections) / 100,
            "credit_given": khata_credit_given / 100,
        },
        "money_received": {
            mode: amt / 100 for mode, amt in sorted(money_received.items())
        },
        "top_items": [
            {"name": t["name"], "qty_sold": t["qty_sold"], "unit": t["unit"],
             "revenue": t["revenue"] / 100}
            for t in top_items
        ],
        "gst_by_rate": [
            {"gst_rate": g["gst_rate"], "taxable": g["taxable"] / 100,
             "cgst": g["cgst"] / 100, "sgst": g["sgst"] / 100}
            for g in gst_by_rate
        ],
    }


def close_day(close_date: str | None = None) -> dict:
    close_date = close_date or _today_ist()
    summary = sales_summary(close_date, close_date)
    with txn() as conn:
        already = conn.execute(
            "SELECT 1 FROM day_closes WHERE close_date = ?", (close_date,)
        ).fetchone()
        conn.execute(
            "INSERT OR REPLACE INTO day_closes (close_date, summary_json) VALUES (?, ?)",
            (close_date, json.dumps(summary)),
        )
    return summary | {"day_closed": close_date, "reclosed": bool(already)}


def reorder_suggestions(days: int = 14) -> dict:
    if days <= 0:
        raise ToolError("days must be positive.")
    today = datetime.now(IST).date()
    start, end = _utc_bounds((today - timedelta(days=days - 1)).isoformat(), today.isoformat())
    conn = get_db()

    velocity = {
        r["product_id"]: r["qty_sold"] / days
        for r in conn.execute(
            """SELECT bi.product_id, SUM(bi.qty) AS qty_sold
               FROM bill_items bi JOIN bills b ON b.id = bi.bill_id
               WHERE b.status = 'final' AND b.finalized_at >= ? AND b.finalized_at < ?
               GROUP BY bi.product_id""",
            (start, end),
        ).fetchall()
    }

    suggestions = []
    for p in conn.execute("SELECT * FROM products WHERE active = 1").fetchall():
        v = velocity.get(p["id"], 0.0)
        days_left = (p["qty"] / v) if v > 0 else None
        below_reorder = p["qty"] <= p["reorder_level"]
        if not below_reorder and (days_left is None or days_left >= 7):
            continue
        target = max(p["reorder_level"] * 2, v * 14)
        suggestions.append({
            "product_id": p["id"],
            "name": " ".join(filter(None, (p["brand"], p["name"], p["variant"]))),
            "qty": p["qty"],
            "unit": p["unit"],
            "reorder_level": p["reorder_level"],
            "daily_velocity": round(v, 2),
            "days_of_stock_left": round(days_left, 1) if days_left is not None else None,
            "suggested_order_qty": max(1, math.ceil(target - p["qty"])),
            "reason": "below reorder level" if below_reorder else "selling out within a week",
        })
    suggestions.sort(key=lambda s: (s["days_of_stock_left"] is None, s["days_of_stock_left"] or 0))
    return {"window_days": days, "suggestions": suggestions}
