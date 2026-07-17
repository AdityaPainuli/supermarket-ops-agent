"""Assembles the in-process MCP server the agent orchestrates.

Each tool wraps a plain business-logic function. ToolError becomes an
is_error result — the model reads the reason and either relays it, asks the
owner for confirmation, or takes a different action. chat_id never comes from
the model; it's bound from the transport via a contextvar.
"""

import asyncio
import json
from typing import Any, Callable

from claude_agent_sdk import create_sdk_mcp_server, tool

from . import artifacts, billing, inventory, khata, prefs, reports
from .context import current_chat_id
from .errors import ToolError


def _obj(properties: dict, required: list[str]) -> dict:
    return {"type": "object", "properties": properties, "required": required}


NUM = {"type": "number"}
INT = {"type": "integer"}
STR = {"type": "string"}
BOOL = {"type": "boolean"}
DATE = {"type": "string", "description": "YYYY-MM-DD (IST business date)"}


def _wrap(fn: Callable, with_chat_id: bool = False, in_thread: bool = False):
    """in_thread: run in a worker thread — for slow artifact rendering
    (reportlab/matplotlib take seconds and would stall every chat). The DB
    layer is thread-local and asyncio.to_thread propagates contextvars, so
    chat_id and the outbox behave identically."""
    async def handler(args: dict[str, Any]) -> dict[str, Any]:
        def call():
            return fn(current_chat_id.get(), **args) if with_chat_id else fn(**args)
        try:
            result = await asyncio.to_thread(call) if in_thread else call()
            return {"content": [{"type": "text",
                                 "text": json.dumps(result, ensure_ascii=False)}]}
        except ToolError as e:
            return {"content": [{"type": "text", "text": str(e)}], "is_error": True}
    return handler


