"""User-facing text: the plugin's i18n layer.

Every human-facing string is a catalog key. ``t(key, **kw)`` asks Hermes first
(``agent.i18n.t`` through ``hermes_api.translate``), so the text follows the
user's Hermes language, and falls back to the built-in English catalog below
when Hermes has no translation for the key. The same English text ships as
``locales/en.yaml`` and the first translation as ``locales/pt-br.yaml``
(declared in ``plugin.yaml`` through ``provides_locales``); a test keeps the
three key sets identical. Keys here omit the ``kanban_empowered.`` prefix that
the YAML catalogs and Hermes use.
"""
from __future__ import annotations

import logging
import re
import time

PREFIX = "kanban_empowered."

# Version of the layout of the human reminders. Bump it whenever the text of a reminder changes: the
# coordinator then re-sends every open wait once, in the new format (see Coordinator._resend_template).
MESSAGE_TEMPLATE_VERSION = 2

EN: dict[str, str] = {
    # ages
    "age.s": "{n} s",
    "age.min": "{n} min",
    "age.h": "{n} h",
    "age.d": "{n} d",
    # doctor
    "doctor.present": "present",
    "doctor.missing": "missing",
    "doctor.none": "none",
    "doctor.unknown": "unknown",
    "doctor.config_invalid": "invalid ({error})",
    "doctor.token.present": "present",
    "doctor.token.missing": "missing",
    "doctor.owner_chats": "{n} configured",
    "doctor.telegram_path.host": "{path} (hostname)",
    "doctor.telegram_path.ip": "{path} (IPv4 fallback)",
    "doctor.conflict.override": "form value {form_value} overrides config.yaml {config_key} {config_value}",
    "doctor.conflict.owner_id": "telegram_owner_id {form_value} is ignored: telegram.owner_ids is set and has no id for {owner}",
    "doctor.conflict.owner_id_differs": "telegram_owner_id {form_value} is ignored: config.yaml {config_key} is {config_value}",
    # explain: header and lookup
    "explain.header": "{id}  {title}  {status} {age} ago",
    "explain.not_found": "card {card} not found {where}",
    "explain.where_board": "on board {board}",
    "explain.where_any": "on any board",
    "explain.board_error": "error reading board {board}: {error}",
    "explain.ambiguous": "card {card} exists on several boards ({boards}); use --board",
    "explain.unknown_card": "card {card} not found on board {board}",
    # explain: conditions
    "explain.dependencies.none": "no open dependencies",
    "explain.dependencies.waiting": "waiting on {id} ({label}, {age}, owner: {owner})",
    "explain.dependencies.no_owner": "no owner",
    "explain.guard.none": "no respawn guard",
    "explain.guard.active": "guarded: {reason} ({count}x, for {age})",
    "explain.guard.unknown_reason": "unknown reason",
    "explain.live.none": "no active run",
    "explain.live.ok": "run #{run}, worker pid {pid}, {heartbeat}",
    "explain.live.no_pid": "run #{run} has no worker pid, {heartbeat}",
    "explain.live.heartbeat": "heartbeat {age} ago",
    "explain.live.no_heartbeat": "no heartbeat yet",
    "explain.fresh.none": "no summary yet",
    "explain.fresh.clean": "summary {age} ago, nothing new since",
    "explain.fresh.stale": "summary {age} ago; {news} since",
    "explain.fresh.and": "{first} and {second}",
    "explain.comment.one": "{n} comment",
    "explain.comment.many": "{n} comments",
    "explain.event.one": "{n} event",
    "explain.event.many": "{n} events",
    "explain.wait.none": "no wait recorded",
    "explain.wait.agent": "the request is addressed to the {agent} agent, not to you: nothing for you to answer",
    "explain.wait.covered": "waits on card {card} ({title}), which cites this one: answer that card first",
    "explain.wait.active": "waiting on {owner} for {age}; next reminder in {next}",
    # status
    "status.running": "running: {n}",
    "status.human_waits": "waiting on a human: {n}",
    "status.guarded": "guarded: {n}",
    "status.resolved_today": "resolved today: {n}",
    "status.boards": "boards: {boards}",
    "status.no_boards": "none",
    "status.row.running": "  running  {board}/{id}  {title}  ({assignee}, {age} ago{heartbeat})",
    "status.row.heartbeat": ", heartbeat {age} ago",
    "status.row.no_assignee": "no assignee",
    "status.row.wait": "  waiting  {board}/{id}  {title}  (owner: {owner}, {age} ago)",
    "status.row.guarded": "  guarded  {board}/{id}  {title}  ({reason}, {count}x, for {age})",
    # natural ages (Telegram): one unit, full words
    "age.nat.min": "{n} min",
    "age.nat.hour.one": "{n} hour",
    "age.nat.hour.many": "{n} hours",
    "age.nat.day.one": "{n} day",
    "age.nat.day.many": "{n} days",
    # waits (human reminders over Telegram)
    "waits.header": "📋 KANBAN · NEEDS YOU",
    "waits.counts": "{pending} · {blocked}",
    "waits.pending.one": "{n} pending",
    "waits.pending.many": "{n} pending",
    "waits.blocked.one": "{n} blocked card",
    "waits.blocked.many": "{n} blocked cards",
    "waits.status": "⏳ Stalled for {age}",
    "waits.status.blocks": "⏳ Stalled for {age} · blocks {cards}",
    "waits.cards.one": "{n} card",
    "waits.cards.many": "{n} cards",
    "waits.action": "👉 {text}",
    "waits.option": "{letter} — {label}",
    "waits.reply.word": "Then reply: “{word}”.",
    "waits.reply.neutral": "Reply to this message when it's done, or say what's missing.",
    "waits.reply.example": "<your answer>",
    "waits.next_step": "Next step: {text}",
    "waits.footer": "↩️ When replying, name the item:",
    "waits.footer.example": "“{n} — {word}”",
    "waits.copy.lead": "Copy for follow-up",
    "waits.default_word": "done",
    "waits.you": "you",
    "waits.no_reason": "(no reason given)",
    "waits.parked.by": "Created already blocked by {actor}, without saying what it needs from you.",
    "waits.parked.action": "Created already blocked, without saying what it needs from you.",
    "waits.parked.reply_to": "A reply unblocks it and sends it to a {assignee} worker. Not sure what is missing? Ask whoever created it.",
    "waits.parked.reply": "A reply unblocks it. Not sure what is missing? Ask whoever created it.",
    "waits.parked.card": "Card: {title}",
    # inbound replies (Telegram) and the done command
    "inbound.which_item": "Which item? Start your reply with its number, from 1 to {n} (e.g. “1 — {word}”).",
    "inbound.changed": "This request has changed since that message; nothing was changed.",
    "inbound.expired": "This request has expired; nothing was changed.",
    "inbound.error": "Something went wrong while processing this reply; check the item before replying again.",
    "inbound.unblocked": "✅ Unblocked {board} · {id}.",
    "inbound.held.none": "Nothing else is waiting on it.",
    "inbound.held.one": "Next in line behind it: 1 card ({ids}).",
    "inbound.held.many": "Next in line behind it: {n} cards ({ids}).",
    "inbound.comment.telegram": "unblocked via Telegram by {name} ({user_id}): {text}",
    "inbound.comment.choice": "choice: {letter} — {label}",
    "inbound.comment.note": "noted via Telegram from {name} ({user_id}), still waiting: {text}",
    "inbound.comment.cli": "unblocked via CLI by {user}",
    "inbound.comment.desktop": "unblocked via Kanban-Empowered (desktop): {text}",
    "inbound.comment.note_desktop": "noted via Kanban-Empowered (desktop), still waiting: {text}",
    "reply.resolved": "✅ {board}: {action}",
    "reply.choice": "Choice: {letter} — {label}",
    "reply.held.none": "Nothing else was waiting on it.",
    "reply.held.one": "1 card was waiting on it and can move on now.",
    "reply.held.many": "{n} cards were waiting on it and can move on now.",
    "reply.noted": "Noted; the item is still waiting.",
    "reply.option_unknown": "{letter} is not one of this item's options; reply with one of: {options}.",
    "reply.option_none": "This item has no options; reply with a word or a sentence.",
    "reply.option_needed": "This item asks for a choice; reply with one of: {options}.",
    "reply.empty": "Write your answer after the item number, e.g. “1 — {word}”.",
    "done.no_wait": "card {card} on board {board} has no open human wait; nothing was changed",
    # guards: alert about cards held by a respawn guard, and the release command
    "guards.head": "🔒 KANBAN · STUCK CARDS",
    "guards.action.one": "👉 This card is stuck behind a respawn guard. Hand it to another profile with the command below.",
    "guards.action.many": "👉 {n} cards are stuck behind a respawn guard. Hand each one to another profile with the command below it.",
    "guards.item.detail": "⏳ Held for {age} · {reason} · assigned to {assignee}",
    "guards.item.pr": "Latest PR: {url} (commented {when})",
    "guards.item.release": "hermes kanban-empowered release {id} --to <profile>",
    "guards.no_assignee": "nobody",
    "guards.reason.active_pr": "a PR is already open",
    "guards.reason.blocker_auth": "a quota or auth blocker",
    "release.done": "released: assigned to {to}",
    "release.no_profile": "profile {to} does not exist",
    "release.same_profile": "handing off to the same profile does not release the guard",
    "release.no_exit": "no compatible exit: {reason}",
    "release.no_guard": "no guard",
    "release.running": "card is running; release not possible now",
    "release.comment": "released the respawn guard ({reason}): assigned to {to} (was {previous}) by {actor}",
    # infra recovery: the comment on an undone breaker block, and the alerts to the owner
    "infra.undo_comment.one": "block undone: {n} infrastructure failure ({pattern}), not a problem with the work",
    "infra.undo_comment.many": "block undone: {n} infrastructure failures ({pattern}), not a problem with the work",
    "infra.head": "🛠️ KANBAN · INFRASTRUCTURE",
    "infra.budget.action": "👉 Check the infrastructure (gateway, workers), then unblock this card yourself.",
    "infra.budget.detail": "Blocked again by infrastructure failures. The automatic undo budget ({count} in {window}) is used up; I will not retry.",
    "infra.budget.how": "Details: hermes kanban-empowered explain {id} --board {board}",
    "infra.budget.retained": "Hermes keeps refusing to run it: an older session still owns this card, so retrying will not help. I undid it once and will not retry.",
    "infra.budget.retained_action": "👉 Close or finish the Hermes session that still owns this card, then unblock it yourself.",
    "infra.systemic": "👉 Check the host (gateway, persistence): {n} workers exited for infrastructure reasons in {window}, not because of their work.",
    # live panel (pinned Telegram message, terminal watch)
    "panel.title": "📋 KANBAN NOW · {time}",
    "panel.counts": "{running} running · {held} on hold · {pending}",
    "panel.nothing": "Nothing needs you right now.",
    "panel.more": "… and {n} more",
    "panel.resolved": "Resolved on its own today: {n}",
    "panel.resolved.last": "Last: {board} at {time}",
    "panel.guards": "🔒 Long respawn guards: {n}",
    "panel.term.title": "Kanban now · {time}",
    "panel.term.counts": "{running} running · {held} held · {waits} depend on you",
    "panel.term.needs": "Needs you",
    "panel.term.item": "  {n}. {board}/{id}: {need}  ({age}, holding {held})",
    "panel.term.resolved.last": "Last: {board} · {id} · {time}",
    "panel.term.running": "  running  {board}/{id}  {title}  ({assignee}, {age} ago)",
    "panel.term.held": "  held     {board}/{id}  ({reason}, for {age})",
    "panel.term.how": "Resolve an item with: hermes kanban-empowered done <id>",
    "inbound.panel_changed": "The panel changed; reply again.",
    "status.watch.hint": "Refreshing every {n} s. Press Ctrl+C to exit.",
    "status.watch.error": "Could not read the state: {error}",
    # agent-facing: the worker guard's veto of an unstructured human block
    "guard.block": "kanban-empowered: a block that waits on a person needs a structured ask.\n{template}",
    # agent-facing: the worker guard's veto of a kanban_complete that skips the card's review chain
    "guard.review_implementer": ("kanban-empowered: this card has reviews; the implementer does not complete it. "
                                 "Ask for review with kanban_request_review to {name} instead of completing it."),
    "guard.review_middle": ("kanban-empowered: this card has reviews and you are not the last reviewer. "
                            "Hand it on with kanban_request_changes(reason=\"approved, on to {name}\") "
                            "instead of completing it."),
    # agent-facing: the worker guard's veto of a kanban_request_review without a passing gate
    "guard.gate_missing": ("kanban-empowered: this card requires the automatic gate. Commit, run the project's gate "
                           "script on this commit, then ask for review."),
    "guard.gate_failed": ("kanban-empowered: this card requires a passing gate and the gate for this commit is red "
                          "({reasons}). Fix it on this card, run the gate again, then ask for review."),
    "guard.template": (
        "Use these lines in the block reason; the first three are required:\n"
        "Need: <the action you need from the person, at most two sentences, no card ids>\n"
        "Why: <why the work cannot move without it, one short sentence>\n"
        "How to reply: <the word the person should reply, e.g. reply \"done\">\n"
        "Subject: <optional: a short topic shown next to the board name>\n"
        "Next step: <optional: what you will do once answered>\n"
        "Options: <optional: one choice per line below>\n"
        "A — <first choice>\n"
        "B — <second choice>"
    ),
    # setup alerts (Telegram): one short message per issue, never inside a reminder
    "config.head": "⚙️ KANBAN · SETUP",
    "config.veto": (
        "👉 Re-apply the kanban veto hooks patch to this Hermes build, then check with: "
        "hermes kanban-empowered doctor\nUntil then the guards run in cooperative mode only."
    ),
    "config.escalation_no_chat": (
        "👉 Add a Telegram chat id for the escalation contact (telegram.owner_ids).\n"
        "It is configured but has no chat id, so escalations reach nobody else."
    ),
    "config.escalation_no_target": (
        "👉 A request has been waiting past the escalation time, but no escalation contact is set, "
        "so it reaches only you.\n"
        "Set escalate_to (and its chat id in telegram.owner_ids) in the plugin settings."
    ),
    # Hermes Desktop "Empowered" dashboard (desktop/plugin.js asks for every ui.* key through GET /i18n)
    "ui.subtitle": "Flow coordinator",
    "ui.filter.all": "All boards",
    "ui.live": "Live",
    "ui.updated": "updated {age} ago",
    "ui.offline": "Offline",
    "ui.settings": "Plugin settings",
    "ui.version": "Installed plugin version",
    "ui.map.title": "Project map",
    "ui.map.select": "Select a project",
    "ui.map.invite": "Select a project to see how its cards flow.",
    "ui.map.fold": "Hide the map",
    "ui.map.unfold": "Show the map",
    "ui.running.project_count.one": "{n} card running",
    "ui.running.project_count.many": "{n} cards running",
    "ui.map.empty": "This project has no cards yet.",
    "ui.map.showing": "Showing {shown} of {total} cards",
    "ui.map.mode.profile": "By profile",
    "ui.map.mode.timeline": "Timeline",
    "ui.map.no_agent": "No agent",
    "ui.map.now": "Now",
    "ui.map.next": "Up next",
    "ui.map.end_known": "Known end so far: new cards may appear",
    "ui.map.before": "+{n} before",
    "ui.map.after": "+{n} after",
    "ui.map.zoom_in": "Zoom in",
    "ui.map.zoom_out": "Zoom out",
    "ui.map.zoom_fit": "Fit",
    "ui.map.status.todo": "to do",
    "ui.map.status.ready": "ready",
    "ui.map.status.running": "running",
    "ui.map.status.review": "in review",
    "ui.map.status.blocked": "blocked",
    "ui.map.status.triage": "in triage",
    "ui.map.status.done": "done",
    "ui.map.panel.created": "Created",
    "ui.map.panel.completed": "Completed",
    "ui.map.panel.depends": "Depends on",
    "ui.map.panel.releases": "Releases",
    "ui.map.panel.close": "Close",
    "ui.map.panel.gone": "This card is no longer available.",
    "ui.map.bucket.hour": "{month}/{day} {hour}h",
    "ui.map.bucket.day": "{month}/{day}",
    "ui.map.bucket.week": "wk {month}/{day}",
    "ui.map.bucket.undated": "no date",
    "ui.next.title": "Next cards",
    "ui.next.invite": "Select a project to see the cards planned to run next.",
    "ui.next.now": "Now: {n} running",
    "ui.next.idle": "Nothing running now",
    "ui.next.reason.ready": "in the queue",
    "ui.next.reason.review": "awaiting review",
    "ui.next.reason.after": "after {title}",
    "ui.next.more": "+{n} more in the queue",
    "ui.next.behind": "+{n} waiting on a blocked card",
    "ui.next.empty": "No card is planned to run on this project.",
    "ui.next.forecast": "Forecast in Hermes' dispatch order (priority, then oldest). A priority change, new cards or a profile at its limit can reorder it.",
    "ui.loading": "Loading…",
    "ui.age.s": "{n} s",
    "ui.age.min": "{n} min",
    "ui.age.h": "{n} h",
    "ui.age.d": "{n} d",
    "ui.metric.needs_you": "Need you",
    "ui.metric.impacted": "Impacted cards",
    "ui.metric.workers": "Active workers",
    "ui.metric.incidents": "Incidents",
    "ui.section.needs_you": "Needs you",
    "ui.section.running": "Running now",
    "ui.section.timeline": "Coordinator at work",
    "ui.needs.retained_text": "Hermes keeps refusing to run it: an older session still owns this card, so retrying will not help. Close or finish that session, then unblock the card.",
    "ui.incident.title": "Incident: failures in a row",
    "ui.incident.text": "{n} workers stopped for infrastructure reasons in the last {window}, not because of their work.",
    "ui.incident.card": "{count} failures · last {age} ago",
    "ui.incident.retained": "Hermes refused to run it: an older session still owns the card.",
    "ui.incident.error": "Last error: {error}",
    "ui.incident.ongoing": "Still happening: the last failure was {age} ago. Check the gateway and the workers.",
    "ui.incident.resolved": "Already settled: the cards involved are done or moving again. Nothing to do.",
    "ui.incident.quiet": "No new failure for {age}.",
    "ui.incident.clears": "This incident clears by itself in {age} if nothing else fails.",
    "ui.incident.status": "now {status}",
    "ui.tab.main": "Main",
    "ui.tab.flow": "Indicators",
    "ui.flow.period": "Period",
    "ui.flow.days": "{n} days",
    "ui.flow.audit.title": "Audit",
    "ui.flow.audit.bottleneck": "Biggest bottleneck: {state}, {pct}% of the time cards spent stalled.",
    "ui.flow.audit.queue": "Busiest profile: {profile}, {n} cards in its queue for {age} on average.",
    "ui.flow.audit.unstable": "Least stable profile: {profile}, {n} failures, mostly {kind}.",
    "ui.flow.audit.human": "Your average response to a card waiting on you: {age}.",
    "ui.flow.audit.old": "{n} open cards are older than 3 days.",
    "ui.flow.audit.calm": "No bottleneck in this period.",
    "ui.flow.state.queue": "in queue",
    "ui.flow.state.running": "running",
    "ui.flow.state.human": "waiting on you",
    "ui.flow.state.dep": "waiting on another card",
    "ui.flow.state.guard": "held by a guard",
    "ui.flow.state.failure": "parked by failures",
    "ui.flow.time.title": "Where the time goes",
    "ui.flow.time.help": "Time cards spent in each state, per project. The biggest stalled slice is the bottleneck.",
    "ui.flow.queue.title": "Queue per profile",
    "ui.flow.queue.help": "Cards waiting for each agent, and for how long on average.",
    "ui.flow.queue.row": "{n} · {age}",
    "ui.flow.queue.empty": "No card is waiting in a queue.",
    "ui.flow.human.title": "Waiting on you",
    "ui.flow.human.help": "How long cards wait for your answer.",
    "ui.flow.human.avg": "average response",
    "ui.flow.human.reminders": "reminders per wait",
    "ui.flow.human.open": "open waits",
    "ui.flow.human.trend": "average response per day",
    "ui.flow.failures.title": "Rework and failures",
    "ui.flow.failures.help": "Failed and repeated runs per profile, by type.",
    "ui.flow.failures.empty": "No failure or rework in this period.",
    "ui.flow.failure.infra": "infrastructure / sign-in",
    "ui.flow.failure.content": "content",
    "ui.flow.failure.quota": "quota",
    "ui.flow.failure.rework": "returned review / loop",
    "ui.flow.aging.title": "Age of open work",
    "ui.flow.aging.help": "Open cards by age.",
    "ui.flow.aging.0": "< 1 day",
    "ui.flow.aging.1": "1–3 days",
    "ui.flow.aging.2": "3–7 days",
    "ui.flow.aging.3": "1–2 weeks",
    "ui.flow.aging.4": "> 2 weeks",
    "ui.flow.empty": "No activity in this period.",
    "handoff.reason.marked": "it is marked to run outside a worker",
    "handoff.reason.profile": "cards of {target} are set to never run in a worker",
    "handoff.reason.capability": "a worker said it cannot run this card",
    "handoff.reason.sticky": "it was already handed off once, and a worker would refuse it again",
    "handoff.comment": "handed off to an interactive session of {target}, not unblocked: {reason}. Answer from {by}: {answer}",
    "handoff.instruction": "[Kanban Empowered] Card {task_id} “{title}” (project {board}, assignee {target}) is blocked and a worker cannot run it: {reason}.\nOwner's answer: {answer}\nPlease do this step here, in this session. When it is done, complete the card in the kanban; if something is still missing, block it again saying what.",
    "handoff.reply": "Not unblocked: {reason}. I passed it on to the Hermes session of this chat; the card stays blocked until the session does the step.",
    "handoff.alert": "⏳ {board}: the card “{title}” was handed off to an interactive session {age} ago and nobody has picked it up. Open a Hermes session and ask it to run card {task_id}.",
    "done.outside": "card {card} was not unblocked: {reason}. Do the step here and complete the card, or use --worker to unblock it for a worker anyway.",
    "ui.timeline.handoff": "Handed off to an interactive session via {source}",
    "ui.section.handoffs": "With an interactive session",
    "ui.metric.handoffs": "Handed off",
    "ui.handoff.waiting": "not picked up yet",
    "ui.handoff.ack.comment": "picked up (comment on the card)",
    "ui.handoff.ack.resolved": "done",
    "ui.handoff.ack.reblocked": "blocked again",
    "ui.handoff.since": "handed off {age} ago",
    "ui.handoff.to": "to {target}",
    "ui.handoff.route": "An answer here will not unblock the card: {reason}. It goes to an interactive session instead.",
    "ui.handoff.sent": "Not unblocked: {reason}. Send the text below in a Hermes chat session so it does the step there.",
    "ui.handoff.copy": "Copy",
    "ui.handoff.copied": "Copied",
    "ui.handoff.force": "Unblock for a worker anyway",
    "ui.handoff.mark_on": "Run outside a worker",
    "ui.handoff.mark_off": "Allow workers again",
    "ui.handoff.empty": "Nothing handed off.",
    "ui.flow.audit.wall": "Some card was stalled for {wall} of clock time; added card by card it would be {summed}, because stalled cards overlap.",
    "ui.flow.time.wall": "Clock time with some card stalled: {wall} (cards added up: {summed}).",
    "ui.section.infra": "Infrastructure",
    "ui.needs.ago": "{age} ago",
    "ui.needs.blocks.one": "Blocks {n} card",
    "ui.needs.blocks.many": "Blocks {n} cards",
    "ui.needs.project_count.one": "{n} card waiting for you",
    "ui.needs.project_count.many": "{n} cards waiting for you",
    "ui.needs.covers": "Unblocks along: {list}",
    "ui.drawer.covered_by": "This card waits on {title} ({card}), which cites it. Answer that card first; this one is shown under it and sends no reminder of its own.",
    "ui.needs.details": "View details",
    "ui.chain.explain": "Explain the block",
    "ui.chain.title": "Explain the block",
    "ui.chain.and": "and",
    "ui.chain.starts_here": "The block starts here",
    "ui.chain.also": "Also waits on: {names}",
    "ui.chain.empty": "This card holds no other card back.",
    "ui.chain.back": "Back to coordinator activity",
    "ui.needs.reminder_sent": "Reminder sent · next in {age}",
    "ui.needs.reminder_next": "First reminder in {age}",
    "ui.needs.reminder_overdue": "Reminder due now",
    "ui.needs.empty": "Nothing needs you right now.",
    "ui.story.button": "Explain this project's blocks",
    "ui.story.title": "What this project needs from you",
    "ui.story.working": "Writing the explanation from the cards…",
    "ui.story.working_hint": "This can take up to a minute. You can keep using the page; the explanation appears here when it is ready.",
    "ui.story.error": "No model answered. Check the Hermes auxiliary model and try again in a minute.",
    "ui.story.close": "Close",
    "ui.story.note": "Written by the Hermes auxiliary model from the cards' text {age} ago. Check it against each card before answering.",
    "ui.needs.guard": "Stuck behind a respawn guard",
    "ui.needs.guard_text": "Hermes will not start this card: {reason}. Clear the cause, or hand it to another profile:",
    "ui.needs.guard_error": "Last error: {error}",
    "ui.needs.exhausted": "Retries exhausted",
    "ui.needs.exhausted_text": "Parked by infrastructure failures; the automatic undo budget is used up. Check the gateway and workers, then unblock it yourself.",
    "ui.running.profile": "Profile",
    "ui.running.board": "Board",
    "ui.running.since": "Running for",
    "ui.running.activity": "Last activity {age} ago",
    "ui.running.task": "Current task",
    "ui.now.tool": "Using {tool}",
    "ui.now.raw": "the agent's own words, no summary yet",
    "ui.running.empty": "No worker is running.",
    "ui.activity.started": "started",
    "ui.activity.heartbeat": "heartbeat {age} ago",
    "ui.timeline.human_done": "Unblocked via {source}",
    "ui.timeline.source.telegram": "Telegram",
    "ui.timeline.source.desktop": "desktop",
    "ui.timeline.source.cli": "CLI",
    "ui.timeline.source.other": "another channel",
    "ui.timeline.guard_release": "Respawn guard released",
    "ui.timeline.infra_undo": "Infrastructure failure undone",
    "ui.timeline.reminder_sent.one": "Reminder sent ({n} item)",
    "ui.timeline.reminder_sent.many": "Reminder sent ({n} items)",
    "ui.timeline.panel_updated": "Telegram panel updated",
    "ui.timeline.empty": "No coordinator action yet.",
    "ui.infra.recent": "Infrastructure failures (last hour)",
    "ui.infra.systemic": "Failures in a row",
    "ui.infra.systemic.on": "active",
    "ui.infra.systemic.off": "none",
    "ui.infra.telegram": "Telegram path",
    "ui.infra.telegram.host": "normal",
    "ui.infra.telegram.ip": "IPv4 fallback",
    "ui.infra.telegram.unknown": "unknown",
    "ui.infra.telegram.none": "not recorded yet",
    "ui.infra.telegram.no_token": "no bot token in this process",
    "ui.infra.budget": "Retries exhausted",
    "ui.infra.budget.none": "No card has used up its retries.",
    "ui.infra.attempts.one": "undone automatically {n} time",
    "ui.infra.attempts.many": "undone automatically {n} times",
    "ui.drawer.project": "Project",
    "ui.drawer.card": "Card",
    "ui.drawer.why": "Why it needs you",
    "ui.drawer.options": "Options",
    "ui.drawer.reply": "Your answer",
    "ui.drawer.reply_hint": "Reply “{word}” or describe what is missing.",
    "ui.drawer.reply_hint_options": "Pick an option above or write your answer.",
    "ui.drawer.send": "Send",
    "ui.drawer.sending": "Sending…",
    "ui.drawer.close": "Close",
    "ui.drawer.conditions": "Conditions",
    "ui.drawer.comments": "Recent comments",
    "ui.drawer.no_comments": "No comments yet.",
    "ui.drawer.stage": "Reminder stage: {stage}",
    "ui.stage.reminder": "reminder {n}",
    "ui.stage.escalation": "escalation",
    "ui.stage.digest": "digest",
    "ui.stage.none": "no reminder sent yet",
    "ui.answer.not_found": "This card is not waiting on you any more.",
    "ui.answer.failed": "Could not send the answer: {error}",
    "ui.error.title": "Kanban Empowered is not answering",
    "ui.error.backend": "Enable the kanban-empowered plugin (plugins.enabled in config.yaml) and restart the gateway.",
    "ui.error.retry": "Retry",
    "board_status.label.active": "Active",
    "board_status.label.suspended": "Suspended",
    "board_status.label.done": "Done",
    "board_status.refuse.suspended": "Project suspended in Kanban Empowered — reactivate it to continue.",
    "board_status.refuse.done": "Project marked done in Kanban Empowered — reactivate it to continue.",
    "board_status.list.row": "{board}  {status}  {name}",
    "board_status.list.empty": "no boards",
    "board_status.set": "{board}: {old} → {new}",
    "board_status.set.held": "New cards on this board will not be started; running ones finish normally. Cards in review may still be picked up by a reviewer.",
    "board_status.set.reactivated": "Claims flow again and the reminders restart from now.",
    "board_status.unchanged": "{board} is already {status}",
    "board_status.unknown_board": "board {board} not found",
    "board_status.bad_status": "unknown status: {status}. Use active, suspended or done (ativo, suspenso, concluído).",
    "doctor.board_status": "{board} ({status})",
    "explain.wait.paused": "waiting on {owner} for {age}; reminders paused (project {status})",
    "panel.suspended.one": "⏸ {n} suspended project",
    "panel.suspended.many": "⏸ {n} suspended projects",
    "ui.status.active": "Active",
    "ui.status.suspended": "Suspended",
    "ui.status.done": "Done",
    "ui.section.suspended": "Suspended projects",
    "ui.needs.reminders_paused": "Reminders paused",
    "ui.projects": "Projects",
    "ui.projects.title": "Project status",
    "ui.projects.note": "new cards will not be started",
    "ui.projects.failed": "Could not change the status: {error}",
    "ui.timeline.board_status.active": "Project {board} reactivated",
    "ui.timeline.board_status.suspended": "Project {board} suspended",
    "ui.timeline.board_status.done": "Project {board} marked done",
    "explain.project.held": "start held: project {status}",
    "doctor.hold_scope.partial": "new claims held, except review-lane claims (a reviewer can still pick up a card in review; needs a core patch update)",
    "doctor.hold_scope.none": "none: veto hooks missing, claims are not held",
}


