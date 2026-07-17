"""Sales analysis deck (python-pptx + matplotlib PNG charts).

Slides: title/KPIs, daily sales trend, top items, payment mix, GST by slab,
stock health, insights. Charts follow the dataviz method: form by job,
validated light palette, thin marks, recessive grid, direct labels.
"""

import io
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.ticker import MaxNLocator
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.util import Inches, Pt

from ..store.db import get_db
from ..tools.reports import _utc_bounds, sales_summary

IST = ZoneInfo("Asia/Kolkata")

SURFACE = "#fcfcfb"
INK = "#0b0b0b"
SECONDARY = "#52514e"
MUTED = "#898781"
GRID = "#e1e0d9"
BLUE = "#2a78d6"          # sequential/magnitude hue
CATEGORICAL = {"upi": "#2a78d6", "cash": "#008300", "card": "#e87ba4", "credit": "#eda100"}

INK_RGB = RGBColor(0x0B, 0x0B, 0x0B)
SEC_RGB = RGBColor(0x52, 0x51, 0x4E)
BLUE_RGB = RGBColor(0x2A, 0x78, 0xD6)

SLIDE_W, SLIDE_H = Inches(13.333), Inches(7.5)


def _fig(width=11.0, height=5.2):
    fig, ax = plt.subplots(figsize=(width, height), dpi=160)
    fig.patch.set_facecolor(SURFACE)
    ax.set_facecolor(SURFACE)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_color(GRID)
    ax.tick_params(colors=MUTED, labelsize=11)
    ax.yaxis.grid(True, color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)
    return fig, ax


def _png(fig) -> io.BytesIO:
    buf = io.BytesIO()
    fig.savefig(buf, format="png", bbox_inches="tight", facecolor=SURFACE)
    plt.close(fig)
    buf.seek(0)
    return buf


def _daily_sales(from_date: str, to_date: str) -> list[tuple[str, float]]:
    start, end = _utc_bounds(from_date, to_date)
    rows = get_db().execute(
        "SELECT finalized_at, total FROM bills "
        "WHERE status='final' AND finalized_at >= ? AND finalized_at < ?",
        (start, end),
    ).fetchall()
    by_day: dict[str, float] = {}
    d = date.fromisoformat(from_date)
    while d <= date.fromisoformat(to_date):
        by_day[d.isoformat()] = 0.0
        d += timedelta(days=1)
    for r in rows:
        ist_day = (
            datetime.strptime(r["finalized_at"], "%Y-%m-%dT%H:%M:%S.%fZ")
            .replace(tzinfo=ZoneInfo("UTC")).astimezone(IST).date().isoformat()
        )
        by_day[ist_day] = by_day.get(ist_day, 0) + r["total"] / 100
    return sorted(by_day.items())


def _add_slide(prs, title: str):
    slide = prs.slides.add_slide(prs.slide_layouts[6])  # blank
    box = slide.shapes.add_textbox(Inches(0.55), Inches(0.3), Inches(12.2), Inches(0.7))
    p = box.text_frame.paragraphs[0]
    p.text = title
    p.font.size, p.font.bold, p.font.color.rgb = Pt(26), True, INK_RGB
    return slide


def _add_chart(slide, png: io.BytesIO):
    slide.shapes.add_picture(png, Inches(0.55), Inches(1.15), width=Inches(12.2))


def _add_bullets(slide, lines: list[str], top=1.3, size=17):
    box = slide.shapes.add_textbox(Inches(0.8), Inches(top), Inches(11.7), Inches(5.6))
    tf = box.text_frame
    tf.word_wrap = True
    for i, line in enumerate(lines):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        p.text = f"•  {line}"
        p.font.size, p.font.color.rgb = Pt(size), SEC_RGB
        p.space_after = Pt(10)


