"""Human wait tracker: owner, deadlines and condensed reminders for cards blocked on a person.

A card's *current block* is its newest ``blocked``, ``block_loop_detected`` or ``gave_up`` event (:func:`current_block`):
its ``version`` is that event's id and its start time the event's ``created_at``, so every new
block (a re-block, or a park by Hermes' failure breaker) opens a new version and a reminder
answered for an old block can never act on the new one.

A *wait* is a blocked card whose current block is a ``blocked`` event with a human kind (one of
``Settings.human_kinds`` or none): :func:`human_block` is the single definition, shared by the
tracker, ``conditions.fleet_status`` and the panel. A breaker park (newest event ``gave_up``) is
NOT a human wait, whatever ``block_kind`` the card still carries from an earlier block (Hermes
keeps it across an unblock): infrastructure recovery and its alerts handle it, and Hermes' own
notifier announces the ``gave_up``. Once somebody classifies the park as a human block (Hermes
appends a ``blocked`` event), it becomes a wait counted from that event.

Hermes routes a repeated block of the same kind to ``triage`` (event ``block_loop_detected``) "for a
human": that is a wait like any other, in ``triage`` instead of ``blocked``. A ``triage`` card with any
other history is an unspecified idea, not a wait.

Deadlines, counted from the start of the wait: one reminder per ``Settings.reminders_s``
entry (30 min, 2 h), the escalation at ``escalate_after_s`` (8 h), then a digest every
``digest_every_s`` (daily; ``blocking_digest_s`` for a wait that holds other cards back). The
first digest is due ``digest`` after the escalation, each later one ``digest`` after the previous
digest was sent. :meth:`WaitTracker.collect_due` is pure with respect to the
sent state: it reports the highest stage already due and not yet sent, at most one per
wait, and only :meth:`WaitTracker.mark_sent` advances it. After a gateway outage every
overdue stage therefore collapses into a single message, and a wait first seen when it is
already old gets one message at once (its highest stage) and the digest cadence from then on.

Board status (``ke.board_status``): the waits of a suspended or done board are still tracked but
never due, so no reminder, escalation, digest or layout re-send goes out for them. Reactivating the
board resets their sent stage (``Store.set_board_status``) and the ladder counts from the reactivation
time (:func:`ladder_anchor`), not from the start of the wait: the first reminder comes one first stage
after the reactivation, with no burst of the stages missed while the board was off. The message still
tells the real age of the request.
"""
from __future__ import annotations

import json
import logging
import re
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Optional

from . import hermes_api
from .asks import Ask, parse_ask
from .settings import Settings
from .store import Store

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Due:
    board: str
    task_id: str
    version: int
    owner: str
    stage: str  # "reminder1" | "reminder2" | "escalation" | "digest" (reminderN for extra reminders)
    age_s: int
    ask: Optional[Ask] = None
    held_behind: list = field(default_factory=list)
    reason: str = ""  # raw block reason; what the message shows when ``ask`` is None
    board_name: str = ""  # the board's display name ("" -> the slug is shown)
    title: str = ""  # the card title: the action shown when there is no ask and no human reason
    body: str = ""  # the card body: its first sentence is the context line of such an item
    parked_by: Optional[str] = None  # created already blocked with no reason: who created it ("" unknown); else None
    assignee: str = ""  # the card's assignee (whose worker an unblock sends it to)


def _payload(event: Any) -> dict:
    p = getattr(event, "payload", None)
    if isinstance(p, str):
        try:
            p = json.loads(p)
        except ValueError:
            return {}
    return p if isinstance(p, dict) else {}


LOOP_EVENT = "block_loop_detected"
PARKED_REASON = "initial_status"  # Hermes' reason on the block of a card created already blocked
BLOCK_EVENTS = frozenset({"blocked", "gave_up", LOOP_EVENT})
WAIT_STATUSES = ("blocked", "triage")  # the statuses a human wait can be in, see human_block