# Language override (``settings.language``): None follows the Hermes language.
_LANG = None
# Configured role names (owner_ids keys, escalate_to): replaced by "you" in agent-written text.
_ROLES: frozenset = frozenset()
_log = logging.getLogger(__name__)


def set_language(lang) -> None:
    """Force the language of the plugin's messages (``"pt"``, ``"en"``...); ``None`` follows Hermes.

    The value is checked with Hermes (``resolve_language_id``): a language Hermes does not support
    is logged once and ignored (the messages follow Hermes). When Hermes cannot be asked, the value
    is kept as given.
    """
    global _LANG
    value = (str(lang).strip() or None) if lang else None
    if value is not None:
        try:
            from . import hermes_api

            resolved = hermes_api.resolve_language(value)
        except Exception:
            resolved = value
        if not resolved:
            _log.warning("kanban-empowered: language %r is not supported by Hermes; following Hermes", value)
        value = resolved or None
    _LANG = value


def active_language() -> str:
    """The language the plugin's messages are in: the override, else Hermes', else ``en``."""
    if _LANG:
        return _LANG
    try:
        from . import hermes_api

        return hermes_api.language() or "en"
    except Exception:
        return "en"


def set_roles(names) -> None:
    """The configured role names that must never reach Telegram (owner_ids keys, escalate_to)."""
    global _ROLES
    _ROLES = frozenset(str(n).strip() for n in (names or ()) if n and str(n).strip())


