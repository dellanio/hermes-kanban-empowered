"""Flow indicators for the Desktop "Indicators" tab, and the rule-based audit that names the bottleneck.

Everything is derived from what Hermes already records on each card (``task_events``) plus the plugin's
own sent reminders; nothing new is collected. A card's state is replayed from its events (see
:data:`_ENTERS`), each interval clipped to the window ``[now - days, now]``:

* ``queue``   ready, waiting for its profile to claim it;
* ``running`` claimed by a worker;
* ``human``   blocked on a person (a kind in ``settings.human_kinds``, untyped, or a block loop);
* ``dep``     waiting on another card (``dependency_wait``, ``todo``) or blocked for a non-human kind;
* ``guard``   ready but refused by Hermes' respawn guard;
* ``failure`` parked by Hermes' failure breaker (``gave_up``).

Read-only. Results are cached per (board filter, window) for ``CACHE_S``: the tab polls, the boards do not
change that fast, and a busy board has thousands of events.
"""
from __future__ import annotations

import logging
import threading
from typing import Any, Optional

from . import hermes_api
from .infra import CONTENT, INFRA, QUOTA, UNKNOWN, classify_exit
from .messages import natural_age, t
from .settings import Settings
from .waits import display_name

log = logging.getLogger(__name__)

CACHE_S = 60
DAY_S = 86400
STATES = ("queue", "running", "human", "dep", "guard", "failure")
AGE_BUCKETS = (DAY_S, 3 * DAY_S, 7 * DAY_S, 14 * DAY_S)  # < 1 d, 1–3 d, 3–7 d, 1–2 wk, > 2 wk
FAILURE_TYPES = ("infra", "content", "quota", "rework")
OPEN_STATUSES = frozenset({"todo", "ready", "running", "blocked", "triage", "review"})
_ENTERS = {  # event kind -> state it moves the card into (``blocked`` is decided by its kind)
    "promoted": "queue", "unblocked": "queue", "crashed": "queue", "reclaimed": "queue", "timed_out": "queue",
    "rate_limited": "queue", "review_requested": "queue", "changes_requested": "queue",
    "claimed": "running", "dependency_wait": "dep", "gave_up": "failure", "block_loop_detected": "human",
    "completed": None, "archived": None,
}
KINDS = tuple(_ENTERS) + ("created", "blocked", "respawn_guarded")

_lock = threading.Lock()
_cache: dict[tuple, tuple[float, dict]] = {}


def _created_state(payload: dict) -> Optional[str]:
    status = payload.get("status")
    return {"ready": "queue", "running": "running", "blocked": "human", "triage": "human"}.get(status, "dep")


def _blocked_state(payload: dict, settings: Settings) -> str:
    kind = payload.get("kind")
    return "human" if kind is None or kind in settings.human_kinds else "dep"


def replay(events: list, settings: Settings) -> list[tuple[str, int, int]]:
    """``(state, start, end)`` intervals of one card from its events (oldest first); the last one is open
    (``end`` = -1). ``respawn_guarded`` only turns a ``queue`` interval into ``guard``."""
    out: list[list] = []
    state: Optional[str] = None
    for e in events:
        payload = e.payload if isinstance(e.payload, dict) else {}
        if e.kind == "created":
            new = _created_state(payload)
        elif e.kind == "blocked":
            new = _blocked_state(payload, settings)
        elif e.kind == "respawn_guarded":
            if state != "queue":
                continue
            new = "guard"
        elif e.kind in _ENTERS:
            new = _ENTERS[e.kind]
        else:
            continue
        if new == state:
            continue
        if out and out[-1][2] == -1:
            out[-1][2] = int(e.created_at)
        if new is not None:
            out.append([new, int(e.created_at), -1])
        state = new
    return [tuple(i) for i in out]


def _clip(start: int, end: int, lo: int, hi: int) -> int:
    end = hi if end == -1 else end
    return max(0, min(end, hi) - max(start, lo))


STALLED = ("human", "dep", "guard", "failure")  # states in which a card is not moving


