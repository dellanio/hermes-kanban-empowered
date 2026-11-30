"""Data of the Hermes Desktop "Empowered" dashboard (served by ``dashboard/plugin_api.py``).

Everything here is built from the same pieces as Telegram, so a card reads the same on both surfaces:
``conditions.fleet_status`` (running cards, human waits), ``waits.human_block`` (THE definition of a
human wait), the reminder renderer (``messages.render_wait_item``, ``short_action``, ``context_line``,
``reply_instruction``, ``strip_ids`` / ``agent_text`` and the role replacement), ``InfraRecovery``
(cards whose infrastructure-undo budget is used up) and, for answers, ``inbound.apply_answer``: the
classification and resolution a Telegram reply goes through (same live version check, same lock).

Board status (``ke.board_status``): the items of a suspended or done board leave "needs you" and the
metrics for a separate ``suspended`` list (same shape, still openable and answerable); every item and
running row carries ``board_status``.

Handoffs (``ke.handoff``): a human wait whose block was answered and handed off to an interactive session leaves
"needs you" for ``handoffs`` (same shape plus ``handoff``: target, reason, how long it waits, whether it was
received); every human wait carries ``route``, what an answer would do (``None``: unblock).

Reads only, except :func:`answer`, which writes through the Hermes domain functions wrapped in
``hermes_api`` (unblock, comment) and the plugin Store (audit action), :func:`set_outside` and
:func:`set_board_status` (plugin Store only). No Hermes module is imported here; ``hermes_api`` is the adapter.
"""
from __future__ import annotations

import json
import logging
import os
from typing import Any, Optional

from . import conditions, covers, flow, graph, handoff, hermes_api, messages, telegram, upcoming
from .asks import parse_ask
from .inbound import apply_answer
from .infra import OWNER_PATTERNS, InfraRecovery
from .messages import (
    _clip_to,
    _guard_reason_text,
    agent_text,
    board_title,
    natural_age,
    plural,
    replace_roles,
    reply_hint,
    short_action,
    strip_ids,
    t,
)
from .settings import Settings
from .store import Store
from .chain import explain_block  # noqa: F401  (GET /chain)
from .now_doing import summaries
from .project_story import stories
from .waits import (
    Due, board_active, display_name, held_behind, human_block, ladder_anchor, wait_candidates, wait_reason,
)

log = logging.getLogger(__name__)

PLUGIN_ID = "kanban-empowered"
TIMELINE_MAX = 10  # "Coordinator acting" lists only the last 10 actions
COMMENTS_MAX = 5
TITLE_MAX = 120
ERROR_MAX = 240
INCIDENT_QUIET_S = 600  # no infrastructure failure for this long: the incident is no longer "happening"
WHY_MAX = 200
COMMENT_BODY_MAX = 600
ACTIVITY_MAX = 120
INFRA_WINDOW_S = 3600
_ACTION_KINDS = ("human_done", "handoff", "guard_release", "infra_undo", "board_status")
_SENT_KINDS = ("waits", "panel")


# -- settings ---------------------------------------------------------------------------------
_cache: dict[str, Any] = {}


def load_settings(api: Any = hermes_api, apply_messages: bool = True) -> Settings:
    """The plugin settings of the active profile (cached until the config or the Hermes home changes).

    An invalid config falls back to the defaults (the dashboard stays usable; ``doctor`` names the
    error). ``apply_messages`` applies the language override and the role names to the message layer,
    as the agent half's ``register`` does: ``plugin_api`` passes it only when it runs on its private copy
    of the package (no agent half in the process). With the agent half present the message layer is the
    agent's (shared with the coordinator's Telegram rendering) and is never rewritten from here.
    """
    raw = api.plugin_settings(PLUGIN_ID)
    try:
        home = str(api.hermes_home())
    except Exception:
        home = os.environ.get("HERMES_HOME", "")
    key = json.dumps([home, raw, bool(apply_messages)], sort_keys=True, default=str)
    cached = _cache.get("settings")
    if cached is not None and cached[0] == key:
        return cached[1]
    try:
        settings = Settings.from_mapping(raw)
    except Exception as exc:
        log.warning("kanban-empowered: invalid plugin config (%s); the dashboard uses the defaults", exc)
        settings = Settings.from_mapping({})
    if apply_messages:
        messages.set_language(settings.language)
        roles = set(settings.owner_ids)
        if settings.escalate_to:
            roles.add(settings.escalate_to)
        messages.set_roles(roles)
    _cache["settings"] = (key, settings)
    return settings


