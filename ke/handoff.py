"""Cards a worker cannot run: an answer hands them off to an interactive session instead of unblocking them.

Hermes dispatches every ``ready`` card with an assignee to a worker of that profile. Unblocking a card that a
worker cannot run (it needs the person's interactive session, a credential or a CLI the worker is fenced from)
only sends it to another worker that blocks it again. This module decides, from data every Hermes installation
records, when an answer must NOT unblock (:func:`route`), and follows the handoff until somebody picks it up.

A card is routed outside workers when, in this order:

1. ``marked``: the owner marked it in the Desktop panel ("run outside a worker");
2. ``profile``: its assignee is in ``waits.outside_worker_profiles`` (empty by default);
3. ``capability``: its current block has Hermes' ``capability`` kind (a worker saying it cannot do this);
4. ``sticky``: one of its blocks was already handed off (after the last "unblock for a worker anyway"), so the
   card never bounces between a worker and the person.

Nothing here depends on profile names, languages or body conventions of one installation. The first block of a
card may still be answered by unblocking (nothing tells it apart beforehand); the worker's ``capability`` re-block
is what turns it, and from then on the card is never sent back to a worker by this plugin.

A handoff never changes the card: it stays blocked (manual and safety blocks are kept), and every step checks the
live block version first, so an answer to an old block never acts. It is *received* (``ack``) at the first sign of
an interactive session on the card after it was requested: a comment by anybody but this plugin, the card leaving
the block (completed, unblocked) or a new block. It is *closed* when the block it was for is gone.
"""
from __future__ import annotations

import logging
from typing import Any, Optional

from . import hermes_api
from .messages import natural_age, t
from .waits import WAIT_STATUSES, block_version, board_active

log = logging.getLogger(__name__)

REASONS = ("marked", "profile", "capability", "sticky")
OUTSIDE_KIND = "capability"
MARK_KEY = "outside:{board}:{task_id}"  # kv: the Desktop toggle "run outside a worker"
OFF_KEY = "outside_off:{board}:{task_id}"  # kv: when the owner last forced "unblock for a worker anyway"


def is_marked(store: Any, board: str, task_id: str) -> bool:
    return bool(store.kv_get(MARK_KEY.format(board=board, task_id=task_id)))


def set_marked(store: Any, board: str, task_id: str, on: bool, ts: int) -> None:
    """The Desktop toggle. Turning it off also clears the "already handed off" memory of the card."""
    key = MARK_KEY.format(board=board, task_id=task_id)
    if on:
        store.kv_set(key, str(int(ts)))
    else:
        store.kv_delete_prefix(key)
        store.kv_set(OFF_KEY.format(board=board, task_id=task_id), str(int(ts)))


def forget(store: Any, board: str, task_id: str, ts: int) -> None:
    """"Unblock for a worker anyway": the mark and the sticky memory no longer route this card."""
    set_marked(store, board, task_id, False, ts)


def route(store: Any, settings: Any, board: str, task: Any, block: Any) -> Optional[str]:
    """Why an answer to ``block`` of ``task`` must be a handoff (one of :data:`REASONS`), or ``None`` to unblock."""
    tid = str(task.id)
    if is_marked(store, board, tid):
        return "marked"
    assignee = str(getattr(task, "assignee", "") or "")
    if assignee and assignee in tuple(getattr(settings, "outside_worker_profiles", ()) or ()):
        return "profile"
    if block is not None and not getattr(block, "breaker", False):
        kind = getattr(block, "kind", None)
        if kind is None and getattr(task, "status", None) == "triage":
            kind = getattr(task, "block_kind", None)  # a block loop: Hermes keeps the repeated kind on the card
        if kind == OUTSIDE_KIND:
            return "capability"
    last = store.last_handoff_at(board, tid)
    if last is not None:
        off = store.kv_get(OFF_KEY.format(board=board, task_id=tid))
        if off is None or int(off) < last:
            return "sticky"
    return None


def reason_text(reason: str, target: str) -> str:
    return t(f"handoff.reason.{reason}", target=target or "?")


def instruction(board: str, board_name: str, task_id: str, title: str, target: str, reason: str, answer: str) -> str:
    """The message the interactive session receives (the owner's Telegram reply is rewritten into it)."""
    return t(
        "handoff.instruction", board=board_name or board, task_id=task_id, title=title or task_id,
        target=target or "?", reason=reason_text(reason, target), answer=answer or "-",
    )


# -- following a handoff ----------------------------------------------------------------------------
def _comment_after(api: Any, conn: Any, task_id: str, since: int) -> bool:
    for c in api.comments(conn, task_id):
        author = str(getattr(c, "author", "") or "")
        if author != hermes_api.COMMENT_AUTHOR and int(getattr(c, "created_at", 0) or 0) >= since:
            return True
    return False


def refresh(api: Any, store: Any, now: float, boards: Optional[list] = None) -> None:
    """Mark open handoffs received / closed from the cards' current state. An unreadable board is left as is."""
    by_board: dict[str, list] = {}
    for row in store.handoffs(open_only=True):
        if boards is None or row["board"] in boards:
            by_board.setdefault(row["board"], []).append(row)
    for board, rows in by_board.items():
        try:
            with api.connect(board) as conn:
                for row in rows:
                    tid, version = row["task_id"], int(row["version"])
                    task = api.task(conn, tid)
                    gone = task is None or task.status not in WAIT_STATUSES
                    moved = not gone and block_version(api.events(conn, tid)) != version
                    if gone or moved:
                        store.ack_handoff(board, tid, version, "resolved" if gone else "reblocked", int(now))
                        store.close_handoff(board, tid, version, int(now))
                    elif row["ack_at"] is None and _comment_after(api, conn, tid, int(row["requested_at"])):
                        store.ack_handoff(board, tid, version, "comment", int(now))
        except Exception:
            log.exception("kanban-empowered: could not follow the handoffs of board %s", board)


def due_alerts(store: Any, settings: Any, now: float) -> list[dict]:
    """Open handoffs nobody picked up for ``handoff_alert_s``, again every ``handoff_repeat_s`` (active boards)."""
    statuses = store.board_statuses()
    out = []
    for row in store.handoffs(open_only=True):
        if row["ack_at"] is not None or not board_active(row["board"], statuses):
            continue
        if now - int(row["requested_at"]) < settings.handoff_alert_s:
            continue
        last = row["alerted_at"]
        if last is not None and now - int(last) < settings.handoff_repeat_s:
            continue
        out.append(row)
    return out


def render_alert(row: dict, board_name: str, title: str, now: float) -> str:
    return t(
        "handoff.alert", board=board_name or row["board"], title=title or row["task_id"], task_id=row["task_id"],
        target=row.get("target") or "?", age=natural_age(max(0, int(now - int(row["requested_at"])))),
    )


def view(row: Optional[dict], now: float) -> Optional[dict]:
    """The handoff as the dashboard shows it, or ``None``."""
    if row is None:
        return None
    age = max(0, int(now - int(row["requested_at"])))
    acked = row["ack_at"] is not None
    return {
        "target": row.get("target") or "",
        "reason": row["reason"],
        "reason_text": reason_text(row["reason"], row.get("target") or ""),
        "requested_by": row.get("requested_by") or "",
        "requested_at": int(row["requested_at"]),
        "age_s": age,
        "age_text": natural_age(age),
        "received": acked,
        "received_text": t(f"ui.handoff.ack.{row['ack_kind']}") if acked else t("ui.handoff.waiting"),
        "alerted": row.get("alerted_at") is not None,
    }
