"""Per-turn request context.

The model never passes chat_id — the transport sets it before running a turn.
current_chat_id is a ContextVar: the SDK client's background reader task
snapshots its context at connect() time, which is safe because a client is
bound to exactly one chat for its whole life.

Artifacts must NOT go through a ContextVar: tool handlers run inside that
same snapshotted context, so a per-turn `outbox.set(...)` from the transport
never reaches them after the first turn. Instead, tools append to a per-chat
outbox dict and the transport drains it when the turn finishes.
"""

from collections import defaultdict
from contextvars import ContextVar

current_chat_id: ContextVar[str] = ContextVar("current_chat_id", default="local")
_outboxes: dict[str, list[str]] = defaultdict(list)


def push_artifact(path: str) -> None:
    _outboxes[current_chat_id.get()].append(path)


def drain_outbox(chat_id: str) -> list[str]:
    """Return and clear everything queued for this chat."""
    return _outboxes.pop(chat_id, [])