def plugin_version() -> str:
    """The ``version`` of this plugin's ``plugin.yaml`` (``""`` when it cannot be read)."""
    import re
    from pathlib import Path

    try:
        text = (Path(__file__).resolve().parent.parent / "plugin.yaml").read_text(encoding="utf-8")
    except OSError:
        return ""
    m = re.search(r"^version:\s*[\"']?([^\"'\s#]+)", text, re.MULTILINE)
    return m.group(1) if m else ""


def settings_view(settings: Settings) -> dict:
    """``GET /settings``: the Desktop switches, the language the plugin speaks and the plugin version."""
    return {
        "show_sidebar_menu": bool(settings.show_sidebar_menu),
        "show_kanban_button": bool(settings.show_kanban_button),
        "language": messages.active_language(),
        "version": plugin_version(),
    }


def ui_strings() -> dict:
    """``GET /i18n``: every ``ui.*`` catalog key in the plugin language (English for a missing translation).

    Placeholders (``{age}``, ``{n}``...) are left for the Desktop half to fill.
    """
    return {
        "language": messages.active_language(),
        "strings": {k: t(k) for k in messages.EN if k.startswith("ui.")},
    }


# -- helpers ----------------------------------------------------------------------------------
def _age(now: float, ts: Any) -> int:
    try:
        return max(0, int(now - float(ts))) if ts else 0
    except (TypeError, ValueError):
        return 0


def _clean(text: Any, limit: int) -> str:
    """Agent- or user-written text as the dashboard may show it: one line, role names replaced, no ids."""
    return _clip_to(strip_ids(replace_roles(text or "")), limit)


def _stage_text(stage: Optional[str]) -> str:
    if not stage:
        return t("ui.stage.none")
    if stage.startswith("reminder") and stage[len("reminder"):].isdigit():
        return t("ui.stage.reminder", n=int(stage[len("reminder"):]))
    if stage in ("escalation", "digest"):
        return t(f"ui.stage.{stage}")
    return stage


def _boards(api: Any) -> list[str]:
    return list(api.boards())


def _status_of(board: str, statuses: dict) -> str:
    row = statuses.get(board)
    return str(row["status"]) if row is not None else "active"


def _check_board(api: Any, board: Optional[str]) -> tuple[list[str], Optional[str]]:
    """``(every board, the filter or None for all)``; LookupError for an unknown board."""
    boards = _boards(api)
    if board in (None, "", "all"):
        return boards, None
    if board not in boards:
        raise LookupError(board)
    return boards, board


# -- items ------------------------------------------------------------------------------------
def _wait_entry(api: Any, conn: Any, store: Store, settings: Settings, now: float, board: str, task: Any,
                block: Any, statuses: Optional[dict] = None) -> tuple[dict, Due]:
    """The "needs you" entry of a human wait, and the reminder ``Due`` it renders as on Telegram.

    On a suspended/done board the reminders are paused (``next_reminder_in_s`` 0, ``reminders_paused``);
    on an active one the next reminder counts from the ladder anchor (the reactivation, if later).
    """
    statuses = store.board_statuses() if statuses is None else statuses
    status = _status_of(board, statuses)
    reason, parked = wait_reason(api, conn, task.id, block)
    ask = parse_ask(reason)
    row = store.latest_wait(board, task.id)
    if row is not None and int(row["version"]) != block.version:
        row = None  # a row of an older block (the tracker has not synced yet)
    age = _age(now, (row or {}).get("started_at") or block.started_at)
    held = held_behind(api, conn, task.id)
    title = str(getattr(task, "title", "") or "")
    body = str(getattr(task, "body", "") or "")
    name = display_name(api, board)
    paused = status != "active"
    if paused:
        next_in = 0
    else:
        digest = conditions._digest_period(conn, task, settings)
        anchor = ladder_anchor(row, statuses) if row is not None else block.started_at
        next_in = conditions._next_reminder_in(_age(now, anchor), settings, row, now, digest)
    stage = (row or {}).get("stage")
    assignee = str(getattr(task, "assignee", "") or "")
    action = short_action(ask, reason, title, parked_by=parked)
    route = handoff.route(store, settings, board, task, block)
    entry = {
        "kind": "human_wait",
        "board": board,
        "board_status": status,
        "board_name": name or board,
        "board_title": board_title(board, name, ask.subject if ask is not None else ""),
        "task_id": task.id,
        "version": int(block.version),
        "title": _clean(title, TITLE_MAX),
        "age_s": age,
        "age_text": natural_age(age),
        "held_behind_count": len(held),
        "need": action,
        "why": _clip_to(agent_text(ask.why), WHY_MAX) if ask is not None else "",
        "next_step": _clip_to(agent_text(ask.next_step), WHY_MAX) if ask is not None and ask.next_step else "",
        "context": messages.context_line(ask, body, action, parked_title=title if parked is not None else None),
        "reply_line": messages.reply_instruction(ask, parked_by=parked, assignee=assignee),
        "parked_by": parked,
        "options": [{"letter": k, "label": _clean(v, 120)} for k, v in (ask.options if ask is not None else ())],
        "reply_hint": reply_hint(ask),
        "stage": stage,
        "stage_text": _stage_text(stage),
        "reminder_sent": bool(stage),
        "next_reminder_in_s": int(next_in),
        "next_reminder_text": natural_age(next_in) if next_in > 0 else "",
        "reminders_paused": paused,
        "assignee": str(getattr(task, "assignee", "") or ""),
        "route": route,
        "route_text": handoff.reason_text(route, str(getattr(task, "assignee", "") or "")) if route else "",
        "outside_marked": handoff.is_marked(store, board, task.id),
        "handoff": handoff.view(store.handoff(board, task.id, int(block.version)), now),
        "_held": list(held),  # internal: the impacted-cards metric (dropped before the JSON goes out)
    }
    due = Due(
        board=board, task_id=task.id, version=int(block.version),
        owner=(row or {}).get("owner") or settings.owner_for(board), stage=stage or "reminder1", age_s=age,
        ask=ask, held_behind=held, reason=reason, board_name=name, title=title, body=body,
        parked_by=parked, assignee=assignee,
    )
    return entry, due


