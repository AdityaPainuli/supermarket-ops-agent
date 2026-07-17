import asyncio
import zipfile

import pytest

from src.tools import artifacts, billing, khata, prefs
from src.tools.context import current_chat_id, drain_outbox
from src.tools.errors import ToolError

from .conftest import product_id


@pytest.fixture
def out_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("ARTIFACTS_DIR", str(tmp_path / "artifacts"))
    return tmp_path / "artifacts"


@pytest.fixture
def final_bill(store):
    prefs.set_preference("local", "shop_name", "Sharma Kirana & General Store")
    prefs.set_preference("local", "gstin", "07ABCDE1234F1Z5")
    prefs.set_preference("local", "shop_address", "12 Market Road, Delhi 110001")
    d = billing.create_bill("local", customer_name="Ramesh")["bill_id"]
    billing.add_bill_item(d, product_id(store, "Loose Sugar"), 2)
    billing.add_bill_item(d, product_id(store, "Aashirvaad Atta"), 1)
    billing.add_bill_item(d, product_id(store, "Maggi Noodles"), 4)
    return billing.finalize_bill(d, "upi", payment_ref="UPI-98765")


def test_invoice_pdf_generated_and_queued(store, out_dir, final_bill):
    result = artifacts.generate_invoice_pdf(final_bill["bill_id"])
    assert result["bill_no"] == final_bill["bill_no"]
    assert drain_outbox(current_chat_id.get()) == [result["file"]]
    data = open(result["file"], "rb").read()
    assert data[:5] == b"%PDF-"
    assert len(data) > 2000


async def test_artifact_from_stale_task_context_still_delivered(store, out_dir, final_bill):
    """The SDK runs tool handlers in tasks whose contextvars were snapshotted
    at connect() — a per-turn ContextVar outbox never reaches them. The
    per-chat outbox must deliver regardless of which task/context pushed."""
    current_chat_id.set("local")

    async def sdk_like_task():
        artifacts.generate_invoice_pdf(final_bill["bill_id"])

    await asyncio.create_task(sdk_like_task())
    box = drain_outbox("local")
    assert len(box) == 1 and box[0].endswith(".pdf")
    assert drain_outbox("local") == []  # drained exactly once


def test_invoice_refused_for_draft(store, out_dir):
    d = billing.create_bill("local")["bill_id"]
    with pytest.raises(ToolError, match="finalized"):
        artifacts.generate_invoice_pdf(d)


def test_amount_in_words_indian_numbering():
    from src.artifacts.invoice_pdf import amount_in_words

    assert amount_in_words(0) == "Zero Rupees Only"
    assert amount_in_words(414) == "Four Hundred Fourteen Rupees Only"
    assert amount_in_words(150) == "One Hundred Fifty Rupees Only"
    assert amount_in_words(123456) == "One Lakh Twenty Three Thousand Four Hundred Fifty Six Rupees Only"
    assert amount_in_words(25000000) == "Two Crore Fifty Lakh Rupees Only"


def test_deck_generated_with_all_slides(store, out_dir, final_bill):
    ramesh = khata.create_customer("Ramesh")["id"]
    khata.khata_add_credit(ramesh, 500)
    result = artifacts.generate_analysis_deck()
    assert drain_outbox(current_chat_id.get()) == [result["file"]]

    from pptx import Presentation
    prs = Presentation(result["file"])
    assert len(prs.slides) == 7
    with zipfile.ZipFile(result["file"]) as z:  # charts embedded as images
        assert sum(1 for n in z.namelist() if n.startswith("ppt/media/")) >= 4
