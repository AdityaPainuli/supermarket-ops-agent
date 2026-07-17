import pytest

from src.tools import billing, inventory
from src.tools.errors import ToolError

from .conftest import product_id


class TestOversell:
    def test_add_more_than_stock_refused_with_available_qty(self, store):
        maggi = product_id(store, "Maggi Noodles")  # qty 6
        draft = billing.create_bill("c")["bill_id"]
        with pytest.raises(ToolError, match=r"Only 6 packet.*cannot bill 10"):
            billing.add_bill_item(draft, maggi, 10)

    def test_finalize_refused_if_stock_dropped_after_add(self, store):
        maggi = product_id(store, "Maggi Noodles")
        draft = billing.create_bill("c")["bill_id"]
        billing.add_bill_item(draft, maggi, 4)
        # another sale drains stock between add and finalize
        other = billing.create_bill("c2")["bill_id"]
        billing.add_bill_item(other, maggi, 4)
        billing.finalize_bill(other, "cash")
        with pytest.raises(ToolError, match="Insufficient stock"):
            billing.finalize_bill(draft, "cash")
        assert billing.get_bill(draft)["status"] == "draft"  # still editable


class TestBelowCost:
    def test_new_product_below_cost_needs_confirm(self, store):
        with pytest.raises(ToolError, match="below cost"):
            inventory.add_product("Test Soap", "piece", 18, cost_price=30, sell_price=25)
        p = inventory.add_product("Test Soap", "piece", 18, cost_price=30, sell_price=25,
                                  confirm_below_cost=True)
        assert p["sell_price"] == 25.0

    def test_price_override_below_cost_needs_confirm(self, store):
        butter = product_id(store, "Amul Butter")  # cost 52
        draft = billing.create_bill("c")["bill_id"]
        billing.add_bill_item(draft, butter, 1)
        with pytest.raises(ToolError, match="below cost"):
            billing.set_item_price(draft, butter, 50)
        bill = billing.set_item_price(draft, butter, 50, confirm_below_cost=True)
        assert bill["items"][0]["unit_price"] == 50.0

    def test_price_update_below_cost_needs_confirm(self, store):
        butter = product_id(store, "Amul Butter")
        with pytest.raises(ToolError, match="below cost"):
            inventory.update_product(butter, sell_price=40)


class TestKhataGuards:
    def test_credit_for_unknown_customer_refused(self, store):
        from src.tools import khata
        with pytest.raises(ToolError, match="No customer"):
            khata.khata_add_credit(999, 500)

    def test_overpayment_needs_confirm(self, store):
        from src.tools import khata
        ramesh = khata.create_customer("Ramesh")["id"]
        khata.khata_add_credit(ramesh, 500)
        with pytest.raises(ToolError, match="exceeds"):
            khata.khata_record_payment(ramesh, 800)
        acct = khata.khata_record_payment(ramesh, 800, allow_overpayment=True)
        assert acct["balance"] == -300.0

    def test_duplicate_customer_refused(self, store):
        from src.tools import khata
        khata.create_customer("Ramesh")
        with pytest.raises(ToolError, match="already exists"):
            khata.create_customer("ramesh")  # case-insensitive


class TestNoDeletion:
    def test_no_delete_api_exists(self):
        assert not hasattr(inventory, "delete_product")

    def test_deactivated_product_cannot_be_billed(self, store):
        maggi = product_id(store, "Maggi Noodles")
        inventory.update_product(maggi, active=False)
        draft = billing.create_bill("c")["bill_id"]
        with pytest.raises(ToolError, match="inactive"):
            billing.add_bill_item(draft, maggi, 1)

    def test_negative_receive_refused(self, store):
        with pytest.raises(ToolError, match="positive"):
            inventory.receive_stock(product_id(store, "Tata Salt"), -5)


class TestLearnedAliases:
    def test_alias_learned_then_searchable(self, store):
        sugar = product_id(store, "Loose Sugar")
        assert inventory.search_products("chini")["matches"] == []
        inventory.add_product_alias(sugar, "chini")
        matches = inventory.search_products("2 kilo chini")["matches"]
        assert any(m["name"] == "Loose Sugar" for m in matches)

    def test_duplicate_alias_refused_with_owner(self, store):
        sugar = product_id(store, "Loose Sugar")
        salt = product_id(store, "Tata Salt")
        inventory.add_product_alias(sugar, "Chini")
        with pytest.raises(ToolError, match=f"alias for product id {sugar}"):
            inventory.add_product_alias(salt, "chini")  # case-insensitive

    def test_alias_for_unknown_product_refused(self, store):
        with pytest.raises(ToolError, match="No product"):
            inventory.add_product_alias(9999, "chini")


class TestUnitIntegrality:
    def test_fractional_packet_refused_on_bill(self, store):
        maggi = product_id(store, "Maggi Noodles")  # unit: packet
        draft = billing.create_bill("c")["bill_id"]
        with pytest.raises(ToolError, match="whole number"):
            billing.add_bill_item(draft, maggi, 2.5)

    def test_fractional_update_refused(self, store):
        maggi = product_id(store, "Maggi Noodles")
        draft = billing.create_bill("c")["bill_id"]
        billing.add_bill_item(draft, maggi, 2)
        with pytest.raises(ToolError, match="whole number"):
            billing.update_bill_item(draft, maggi, 1.5)

    def test_loose_item_fractional_ok(self, store):
        sugar = product_id(store, "Loose Sugar")
        draft = billing.create_bill("c")["bill_id"]
        bill = billing.add_bill_item(draft, sugar, 0.5)
        assert bill["items"][0]["qty"] == 0.5

    def test_fractional_receive_refused_for_packets(self, store):
        maggi = product_id(store, "Maggi Noodles")
        with pytest.raises(ToolError, match="whole number"):
            inventory.receive_stock(maggi, 10.5)