def _infra_entry(api: Any, conn: Any, now: float, row: dict, statuses: Optional[dict] = None) -> dict:
    board = row["board"]
    name = display_name(api, board)
    age = _age(now, row.get("since"))
    try:
        held = len(held_behind(api, conn, row["task_id"]))
    except Exception:
        held = 0
    return {
        "kind": "infra_exhausted",
        "board": board,
        "board_status": _status_of(board, statuses or {}),
        "board_name": name or board,
        "board_title": board_title(board, name),
        "task_id": row["task_id"],
        "title": _clean(row.get("title"), TITLE_MAX),
        "age_s": age,
        "age_text": natural_age(age),
        "held_behind_count": held,
        "attempts": int(row.get("attempts", 0)),
        "attempts_text": plural("ui.infra.attempts", int(row.get("attempts", 0))),
        "failures": int(row.get("failures", 0)),
        "patterns": list(row.get("patterns") or []),
        "last_error_class": row.get("last_error_class") or "infra",
        "retained": bool(row.get("retained")),
        "need": t("ui.needs.retained_text" if row.get("retained") else "ui.needs.exhausted_text"),
    }


def _guard_entry(api: Any, conn: Any, now: float, row: dict, statuses: Optional[dict] = None) -> Optional[dict]:
    """The "needs you" entry of a card Hermes' respawn guard keeps from running, or ``None`` when the
    card is gone or no longer waiting to be dispatched."""
    board = row["board"]
    task = api.task(conn, row["task_id"])
    if task is None or task.status not in ("ready", "review"):
        return None
    name = display_name(api, board)
    age = _age(now, row.get("first_seen"))
    try:
        held = len(held_behind(api, conn, row["task_id"]))
    except Exception:
        held = 0
    error = _clean(getattr(api, "redact", hermes_api.redact)(str(getattr(task, "last_failure_error", "") or "")), ERROR_MAX)
    return {
        "kind": "guard_held",
        "board": board,
        "board_status": _status_of(board, statuses or {}),
        "board_name": name or board,
        "board_title": board_title(board, name),
        "task_id": row["task_id"],
        "title": _clean(task.title, TITLE_MAX),
        "assignee": task.assignee or "",
        "age_s": age,
        "age_text": natural_age(age),
        "held_behind_count": held,
        "reason": row["reason"],
        "need": t("ui.needs.guard_text", reason=_guard_reason_text(row["reason"])),
        "last_error": error,
        "release": t("guards.item.release", id=row["task_id"]),
    }


def _sort_key(entry: dict) -> tuple:
    """Biggest impact first (cards held behind), then the oldest."""
    return (-int(entry.get("held_behind_count", 0)), -int(entry.get("age_s", 0)), entry["board"], entry["task_id"])