@dataclass(frozen=True)
class Block:
    """A card's current block: the newest ``blocked`` / ``block_loop_detected`` / ``gave_up`` event."""

    version: int  # the event id
    started_at: int  # the event's created_at
    kind: Optional[str]  # the block kind of a ``blocked`` event; None for a breaker park
    breaker: bool  # True when the newest event is the failure breaker's ``gave_up``
    reason: str  # the block reason, or the breaker's error
    actor: str = ""  # who blocked it, as Hermes records it (the creator for a card created blocked)

    @property
    def parked(self) -> bool:
        """Created already blocked (Hermes' ``initial_status`` marker) with no kind and no reason for a person."""
        return not self.breaker and self.kind is None and self.reason.strip() == PARKED_REASON


def _latest_block_event(events: list) -> Any:
    found = [e for e in events if e.kind in BLOCK_EVENTS]
    return max(found, key=lambda e: e.id) if found else None


def block_version(events: list) -> int:
    """Version of a card's current block: its newest block event id, 0 when none."""
    ev = _latest_block_event(events)
    return int(ev.id) if ev is not None else 0


def current_block(task: Any, events: list) -> Optional[Block]:
    """The card's current block (see the module doc), or ``None`` when it never was blocked."""
    ev = _latest_block_event(events)
    if ev is None:
        return None
    payload = _payload(ev)
    if ev.kind == "gave_up":
        reason = payload.get("error") or getattr(task, "last_failure_error", None) or ""
        return Block(int(ev.id), int(ev.created_at), None, True, reason if isinstance(reason, str) else "")
    kind = payload.get("kind")
    reason = payload.get("reason")
    actor = payload.get("actor")
    return Block(
        int(ev.id), int(ev.created_at), kind if isinstance(kind, str) else None, False,
        reason if isinstance(reason, str) else "", actor if isinstance(actor, str) else "",
    )


def parked_by(block: Optional[Block]) -> Optional[str]:
    """Who created the card already blocked with no reason (``""`` unknown or a person), or ``None`` when the
    block is not such a park. Hermes records ``user`` when no profile created it."""
    if block is None or not block.parked:
        return None
    return "" if block.actor in ("", "user") else block.actor


def creator_note(api: Any, conn: Any, task_id: str, block: Optional[Block]) -> str:
    """For a card created already blocked with no reason: the first comment its creator wrote on it since,
    which is where an agent explains the wait (Hermes takes no reason at creation). ``""`` when there is none,
    the creator is unknown or a person, or the block is not such a park."""
    who = parked_by(block)
    if not who:
        return ""
    from .messages import reason_text

    try:
        notes = [c for c in api.comments(conn, task_id)
                 if str(getattr(c, "author", "") or "") == who and int(c.created_at or 0) >= block.started_at]
    except Exception:
        log.exception("kanban-empowered: could not read the comments of %s", task_id)
        return ""
    for c in sorted(notes, key=lambda c: (int(c.created_at or 0), c.id)):
        text = reason_text(_plain_note(getattr(c, "body", "")))
        if text:
            return text[:1].upper() + text[1:]
    return ""


# a bold label ending in ":" in front of a comment ("**Why it is blocked (director, 11/08):** ...")
_NOTE_LABEL_RE = re.compile(r"^\s*(\*\*|__)[^\n]{1,120}?:\s*\1\s*|^\s*(\*\*|__)[^\n]{1,120}?\2\s*:\s*")


def _plain_note(body) -> str:
    """A comment as a request: its leading bold label and markdown emphasis dropped."""
    text = _NOTE_LABEL_RE.sub("", str(body or ""), count=1)
    return text.replace("**", "").replace("__", "").strip()


def wait_reason(api: Any, conn: Any, task_id: str, block: Block) -> tuple[str, Optional[str]]:
    """``(reason, parked_by)`` of a human wait: a park its creator explained in a comment reads as a block
    with that reason (no longer "created without saying what it needs")."""
    note = creator_note(api, conn, task_id, block)
    return (note, None) if note else (block.reason, parked_by(block))


