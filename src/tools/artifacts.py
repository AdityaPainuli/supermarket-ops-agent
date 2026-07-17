"""Artifact tools: PDF invoice and PPTX analysis deck.

Files land in ARTIFACTS_DIR and are pushed to the per-chat outbox; the
transport sends them to the chat as documents when the turn completes.
"""

import os
import threading
from pathlib import Path

from .billing import get_bill
from .context import current_chat_id, push_artifact
from .errors import ToolError
from .prefs import get_preferences
from .reports import _today_ist


# Renders run in worker threads (see server._wrap in_thread); pyplot holds
# global state, so concurrent renders from two chats must serialize.
_RENDER_LOCK = threading.Lock()


def _out_dir() -> Path:
    d = Path(os.environ.get("ARTIFACTS_DIR", "artifacts_out"))
    d.mkdir(parents=True, exist_ok=True)
    return d


def _shop(chat_id: str) -> dict:
    return get_preferences(chat_id)["preferences"]


def generate_invoice_pdf(bill_id: int) -> dict:
    from ..artifacts.invoice_pdf import render_invoice

    bill = get_bill(bill_id)
    if bill["status"] != "final":
        raise ToolError(
            f"Bill {bill_id} is {bill['status']} — only finalized bills get invoices. "
            "Finalize it first."
        )
    path = _out_dir() / f"{bill['bill_no']}.pdf"
    with _RENDER_LOCK:
        render_invoice(bill, _shop(current_chat_id.get()), str(path))
    push_artifact(str(path))
    return {"file": str(path), "bill_no": bill["bill_no"], "total": bill["total"],
            "sent": "attached to this chat automatically"}


def generate_analysis_deck(from_date: str | None = None, to_date: str | None = None) -> dict:
    from ..artifacts.deck_pptx import build_deck
    from datetime import date, timedelta

    to_date = to_date or _today_ist()
    from_date = from_date or (date.fromisoformat(to_date) - timedelta(days=6)).isoformat()
    path = _out_dir() / f"analysis-{from_date}-to-{to_date}.pptx"
    with _RENDER_LOCK:
        build_deck(from_date, to_date, _shop(current_chat_id.get()), str(path))
    push_artifact(str(path))
    return {"file": str(path), "period": f"{from_date} to {to_date}",
            "slides": ["title & KPIs", "daily sales", "top items", "payment mix",
                       "GST by slab", "stock health", "insights"],
            "sent": "attached to this chat automatically"}