def _needs_you(api: Any, store: Store, settings: Settings, now: float, waits: list, exhausted: list,
               statuses: Optional[dict] = None, guards: Optional[list] = None) -> list:
    statuses = store.board_statuses() if statuses is None else statuses
    by_board: dict[str, list] = {}
    for w in waits:
        by_board.setdefault(w["board"], []).append(("wait", w))
    for row in exhausted:
        by_board.setdefault(row["board"], []).append(("infra", row))
    for row in guards or ():
        by_board.setdefault(row["board"], []).append(("guard", row))
    out: list[dict] = []
    for board, group in by_board.items():
        try:
            with api.connect(board) as conn:
                for kind, data in group:
                    try:
                        if kind == "infra":
                            out.append(_infra_entry(api, conn, now, data, statuses))
                            continue
                        if kind == "guard":
                            entry = _guard_entry(api, conn, now, data, statuses)
                            if entry is not None:
                                out.append(entry)
                            continue
                        task = api.task(conn, data["task_id"])
                        block = human_block(task, api.events(conn, data["task_id"]), settings)
                        if block is not None:
                            out.append(_wait_entry(api, conn, store, settings, now, board, task, block, statuses)[0])
                    except Exception:
                        log.exception("kanban-empowered: dashboard could not read %s/%s", board, data["task_id"])
        except Exception:
            log.exception("kanban-empowered: dashboard could not read board %s", board)
    return sorted(out, key=_sort_key)


def _group_covered(items: list, waits: list) -> list:
    """Put each covered wait (``ke.covers``) under the wait that cites it: ``covers`` on that entry, its cards
    held counted there, and no entry of its own. A covered wait whose covering entry is missing stays."""
    by = {(w["board"], w["task_id"]): w.get("covered_by") for w in waits if w.get("covered_by")}
    if not by:
        return items
    index = {(e["board"], e["task_id"]): e for e in items if e.get("kind") == "human_wait"}
    out = []
    for e in items:
        cover = by.get((e["board"], e["task_id"])) if e.get("kind") == "human_wait" else None
        parent = index.get((e["board"], cover)) if cover else None
        if parent is None:
            out.append(e)
            continue
        parent.setdefault("covers", []).append(
            {"task_id": e["task_id"], "title": e["title"], "held_behind_count": e["held_behind_count"]}
        )
        held = set(parent.get("_held", ())) | {e["task_id"]} | set(e.get("_held", ()))
        parent["_held"] = sorted(held)
        parent["held_behind_count"] = len(held)
    return sorted(out, key=_sort_key)


def _last_activity(api: Any, conn: Any, task: Any, now: float) -> dict:
    """The newest comment on the card (else "started"), with the heartbeat age apart."""
    text, ts = t("ui.activity.started"), getattr(task, "started_at", None) or getattr(task, "created_at", None)
    try:
        comments = list(api.comments(conn, task.id))
    except Exception:
        comments = []
    if comments:
        newest = max(comments, key=lambda c: (c.created_at or 0, c.id))
        said = _clip_to(agent_text(newest.body), ACTIVITY_MAX)
        if said:
            text, ts = said, newest.created_at
    hb = getattr(task, "last_heartbeat_at", None)
    return {"text": text, "age_s": _age(now, ts), "heartbeat_age_s": _age(now, hb) if hb else None}


def _running(api: Any, now: float, rows: list, statuses: Optional[dict] = None) -> list:
    by_board: dict[str, list] = {}
    for r in rows:
        by_board.setdefault(r["board"], []).append(r)
    out: list[dict] = []
    for board, group in by_board.items():
        name = display_name(api, board)
        try:
            with api.connect(board) as conn:
                for r in group:
                    task = api.task(conn, r["task_id"])
                    if task is None:
                        continue
                    activity = _last_activity(api, conn, task, now)
                    out.append({
                        "board": board,
                        "board_name": name or board,
                        "board_status": _status_of(board, statuses or {}),
                        "task_id": r["task_id"],
                        "title": _clean(r.get("title"), TITLE_MAX),
                        "profile": r.get("assignee") or "",
                        "since_s": int(r.get("age_s", 0)),
                        "last_activity": activity,
                        "current_task": summaries.current(
                            api, board, r["task_id"], r.get("title") or "", r.get("assignee") or "",
                            getattr(task, "started_at", None), now, activity["text"],
                        ),
                    })
        except Exception:
            log.exception("kanban-empowered: dashboard could not read running cards of %s", board)
    return sorted(out, key=lambda r: -r["since_s"])


# -- timeline ---------------------------------------------------------------------------------
def _source(detail: Any) -> str:
    head = str(detail or "").split(":", 1)[0].strip().lower()
    return head if head in ("telegram", "desktop", "cli") else "other"


def _titles(api: Any, wanted: set) -> dict:
    """``{(board, task_id): cleaned title}`` for the cards a timeline names (unreadable ones are left out)."""
    by_board: dict[str, set] = {}
    for board, tid in wanted:
        by_board.setdefault(board, set()).add(tid)
    out: dict = {}
    for board, ids in by_board.items():
        try:
            with api.connect(board) as conn:
                for tid in ids:
                    task = api.task(conn, tid)
                    if task is not None:
                        out[(board, tid)] = _clean(task.title, TITLE_MAX)
        except Exception:
            continue
    return out