def human_block(task: Any, events: list, settings: Settings) -> Optional[Block]:
    """The block ``task`` waits on a person for, or ``None``: THE definition of a human wait.

    The card is ``blocked`` and its current block is a ``blocked`` event whose kind is human
    (in ``settings.human_kinds``, or none), or in ``triage`` because Hermes detected a block loop on such
    a kind. Breaker parks and cards with no block event are not.
    """
    if task is None or task.status not in WAIT_STATUSES:
        return None
    if task.status == "triage":
        latest = _latest_block_event(events)
        if latest is None or latest.kind != LOOP_EVENT:
            return None
    block = current_block(task, events)
    if block is None or block.breaker:
        return None
    if block.kind is not None and block.kind not in settings.human_kinds:
        return None
    if addressed_agent(block.reason, settings) is not None:
        return None
    return block


# "Diretor, …" / "@diretor: …": the request opens by addressing somebody
_ADDRESS_RE = re.compile(r"^\s*@?([^\W\d_][\w-]*)\s*[,:]")


def addressed_agent(reason, settings: Settings) -> Optional[str]:
    """The Hermes profile a block's request opens by addressing ("Diretor, abra um FIX…"), or ``None``.

    Such a request asks that agent, not a person, so the block is no human wait. The request is the ask's
    ``Need`` (else the reason's first line); only an opening address counts, matched case-insensitively against
    this installation's profiles. The plugin's own role names (``owner_ids``, ``escalate_to``) are the reader:
    a request addressed to one of them stays the owner's even when a profile carries that name.
    """
    ask = parse_ask(reason)
    text = ask.need if ask is not None else (str(reason or "").strip().splitlines() or [""])[0]
    m = _ADDRESS_RE.match(text)
    if not m:
        return None
    word = m.group(1).lower()
    roles = {str(r).strip().lower() for r in (settings.owner_ids or {})}
    if settings.escalate_to:
        roles.add(str(settings.escalate_to).strip().lower())
    if word in roles:
        return None
    try:
        names = {p.lower(): p for p in hermes_api.profiles()}
    except Exception:
        return None
    return names.get(word)


def wait_candidates(api: Any, conn: Any) -> list:
    """The cards :func:`human_block` has to look at: every card in a status a wait can be in."""
    return [task for status in WAIT_STATUSES for task in api.list_tasks(conn, status=status)]


def board_active(board: str, statuses: dict) -> bool:
    """True unless ``statuses`` (``Store.board_statuses()``) records ``board`` as suspended or done."""
    row = statuses.get(board)
    return row is None or row.get("status") == "active"


def ladder_anchor(row: dict, statuses: dict) -> int:
    """When the reminder ladder of the wait ``row`` starts: its ``started_at``, or the board's reactivation
    time when that is later (an ``active`` status row only exists after a reactivation)."""
    anchor = int(row["started_at"])
    st = statuses.get(row["board"])
    if st is not None and st.get("status") == "active" and st.get("changed_at"):
        anchor = max(anchor, int(st["changed_at"]))
    return anchor


def display_name(api: Any, board: str) -> str:
    """The board's display name from Hermes' board metadata, ``""`` when it cannot be read."""
    try:
        fn = getattr(api, "board_name", None)
        return str(fn(board) or "") if fn is not None else ""
    except Exception:
        return ""


def held_behind(api: Any, conn: Any, tid: str) -> list[str]:
    """``todo`` descendants of ``tid``, breadth first, each once (only ``todo`` cards are walked)."""
    held: list[str] = []
    seen = {tid}
    queue = deque([tid])
    while queue:
        for child in api.children(conn, queue.popleft()):
            if child in seen:
                continue
            seen.add(child)
            task = api.task(conn, child)
            if task is not None and task.status == "todo":
                held.append(child)
                queue.append(child)
    return held


