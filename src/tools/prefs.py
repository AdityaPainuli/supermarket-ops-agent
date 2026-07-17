"""Owner preferences — the agent's memory outside the context window.

Stored per chat in SQLite, injected into the system prompt when a session is
built, so a /new chat (or a process restart) starts with everything the store
knows about how this owner works.
"""

from ..store.db import get_db, txn
from .errors import ToolError

WELL_KNOWN = {
    "default_payment_mode": "assumed when the owner doesn't say cash/upi/card",
    "shop_name": "printed on invoices",
    "gstin": "printed on invoices",
    "shop_address": "printed on invoices",
    "shop_phone": "printed on invoices",
    "language": "reply language, e.g. 'hinglish' or 'english'",
}


def get_preferences(chat_id: str) -> dict:
    rows = get_db().execute(
        "SELECT key, value FROM preferences WHERE chat_id = ? ORDER BY key", (chat_id,)
    ).fetchall()
    return {
        "preferences": {r["key"]: r["value"] for r in rows},
        "well_known_keys": WELL_KNOWN,
    }


def set_preference(chat_id: str, key: str, value: str | None) -> dict:
    key = key.strip().lower().replace(" ", "_")
    if not key:
        raise ToolError("Preference key required.")
    with txn() as conn:
        if value is None or value == "":
            conn.execute(
                "DELETE FROM preferences WHERE chat_id = ? AND key = ?", (chat_id, key)
            )
        else:
            conn.execute(
                "INSERT OR REPLACE INTO preferences (chat_id, key, value) VALUES (?, ?, ?)",
                (chat_id, key, value),
            )
    return get_preferences(chat_id)