TOOLS = [
    # ---- inventory -----------------------------------------------------
    tool("search_products",
         "Find products by name/brand/variant tokens. ALWAYS resolve items through this "
         "before billing or stock operations — never assume an id or a price. Multiple "
         "plausible matches (e.g. loose atta vs Aashirvaad atta) → ask the owner which one.",
         _obj({"query": STR, "include_inactive": BOOL}, ["query"]),
         )(_wrap(inventory.search_products)),
    tool("add_product",
         "Add a new product to the catalogue. Prices in rupees; sell_price is the "
         "GST-inclusive MRP. Refuses sell below cost unless confirm_below_cost after "
         "explicit owner confirmation.",
         _obj({"name": STR, "brand": STR, "variant": {"type": "string", "description": "pack size, e.g. '5kg', '100g'"},
               "unit": {"type": "string", "enum": list(inventory.VALID_UNITS)},
               "is_loose": BOOL, "hsn": {"type": "string", "description": "HSN code if known"},
               "gst_rate": {"type": "number", "enum": list(inventory.VALID_RATES)},
               "cost_price": NUM, "sell_price": NUM,
               "reorder_level": NUM, "opening_qty": NUM, "confirm_below_cost": BOOL},
              ["name", "unit", "gst_rate", "cost_price", "sell_price"]),
         )(_wrap(inventory.add_product)),
    tool("receive_stock",
         "Record incoming stock for an existing product; optionally update cost/sell price. "
         "Reactivates the product if it was inactive.",
         _obj({"product_id": INT, "qty": NUM, "cost_price": NUM, "sell_price": NUM},
              ["product_id", "qty"]),
         )(_wrap(inventory.receive_stock)),
    tool("get_stock", "Current stock, prices and GST details for one product.",
         _obj({"product_id": INT}, ["product_id"]),
         )(_wrap(inventory.get_stock)),
    tool("low_stock_report", "All active products at or below their reorder level.",
         _obj({}, []),
         )(_wrap(inventory.low_stock_report)),
    tool("add_product_alias",
         "Teach the store a local name for a product (e.g. 'chini' → Loose Sugar, or a "
         "nickname the owner uses). Saved permanently; search_products matches it from "
         "then on. Use after resolving what the owner meant.",
         _obj({"product_id": INT, "alias": STR}, ["product_id", "alias"]),
         )(_wrap(inventory.add_product_alias)),
    tool("update_product",
         "Update product fields (name, brand, variant, unit, hsn, gst_rate, cost_price, "
         "sell_price, reorder_level, active). Deactivate with active=false — products are "
         "never deleted.",
         _obj({"product_id": INT, "name": STR, "brand": STR, "variant": STR,
               "unit": {"type": "string", "enum": list(inventory.VALID_UNITS)},
               "hsn": STR, "gst_rate": {"type": "number", "enum": list(inventory.VALID_RATES)},
               "cost_price": NUM, "sell_price": NUM, "reorder_level": NUM,
               "active": BOOL, "confirm_below_cost": BOOL},
              ["product_id"]),
         )(_wrap(inventory.update_product)),
    # ---- billing -------------------------------------------------------
    tool("create_bill",
         "Start a new draft bill. Optional customer_name for the invoice header. "
         "Drafts never touch stock; only finalize_bill does.",
         _obj({"customer_name": STR}, []),
         )(_wrap(billing.create_bill, with_chat_id=True)),
    tool("list_draft_bills",
         "Open draft bills for this chat — use to recover the current bill id.",
         _obj({}, []),
         )(_wrap(billing.list_draft_bills, with_chat_id=True)),
    tool("list_recent_bills",
         "Most recent finalized bills for this chat (newest first) — use when the owner "
         "says 'that bill' / 'the last bill' and you don't have its id.",
         _obj({"limit": INT}, []),
         )(_wrap(billing.list_recent_bills, with_chat_id=True)),
    tool("add_bill_item",
         "Add a product to a draft bill at its catalogue price. Refuses quantities beyond "
         "current stock, reporting what's available.",
         _obj({"bill_id": INT, "product_id": INT,
               "qty": {"type": "number", "description": "in the product's unit; loose items may be fractional (0.5 kg)"}},
              ["bill_id", "product_id", "qty"]),
         )(_wrap(billing.add_bill_item)),
    tool("update_bill_item", "Change an item's quantity on a draft bill (pass the new total qty).",
         _obj({"bill_id": INT, "product_id": INT, "qty": NUM},
              ["bill_id", "product_id", "qty"]),
         )(_wrap(billing.update_bill_item)),
    tool("remove_bill_item", "Remove an item from a draft bill.",
         _obj({"bill_id": INT, "product_id": INT}, ["bill_id", "product_id"]),
         )(_wrap(billing.remove_bill_item)),
    tool("set_item_price",
         "Override an item's unit price on a draft bill (e.g. a discount). Below cost "
         "requires confirm_below_cost after the owner explicitly agrees.",
         _obj({"bill_id": INT, "product_id": INT, "unit_price": NUM, "confirm_below_cost": BOOL},
              ["bill_id", "product_id", "unit_price"]),
         )(_wrap(billing.set_item_price)),
    tool("get_bill", "Full bill with items, GST breakup by rate, round-off and total.",
         _obj({"bill_id": INT}, ["bill_id"]),
         )(_wrap(billing.get_bill)),
    tool("finalize_bill",
         "Finalize a draft: atomically decrements stock (refuses on any shortage), assigns "
         "the invoice number, records payment. payment_mode 'credit' puts the total on the "
         "customer's khata (khata_customer_id required). Safe to retry — a finalized bill "
         "is returned unchanged.",
         _obj({"bill_id": INT,
               "payment_mode": {"type": "string", "enum": list(billing.PAYMENT_MODES)},
               "payment_ref": {"type": "string", "description": "UPI/card reference if given"},
               "khata_customer_id": INT},
              ["bill_id", "payment_mode"]),
         )(_wrap(billing.finalize_bill)),
    tool("cancel_bill", "Cancel a draft bill. Finalized bills cannot be cancelled.",
         _obj({"bill_id": INT}, ["bill_id"]),
         )(_wrap(billing.cancel_bill)),
    # ---- khata ---------------------------------------------------------
    tool("find_customer",
         "Find khata customers by name. Always resolve here before any khata operation; "
         "if nobody matches, confirm with the owner before create_customer.",
         _obj({"query": STR}, ["query"]),
         )(_wrap(khata.find_customer)),
    tool("create_customer", "Add a new khata customer (needs owner's confirmation for new names).",
         _obj({"name": STR, "phone": STR}, ["name"]),
         )(_wrap(khata.create_customer)),
    tool("khata_add_credit", "Put an amount (₹) on an existing customer's khata.",
         _obj({"customer_id": INT, "amount": NUM, "note": STR}, ["customer_id", "amount"]),
         )(_wrap(khata.khata_add_credit)),
    tool("khata_record_payment",
         "Record a khata payment. Refuses amounts above the outstanding balance unless "
         "allow_overpayment after the owner confirms (excess becomes an advance).",
         _obj({"customer_id": INT, "amount": NUM,
               "mode": {"type": "string", "enum": list(khata.PAYMENT_MODES)},
               "allow_overpayment": BOOL},
              ["customer_id", "amount"]),
         )(_wrap(khata.khata_record_payment)),
    tool("khata_balance",
         "One customer's balance with recent entries, or (no args) every outstanding account.",
         _obj({"customer_id": INT}, []),
         )(_wrap(khata.khata_balance)),
    # ---- reports -------------------------------------------------------
    tool("sales_summary",
         "Sales for a date range (defaults: today): totals, tax collected, payment split, "
         "khata collections and credit given, money actually received per mode, "
         "top items, GST by slab.",
         _obj({"from_date": DATE, "to_date": DATE}, []),
         )(_wrap(reports.sales_summary)),
    tool("close_day",
         "Close the day: today's summary (sales, tax, payment split, khata collections, "
         "money received per mode) recorded durably. Re-closing the same date just "
         "refreshes it.",
         _obj({"close_date": DATE}, []),
         )(_wrap(reports.close_day)),
    tool("reorder_suggestions",
         "What to reorder, from sales velocity: items below reorder level or selling out "
         "within a week, with suggested quantities.",
         _obj({"days": {"type": "integer", "description": "velocity window, default 14"}}, []),
         )(_wrap(reports.reorder_suggestions)),
    # ---- artifacts -------------------------------------------------------
    tool("generate_invoice_pdf",
         "Render a finalized bill as a GST tax-invoice PDF (branded with the shop's "
         "name/GSTIN preferences) and send it to the chat automatically.",
         _obj({"bill_id": INT}, ["bill_id"]),
         )(_wrap(artifacts.generate_invoice_pdf, in_thread=True)),
    tool("generate_analysis_deck",
         "Build a PPTX sales-analysis deck with charts (daily trend, top items, payment "
         "mix, GST by slab, stock health, insights) for a date range — defaults to the "
         "last 7 days — and send it to the chat automatically.",
         _obj({"from_date": DATE, "to_date": DATE}, []),
         )(_wrap(artifacts.generate_analysis_deck, in_thread=True)),
    # ---- preferences (memory) -------------------------------------------
    tool("get_preferences", "The owner's standing preferences (also injected at session start).",
         _obj({}, []),
         )(_wrap(prefs.get_preferences, with_chat_id=True)),
    tool("set_preference",
         "Remember a standing preference across chats (default_payment_mode, shop_name, "
         "gstin, shop_address, brand defaults like 'default_atta', language...). "
         "Empty value deletes the key.",
         _obj({"key": STR, "value": STR}, ["key"]),
         )(_wrap(prefs.set_preference, with_chat_id=True)),
]


def build_server():
    return create_sdk_mcp_server(name="store", version="1.0.0", tools=TOOLS)
