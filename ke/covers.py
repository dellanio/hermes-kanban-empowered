"""Waits that only wait on another wait: a card whose id another open human wait of the board cites.

An agent often creates several cards blocked at once (``initial_status``, no block kind) and leaves one of them
for a person: "run this script; it unblocks t_72bb187f and archives t_21e0190e". For Hermes all of them are the
same untyped block, so every one would show as a separate request to the owner, with its own reminders, when only
the card that cites the others needs an answer.

The signal used is the card id itself (Hermes' ``t_`` + 8 hex digits), in the body or the comments of another open
human wait: no language, profile name or convention of one installation. A wait cited that way is *covered* by the
citing one: it is shown under it ("unblocks along"), sends no reminder of its own and is not counted. When the
citing card is resolved the covered wait stands on its own again.

Rules: only waits of the same board count (a done, running or todo card citing it covers nothing); two waits citing
each other cover neither; a chain resolves to the wait that nobody covers, and a cycle covers nobody. The plugin's
own comments are not read (they cite the card they are on).
"""
from __future__ import annotations

import logging
import re
from typing import Any, Optional

from . import hermes_api
from .waits import human_block, wait_candidates

log = logging.getLogger(__name__)

ID_RE = re.compile(r"(?<![0-9A-Za-z_])t_[0-9a-f]{8}(?![0-9A-Za-z_])")


def cited_ids(api: Any, conn: Any, task: Any) -> set[str]:
    """Card ids cited in the body and the comments (not the plugin's) of ``task``, without its own id."""
    texts = [str(getattr(task, "body", "") or "")]
    try:
        for c in api.comments(conn, task.id):
            if str(getattr(c, "author", "") or "") != hermes_api.COMMENT_AUTHOR:
                texts.append(str(getattr(c, "body", "") or ""))
    except Exception:
        log.exception("kanban-empowered: could not read the comments of %s", task.id)
    found = set()
    for text in texts:
        found.update(ID_RE.findall(text))
    found.discard(str(task.id))
    return found


def covered_map(api: Any, conn: Any, waits: dict) -> dict[str, str]:
    """``{covered id: covering id}`` among ``waits`` (``{id: task}``, the human waits of one board)."""
    incoming: dict[str, set] = {}
    for tid, task in waits.items():
        for cited in cited_ids(api, conn, task) & set(waits):
            incoming.setdefault(cited, set()).add(tid)
    for a in list(incoming):
        for b in list(incoming.get(a, ())):
            if a in incoming.get(b, ()):  # they cite each other: neither waits on the other
                incoming[a].discard(b)
                incoming[b].discard(a)

    def order(tid: str) -> tuple:
        return (int(getattr(waits[tid], "created_at", 0) or 0), tid)

    parent = {a: min(bs, key=order) for a, bs in incoming.items() if bs}
    out: dict[str, str] = {}
    for a in parent:
        seen, node = {a}, parent[a]
        while node in parent:
            if node in seen:
                node = None  # a cycle: nobody in it is covered
                break
            seen.add(node)
            node = parent[node]
        if node is not None:
            out[a] = node
    return out


def board_covered(api: Any, conn: Any, settings: Any) -> dict[str, str]:
    """:func:`covered_map` of every human wait of the board ``conn`` is open on."""
    waits = {}
    for task in wait_candidates(api, conn):
        if human_block(task, api.events(conn, task.id), settings) is not None:
            waits[task.id] = task
    return covered_map(api, conn, waits) if len(waits) > 1 else {}


def covering(api: Any, conn: Any, settings: Any, task_id: str) -> Optional[str]:
    """The wait that covers ``task_id``, or ``None``."""
    return board_covered(api, conn, settings).get(task_id)
