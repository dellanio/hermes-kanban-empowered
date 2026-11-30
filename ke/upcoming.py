"""Upcoming cards of one board (``GET /upcoming``): the next cards Hermes' dispatcher is expected to run.

A forecast, read-only. It mirrors the dispatcher's own order so the strip shows what will really happen:

* ``review`` cards nobody holds go first (Hermes reserves capacity for the review lane), then ``ready`` ones;
  inside a lane, ``priority DESC, created_at ASC`` — the order of ``_lane_rows`` in
  ``hermes_cli/kanban_db_dispatch.py``;
* a ``todo`` card becomes ``ready`` only when all its parents are ``done``/``archived`` (``recompute_ready`` in
  ``hermes_cli/kanban_db.py``), so it comes after the cards it waits for, nearest first;
* a card that waits, directly or through other cards, on a ``blocked``/``triage`` card is not upcoming: it is
  only counted (those blocks already show under "Needs you").

If a Hermes update changes that order, this module and ``tests/test_upcoming.py`` are what to adjust. The
per-profile cap, a priority change or new cards created by an agent can still reorder the forecast.
"""
from __future__ import annotations

import threading
from typing import Any

from . import hermes_api
from .graph import _check_board, _title
from .settings import Settings
from .waits import display_name

LIMIT = 5
CACHE_S = 5

_FINISHED = frozenset({"done", "archived"})
_ACTIVE = frozenset({"running", "review", "ready"})  # on their way: a child of these is upcoming
_LANES = ("review", "ready")

_lock = threading.Lock()
_cache: dict[str, tuple[float, dict]] = {}


def _order(task: Any) -> tuple:
    return (-(task.priority or 0), task.created_at or 0, task.id)


def _entry(task: Any, reason: str, after: str = "") -> dict:
    return {"id": task.id, "title": _title(task), "assignee": task.assignee or "", "status": task.status,
            "reason": reason, "after": after}


def forecast(tasks: list, parents: dict[str, list[str]], limit: int = LIMIT) -> dict:
    """``{"running", "next", "more", "behind_blocked"}`` for the board's ``tasks``.

    ``parents`` maps a card id to its parent ids (ids missing from ``tasks`` are ignored: a card outside the
    board cannot hold one in it).
    """
    by_id = {x.id: x for x in tasks}
    state: dict[str, tuple[str, int]] = {}  # todo id -> ("due" | "after" | "stuck", depth)
    blockers: set[str] = set()  # the stopped cards that hold a todo

    def judge(tid: str, seen: frozenset) -> tuple[str, int]:
        if tid in state:
            return state[tid]
        if tid in seen:
            return ("stuck", 0)  # a cycle never becomes ready
        depth, verdict = 0, "due"
        for pid in parents.get(tid, []):
            parent = by_id.get(pid)
            if parent is None or parent.status in _FINISHED:
                continue
            if parent.status in _ACTIVE:
                verdict, depth = "after", max(depth, 1)
            elif parent.status == "todo":
                sub, sub_depth = judge(pid, seen | {tid})
                if sub == "stuck":
                    verdict = "stuck"
                    break
                verdict, depth = "after", max(depth, sub_depth + 1)
            else:  # blocked, triage, scheduled or anything Hermes does not dispatch on its own
                blockers.add(pid)
                verdict = "stuck"
                break
        state[tid] = (verdict, depth)
        return state[tid]

    queue: list[dict] = []
    for lane in _LANES:
        rows = sorted((x for x in tasks if x.status == lane and not x.claim_lock), key=_order)
        queue += [_entry(x, lane) for x in rows]
    todos = [x for x in tasks if x.status == "todo"]
    later = []
    behind = 0
    for task in todos:
        verdict, depth = judge(task.id, frozenset())
        if verdict == "stuck":
            behind += not _in_cycle(task.id, parents, by_id)
        else:
            later.append((depth, _order(task), task))
    for depth, _key, task in sorted(later, key=lambda r: (r[0], r[1])):
        if depth == 0:
            queue.append(_entry(task, "ready"))
            continue
        waiting = [by_id[p] for p in parents.get(task.id, []) if p in by_id and by_id[p].status not in _FINISHED]
        nearest = sorted(waiting, key=lambda p: (p.status == "todo", _order(p)))[0]
        queue.append(_entry(task, "after", _title(nearest)))
    running = [{"id": x.id, "title": _title(x), "assignee": x.assignee or ""}
               for x in sorted(tasks, key=_order) if x.status == "running"]
    return {"running": running, "next": queue[:limit], "more": max(0, len(queue) - limit),
            "behind_blocked": behind, "blockers": [_title(by_id[b]) for b in sorted(blockers, key=lambda b: _order(by_id[b]))]}


def _in_cycle(tid: str, parents: dict[str, list[str]], by_id: dict) -> bool:
    """True when ``tid`` reaches itself through its ``todo`` ancestors (a cycle, not a block)."""
    stack, seen = [p for p in parents.get(tid, []) if p in by_id], set()
    while stack:
        pid = stack.pop()
        if pid == tid:
            return True
        if pid in seen or by_id[pid].status != "todo":
            continue
        seen.add(pid)
        stack += [p for p in parents.get(pid, []) if p in by_id]
    return False


def compute(api: Any, settings: Settings | None, now: float, board: str) -> dict:
    """The forecast of ``board``. LookupError when the board does not exist."""
    _check_board(api, board)
    with api.connect(board) as conn:
        tasks = api.list_tasks(conn)
        parents = {x.id: api.parents(conn, x.id) for x in tasks if x.status == "todo"}
    data = forecast(tasks, parents)
    return {"board": board, "board_name": display_name(api, board) or board, "generated_at": int(now), **data}


def upcoming(settings: Settings | None, now: float, board: str, api: Any = hermes_api) -> dict:
    """Cached :func:`compute` (``CACHE_S`` per board)."""
    with _lock:
        hit = _cache.get(board)
        if hit is not None and now - hit[0] < CACHE_S:
            return hit[1]
    data = compute(api, settings, now, board)
    with _lock:
        _cache[board] = (now, data)
    return data


def clear_cache() -> None:
    with _lock:
        _cache.clear()