def _timeline(api: Any, store: Store, boards: list, only: Optional[str]) -> list:
    entries: list[dict] = []
    for a in store.recent_actions(_ACTION_KINDS, limit=TIMELINE_MAX, board=only):
        if only is not None and a["board"] != only:
            continue
        kind = a["kind"]
        if kind == "human_done":
            source = _source(a["detail"])
            detail, text = source, t("ui.timeline.human_done", source=t(f"ui.timeline.source.{source}"))
        elif kind == "handoff":
            source = _source(a["detail"])
            detail, text = source, t("ui.timeline.handoff", source=t(f"ui.timeline.source.{source}"))
        elif kind == "board_status":
            detail = str(a["detail"] or "").rsplit("->", 1)[-1].strip()
            if detail not in ("active", "suspended", "done"):
                continue
            text = t(f"ui.timeline.board_status.{detail}", board=display_name(api, a["board"]) or a["board"])
        elif kind == "guard_release":
            detail = str(a["detail"] or "").rsplit("->", 1)[-1].strip() if "->" in str(a["detail"] or "") else ""
            text = t("ui.timeline.guard_release")
        else:
            detail = str(a["detail"] or "").split(":", 1)[-1].strip()
            text = t("ui.timeline.infra_undo")
        entries.append({"ts": int(a["ts"]), "kind": kind, "board": a["board"], "task_id": a["task_id"],
                        "title": "", "detail": detail, "text": text})
    sent_kinds = _SENT_KINDS if only is None else ("waits",)  # the panel spans every board
    for m in store.recent_sent_messages(sent_kinds, limit=TIMELINE_MAX, board=only):
        items = [i for i in m["items"] if isinstance(i, dict) and "board" in i and "task_id" in i]
        if m["kind"] == "panel":
            if only is not None:
                continue  # the panel spans every board
            entries.append({"ts": int(m["created_at"]), "kind": "panel_updated", "board": "", "task_id": "",
                            "title": "", "detail": str(len(items)), "text": t("ui.timeline.panel_updated")})
            continue
        if only is not None:
            items = [i for i in items if i["board"] == only]
            if not items:
                continue
        first = items[0] if items else {"board": "", "task_id": ""}
        entries.append({"ts": int(m["created_at"]), "kind": "reminder_sent", "board": str(first["board"]),
                        "task_id": str(first["task_id"]), "title": "", "detail": str(len(items)),
                        "text": plural("ui.timeline.reminder_sent", len(items))})
    entries.sort(key=lambda e: -e["ts"])
    entries = entries[:TIMELINE_MAX]
    titles = _titles(api, {(e["board"], e["task_id"]) for e in entries if e["board"] and e["task_id"]})
    for e in entries:
        e["title"] = titles.get((e["board"], e["task_id"]), "")
        e.pop("task_id")
    return entries


# -- infrastructure -----------------------------------------------------------------------------
def _last_run_error(api: Any, conn: Any, task_id: str) -> str:
    """The newest run error of a card, redacted and clipped (``""`` when none)."""
    for run in reversed(list(api.runs(conn, task_id) or ())):
        error = getattr(run, "error", None)
        if error:
            return _clean(getattr(api, "redact", hermes_api.redact)(str(error)), ERROR_MAX)
    return ""


def _incident(api: Any, store: Store, settings: Settings, now: float) -> Optional[dict]:
    """What the "failures in a row" incident is about, in plain terms, or ``None`` when it is not active.

    The cards whose workers stopped for infrastructure reasons in the alert window, each with its count,
    newest failure, current status and last error; whether it is still happening (a failure within
    ``INCIDENT_QUIET_S``) or already settled (every card involved is done, archived or running again);
    and when it clears by itself (when fewer than ``infra_alert_count`` exits remain in the window).
    """
    window = settings.infra_alert_window_s
    exits = [a for a in store.actions_since(int(now - window))
             if a["kind"] == "infra_exit" and str(a["detail"] or "").startswith("infra:")]
    if settings.infra_alert_count <= 0 or len(exits) < settings.infra_alert_count:
        return None
    by_card: dict[tuple, list] = {}
    for a in exits:
        by_card.setdefault((a["board"], a["task_id"]), []).append(int(a["ts"]))
    cards = []
    for (board, task_id), stamps in by_card.items():
        card = {"board": board, "board_title": board_title(board, display_name(api, board)), "task_id": task_id,
                "title": "", "status": "", "count": len(stamps), "last_s": _age(now, max(stamps)),
                "last_error": "", "retained": False}
        try:
            with api.connect(board) as conn:
                task = api.task(conn, task_id)
                if task is not None:
                    card.update(title=_clean(task.title, TITLE_MAX), status=task.status)
                card["last_error"] = _last_run_error(api, conn, task_id)
        except Exception:
            log.exception("kanban-empowered: could not read %s/%s for the incident", board, task_id)
        low = card["last_error"].lower()
        card["retained"] = any(p in low for p in OWNER_PATTERNS)
        cards.append(card)
    cards.sort(key=lambda c: (c["last_s"], c["board"], c["task_id"]))
    stamps = sorted(ts for group in by_card.values() for ts in group)
    last_s = _age(now, stamps[-1])
    clears_at = stamps[len(stamps) - settings.infra_alert_count] + window
    return {
        "exits": len(stamps),
        "window_s": int(window),
        "window_text": natural_age(int(window)),
        "cards": cards,
        "last_s": last_s,
        "ongoing": last_s < INCIDENT_QUIET_S,
        "resolved": all(c["status"] in ("done", "archived", "running") for c in cards),
        "clears_in_s": max(0, int(clears_at - now)),
    }


