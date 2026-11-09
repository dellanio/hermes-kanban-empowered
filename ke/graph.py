"""The project map of the Desktop dashboard (``GET /graph``): one board's cards as a flow.

All the rules live here (which cards are shown, dependency levels, timeline periods, who waits for the
owner); the browser only turns lanes and columns into pixels. Read-only.
"""
from __future__ import annotations

import re
import threading
from datetime import datetime, timedelta
from typing import Any

from . import covers, hermes_api
from .chain import short_title
from .messages import _clip_to, strip_ids, t
from .settings import Settings
from .waits import WAIT_STATUSES, display_name, human_block

MAX_CARDS = 100
CACHE_S = 5
TITLE_MAX = 200
SUMMARY_MAX = 240

_HOUR = 3600
_DAY = 86400
_MAX_HOURLY = 48 * _HOUR
_MAX_DAILY = 60 * _DAY
_STATUS_RANK = {"blocked": 0, "triage": 0, "running": 1, "review": 1, "ready": 2, "todo": 3}
_OTHER_RANK = 4
_NOW_STATUSES = frozenset({"running", "review", "blocked", "triage"})
_UNDATED = "undated"
_SENTENCE_RE = re.compile(r"^(.+?[.!?])(?:\s|$)")

_lock = threading.Lock()
_cache: dict[str, tuple[float, dict]] = {}


def _done_at(task) -> int:
    return task.completed_at or task.created_at or 0


def select_cards(tasks: list, limit: int = MAX_CARDS) -> list:
    """The cards the map shows: every open card first (most urgent status, then newest), then the latest ``done``."""
    opened = sorted((x for x in tasks if x.status != "done"),
                    key=lambda x: (_STATUS_RANK.get(x.status, _OTHER_RANK), -(x.created_at or 0)))
    done = sorted((x for x in tasks if x.status == "done"), key=_done_at, reverse=True)
    return (opened + done)[:limit]


def compute_levels(ids: list[str], parents: dict[str, list[str]]) -> dict[str, int]:
    """Longest distance of each card from a card without parents; bounded passes, so a cycle cannot hang it."""
    level = {tid: 0 for tid in ids}
    links = {tid: [p for p in parents.get(tid, ()) if p in level] for tid in ids}
    top = len(ids) - 1
    for _ in ids:
        changed = False
        for tid, ps in links.items():
            deepest = 1 + max((level[p] for p in ps), default=-1)
            if level[tid] < deepest <= top:
                level[tid], changed = deepest, True
        if not changed:
            break
    return level


def period_unit(first: int, last: int) -> str:
    """The size of a timeline column for done cards spread from ``first`` to ``last``."""
    span = last - first
    return "hour" if span <= _MAX_HOURLY else "day" if span <= _MAX_DAILY else "week"


def bucket_key(ts: int, unit: str) -> str:
    """A sortable period key, in the gateway's local time; weeks start on Monday."""
    when = datetime.fromtimestamp(ts)
    if unit == "hour":
        return when.strftime("%Y-%m-%dT%H")
    if unit == "day":
        return when.strftime("%Y-%m-%d")
    return (when - timedelta(days=when.weekday())).strftime("w%Y-%m-%d")


def bucket_label(key: str, unit: str) -> str:
    """The column title of a :func:`bucket_key`, in the plugin language."""
    date, _, hour = key.lstrip("w").partition("T")
    _year, month, day = date.split("-")
    return t(f"ui.map.bucket.{unit}", month=month, day=day, hour=hour)


def lane_order(tasks: list) -> list[str]:
    """The lanes (assignees, ``""`` for none): most open cards first, then by name, no agent last on ties."""
    opened: dict[str, int] = {}
    for task in tasks:
        name = task.assignee or ""
        opened[name] = opened.get(name, 0) + (task.status != "done")
    return sorted(opened, key=lambda name: (-opened[name], name == "", name))


def _check_board(api: Any, board: str) -> None:
    if board == "all" or board not in api.boards():
        raise LookupError(board)


def _title(task: Any) -> str:
    return _clip_to(strip_ids(task.title), TITLE_MAX) or task.id