def union_s(intervals: list, lo: int, hi: int) -> int:
    """Seconds covered by at least one ``(start, end)`` interval inside ``[lo, hi]`` (``end`` -1 = still open).

    Clock time, not the sum: two cards stalled over the same hour count one hour."""
    spans = sorted((max(s, lo), min(hi if e == -1 else e, hi)) for s, e in intervals)
    total, cur_s, cur_e = 0, None, None
    for s, e in spans:
        if e <= s:
            continue
        if cur_e is None or s > cur_e:
            if cur_e is not None:
                total += cur_e - cur_s
            cur_s, cur_e = s, e
        else:
            cur_e = max(cur_e, e)
    if cur_e is not None:
        total += cur_e - cur_s
    return total


def _failure_type(e: Any, settings: Settings) -> Optional[str]:
    payload = e.payload if isinstance(e.payload, dict) else {}
    if e.kind in ("block_loop_detected", "changes_requested"):
        return "rework"
    if e.kind == "rate_limited":
        return "quota"
    if e.kind not in ("crashed", "gave_up", "timed_out"):
        return None
    if e.kind == "gave_up":
        return None  # the crash that tripped the breaker is already counted
    cls = classify_exit(payload.get("error") or payload.get("worker_output"), payload.get("exit_kind"),
                        settings.infra_patterns)
    return {INFRA: "infra", QUOTA: "quota", CONTENT: "content", UNKNOWN: "infra"}.get(cls, "content")


def _board_flow(api: Any, board: str, settings: Settings, lo: int, now: int, acc: dict) -> None:
    with api.connect(board) as conn:
        tasks = {tk.id: tk for tk in api.list_tasks(conn)}
        by_task = api.flow_events(conn, lo, KINDS)
    time_by_state = {s: 0 for s in STATES}
    board_spans: list = []
    for tid, events in by_task.items():
        task = tasks.get(tid)
        profile = (getattr(task, "assignee", None) or "—") if task is not None else "—"
        intervals = replay(events, settings)
        for state, start, end in intervals:
            time_by_state[state] += _clip(start, end, lo, now)
            if state in STALLED:
                acc["stalled_spans"].setdefault(state, []).append((start, end))
                board_spans.append((start, end))
            if state == "human" and end != -1:
                acc["human_waits"].append((start, end))
        if intervals and intervals[-1][2] == -1 and task is not None and task.status in OPEN_STATUSES:
            state, start, _ = intervals[-1]
            if state == "queue":
                q = acc["queue"].setdefault(profile, [0, 0])
                q[0] += 1
                q[1] += now - start
            if state == "human":
                acc["open_waits"] += 1
        for e in events:
            if e.created_at < lo:
                continue
            kind = _failure_type(e, settings)
            if kind is not None:
                acc["failures"].setdefault(profile, {k: 0 for k in FAILURE_TYPES})[kind] += 1
    for task in tasks.values():
        if task.status in OPEN_STATUSES and task.created_at:
            age = now - int(task.created_at)
            acc["aging"][sum(1 for b in AGE_BUCKETS if age >= b)] += 1
            if age >= 3 * DAY_S:
                acc["old_open"] += 1
    acc["time_by_board"].append({"board": board, "board_title": display_name(api, board) or board,
                                 "seconds": time_by_state, "stalled_wall_s": union_s(board_spans, lo, now)})


def _reminders(store: Any, lo: int, scope: set) -> tuple[int, int]:
    """Wait items reminded in the window, and the distinct waits they were about."""
    items: list[tuple] = []
    for m in store.recent_sent_messages(("waits",), limit=2000):
        if int(m["created_at"]) < lo:
            break
        items += [(i["board"], i["task_id"]) for i in m["items"]
                  if isinstance(i, dict) and i.get("board") in scope and "task_id" in i]
    return len(items), len(set(items))


