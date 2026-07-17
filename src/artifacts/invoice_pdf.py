"""GST tax invoice PDF (reportlab).

Branded from owner preferences (shop name, address, GSTIN, phone), item table
with HSN and per-line GST, rate-wise CGST/SGST breakup, round-off line and
amount in words. Uses matplotlib's bundled DejaVuSans for the ₹ glyph — no
extra dependency, works in a slim Docker image.
"""

from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (
    HRFlowable,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)
from reportlab.lib.styles import ParagraphStyle

INK = colors.HexColor("#0b0b0b")
SECONDARY = colors.HexColor("#52514e")
MUTED = colors.HexColor("#898781")
HAIRLINE = colors.HexColor("#e1e0d9")
ACCENT = colors.HexColor("#2a78d6")

_FONT = "Helvetica"
_FONT_BOLD = "Helvetica-Bold"
_RUPEE = "Rs. "
try:  # matplotlib ships DejaVuSans, which has ₹
    import matplotlib
    ttf_dir = Path(matplotlib.get_data_path()) / "fonts" / "ttf"
    pdfmetrics.registerFont(TTFont("DejaVu", str(ttf_dir / "DejaVuSans.ttf")))
    pdfmetrics.registerFont(TTFont("DejaVu-Bold", str(ttf_dir / "DejaVuSans-Bold.ttf")))
    _FONT, _FONT_BOLD, _RUPEE = "DejaVu", "DejaVu-Bold", "₹"
except Exception:
    pass


def _inr(amount: float) -> str:
    return f"{_RUPEE}{amount:,.2f}"


IST = ZoneInfo("Asia/Kolkata")


def _ist_date(utc_ts: str | None) -> str:
    """DB timestamps are UTC; the invoice date must be the IST business date
    (it has to agree with the INV-YYYYMMDD-NNN number)."""
    if not utc_ts:
        return ""
    return (
        datetime.strptime(utc_ts, "%Y-%m-%dT%H:%M:%S.%fZ")
        .replace(tzinfo=ZoneInfo("UTC")).astimezone(IST).date().isoformat()
    )


_ONES = ["", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine",
         "Ten", "Eleven", "Twelve", "Thirteen", "Fourteen", "Fifteen", "Sixteen",
         "Seventeen", "Eighteen", "Nineteen"]
_TENS = ["", "", "Twenty", "Thirty", "Forty", "Fifty", "Sixty", "Seventy", "Eighty", "Ninety"]