def _infra(store: Store, settings: Settings, now: float, exhausted: list, api: Any = hermes_api) -> dict:
    recent = store.count_actions_since("infra_exit", int(now - INFRA_WINDOW_S), "infra:")
    in_window = store.count_actions_since("infra_exit", int(now - settings.infra_alert_window_s), "infra:")
    systemic = settings.infra_alert_count > 0 and in_window >= settings.infra_alert_count
    path = telegram.read_path_file(settings.shared_state_dir / "telegram_path")
    kind = telegram.classify_path(path) if path else None
    token = bool(hermes_api.telegram_token())  # via Hermes' secret scope; never returned
    return {
        "recent_infra_exits_1h": int(recent),
        "systemic_alert_active": bool(systemic),
        "systemic_window_exits": int(in_window),
        "alert_count": int(settings.infra_alert_count),
        "budget_exhausted": [
            {"board": r["board"], "task_id": r["task_id"], "title": _clean(r.get("title"), TITLE_MAX),
             "attempts": int(r.get("attempts", 0)), "last_error_class": r.get("last_error_class") or "infra",
             "patterns": list(r.get("patterns") or [])}
            for r in exhausted
        ],
        "telegram_path": kind,
        "telegram_token": token,
        "telegram_ok": bool(token and kind in ("host", "ip")),
        "incident": _incident(api, store, settings, now) if systemic else None,
    }


# -- public API -------------------------------------------------------------------------------
def overview(settings: Settings, store: Store, now: float, board: Optional[str] = None, api: Any = hermes_api) -> dict:
    """``GET /overview``: metrics, needs-you items, running cards, the coordinator timeline, infrastructure.

    ``board`` filters every list (``None`` / ``"all"``: every board); LookupError for an unknown board.
    """
    boards, only = _check_board(api, board)
    scope = [only] if only is not None else boards
    statuses = store.board_statuses()
    handoff.refresh(api, store, now, scope)
    fs = conditions.fleet_status(store, now, settings=settings, api=api)
    waits = [w for w in fs["human_waits"] if w["board"] in scope]
    running_rows = [r for r in fs["running"] if r["board"] in scope]
    exhausted = InfraRecovery(settings, store, api).exhausted(now, scope)
    guards = [r for r in store.guard_alerts() if r["board"] in scope
              and now - r["first_seen"] >= settings.guard_alert_after_s]
    items = _group_covered(_needs_you(api, store, settings, now, waits, exhausted, statuses, guards), waits)
    handed = [e for e in items if e.get("handoff") and board_active(e["board"], statuses)]
    for e in handed:
        e.pop("_held", None)
    handed.sort(key=lambda e: -int(e["handoff"]["age_s"]))
    items = [e for e in items if not (e.get("handoff") and board_active(e["board"], statuses))]
    needs = [e for e in items if board_active(e["board"], statuses)]
    suspended = [{**e, "status": e["board_status"]} for e in items if not board_active(e["board"], statuses)]
    infra = _infra(store, settings, now, exhausted, api)
    impacted = {(e["board"], tid) for e in needs for tid in e.pop("_held", ())}
    for e in suspended:
        e.pop("_held", None)
    running = _running(api, now, running_rows, statuses)
    active_exhausted = [r for r in exhausted if board_active(r["board"], statuses)]
    return {
        "generated_at": int(now),
        "board": only or "all",
        "metrics": {  # active boards only
            "needs_you": sum(1 for e in needs if e["kind"] == "human_wait"),
            "impacted_cards": len(impacted),
            "workers_running": sum(1 for r in running if r["board_status"] == "active"),
            "handoffs": len(handed),
            "incidents": len(active_exhausted) + (1 if infra["systemic_alert_active"] else 0),
        },
        "needs_you": needs,
        "handoffs": handed,
        "suspended": suspended,
        "running": running,
        "timeline": _timeline(api, store, boards, only),
        "infra": infra,
        "boards": boards,
        "board_names": {b: display_name(api, b) or b for b in boards},
        "boards_status": [
            {"board": b, "board_title": display_name(api, b) or b, "status": _status_of(b, statuses)} for b in boards
        ],
    }