def _audit(data: dict) -> list[str]:
    """The audit, as plain sentences chosen by fixed rules (no model)."""
    lines: list[str] = []
    # clock time per stalled state: cards stalled over the same hours are not added up
    stalled = dict(data["stalled"]["wall_by_state"])
    if sum(stalled.values()) > 0:
        worst = max(stalled, key=stalled.get)
        share = round(100 * stalled[worst] / sum(stalled.values()))
        lines.append(t("ui.flow.audit.bottleneck", state=t(f"ui.flow.state.{worst}"), pct=share))
        st = data["stalled"]
        if st["summed_s"] > st["wall_s"] > 0:
            lines.append(t("ui.flow.audit.wall", wall=natural_age(st["wall_s"]), summed=natural_age(st["summed_s"])))
    if data["queue"]:
        top = data["queue"][0]
        lines.append(t("ui.flow.audit.queue", profile=top["profile"], n=top["count"],
                       age=natural_age(top["avg_wait_s"])))
    if data["failures"] and data["failures"][0]["total"] > 0:
        top = data["failures"][0]
        kind = max(FAILURE_TYPES, key=lambda k: top["by_type"][k])
        lines.append(t("ui.flow.audit.unstable", profile=top["profile"], n=top["total"],
                       kind=t(f"ui.flow.failure.{kind}")))
    if data["human"]["answered"]:
        lines.append(t("ui.flow.audit.human", age=natural_age(data["human"]["avg_response_s"])))
    if data["old_open"]:
        lines.append(t("ui.flow.audit.old", n=data["old_open"]))
    return lines or [t("ui.flow.audit.calm")]


def compute(api: Any, store: Any, settings: Settings, now: float, boards: list[str], days: int) -> dict:
    lo, hi = int(now - days * DAY_S), int(now)
    acc: dict = {"time_by_board": [], "queue": {}, "human_waits": [], "open_waits": 0, "failures": {},
                 "aging": [0] * (len(AGE_BUCKETS) + 1), "old_open": 0, "stalled_spans": {}}
    for board in boards:
        try:
            _board_flow(api, board, settings, lo, hi, acc)
        except Exception:
            log.exception("kanban-empowered: could not compute the flow of board %r", board)
    answered = [(s, e) for s, e in acc["human_waits"] if lo <= e <= hi]
    per_day: dict[int, list[int]] = {}
    for s, e in answered:
        per_day.setdefault((e - lo) // DAY_S, []).append(e - s)
    reminded, waits_reminded = _reminders(store, lo, set(boards))
    data = {
        "days": days,
        "generated_at": hi,
        "states": list(STATES),
        "time_by_board": sorted(acc["time_by_board"], key=lambda b: -sum(b["seconds"].values())),
        "queue": sorted(({"profile": p, "count": c, "avg_wait_s": w // c} for p, (c, w) in acc["queue"].items()),
                        key=lambda q: (-q["count"], -q["avg_wait_s"], q["profile"])),
        "human": {
            "answered": len(answered),
            "avg_response_s": (sum(e - s for s, e in answered) // len(answered)) if answered else 0,
            "reminders_per_wait": round(reminded / waits_reminded, 1) if waits_reminded else 0,
            "open": acc["open_waits"],
            "per_day": [(sum(per_day[d]) // len(per_day[d])) if d in per_day else None for d in range(days)],
        },
        "failures": sorted(({"profile": p, "by_type": v, "total": sum(v.values())} for p, v in acc["failures"].items()),
                           key=lambda f: (-f["total"], f["profile"])),
        "failure_types": list(FAILURE_TYPES),
        "aging": acc["aging"],
        "old_open": acc["old_open"],
        # clock time with at least one card stalled, against the plain card-by-card sum
        "stalled": {
            "wall_s": union_s([sp for spans in acc["stalled_spans"].values() for sp in spans], lo, hi),
            "summed_s": sum(b["seconds"][s] for b in acc["time_by_board"] for s in STALLED),
            "wall_by_state": {s: union_s(acc["stalled_spans"].get(s, []), lo, hi) for s in STALLED},
        },
    }
    data["audit"] = _audit(data)
    return data


def flow(settings: Settings, store: Any, now: float, boards: list[str], days: int, api: Any = hermes_api) -> dict:
    """Cached :func:`compute` (``CACHE_S`` per board set and window)."""
    key = (tuple(boards), int(days))
    with _lock:
        hit = _cache.get(key)
        if hit is not None and now - hit[0] < CACHE_S:
            return hit[1]
    data = compute(api, store, settings, now, boards, days)
    with _lock:
        _cache[key] = (now, data)
    return data


def clear_cache() -> None:
    with _lock:
        _cache.clear()

