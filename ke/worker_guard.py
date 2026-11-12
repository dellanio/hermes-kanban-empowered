"""``pre_tool_call`` guard: humans-waiting blocks must carry a structured ask.

Hermes treats a raising ``pre_tool_call`` callback as a veto (fail-closed), so
this never raises: unexpected input is read as "missing" and only a
``kanban_block`` that waits on a human can be vetoed.
"""
from __future__ import annotations

from .asks import ask_template, parse_ask

# Used only if the i18n layer itself fails: the guard must always explain what it wants.
_FALLBACK_MESSAGE = (
    "kanban-empowered: a block that waits on a person needs a structured ask.\n"
    "Use these lines in the block reason; the first three are required:\n"
    "Need: <the action you need from the person, at most two sentences, no card ids>\n"
    "Why: <why the work cannot move without it, one short sentence>\n"
    "How to reply: <the word the person should reply, e.g. reply \"done\">\n"
    "Subject: <optional: a short topic shown next to the board name>\n"
    "Next step: <optional: what you will do once answered>\n"
    "Options: <optional: one choice per line below>\n"
    "A — <first choice>\n"
    "B — <second choice>"
)


def _block_message() -> str:
    """The veto text for the agent, in the user's language (English by default)."""
    try:
        from .messages import t

        return t("guard.block", template=ask_template())
    except Exception:
        return _FALLBACK_MESSAGE


def _review_message(kind: str, name: str) -> str:
    """The veto text for a ``kanban_complete`` that skips the card's review chain."""
    try:
        from .messages import t

        return t("guard.review_" + kind, name=name)
    except Exception:
        if kind == "middle":
            return ("kanban-empowered: this card has reviews and you are not the last reviewer. "
                    f'Hand it on with kanban_request_changes(reason="approved, on to {name}") instead of completing it.')
        return ("kanban-empowered: this card has reviews; the implementer does not complete it. "
                f"Ask for review with kanban_request_review to {name} instead of completing it.")


def current_task_context(args):
    """(card body, profile) of the card this dispatched worker owns; (None, None) outside a worker."""
    import os

    tid = os.environ.get("HERMES_KANBAN_TASK", "").strip()
    profile = os.environ.get("HERMES_PROFILE", "").strip() or None
    if not tid or not profile:
        return None, None
    if isinstance(args, dict) and args.get("task_id") not in (None, "", tid):
        return None, None  # another card: Hermes' own ownership check answers that one
    from .hermes_api import worker_task

    task = worker_task(tid)
    body = getattr(task, "body", None) if task is not None else None
    return body, profile


def current_gate_record(args):
    """Gate record of the dispatched worker's card workspace (see ``ke.gate``); None when unknown."""
    import os

    tid = os.environ.get("HERMES_KANBAN_TASK", "").strip()
    if not tid:
        return None
    from .hermes_api import worker_task

    from .gate import record

    task = worker_task(tid)
    return record(getattr(task, "workspace_path", None) if task is not None else None)


def _gate_message(key: str, **kw) -> str:
    try:
        from .messages import t

        return t("guard." + key, **kw)
    except Exception:
        if key == "gate_failed":
            return ("kanban-empowered: this card requires a passing gate and the gate for this commit is red "
                    f"({kw.get('reasons', '')}). Fix it on this card, run the gate again, then ask for review.")
        return ("kanban-empowered: this card requires the automatic gate. Commit, run the project's gate script on "
                "this commit, then ask for review.")


def _is_implementer(body, profile) -> bool:
    from .review_chain import parse as parse_chain

    return not (isinstance(profile, str) and profile.strip().lower() in parse_chain(body))


def _gate_veto(args, settings, task_context, gate_record):
    """Veto ``kanban_request_review`` by the implementer when the card's gate is missing or red (fails open)."""
    if not getattr(settings, "enforce_gate", False):
        return None
    try:
        from .gate import green, parse

        body, profile = (task_context or current_task_context)(args)
        required, _ = parse(body)
        if not required or not _is_implementer(body, profile):
            return None
        rec = (gate_record or current_gate_record)(args)
    except Exception:
        return None
    if rec is None:
        return {"action": "block", "message": _gate_message("gate_missing")}
    if not green(rec):
        reasons = "; ".join(str(r) for r in (rec.get("reasons") or [])[:3]) or str(rec.get("status"))
        return {"action": "block", "message": _gate_message("gate_failed", reasons=reasons)}
    return None


def _auto_approved(args, settings, task_context, gate_record) -> bool:
    """True when the card allows automatic approval and the gate for its commit decided ``auto``."""
    if not getattr(settings, "enforce_gate", False):
        return False
    try:
        from .gate import auto, parse

        body, _ = (task_context or current_task_context)(args)
        required, allowed = parse(body)
        return bool(required and allowed and auto((gate_record or current_gate_record)(args)))
    except Exception:
        return False


def _review_chain_veto(args, settings, task_context, gate_record=None):
    if not getattr(settings, "enforce_review_chain", False):
        return None
    try:
        from .review_chain import parse, verdict

        body, profile = (task_context or current_task_context)(args)
        found = verdict(parse(body), profile)
    except Exception:
        return None  # never wedge a worker on a read error: this guard fails open
    if found is None:
        return None
    if found[0] == "implementer" and _auto_approved(args, settings, task_context, gate_record):
        return None  # small change the gate approved on its own, on a card that allows it
    return {"action": "block", "message": _review_message(*found)}


def pre_tool_call(tool_name, args=None, settings=None, task_context=None, gate_record=None, **kw):
    if tool_name not in ("kanban_block", "kanban_complete", "kanban_request_review"):
        return None
    if settings is None:
        from .settings import Settings

        settings = Settings.from_mapping({})
    if tool_name == "kanban_request_review":
        return _gate_veto(args, settings, task_context, gate_record)
    if tool_name == "kanban_complete":
        return _review_chain_veto(args, settings, task_context, gate_record)
    if not settings.require_structured_ask:
        return None
    if not isinstance(args, dict):
        args = {}
    kind = args.get("kind")
    try:
        waits_on_human = kind is None or kind in settings.human_kinds
    except Exception:
        waits_on_human = False
    if not waits_on_human:
        return None
    if parse_ask(args.get("reason")) is not None:
        return None
    return {"action": "block", "message": _block_message()}