def _waits(api: Any, conn: Any, settings: Settings, shown: list) -> tuple[set, dict]:
    """The ids of the shown cards in a human wait, and the board's covered waits."""
    candidates = [x for x in shown if x.status in WAIT_STATUSES]
    if not candidates:
        return set(), {}
    human = {x.id for x in candidates if human_block(x, api.events(conn, x.id), settings) is not None}
    return human, covers.board_covered(api, conn, settings)


def _timeline(shown: list) -> tuple[dict[str, str], list[dict]]:
    """``({card id: past period key}, the past periods in order)`` for the ``done`` cards shown."""
    done = [x for x in shown if x.status == "done"]
    dated = [_done_at(x) for x in done if _done_at(x)]
    unit = period_unit(min(dated), max(dated)) if dated else "day"
    keys = {x.id: bucket_key(_done_at(x), unit) if _done_at(x) else _UNDATED for x in done}
    buckets = [{"key": k, "label": bucket_label(k, unit)} for k in sorted(set(keys.values()) - {_UNDATED})]
    if _UNDATED in keys.values():
        buckets.insert(0, {"key": _UNDATED, "label": t("ui.map.bucket.undated")})
    return keys, buckets


def compute(api: Any, settings: Settings, now: float, board: str) -> dict:
    """The map of ``board``. LookupError when the board does not exist."""
    _check_board(api, board)
    with api.connect(board) as conn:
        tasks = api.list_tasks(conn)
        shown = select_cards(tasks, MAX_CARDS)
        parents = {x.id: api.parents(conn, x.id) for x in shown}
        children = {x.id: api.children(conn, x.id) for x in shown}
        human, covered = _waits(api, conn, settings, shown)
    alive = {x.id for x in tasks}
    ids = {x.id for x in shown}
    levels = compute_levels([x.id for x in shown], parents)
    periods, buckets = _timeline(shown)

    def cut(links: list[str]) -> int:
        return sum(1 for other in links if other in alive and other not in ids)

    nodes = [{
        "id": x.id,
        "title": _title(x),
        "status": x.status,
        "assignee": x.assignee or "",
        "created_at": x.created_at,
        "completed_at": x.completed_at,
        "level": levels[x.id],
        "bucket": periods.get(x.id) or ("now" if x.status in _NOW_STATUSES else "next"),
        "needs_you": x.id in human and x.id not in covered,
        "covered": x.id in covered,
        "before": cut(parents[x.id]),
        "after": cut(children[x.id]),
    } for x in shown]
    return {
        "board": board,
        "board_name": display_name(api, board) or board,
        "total": len(tasks),
        "shown": len(shown),
        "generated_at": int(now),
        "profiles": lane_order(shown),
        "nodes": nodes,
        "edges": [{"from": p, "to": kid} for kid, ps in parents.items() for p in ps if p in ids],
        "buckets": buckets,
    }


def graph(settings: Settings, now: float, board: str, api: Any = hermes_api) -> dict:
    """Cached :func:`compute` (``CACHE_S`` per board): two open windows do not double the reads."""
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


def _summary(body: Any) -> str:
    text = strip_ids(body)
    match = _SENTENCE_RE.match(text)
    return _clip_to(match.group(1) if match else text, SUMMARY_MAX)


def _linked(api: Any, conn: Any, ids: list[str]) -> list[dict]:
    """``[{id, short}]`` of the cards in ``ids`` that still exist and are not archived."""
    out = []
    for tid in ids:
        task = api.task(conn, tid)
        if task is not None and task.status != "archived":
            out.append({"id": tid, "short": short_title(strip_ids(task.title), tid)})
    return out


def card_detail(board: str, task_id: str, api: Any = hermes_api) -> dict:
    """One card for the map's read-only panel. LookupError when the board or the card does not exist."""
    _check_board(api, board)
    with api.connect(board) as conn:
        task = api.task(conn, task_id)
        if task is None:
            raise LookupError(task_id)
        return {
            "id": task.id,
            "title": strip_ids(task.title) or task.id,
            "status": task.status,
            "assignee": task.assignee or "",
            "created_at": task.created_at,
            "completed_at": task.completed_at,
            "summary": _summary(task.body),
            "parents": _linked(api, conn, api.parents(conn, task_id)),
            "children": _linked(api, conn, api.children(conn, task_id)),
        }