def build_deck(from_date: str, to_date: str, shop: dict, out_path: str) -> str:
    summary = sales_summary(from_date, to_date)
    daily = _daily_sales(from_date, to_date)
    conn = get_db()

    prs = Presentation()
    prs.slide_width, prs.slide_height = SLIDE_W, SLIDE_H

    # -- 1. title + KPIs ----------------------------------------------------
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    box = slide.shapes.add_textbox(Inches(0.55), Inches(2.1), Inches(12.2), Inches(2.6))
    tf = box.text_frame
    tf.paragraphs[0].text = shop.get("shop_name", "Kirana Store")
    tf.paragraphs[0].font.size, tf.paragraphs[0].font.bold = Pt(40), True
    tf.paragraphs[0].font.color.rgb = INK_RGB
    p = tf.add_paragraph()
    p.text = f"Sales Analysis · {from_date} to {to_date}"
    p.font.size, p.font.color.rgb = Pt(22), BLUE_RGB
    avg = summary["gross_sales"] / summary["bill_count"] if summary["bill_count"] else 0
    p = tf.add_paragraph()
    p.text = (f"Sales ₹{summary['gross_sales']:,.0f}   ·   {summary['bill_count']} bills   ·   "
              f"GST collected ₹{summary['tax_collected']:,.2f}   ·   avg bill ₹{avg:,.0f}")
    p.font.size, p.font.color.rgb = Pt(16), SEC_RGB

    # -- 2. daily trend -----------------------------------------------------
    slide = _add_slide(prs, "Daily sales")
    fig, ax = _fig()
    days = [d[5:] for d, _ in daily]
    values = [v for _, v in daily]
    ax.plot(days, values, color=BLUE, linewidth=2, marker="o", markersize=6)
    if values:
        ax.annotate(f"₹{values[-1]:,.0f}", (len(days) - 1, values[-1]),
                    textcoords="offset points", xytext=(8, 6), color=INK, fontsize=12)
    ax.set_ylabel("Sales (₹)", color=MUTED)
    ax.yaxis.set_major_locator(MaxNLocator(5))
    _add_chart(slide, _png(fig))

    # -- 3. top items ---------------------------------------------------------
    slide = _add_slide(prs, "Top items by revenue")
    top = summary["top_items"][:8][::-1]
    fig, ax = _fig(height=5.4)
    names = [t["name"] for t in top]
    revs = [t["revenue"] for t in top]
    bars = ax.barh(names, revs, color=BLUE, height=0.55)
    ax.xaxis.grid(True, color=GRID, linewidth=0.8)
    ax.yaxis.grid(False)
    for bar, t in zip(bars, top):
        ax.annotate(f" ₹{t['revenue']:,.0f} ({t['qty_sold']:g} {t['unit']})",
                    (bar.get_width(), bar.get_y() + bar.get_height() / 2),
                    va="center", color=SECONDARY, fontsize=11)
    ax.set_xlim(0, max(revs) * 1.3 if revs else 1)
    _add_chart(slide, _png(fig))

    # -- 4. payment mix -------------------------------------------------------
    slide = _add_slide(prs, "Payment mix")
    fig, ax = _fig(height=4.2)
    modes = list(summary["payment_split"].keys())
    amounts = [summary["payment_split"][m]["amount"] for m in modes]
    bars = ax.barh(modes, amounts,
                   color=[CATEGORICAL.get(m, MUTED) for m in modes], height=0.5)
    ax.xaxis.grid(True, color=GRID, linewidth=0.8)
    ax.yaxis.grid(False)
    total = sum(amounts) or 1
    for bar, m in zip(bars, modes):
        v = summary["payment_split"][m]
        ax.annotate(f" ₹{v['amount']:,.0f} · {v['count']} bills · {v['amount']/total:.0%}",
                    (bar.get_width(), bar.get_y() + bar.get_height() / 2),
                    va="center", color=SECONDARY, fontsize=11)
    ax.set_xlim(0, max(amounts) * 1.45 if amounts else 1)
    _add_chart(slide, _png(fig))

    # -- 5. GST by slab -------------------------------------------------------
    slide = _add_slide(prs, "GST collected by slab")
    fig, ax = _fig(height=4.6)
    slabs = [f"{g['gst_rate']:g}%" for g in summary["gst_by_rate"]]
    taxes = [g["cgst"] + g["sgst"] for g in summary["gst_by_rate"]]
    bars = ax.bar(slabs, taxes, color=BLUE, width=0.5)
    for bar, g in zip(bars, summary["gst_by_rate"]):
        ax.annotate(f"₹{g['cgst'] + g['sgst']:,.2f}\n(on ₹{g['taxable']:,.0f})",
                    (bar.get_x() + bar.get_width() / 2, bar.get_height()),
                    ha="center", va="bottom", color=SECONDARY, fontsize=11)
    ax.set_ylabel("CGST + SGST (₹)", color=MUTED)
    ax.set_ylim(0, max(taxes) * 1.35 if taxes else 1)
    _add_chart(slide, _png(fig))

    # -- 6. stock health --------------------------------------------------------
    from ..tools.reports import reorder_suggestions

    slide = _add_slide(prs, "Stock health & reorder")
    sug = reorder_suggestions()["suggestions"]
    (active,) = conn.execute("SELECT COUNT(*) FROM products WHERE active=1").fetchone()
    lines = [f"{active} active SKUs · {len(sug)} need attention"]
    for s in sug[:9]:
        left = (f"{s['days_of_stock_left']:g} days left"
                if s["days_of_stock_left"] is not None else "no recent sales")
        lines.append(f"{s['name']}: {s['qty']:g} {s['unit']} in stock ({left}, "
                     f"{s['reason']}) → order {s['suggested_order_qty']}")
    if not sug:
        lines.append("Nothing below reorder level — stock position healthy.")
    _add_bullets(slide, lines)

    # -- 7. insights -------------------------------------------------------------
    slide = _add_slide(prs, "Insights")
    insights = []
    if summary["top_items"]:
        t = summary["top_items"][0]
        share = t["revenue"] / summary["gross_sales"] * 100 if summary["gross_sales"] else 0
        insights.append(f"{t['name']} leads with ₹{t['revenue']:,.0f} — {share:.0f}% of revenue.")
    if daily and any(v for _, v in daily):
        best = max(daily, key=lambda d: d[1])
        insights.append(f"Best day: {best[0]} (₹{best[1]:,.0f}).")
    split = summary["payment_split"]
    if split:
        lead = max(split, key=lambda m: split[m]["amount"])
        insights.append(f"{lead.upper()} dominates payments "
                        f"({split[lead]['amount'] / (summary['gross_sales'] or 1):.0%} of sales value).")
    (khata_out,) = conn.execute(
        "SELECT COALESCE(SUM(CASE kind WHEN 'credit' THEN amount ELSE -amount END),0) "
        "FROM khata_entries"
    ).fetchone()
    if khata_out > 0:
        insights.append(f"Khata exposure: ₹{khata_out / 100:,.0f} outstanding — chase collections.")
    insights.append(f"GST liability for the period: ₹{summary['tax_collected']:,.2f} "
                    "(CGST+SGST, ready for filing).")
    _add_bullets(slide, insights)

    prs.save(out_path)
    return out_path