FLOW_DAYS = (7, 30)


def flow_view(settings: Settings, store: Store, now: float, board: Optional[str] = None, days: int = 7,
              api: Any = hermes_api) -> dict:
    """``GET /flow``: the Indicators tab (see ``ke.flow``). Suspended/done boards are left out of "all", as in
    the main tab's counters; LookupError for an unknown board, ValueError for a window not in ``FLOW_DAYS``."""
    if days not in FLOW_DAYS:
        raise ValueError(days)
    boards, only = _check_board(api, board)
    if only is not None:
        scope = [only]
    else:
        statuses = store.board_statuses()
        scope = [b for b in boards if board_active(b, statuses)]
    return {**flow.flow(settings, store, now, scope, days, api=api), "board": only or "all"}


def count(settings: Settings, now: float, api: Any = hermes_api, store: Optional[Store] = None) -> dict:
    """``GET /count``: how many human waits need you (the Kanban header button's badge).

    Only the blocked cards of each board are read (no held-behind walk, no infra assessment, no
    comments); an unreadable board is skipped, as in ``fleet_status``. With ``store`` the suspended and
    done boards are left out, like the ``needs_you`` metric.
    """
    statuses = store.board_statuses() if store is not None else {}
    n = 0
    for board in _boards(api):
        if not board_active(board, statuses):
            continue
        try:
            with api.connect(board) as conn:
                found = {}
                for task in wait_candidates(api, conn):
                    block = human_block(task, api.events(conn, task.id), settings)
                    if block is not None and (store is None or store.handoff(board, task.id, block.version) is None):
                        found[task.id] = task
                covered = covers.covered_map(api, conn, found) if len(found) > 1 else {}
                n += sum(1 for tid in found if tid not in covered)
        except Exception:
            continue
    return {"needs_you": n, "generated_at": int(now)}


def _comments(api: Any, conn: Any, task_id: str, now: float) -> list:
    rows = sorted(api.comments(conn, task_id), key=lambda c: (c.created_at or 0, c.id))[-COMMENTS_MAX:]
    return [
        {"author": _clean(c.author, 60), "body": _clean(c.body, COMMENT_BODY_MAX), "ts": int(c.created_at or 0),
         "age_s": _age(now, c.created_at)}
        for c in rows
    ]


def graph_view(settings: Settings, now: float, board: str, api: Any = hermes_api) -> dict:
    """``GET /graph``: the project map of one board (see ``ke.graph``). LookupError for an unknown board."""
    return graph.graph(settings, now, board, api)


def upcoming_view(settings: Settings, now: float, board: str, api: Any = hermes_api) -> dict:
    """``GET /upcoming``: the next cards of one board (see ``ke.upcoming``). LookupError for an unknown board."""
    return upcoming.upcoming(settings, now, board, api)


def project_story(settings: Settings, store: Store, now: float, board: str, api: Any = hermes_api) -> dict:
    """``GET /story``: the "Explain this project's blocks" story of one board's needs-you cards (see
    ``ke.project_story``). LookupError for an unknown board."""
    if board in (None, "", "all"):
        raise LookupError(board)
    view = overview(settings, store, now, board=board, api=api)
    items = view["needs_you"] or [e for e in view["suspended"] if e["board"] == board]
    return stories.get(api, board, items, now)


def card_view(board: str, task_id: str, api: Any = hermes_api) -> dict:
    """``GET /card``: one card for the map's read-only panel. LookupError for an unknown board or card."""
    return graph.card_detail(board, task_id, api)


