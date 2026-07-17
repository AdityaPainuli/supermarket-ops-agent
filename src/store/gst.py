"""GST math for intra-state (CGST + SGST) retail bills.

All money moves through this module as integer paise. Sell prices are
GST-inclusive (kirana MRP convention), so tax is backed out of the line total:

    taxable = line_total * 100 / (100 + rate)

Rounding is ROUND_HALF_UP at each step, arranged so the parts always sum
exactly: taxable + cgst + sgst == line_total, and the invoice grand total is
the gross rounded to the nearest rupee with an explicit round-off amount.
"""

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP

PAISE = Decimal("1")


def to_paise(rupees: str | int | float | Decimal) -> int:
    """'62' / '61.50' / Decimal -> paise int. Half-up to the paisa."""
    d = Decimal(str(rupees)) * 100
    return int(d.quantize(PAISE, rounding=ROUND_HALF_UP))


def to_rupees(paise: int) -> Decimal:
    return Decimal(paise) / 100


def fmt_inr(paise: int) -> str:
    """-12345 -> '-₹123.45'"""
    sign = "-" if paise < 0 else ""
    p = abs(paise)
    return f"{sign}₹{p // 100}.{p % 100:02d}"


@dataclass(frozen=True)
class LineTax:
    line_total: int    # GST-inclusive
    taxable: int       
    cgst: int          
    sgst: int          
    gst_rate: Decimal  # percent, e.g. Decimal('5')


@dataclass(frozen=True)
class BillTotals:
    subtotal: int   # sum of taxable values
    cgst: int
    sgst: int
    gross: int      # sum of line totals
    round_off: int  # signed: total - gross
    total: int      # gross rounded to nearest rupee


def line_breakup(qty: Decimal, unit_price_paise: int, gst_rate: Decimal) -> LineTax:
    if qty <= 0:
        raise ValueError("qty must be positive")
    if unit_price_paise < 0:
        raise ValueError("unit price must be non-negative")
    line_total = int((qty * unit_price_paise).quantize(PAISE, rounding=ROUND_HALF_UP))
    taxable = int(
        (Decimal(line_total) * 100 / (100 + gst_rate)).quantize(PAISE, rounding=ROUND_HALF_UP)
    )
    tax = line_total - taxable
    cgst = int((Decimal(tax) / 2).quantize(PAISE, rounding=ROUND_HALF_UP))
    sgst = tax - cgst
    return LineTax(line_total=line_total, taxable=taxable, cgst=cgst, sgst=sgst, gst_rate=gst_rate)


def bill_totals(lines: list[LineTax]) -> BillTotals:
    gross = sum(l.line_total for l in lines)
    subtotal = sum(l.taxable for l in lines)
    cgst = sum(l.cgst for l in lines)
    sgst = sum(l.sgst for l in lines)
    total = int((Decimal(gross) / 100).quantize(PAISE, rounding=ROUND_HALF_UP)) * 100
    return BillTotals(
        subtotal=subtotal, cgst=cgst, sgst=sgst,
        gross=gross, round_off=total - gross, total=total,
    )


def rate_wise_breakup(lines: list[LineTax]) -> list[dict]:
    """Group lines by GST rate for the invoice tax table."""
    by_rate: dict[Decimal, dict] = {}
    for l in lines:
        row = by_rate.setdefault(
            l.gst_rate, {"gst_rate": l.gst_rate, "taxable": 0, "cgst": 0, "sgst": 0}
        )
        row["taxable"] += l.taxable
        row["cgst"] += l.cgst
        row["sgst"] += l.sgst
    return [by_rate[r] for r in sorted(by_rate)]
