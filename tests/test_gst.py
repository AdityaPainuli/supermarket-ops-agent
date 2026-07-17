from decimal import Decimal

import pytest

from src.store.gst import (
    LineTax,
    bill_totals,
    fmt_inr,
    line_breakup,
    rate_wise_breakup,
    to_paise,
    to_rupees,
)


class TestMoney:
    def test_to_paise(self):
        assert to_paise("62") == 6200
        assert to_paise("61.50") == 6150
        assert to_paise("0.005") == 1  # half-up
        assert to_paise(Decimal("270")) == 27000

    def test_to_rupees_roundtrip(self):
        assert to_rupees(6150) == Decimal("61.5")

    def test_fmt_inr(self):
        assert fmt_inr(6200) == "₹62.00"
        assert fmt_inr(-25) == "-₹0.25"
        assert fmt_inr(1012345) == "₹10123.45"


class TestLineBreakup:
    def test_zero_rate_no_tax(self):
        # 2kg loose atta @ ₹38/kg
        l = line_breakup(Decimal("2"), 3800, Decimal("0"))
        assert l.line_total == 7600
        assert l.taxable == 7600
        assert l.cgst == 0 and l.sgst == 0

    def test_five_percent_inclusive(self):
        # Aashirvaad Atta 5kg @ ₹270: taxable = 27000*100/105 = 25714.28.. -> 25714
        l = line_breakup(Decimal("1"), 27000, Decimal("5"))
        assert l.line_total == 27000
        assert l.taxable == 25714
        assert l.cgst == 643 and l.sgst == 643
        assert l.taxable + l.cgst + l.sgst == l.line_total

    def test_twelve_percent_amul_butter(self):
        # ₹62 @ 12%: taxable = 6200*100/112 = 5535.71.. -> 5536, tax 664
        l = line_breakup(Decimal("1"), 6200, Decimal("12"))
        assert l.taxable == 5536
        assert l.cgst == 332 and l.sgst == 332

    def test_odd_paisa_tax_split(self):
        # ₹9.99 @ 12%: taxable 891.96 -> 892, tax 107 (odd) -> cgst 54, sgst 53
        l = line_breakup(Decimal("1"), 999, Decimal("12"))
        assert l.cgst + l.sgst == l.line_total - l.taxable
        assert abs(l.cgst - l.sgst) <= 1

    def test_fractional_qty_loose(self):
        # 0.75 kg toor dal @ ₹135/kg = ₹101.25
        l = line_breakup(Decimal("0.75"), 13500, Decimal("0"))
        assert l.line_total == 10125

    def test_parts_always_sum_exactly(self):
        # property sweep: invariant taxable + cgst + sgst == line_total
        for rate in (Decimal("0"), Decimal("5"), Decimal("12"), Decimal("18"), Decimal("28")):
            for price in (1, 7, 999, 1400, 6200, 27000, 99999):
                for qty in (Decimal("1"), Decimal("3"), Decimal("0.5"), Decimal("2.25")):
                    l = line_breakup(qty, price, rate)
                    assert l.taxable + l.cgst + l.sgst == l.line_total, (rate, price, qty)

    def test_rejects_bad_inputs(self):
        with pytest.raises(ValueError):
            line_breakup(Decimal("0"), 100, Decimal("5"))
        with pytest.raises(ValueError):
            line_breakup(Decimal("1"), -1, Decimal("5"))


class TestBillTotals:
    def test_whole_rupee_gross_no_roundoff(self):
        lines = [
            line_breakup(Decimal("1"), 27000, Decimal("5")),
            line_breakup(Decimal("1"), 6200, Decimal("12")),
        ]
        t = bill_totals(lines)
        assert t.gross == 33200
        assert t.round_off == 0
        assert t.total == 33200
        assert t.subtotal + t.cgst + t.sgst + t.round_off == t.total

    def test_roundoff_down(self):
        # ₹101.25 -> ₹101, round_off -25
        t = bill_totals([line_breakup(Decimal("0.75"), 13500, Decimal("0"))])
        assert t.total == 10100
        assert t.round_off == -25

    def test_roundoff_up(self):
        # ₹101.50 -> ₹102 (half-up), round_off +50
        t = bill_totals([line_breakup(Decimal("1"), 10150, Decimal("0"))])
        assert t.total == 10200
        assert t.round_off == 50

    def test_grand_total_identity(self):
        lines = [
            line_breakup(Decimal("2"), 4400, Decimal("5")),      # 2kg sugar
            line_breakup(Decimal("1"), 27000, Decimal("5")),     # atta 5kg
            line_breakup(Decimal("4"), 1400, Decimal("12")),     # 4 maggi
            line_breakup(Decimal("1"), 6200, Decimal("12")),     # butter
        ]
        t = bill_totals(lines)
        assert t.subtotal + t.cgst + t.sgst == t.gross
        assert t.gross + t.round_off == t.total
        assert t.total % 100 == 0  # grand total is whole rupees


class TestRateWiseBreakup:
    def test_groups_by_rate(self):
        lines = [
            line_breakup(Decimal("2"), 4400, Decimal("5")),
            line_breakup(Decimal("1"), 27000, Decimal("5")),
            line_breakup(Decimal("1"), 6200, Decimal("12")),
            line_breakup(Decimal("2"), 3800, Decimal("0")),
        ]
        rows = rate_wise_breakup(lines)
        assert [r["gst_rate"] for r in rows] == [Decimal("0"), Decimal("5"), Decimal("12")]
        five = rows[1]
        assert five["taxable"] == sum(l.taxable for l in lines[:2])
        assert five["cgst"] == sum(l.cgst for l in lines[:2])