def _translate(full_key: str, **kw):
    """Hermes' translation, or ``None``. The adapter is imported here, not at module load, so the
    built-in English text (the worker guard's veto above all) survives a Hermes module that moved."""
    try:
        from . import hermes_api
    except Exception:
        return None
    if _LANG:
        return hermes_api.translate(full_key, lang=_LANG, **kw)
    return hermes_api.translate(full_key, **kw)


def t(key: str, **kw) -> str:
    """Text for ``key`` in the user's Hermes language (or ``settings.language``), English when Hermes has none.

    ``kw`` are format arguments; they must not be named ``lang`` or ``key`` (``agent.i18n.t``
    takes ``lang`` itself, and ``key`` is this function's own parameter).
    """
    out = _translate(PREFIX + key, **kw)
    if out is not None:
        return out
    text = EN.get(key)
    if text is None:
        return key
    try:
        return text.format(**kw)
    except (KeyError, IndexError, ValueError):
        return text


def plural(key: str, n: int, **kw) -> str:
    """``<key>.one`` for 1, ``<key>.many`` otherwise."""
    return t(f"{key}.one" if n == 1 else f"{key}.many", n=n, **kw)


def human_age(seconds: int) -> str:
    """``5 h 20 min``, ``40 min``, ``2 d 3 h``, ``12 s`` (the two most significant units)."""
    s = max(0, int(seconds))
    if s < 60:
        return t("age.s", n=s)
    if s < 3600:
        return t("age.min", n=s // 60)
    if s < 86400:
        h, m = divmod(s // 60, 60)
        return f"{t('age.h', n=h)} {t('age.min', n=m)}" if m else t("age.h", n=h)
    d, rem = divmod(s, 86400)
    h = rem // 3600
    return f"{t('age.d', n=d)} {t('age.h', n=h)}" if h else t("age.d", n=d)


def natural_age(seconds: int) -> str:
    """``14 days``, ``15 hours``, ``40 min``: the most significant unit only, in words (Telegram)."""
    s = max(0, int(seconds))
    if s >= 86400:
        return plural("age.nat.day", s // 86400)
    if s >= 3600:
        return plural("age.nat.hour", s // 3600)
    return t("age.nat.min", n=max(1, s // 60))


# -- Telegram text hygiene: no card ids, hashes or CLI commands ---------------------------
_CARD_ID_RE = re.compile(r"\bt_[0-9a-f]{8}\b")
_UUID_RE = re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b")
# a standalone hex run of 7+ characters (either case) with at least one digit and one a-f letter (a hash)
_HASH_RE = re.compile(
    r"(?<![\w/.\-])(?=[0-9a-fA-F]*[0-9])(?=[0-9a-fA-F]*[a-fA-F])[0-9a-fA-F]{7,}(?![\w/\-])"
)
_CODE_CLI_RE = re.compile(r"`[^`\n]*\bhermes\s+kanban[^`\n]*`")
# "hermes kanban-empowered done …", "hermes kanban show …": case-sensitive, a lower-case subcommand
# must follow, so prose such as "Abra o Hermes Kanban e aprove o card" is left alone
_CLI_RE = re.compile(
    r"(?:\b(?:[Rr]un|[Rr]ode|[Ee]xecute|[Uu]se)\s*:?\s*)?\bhermes\s+kanban(?:-empowered)?\s+[a-z][a-z\-]*\b[^.;\n]*"
)
_LETTER_RE = re.compile(r"[^\W\d_]")
_SENTENCE_RE = re.compile(r"(?<=[.!?…])\s+(?=\S)")


def strip_ids(text) -> str:
    """``text`` on one line without card ids, hashes or ``hermes kanban…`` commands (tidied up)."""
    text = " ".join(str(text or "").split())
    text = _CODE_CLI_RE.sub("", text)
    text = _CLI_RE.sub("", text)
    text = _CARD_ID_RE.sub("", text)
    text = _UUID_RE.sub("", text)
    text = _HASH_RE.sub("", text)
    # tidy what the removals left behind
    text = re.sub(r"\(\s*[,;]?\s*\)|\[\s*\]", "", text)
    text = re.sub(r"\s+([.,;:!?)\]])", r"\1", text)
    text = re.sub(r"([(\[])\s+", r"\1", text)
    text = re.sub(r"[,;:]+(?=[.!?])", "", text)
    text = re.sub(r"([,;])(?:\s*[,;])+", r"\1", text)
    text = re.sub(r"\s{2,}", " ", text).strip()
    return text.strip(" ,;")


# Portuguese article/contraction in front of a role name -> what stays in front of "você"
_PT_BEFORE_YOU = {
    "do": "de", "da": "de", "dos": "de", "das": "de",
    "no": "em", "na": "em", "nos": "em", "nas": "em",
    "pelo": "por", "pela": "por", "pelos": "por", "pelas": "por",
    "ao": "a", "aos": "a", "à": "a", "às": "a",
    "o": "", "os": "",
}


def replace_roles(text) -> str:
    """Configured role names in agent-written text become the reader ("você"/"you", whole word, any
    case). In Portuguese the article or contraction in front is adapted ("do sponsor" -> "de você",
    "pelo sponsor" -> "por você", "o sponsor" -> "você"; "a sponsor" keeps its "a"); in other
    languages a leading "the" goes with the name."""
    text = str(text or "")
    if not _ROLES:
        return text
    names = "|".join(re.escape(r) for r in sorted(_ROLES, key=len, reverse=True))
    you = t("waits.you")
    if active_language().lower().startswith("pt"):
        before = "|".join(sorted(_PT_BEFORE_YOU, key=len, reverse=True))

        def pt(m):
            word = m.group(1)
            if not word:
                return you
            lead = _PT_BEFORE_YOU[word.lower()]
            if not lead:
                return you
            if word[:1].isupper():
                lead = lead[:1].upper() + lead[1:]
            return f"{lead} {you}"

        return re.sub(rf"(?:\b({before})\s+)?\b(?:{names})\b", pt, text, flags=re.IGNORECASE)
    return re.sub(rf"(?:\bthe\s+)?\b(?:{names})\b", you, text, flags=re.IGNORECASE)


def agent_text(text) -> str:
    """Agent-written text as Telegram may show it: role names replaced, ids/hashes/commands removed."""
    out = strip_ids(replace_roles(text))
    return out if _LETTER_RE.search(out) else ""


def sentences(text: str, n: int = 2) -> str:
    """The first ``n`` sentences of ``text``."""
    parts = _SENTENCE_RE.split(text.strip())
    return " ".join(parts[:n])


_CIRCLED = "①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳"


def circled(n: int) -> str:
    """①..⑳, then ``(21)``, ``(22)``…"""
    return _CIRCLED[n - 1] if 1 <= n <= len(_CIRCLED) else f"({n})"


def board_title(board: str, name: str = "", subject: str = "") -> str:
    """``VOZ HERMES`` (the display name, else the slug, upper-cased, ``-``/``_`` as spaces) [`` · SUBJECT``]."""
    base = _clip_to(str(name or board).replace("-", " ").replace("_", " "), _NAME_MAX).upper()
    subject = _clip_to(strip_ids(replace_roles(subject)), _NAME_MAX)
    return f"{base} · {subject.upper()}" if subject else base


_NAME_MAX = 60  # characters of a board name or a subject in a title


# -- human wait reminders ---------------------------------------------------------
_RAW_REASON_MAX = 600
_HELD_IDS_SHOWN = 5
_ACTION_MAX = 300
_CONTEXT_MAX = 200
_OPTION_MAX = 120
SEPARATOR = "-" * 38


def _clip(text: str) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= _RAW_REASON_MAX else text[: _RAW_REASON_MAX - 1] + "…"


def _sentence_end(text: str) -> str:
    return text if not text or text[-1] in ".!?…" else text + "."


# Hermes writes machine markers where a person would write a reason (``initial_status`` on a card created
# already blocked, ``parent_not_done``, a bare block kind...): a lower-case snake_case token, or one of
# these single words. They say nothing to the owner, so they count as "no reason".
_MARKER_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_MARKER_WORDS = frozenset({
    "initial_status", "dependency", "manual", "gave_up", "unblocked", "blocked", "transient", "needs_input",
    "parent_not_done", "no_open_parent", "reassign", "scheduled", "triage",
})


def is_technical_reason(reason) -> bool:
    """True when ``reason`` is a Hermes marker (``initial_status``) rather than text written for a person."""
    text = str(reason or "").strip()
    return bool(_MARKER_RE.match(text)) and ("_" in text or text in _MARKER_WORDS)


def reason_text(reason) -> str:
    """The block reason as human text, ``""`` when it is empty, a technical marker or only ids/symbols."""
    text = str(reason or "")[:_BODY_MAX * 4].strip()
    if not text or is_technical_reason(text):
        return ""
    return text if agent_text(text) else ""


def short_action(ask, reason: str = "", title: str = "", parked_by=None) -> str:
    """The request in at most two sentences, without ids.

    A structured ask gives its ``need``. Without one the action is the block reason when it is human
    text, else the card title; with neither the "(no reason given)" line. A card created already blocked with
    no reason (``parked_by`` not None: its creator, ``""`` unknown) says so instead of passing its title off
    as a task for the owner.
    """
    if ask is None and parked_by is not None and not reason_text(reason):
        return t("waits.parked.by", actor=parked_by) if parked_by else t("waits.parked.action")
    raw = ask.need if ask is not None else (reason_text(reason) or str(title or "")[:_BODY_MAX])
    text = _clip_to(sentences(agent_text(raw)), _ACTION_MAX)
    return text or t("waits.no_reason")


def reply_hint(ask) -> str:
    """What a reply to this item looks like: ``A`` for an ask with options, its primary word, else a neutral
    placeholder (an item without declared reply words has no word to suggest)."""
    from .asks import primary_word

    if ask is None:
        return t("waits.reply.example")
    if ask.options:
        return ask.options[0][0]
    return primary_word(ask) or t("waits.default_word")


def _reply_line(ask, parked_by=None, assignee: str = "") -> str:
    from .asks import primary_word, reply_is_plain

    if ask is None and parked_by is not None:
        return t("waits.parked.reply_to", assignee=assignee) if assignee else t("waits.parked.reply")
    if ask is None:
        return t("waits.reply.neutral")
    if reply_is_plain(ask) and primary_word(ask):
        return t("waits.reply.word", word=reply_hint(ask))
    text = _clip_to(sentences(agent_text(ask.reply)), _ACTION_MAX)
    if not text:
        return t("waits.reply.word", word=reply_hint(ask))
    return _sentence_end(text[:1].upper() + text[1:])


_BODY_MAX = 1000  # characters of a card body (or title/reason) ever cleaned: the rest cannot reach a message
_MIN_CONTEXT_LETTERS = 8  # a context line with fewer letters says nothing ("ok", "TODO")
_FENCE_RE = re.compile(r"^\s*(```|~~~)")
_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}(\s|$)")
_RULE_RE = re.compile(r"^\s*([-*_=])(\s*\1){2,}\s*$")
_TABLE_RE = re.compile(r"^\s*\|.*$|^[\s|:\-]+$")
_LIST_RE = re.compile(r"^\s*(?:[-*+]|\d{1,3}[.)])\s+")
_LINK_RE = re.compile(r"!?\[([^\]\n]*)\]\([^)\n]*\)")
_EMPH_RE = re.compile(r"\*\*|__|`|(?<!\w)_|_(?!\w)|(?<!\w)\*|\*(?!\w)")


def _body_blocks(raw: str):
    """Paragraph-like blocks of a markdown body: code fences, headings, rules and table rows are dropped."""
    block: list[str] = []
    in_fence = False
    for line in raw.splitlines():
        if _FENCE_RE.match(line):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        if not line.strip():
            if block:
                yield block
            block = []
            continue
        if _HEADING_RE.match(line) or _RULE_RE.match(line) or _TABLE_RE.match(line):
            continue
        block.append(line)
    if block:
        yield block


def _plain(text: str) -> str:
    text = re.sub(r"^\s*>+\s*", "", _LIST_RE.sub("", text, count=1))
    return _EMPH_RE.sub("", _LINK_RE.sub(r"\1", text))


def body_context(body, action: str = "") -> str:
    """The first sentence of the first useful paragraph of a card body as a context line (markdown noise and
    ids stripped, at most ``_CONTEXT_MAX``), ``""`` when there is none or it only repeats ``action``."""
    raw = str(body or "")[:_BODY_MAX]  # before any cleaning: a huge body must stay cheap
    for block in _body_blocks(raw):
        lines = [block[0]] if _LIST_RE.match(block[0]) else block  # a list contributes its first item
        first = _clip_to(sentences(agent_text(" ".join(_plain(line) for line in lines)), 1), _CONTEXT_MAX)
        if len(_LETTER_RE.findall(first)) >= _MIN_CONTEXT_LETTERS:
            return "" if first == action else first
    return ""


def _context_line(ask, body="", action: str = "", parked_title=None) -> str:
    if ask is None and parked_title is not None:
        title = " ".join(agent_text(parked_title).split())
        return _clip_to(t("waits.parked.card", title=title), _CONTEXT_MAX) if title else ""
    if ask is None:
        return body_context(body, action)
    if ask.next_step and agent_text(ask.next_step):
        return _clip_to(t("waits.next_step", text=agent_text(ask.next_step)), _CONTEXT_MAX)
    return _clip_to(agent_text(ask.why), _CONTEXT_MAX)


def _wait_item(due, number: int, copy: bool = False) -> list[str]:
    """One item: title, status, action (+ options or reply instruction), context."""
    ask = due.ask
    title = board_title(due.board, getattr(due, "board_name", ""), ask.subject if ask is not None else "")
    held = len(due.held_behind)
    age = natural_age(due.age_s)
    status = (
        t("waits.status.blocks", age=age, cards=plural("waits.cards", held)) if held else t("waits.status", age=age)
    )
    lines = [f"{circled(number)} {title}" if number else title, status, ""]
    parked = getattr(due, "parked_by", None)
    if parked is not None and reason_text(due.reason):
        parked = None
    action = short_action(ask, due.reason, getattr(due, "title", ""), parked_by=parked)
    if ask is not None and ask.options:
        if action[-1:] in ".;:!":
            action = action[:-1]
        if action[-1:] != "?":
            action += ":"
        lines += [t("waits.action", text=action), ""]
        lines += [t("waits.option", letter=k, label=_clip_to(strip_ids(replace_roles(v)), _OPTION_MAX))
                  for k, v in ask.options]
    else:
        lines.append(t("waits.action", text=action))
        if not copy:
            lines.append(_reply_line(ask, parked, getattr(due, "assignee", "")))
    context = _context_line(
        ask, getattr(due, "body", ""), action, getattr(due, "title", "") if parked is not None else None
    )
    if context:
        lines += ["", context]
    return lines


def render_wait_item(due) -> str:
    """One reminder item exactly as Telegram shows it on a single-item message (no header, brand or footer)."""
    return "\n".join(_wait_item(due, 0))


def context_line(ask, body="", action: str = "", parked_title=None) -> str:
    """The item's context line as the reminder shows it (``Next step: …``, the why, or the body's first sentence;
    the card title for a card created already blocked with no reason)."""
    return _context_line(ask, body, action, parked_title)


def reply_instruction(ask, parked_by=None, assignee: str = "") -> str:
    """The item's reply instruction as the reminder shows it (``Then reply: “done”.`` / the neutral line)."""
    return _reply_line(ask, parked_by, assignee)


def render_waits(owner: str, dues: list, copy: bool = False) -> str:
    """The reminder message: a header, then one block per item (numbered when there are several).

    ``owner`` is not shown (role names never reach Telegram). ``copy`` renders the escalated copy
    for the ``escalate_to`` contact: a "copy for follow-up" lead, the same items, no reply
    instructions (a reply from the contact is never accepted).
    """
    if not dues:
        return ""
    held = {tid for d in dues for tid in d.held_behind}
    lines = [t("waits.copy.lead")] if copy else []
    pending = plural("waits.pending", len(dues))
    lines += [
        t("waits.header"),
        t("waits.counts", pending=pending, blocked=plural("waits.blocked", len(held))) if held else pending,
        "",
    ]
    many = len(dues) > 1
    for n, due in enumerate(dues, start=1):
        if n > 1:
            lines += ["", SEPARATOR]
        lines += _wait_item(due, n if many else 0, copy=copy)
    if many and not copy:
        lines += ["", t("waits.footer")]
        lines += [t("waits.footer.example", n=n, word=reply_hint(d.ask)) for n, d in enumerate(dues, start=1)]
    return "\n".join(lines)


def render_done(board: str, task_id: str, held: list) -> str:
    """CLI confirmation after a human resolved a wait: the card and what is next in line behind it."""
    held = list(held)
    if not held:
        tail = t("inbound.held.none")
    else:
        shown = held[:_HELD_IDS_SHOWN]
        ids = ", ".join(shown) + (", …" if len(held) > len(shown) else "")
        tail = t("inbound.held.one", ids=ids) if len(held) == 1 else t("inbound.held.many", n=len(held), ids=ids)
    return "\n".join([t("inbound.unblocked", board=board, id=task_id), tail])


def render_answer(title: str, action: str, held: int, choice=None) -> str:
    """Telegram confirmation of a resolved item: the board and the short action, no ids."""
    lines = [t("reply.resolved", board=title, action=action)]
    if choice is not None:
        label = _clip_to(strip_ids(replace_roles(choice[1])), _OPTION_MAX)
        lines.append(t("reply.choice", letter=choice[0], label=label))
    lines.append(plural("reply.held", held) if held else t("reply.held.none"))
    return "\n".join(lines)


def render_config_alert(kind: str) -> str:
    """A setup alert (``veto``, ``escalation_no_chat``): its own message, never part of a reminder."""
    return "\n".join([t("config.head"), t(f"config.{kind}")])


# -- Telegram delivery: brand prefix, size limit, splitting -----------------------------------
BRAND = "[Kanban - Empowered]"  # the plugin's name: fixed, never translated, so not in the locale catalogs
TELEGRAM_LIMIT = 4096  # sendMessage text limit (UTF-16 code units)


def branded(text: str) -> str:
    """``text`` under the brand line (``[Kanban - Empowered]`` + newline); already branded text is unchanged.

    Every Telegram message the plugin sends or edits goes through this (see ``Coordinator._tg_send`` /
    ``_tg_call`` and ``inbound._reply``). Renderers that split to the limit apply it themselves, because the
    prefix counts toward the 4096 units of every chunk.
    """
    text = str(text)
    line = BRAND + "\n"
    return text if text.startswith(line) else line + text


def _tg_len(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def _clip_item(text: str, limit: int) -> str:
    """Fit one rendered item in ``limit``: the first and the last line stay, the middle is clipped."""
    if _tg_len(text) <= limit:
        return text
    lines = text.split("\n")
    head, footer, middle = lines[0], lines[-1], "\n".join(lines[1:-1])
    budget = limit - _tg_len(head) - _tg_len(footer) - 2
    if budget < 2:  # pathological: no room for a footer, plain clip
        return _prefix(text, max(0, limit - 1)) + "…"
    return "\n".join([head, _prefix(middle, budget - 1).rstrip() + "…", footer])


def _prefix(text: str, units: int) -> str:
    """The longest prefix of ``text`` that is at most ``units`` UTF-16 units long (binary search)."""
    if _tg_len(text) <= units:
        return text
    lo, hi = 0, len(text)  # invariant: text[:lo] fits
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if _tg_len(text[:mid]) <= units:
            lo = mid
        else:
            hi = mid - 1
    return text[:lo]


def render_waits_chunks(
    owner: str,
    dues: list,
    limit: int = TELEGRAM_LIMIT,
    lead: str = "",
    copy: bool = False,
) -> list[tuple[str, list]]:
    """Reminder messages for ``owner``, each within the Telegram limit, as ``(text, dues)`` pairs.

    Dues are packed in order and a due is never split across messages; a single due that alone
    exceeds the limit is clipped (its first and last lines are kept). Every message starts with the
    brand line (counted in the limit), repeats the header (counted over its own items) and numbering restarts at 1, and ``dues`` is that
    message's item list in numbering order, so a reply to a message maps "n — …" to
    ``dues[n - 1]`` of that message and no other. ``lead`` is a line put first in every message
    (after the brand line) and ``copy`` renders the escalated copy (see :func:`render_waits`).
    """
    def render(chunk: list, clip: bool = False) -> str:
        marker = BRAND + "\n" + (lead + "\n" if lead else "")
        text = render_waits(owner, chunk, copy=copy)
        return marker + (_clip_item(text, limit - _tg_len(marker)) if clip else text)

    out: list[tuple[str, list]] = []
    current: list = []
    for due in dues:
        if current and _tg_len(render(current + [due])) > limit:
            out.append((render(current), current))
            current = []
        current = current + [due]
        if len(current) == 1 and _tg_len(render(current)) > limit:
            out.append((render(current, clip=True), current))
            current = []
    if current:
        out.append((render(current), current))
    return out


# -- guard alerts (Telegram) -------------------------------------------------------------
_TITLE_MAX = 100
_URL_MAX = 300
_GUARD_REASONS = ("active_pr", "blocker_auth")


def _guard_reason_text(reason: str) -> str:
    return t(f"guards.reason.{reason}") if reason in _GUARD_REASONS else _clip_to(reason, _TITLE_MAX)


def _clip_to(text: str, limit: int) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _card_line(n: int, alert: dict) -> str:
    title = board_title(alert["board"], alert.get("board_name", ""))
    card = _clip_to(strip_ids(replace_roles(alert.get("title") or "")), _TITLE_MAX)
    head = f"{title} · {card}" if card else title
    return f"{circled(n)} {head}" if n else head


def _guard_item(n: int, alert: dict) -> list[str]:
    lines = [
        _card_line(n, alert),
        t("guards.item.detail", age=natural_age(alert.get("age_s", 0)), reason=_guard_reason_text(alert["reason"]),
          assignee=alert.get("assignee") or t("guards.no_assignee")),
    ]
    if alert.get("pr_url"):
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(alert.get("pr_at") or 0))
        lines.append(t("guards.item.pr", url=_clip_to(alert["pr_url"], _URL_MAX), when=when))
    lines.append(t("guards.item.release", id=alert["task_id"]))  # the action itself needs the id
    return lines


def render_guards(alerts: list) -> str:
    """One alert message: a headline, the action, one block per card with its release command."""
    if not alerts:
        return ""
    action = t("guards.action.one") if len(alerts) == 1 else t("guards.action.many", n=len(alerts))
    lines = [t("guards.head"), action]
    many = len(alerts) > 1
    for n, alert in enumerate(alerts, start=1):
        lines.append("")
        lines.extend(_guard_item(n if many else 0, alert))
    return "\n".join(lines)


def render_guard_chunks(alerts: list, limit: int = TELEGRAM_LIMIT) -> list[tuple[str, list]]:
    """Branded alert messages within the Telegram limit as ``(text, alerts)`` pairs; an alert is never split."""
    out: list[tuple[str, list]] = []
    current: list = []
    for alert in alerts:
        if current and _tg_len(branded(render_guards(current + [alert]))) > limit:
            out.append((branded(render_guards(current)), current))
            current = []
        current = current + [alert]
    if current:
        out.append((branded(render_guards(current)), current))
    return [(_prefix(text, limit), items) for text, items in out]


# -- infra recovery alerts (Telegram) ---------------------------------------------------
def undo_comment(n: int, pattern: str) -> str:
    """The card comment that explains why a breaker block was undone."""
    return t("infra.undo_comment.one" if n == 1 else "infra.undo_comment.many", n=n, pattern=pattern)


def render_infra_alert(alert: dict) -> str:
    """One infra alert: ``kind`` "budget" (a card whose undo budget is used up) or "systemic"."""
    if alert.get("kind") == "systemic":
        return "\n".join([
            t("infra.head"),
            t("infra.systemic", n=alert.get("n", 0), window=natural_age(alert.get("window_s", 0))),
        ])
    return "\n".join([
        t("infra.head"),
        t("infra.budget.retained_action" if alert.get("retained") else "infra.budget.action"),
        "",
        _card_line(0, alert),
        t("infra.budget.retained") if alert.get("retained")
        else t("infra.budget.detail", count=alert.get("count", 0), window=natural_age(alert.get("window_s", 0))),
        t("infra.budget.how", board=alert["board"], id=alert["task_id"]),  # the action itself needs the id
    ])