class WaitTracker:
    def __init__(self, settings: Settings, store: Store, api: Any = hermes_api) -> None:
        self.settings = settings
        self.store = store
        self.api = api

    # -- schedule ------------------------------------------------------------
    def _fixed_stages(self) -> list[tuple[int, str]]:
        """``(offset, stage)`` in time order for the non-repeating stages."""
        s = self.settings
        stages = [(off, f"reminder{i}") for i, off in enumerate(sorted(s.reminders_s), start=1)]
        stages.append((s.escalate_after_s, "escalation"))
        stages.sort(key=lambda p: p[0])  # stable: an escalation tied with a reminder stays last
        return stages

    def _highest_due_stage(self, age: int, digest: Optional[int] = None) -> Optional[tuple[str, int, int]]:
        """``(stage, offset, rank)`` of the latest deadline at or before ``age``, or ``None``."""
        fixed = self._fixed_stages()
        s = self.settings
        digest = max(1, s.digest_every_s if digest is None else digest)
        if age >= s.escalate_after_s + digest:
            k = (age - s.escalate_after_s) // digest
            return "digest", s.escalate_after_s + k * digest, len(fixed)
        found = None
        for rank, (off, name) in enumerate(fixed):
            if off <= age:
                found = (name, off, rank)
        return found

    def _rank(self, stage: Optional[str]) -> int:
        """Position of an already-sent stage in the schedule (-1 for none or an unknown name)."""
        if stage is None:
            return -1
        fixed = self._fixed_stages()
        if stage == "digest":
            return len(fixed)
        for rank, (_, name) in enumerate(fixed):
            if name == stage:
                return rank
        return -1

    def _digest_period(self, row: dict, age: int) -> int:
        """Digest period of a wait: ``blocking_digest_s`` when it holds other cards back, else ``digest_every_s``.

        The cards held are only looked up when the two periods differ and a digest could be due.
        """
        s = self.settings
        plain, blocking = max(1, s.digest_every_s), max(1, s.blocking_digest_s)
        if plain == blocking or age < s.escalate_after_s + min(plain, blocking):
            return plain
        try:
            with self.api.connect(row["board"]) as conn:
                return blocking if held_behind(self.api, conn, row["task_id"]) else plain
        except Exception:
            log.exception(
                "kanban-empowered: could not count the cards held by %s/%s", row["board"], row["task_id"]
            )
            return plain

    # -- sync ----------------------------------------------------------------
    def sync(self, now: float) -> None:
        """Mirror the human-blocked cards into ``waits`` and drop rows that no longer apply.

        A board that cannot be read keeps its rows untouched (a locked DB must not erase
        reminder state); rows of boards that no longer exist are removed.
        """
        boards = list(self.api.boards())
        wanted: set[tuple[str, str, int]] = set()
        readable: set[str] = set()
        for board in boards:
            try:
                for tid, version, started_at in self._human_blocks(board):
                    self.store.upsert_wait(board, tid, version, self.settings.owner_for(board), started_at)
                    wanted.add((board, tid, version))
                readable.add(board)
            except Exception:
                log.exception("kanban-empowered: could not read human waits of board %s", board)
        known = set(boards)
        for row in self.store.all_waits():
            key = (row["board"], row["task_id"], row["version"])
            if key in wanted:
                continue
            if row["board"] in readable or row["board"] not in known:
                self.store.delete_wait(*key)

    def _human_blocks(self, board: str) -> list[tuple[str, int, int]]:
        found: list[tuple[str, int, int]] = []
        with self.api.connect(board) as conn:
            for task in wait_candidates(self.api, conn):
                block = human_block(task, self.api.events(conn, task.id), self.settings)
                if block is not None:
                    found.append((task.id, block.version, block.started_at))
        return found

    # -- due -----------------------------------------------------------------
    def active_rows(self) -> list[dict]:
        """The wait rows of active boards, each with ``anchor`` (:func:`ladder_anchor`): the only waits the
        ladder applies to. The waits of a suspended or done board are left out."""
        statuses = self.store.board_statuses()
        return [
            {**row, "anchor": ladder_anchor(row, statuses)}
            for row in self.store.all_waits()
            if board_active(row["board"], statuses)
        ]

    def collect_due(self, now: float) -> list[Due]:
        """At most one :class:`Due` per wait of an active board: the highest overdue stage not yet sent.

        Stages are counted from the ladder anchor; the ``Due`` carries the real age of the wait.
        """
        out: list[Due] = []
        handed = getattr(self.store, "handoff", None)
        covered: dict[str, dict] = {}
        for row in self.active_rows():
            try:
                if handed is not None and handed(row["board"], row["task_id"], row["version"]) is not None:
                    continue  # answered and handed off to an interactive session: ke.handoff alerts instead
                if row["task_id"] in self._covered(row["board"], covered):
                    continue  # another wait cites it: that one is reminded (ke.covers)
                age = max(0, int(now - row["started_at"]))
                ladder = max(0, int(now - row["anchor"]))
                digest = self._digest_period(row, ladder)
                hit = self._highest_due_stage(ladder, digest)
                if hit is None:
                    continue
                stage, offset, rank = hit
                sent = self._rank(row["stage"])
                if sent > rank:
                    continue
                if sent == rank:
                    # only a digest repeats, one period after the previous one was sent
                    last = row["last_sent_at"]
                    if stage != "digest" or (last is not None and now - last < digest):
                        continue
                due = self._build(row, stage, age)
                if due is not None:
                    out.append(due)
            except Exception:
                log.exception(
                    "kanban-empowered: could not evaluate wait %s/%s", row["board"], row["task_id"]
                )
        return out

    def _covered(self, board: str, cache: dict) -> dict:
        """The covered waits of ``board`` (``ke.covers``), read once per ``collect_due``; ``{}`` when unreadable."""
        if board not in cache:
            from . import covers

            try:
                with self.api.connect(board) as conn:
                    cache[board] = covers.board_covered(self.api, conn, self.settings)
            except Exception:
                log.exception("kanban-empowered: could not read the covered waits of board %s", board)
                cache[board] = {}
        return cache[board]

    def due_for(self, row: dict, now: float) -> Optional[Due]:
        """A :class:`Due` for ``row`` as it stands now (its current stage), for a re-send in the current
        message format; ``None`` when the card is not that human wait any more."""
        age = max(0, int(now - row["started_at"]))
        return self._build(row, row["stage"] or "reminder1", age)

    def _build(self, row: dict, stage: str, age: int) -> Optional[Due]:
        board, tid, version = row["board"], row["task_id"], row["version"]
        with self.api.connect(board) as conn:
            task = self.api.task(conn, tid)
            if task is None or task.status not in WAIT_STATUSES:
                return None  # resolved since the last sync; the next sync removes the row
            block = human_block(task, self.api.events(conn, tid), self.settings)
            if block is None or block.version != version:
                return None  # re-blocked since the last sync: the new version is not tracked yet
            reason, parked = wait_reason(self.api, conn, tid, block)
            title = str(getattr(task, "title", "") or "")
            body = str(getattr(task, "body", "") or "")
            held = held_behind(self.api, conn, tid)
        return Due(
            board=board,
            task_id=tid,
            version=version,
            owner=row["owner"] or self.settings.owner_for(board),
            stage=stage,
            age_s=age,
            ask=parse_ask(reason),
            held_behind=held,
            reason=reason,
            board_name=display_name(self.api, board),
            title=title,
            body=body,
            parked_by=parked,
            assignee=str(getattr(task, "assignee", "") or ""),
        )

    # -- sent ----------------------------------------------------------------
    def mark_sent(self, due: Due, now: float) -> None:
        self.store.mark_wait_sent(due.board, due.task_id, due.version, due.stage, int(now))