def _two(n: int) -> str:
    return _ONES[n] if n < 20 else (_TENS[n // 10] + (" " + _ONES[n % 10] if n % 10 else ""))


def _three(n: int) -> str:
    s = ""
    if n >= 100:
        s = _ONES[n // 100] + " Hundred"
        if n % 100:
            s += " "
    return s + _two(n % 100) if n % 100 or not s else s


def amount_in_words(rupees: int) -> str:
    """Indian numbering: crore / lakh / thousand."""
    if rupees == 0:
        return "Zero Rupees Only"
    parts = []
    for div, label in ((10**7, "Crore"), (10**5, "Lakh"), (10**3, "Thousand")):
        if rupees >= div:
            parts.append(f"{_two(rupees // div) if div > 10**3 else _three(rupees // div)} {label}")
            rupees %= div
    if rupees:
        parts.append(_three(rupees))
    return " ".join(parts) + " Rupees Only"


def _style(name, size, color=INK, bold=False, align=0, leading=None):
    return ParagraphStyle(
        name, fontName=_FONT_BOLD if bold else _FONT, fontSize=size,
        textColor=color, alignment=align, leading=leading or size * 1.35,
    )


def render_invoice(bill: dict, shop: dict, out_path: str) -> str:
    """bill: dict from billing.get_bill (must be final). shop: preference map."""
    doc = SimpleDocTemplate(
        out_path, pagesize=A4,
        leftMargin=16 * mm, rightMargin=16 * mm, topMargin=14 * mm, bottomMargin=14 * mm,
        title=f"Invoice {bill['bill_no']}",
    )
    story = []

    shop_name = shop.get("shop_name", "Kirana Store")
    header_bits = [b for b in (
        shop.get("shop_address"),
        f"Phone: {shop['shop_phone']}" if shop.get("shop_phone") else None,
        f"GSTIN: {shop['gstin']}" if shop.get("gstin") else None,
    ) if b]

    story.append(Paragraph(shop_name, _style("shop", 17, bold=True)))
    if header_bits:
        story.append(Paragraph("  ·  ".join(header_bits), _style("hdr", 8.5, SECONDARY)))
    story.append(Spacer(1, 3 * mm))
    story.append(HRFlowable(width="100%", thickness=1.2, color=ACCENT))
    story.append(Spacer(1, 3 * mm))

    meta = Table(
        [[Paragraph("TAX INVOICE", _style("t", 11, ACCENT, bold=True)),
          Paragraph(f"Invoice No: <b>{bill['bill_no']}</b><br/>"
                    f"Date: {_ist_date(bill['finalized_at'])}<br/>"
                    f"Payment: {(bill['payment_mode'] or '').upper()}"
                    + (f" ({bill['payment_ref']})" if bill.get("payment_ref") else ""),
                    _style("m", 9, SECONDARY, align=2))]],
        colWidths=[90 * mm, 88 * mm],
    )
    meta.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP")]))
    story.append(meta)
    if bill.get("customer"):
        story.append(Paragraph(f"Billed to: {bill['customer']}", _style("cust", 9.5, SECONDARY)))
    story.append(Spacer(1, 4 * mm))

    head = ["#", "Item", "HSN", "Qty", "Rate", "GST%", "Amount"]
    rows = [head]
    for i, item in enumerate(bill["items"], 1):
        rows.append([
            str(i), item["name"], item.get("hsn", ""),
            f"{item['qty']:g} {item['unit']}",
            _inr(item["unit_price"]), f"{item['gst_rate']:g}%",
            _inr(item["line_total"]),
        ])
    items = Table(rows, colWidths=[8 * mm, 62 * mm, 16 * mm, 22 * mm, 26 * mm, 14 * mm, 30 * mm])
    items.setStyle(TableStyle([
        ("FONTNAME", (0, 0), (-1, 0), _FONT_BOLD),
        ("FONTNAME", (0, 1), (-1, -1), _FONT),
        ("FONTSIZE", (0, 0), (-1, -1), 8.5),
        ("TEXTCOLOR", (0, 0), (-1, 0), SECONDARY),
        ("TEXTCOLOR", (0, 1), (-1, -1), INK),
        ("ALIGN", (3, 0), (-1, -1), "RIGHT"),
        ("LINEBELOW", (0, 0), (-1, 0), 0.8, INK),
        ("LINEBELOW", (0, 1), (-1, -2), 0.4, HAIRLINE),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]))
    story.append(items)
    story.append(Spacer(1, 4 * mm))

    breakup_rows = [["GST Rate", "Taxable Value", "CGST", "SGST"]]
    for b in bill["tax_breakup"]:
        breakup_rows.append([
            f"{b['gst_rate']:g}%", _inr(b["taxable"]), _inr(b["cgst"]), _inr(b["sgst"]),
        ])
    totals_rows = [
        ["Taxable Total", _inr(bill["subtotal"])],
        ["CGST", _inr(bill["cgst"])],
        ["SGST", _inr(bill["sgst"])],
        ["Round-off", _inr(bill["round_off"])],
        ["Grand Total", _inr(bill["total"])],
    ]
    breakup = Table(breakup_rows, colWidths=[18 * mm, 30 * mm, 24 * mm, 24 * mm])
    breakup.setStyle(TableStyle([
        ("FONTNAME", (0, 0), (-1, 0), _FONT_BOLD),
        ("FONTNAME", (0, 1), (-1, -1), _FONT),
        ("FONTSIZE", (0, 0), (-1, -1), 8),
        ("TEXTCOLOR", (0, 0), (-1, 0), SECONDARY),
        ("ALIGN", (1, 0), (-1, -1), "RIGHT"),
        ("LINEBELOW", (0, 0), (-1, 0), 0.6, HAIRLINE),
    ]))
    totals = Table(totals_rows, colWidths=[34 * mm, 34 * mm])
    totals.setStyle(TableStyle([
        ("FONTNAME", (0, 0), (-1, -2), _FONT),
        ("FONTNAME", (0, -1), (-1, -1), _FONT_BOLD),
        ("FONTSIZE", (0, 0), (-1, -2), 8.5),
        ("FONTSIZE", (0, -1), (-1, -1), 10.5),
        ("ALIGN", (1, 0), (1, -1), "RIGHT"),
        ("TEXTCOLOR", (0, 0), (-1, -2), SECONDARY),
        ("TEXTCOLOR", (0, -1), (-1, -1), INK),
        ("LINEABOVE", (0, -1), (-1, -1), 0.8, INK),
        ("TOPPADDING", (0, -1), (-1, -1), 4),
    ]))
    both = Table([[breakup, totals]], colWidths=[102 * mm, 76 * mm])
    both.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP")]))
    story.append(both)
    story.append(Spacer(1, 3 * mm))

    story.append(Paragraph(
        f"Amount in words: <b>{amount_in_words(int(round(bill['total'])))}</b>",
        _style("words", 8.5, SECONDARY),
    ))
    story.append(Spacer(1, 6 * mm))
    story.append(HRFlowable(width="100%", thickness=0.5, color=HAIRLINE))
    story.append(Paragraph(
        f"Thank you for shopping at {shop_name}!"
        + ("  ·  This is a computer-generated invoice." if shop.get("gstin") else ""),
        _style("foot", 8, MUTED, align=1),
    ))

    doc.build(story)
    return out_path