def item(settings: Settings, store: Store, now: float, board: str, task_id: str, api: Any = hermes_api) -> dict:
    """``GET /item``: the needs-you entry plus the reminder text as Telegram renders it, the ``explain``
    conditions and the last comments. LookupError when the card is not waiting on anybody (any more)."""
    _check_board(api, board)
    if board in (None, "", "all"):
        raise LookupError(board)
    with api.connect(board) as conn:
        task = api.task(conn, task_id)
        if task is None:
            raise LookupError(task_id)
        block = human_block(task, api.events(conn, task_id), settings)
        statuses = store.board_statuses()
        if block is not None:
            entry, due = _wait_entry(api, conn, store, settings, now, board, task, block, statuses)
            entry.pop("_held", None)
            entry["reminder_text"] = messages.render_wait_item(due)
            by = covers.covering(api, conn, settings, task_id)
            other = api.task(conn, by) if by else None
            entry["covered_by"] = {"task_id": by, "title": str(getattr(other, "title", "") or by)} if by else None
        else:
            rows = [r for r in InfraRecovery(settings, store, api).exhausted(now, [board]) if r["task_id"] == task_id]
            if not rows:
                raise LookupError(task_id)
            entry = _infra_entry(api, conn, now, rows[0], statuses)
            alert = {"kind": "budget", "board": board, "board_name": display_name(api, board), "task_id": task_id,
                     "title": task.title, "count": rows[0]["attempts"], "window_s": settings.infra_undo_window_s}
            entry["reminder_text"] = messages.render_infra_alert(alert).split("\n", 1)[-1]
        cc = conditions.explain(conn, board, task_id, store, now, settings)
        entry["conditions"] = [{"name": c.name, "ok": c.ok, "warn": c.warn, "text": c.text} for c in cc.conditions]
        entry["comments"] = _comments(api, conn, task_id, now)
    return entry


def answer(
    settings: Settings,
    store: Store,
    now: float,
    board: str,
    task_id: str,
    version: int,
    text: Optional[str] = None,
    option: Optional[str] = None,
    api: Any = hermes_api,
    force_worker: bool = False,
) -> dict:
    """``POST /answer``: the owner's answer typed in the Desktop drawer, classified and applied exactly like
    a Telegram reply (option letter / confirmation / negation = note only / any other text = the answer).

    ``option`` wins over ``text``. The comment says "via Kanban-Empowered (desktop)" and the audit action
    is ``human_done`` (or ``human_note``) with detail ``desktop``: Desktop sends no identity, and no
    body field is trusted as one.

    Only a human wait (``waits.human_block``) can be answered, as on Telegram, whose items are always
    human waits: a breaker park, a non-human block kind, a card resolved elsewhere or an unknown card is
    ``not_found``. The version check stays in ``apply_answer`` (``changed`` for a re-blocked card).

    ``result``: ``resolved`` | ``handed_off`` | ``noted`` | ``ambiguous`` | ``changed`` | ``not_found`` | ``error``
    (an exception while resolving; the message is the translated "something went wrong" text). ``handed_off``
    (a card a worker cannot run, ``ke.handoff``) comes with ``instruction``, the text to send in a Hermes chat
    session; ``force_worker`` is the owner's "unblock for a worker anyway".
    """
    def not_found() -> dict:
        return {"result": "not_found", "message": t("ui.answer.not_found"), "overview_item_removed": False,
                "held_behind_count": 0}

    if board not in _boards(api):
        return not_found()
    with api.connect(board) as conn:
        task = api.task(conn, task_id)
        if task is None or human_block(task, api.events(conn, task_id), settings) is None:
            return not_found()
    body = (option if option else text or "").strip()
    outcome = apply_answer(
        api, store, board, task_id, int(version), body, now,
        detail="desktop",
        resolved_comment=lambda said: t("inbound.comment.desktop", text=said),
        note_comment=lambda said: t("inbound.comment.note_desktop", text=said),
        settings=settings, requested_by="desktop", force_worker=force_worker,
    )
    return {
        "result": outcome.result,
        "message": outcome.message,
        "overview_item_removed": outcome.result in ("resolved", "handed_off"),
        "held_behind_count": len(outcome.held),
        "instruction": outcome.instruction,
        "reason": outcome.reason,
    }


def set_outside(settings: Settings, store: Store, now: float, board: str, task_id: str, on: bool,
                api: Any = hermes_api) -> dict:
    """``POST /outside``: the Desktop toggle "run outside a worker" of a card (plugin Store only). LookupError for
    an unknown board or card."""
    if board not in _boards(api):
        raise LookupError(board)
    with api.connect(board) as conn:
        if api.task(conn, task_id) is None:
            raise LookupError(task_id)
    handoff.set_marked(store, board, task_id, bool(on), int(now))
    store.log_action(board, task_id, "outside_mark", f"desktop:{'on' if on else 'off'}", int(now))
    return {"ok": True, "outside": bool(on)}


def set_board_status(
    settings: Settings, store: Store, now: float, board: str, status: str, api: Any = hermes_api
) -> dict:
    """``POST /board-status``: set a board's status from the Desktop (actor ``desktop``).

    ``status`` is already one of ``active`` / ``suspended`` / ``done`` (validated by the route); LookupError
    when ``board`` is not a live board. ``changed`` is False when the board already had that status.
    """
    if not api.board_exists(board):
        raise LookupError(board)
    previous = store.set_board_status(board, status, int(now), "desktop")
    return {"ok": True, "status": status, "previous": previous or status, "changed": previous is not None}
