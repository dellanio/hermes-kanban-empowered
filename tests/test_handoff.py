"""Cards a worker cannot run: handed off to an interactive session instead of unblocked (``ke.handoff``)."""
from __future__ import annotations

import pytest

from conftest import block_task, create_task, settings_for_test
from test_inbound import OWNER, _comments, _status, reply_event
from test_waits import make_human_block

CAP_REASON = "Need: run this in the operator's own session\nWhy: this worker cannot run the CLI\nHow to reply: ok"


@pytest.fixture
def env(kanban_home, tmp_path, fake_tg, clock):
    import types

    from ke import hermes_api
    from ke.store import Store

    settings = settings_for_test(tmp_path, owner_ids={"sponsor": int(OWNER)})
    store = Store(settings.shared_state_dir / "state.db")
    yield types.SimpleNamespace(settings=settings, store=store, api=hermes_api, telegram=fake_tg, clock=clock)
    store.close()


def _answer(env, tid, version, text="ok", **kw):
    from ke.inbound import apply_answer

    return apply_answer(
        env.api, env.store, "default", tid, version, text, env.clock.now, detail="telegram:1",
        resolved_comment=lambda said: f"done: {said}", note_comment=lambda said: f"note: {said}",
        settings=env.settings, requested_by="Dell", **kw,
    )


def _sent(env, tid, version):
    env.store.add_sent_message(4242, int(OWNER), "waits", [{"board": "default", "task_id": tid, "version": version}],
                               int(env.clock.now))
    return 4242


def _capability_card(env, **kw):
    with env.api.connect("default") as conn:
        tid, ev = make_human_block(conn, reason=CAP_REASON, kind="capability", title="operator step", **kw)
    env.clock.now = float(ev.created_at) + 60
    return tid, int(ev.id)


def _rebound(env, tid, kind="capability", reason=CAP_REASON):
    """A worker takes the (unblocked) card and blocks it again."""
    from hermes_cli import kanban_db as kb

    from ke.waits import block_version

    with env.api.connect("default") as conn:
        assert kb.claim_task(conn, tid) is not None
        assert block_task(conn, tid, reason=reason, kind=kind)
        return block_version(env.api.events(conn, tid))  # a same-kind re-block is a loop (triage): its event


# -- 1. a legitimate block stays ----------------------------------------------------------------------
def test_a_manual_block_stays_blocked_when_its_parents_are_done(env):
    """Created blocked on purpose, parent done: nothing in the plugin unblocks it without an answer."""
    from hermes_cli import kanban_db as kb

    from ke import handoff
    from ke.waits import WaitTracker

    with env.api.connect("default") as conn:
        parent = create_task(conn, title="parent", assignee="dev")
        assert kb.claim_task(conn, parent) is not None
        assert kb.complete_task(conn, parent, result="ok")
        tid = create_task(conn, title="operator step", assignee="ops", parents=[parent], initial_status="blocked")
        assert env.api.task(conn, tid).status == "blocked"
    tracker = WaitTracker(env.settings, env.store, env.api)
    for minutes in (0, 60, 600, 6000):
        env.clock.now += minutes * 60
        tracker.sync(env.clock.now)
        tracker.collect_due(env.clock.now)
        handoff.refresh(env.api, env.store, env.clock.now)
    assert _status(tid) == "blocked"


# -- 2. stale answers ---------------------------------------------------------------------------------
def test_an_answer_to_an_old_block_neither_hands_off_nor_unblocks(env):
    tid, version = _capability_card(env)
    with env.api.connect("default") as conn:
        assert env.api.unblock(conn, tid)
    new_version = _rebound(env, tid)
    out = _answer(env, tid, version)
    assert out.result == "changed"
    assert env.store.handoffs(open_only=False) == []
    assert _status(tid) in ("blocked", "triage")  # still waiting: a repeated capability block is a loop
    assert _answer(env, tid, new_version).result == "handed_off"  # the live block is handed off


# -- 3. routing ---------------------------------------------------------------------------------------
def test_a_card_without_any_signal_is_unblocked_as_before(env):
    with env.api.connect("default") as conn:
        tid, ev = make_human_block(conn, title="plain question")
    out = _answer(env, tid, int(ev.id))
    assert out.result == "resolved" and _status(tid) != "blocked"
    assert env.store.handoffs(open_only=False) == []


def test_telegram_answer_to_a_capability_block_is_handed_off_to_the_chat_session(env):
    from ke.inbound import handle_inbound

    tid, version = _capability_card(env, assignee="ops")
    sent = _sent(env, tid, version)
    r = handle_inbound(reply_event(OWNER, sent, "ok, pode seguir", message_id="51"), env.settings, env.store,
                       env.api, env.telegram, env.clock.now)
    assert r["action"] == "rewrite"
    assert tid in r["text"] and "operator step" in r["text"] and "ok, pode seguir" in r["text"]
    assert _status(tid) == "blocked"  # the block is kept
    row = env.store.handoff("default", tid, version)
    assert row["target"] == "ops" and row["reason"] == "capability" and row["requested_by"] == "telegram:" + OWNER
    assert row["requested_at"] == int(env.clock.now) and row["ack_at"] is None
    assert "ops" in _comments(tid)[-1]
    assert [a["kind"] for a in env.store.actions_since(0)] == ["handoff"]
    assert env.telegram.calls["send"][-1]["reply_to"] == 51  # the owner is told it was not unblocked


def test_profiles_set_outside_workers_and_the_desktop_mark_route_too(env):
    import dataclasses

    from ke import handoff

    with env.api.connect("default") as conn:
        tid, ev = make_human_block(conn, title="desk", assignee="desk")
        tid2, ev2 = make_human_block(conn, title="marked", assignee="dev")
    env.settings = dataclasses.replace(env.settings, outside_worker_profiles=("desk",))
    assert _answer(env, tid, int(ev.id)).reason == "profile"
    handoff.set_marked(env.store, "default", tid2, True, int(env.clock.now))
    assert _answer(env, tid2, int(ev2.id)).reason == "marked"
    assert _status(tid) == _status(tid2) == "blocked"


def test_the_desktop_answer_returns_the_instruction_and_can_force_a_worker(env):
    from ke import dashboard

    tid, version = _capability_card(env)
    res = dashboard.answer(env.settings, env.store, env.clock.now, "default", tid, version, text="ok")
    assert res["result"] == "handed_off" and tid in res["instruction"] and res["overview_item_removed"]
    res = dashboard.answer(env.settings, env.store, env.clock.now, "default", tid, version, text="ok",
                           force_worker=True)
    assert res["result"] == "resolved" and _status(tid) != "blocked"


def test_overview_moves_a_handed_off_wait_out_of_needs_you(env):
    from ke import dashboard

    tid, version = _capability_card(env)
    before = dashboard.overview(env.settings, env.store, env.clock.now)
    (item,) = before["needs_you"]
    assert item["route"] == "capability" and item["handoff"] is None
    _answer(env, tid, version)
    after = dashboard.overview(env.settings, env.store, env.clock.now + 300)
    assert after["needs_you"] == [] and after["metrics"]["needs_you"] == 0
    (h,) = after["handoffs"]
    assert h["handoff"]["age_s"] == 300 and not h["handoff"]["received"]
    assert dashboard.count(env.settings, env.clock.now, store=env.store)["needs_you"] == 0


# -- 4. no loops ---------------------------------------------------------------------------------------
def test_a_card_handed_off_once_is_never_sent_back_to_a_worker(env):
    with env.api.connect("default") as conn:
        tid, ev = make_human_block(conn, title="operator step")
    assert _answer(env, tid, int(ev.id)).result == "resolved"  # nothing told it apart: first answer unblocks
    v2 = _rebound(env, tid)  # the worker refuses: capability
    assert _answer(env, tid, v2).result == "handed_off"
    # somebody unblocks it by hand and a worker asks a plain question again: still not unblocked by the plugin
    with env.api.connect("default") as conn:
        assert env.api.unblock(conn, tid)
    v3 = _rebound(env, tid, kind="needs_input", reason="Need: x\nWhy: y\nHow to reply: z")
    out = _answer(env, tid, v3)
    assert out.result == "handed_off" and out.reason == "sticky"
    assert _status(tid) == "blocked"
    assert len(env.store.handoffs(open_only=False)) == 2  # the history of each block is kept


def test_answering_twice_keeps_the_first_handoff_record(env):
    tid, version = _capability_card(env)
    _answer(env, tid, version, "first")
    env.clock.now += 120
    assert _answer(env, tid, version, "second").result == "handed_off"
    (row,) = env.store.handoffs()
    assert row["answer"] == "first" and row["requested_at"] == int(env.clock.now) - 120


def test_unblock_for_a_worker_anyway_clears_the_memory(env):
    tid, version = _capability_card(env)
    _answer(env, tid, version)
    assert _answer(env, tid, version, force_worker=True).result == "resolved"
    v2 = _rebound(env, tid, kind="needs_input", reason="Need: x\nWhy: y\nHow to reply: z")
    assert _answer(env, tid, v2).result == "resolved"  # the owner chose workers: not sticky any more


def test_cli_done_leaves_such_a_card_blocked_unless_worker(env, capsys):
    from ke import cli

    tid, version = _capability_card(env)
    from ke.waits import WaitTracker

    WaitTracker(env.settings, env.store, env.api).sync(env.clock.now)
    assert cli.run_done(env.settings, tid, "default") == 1
    assert _status(tid) == "blocked" and "--worker" in capsys.readouterr().out
    assert cli.run_done(env.settings, tid, "default", worker=True) == 0
    assert _status(tid) != "blocked"


# -- following the handoff ----------------------------------------------------------------------------
def test_a_comment_from_the_session_is_the_receipt_and_completion_closes_it(env):
    from hermes_cli import kanban_db as kb

    from ke import handoff

    tid, version = _capability_card(env)
    env.clock.now -= 120  # the fake clock runs ahead of the real one that stamps the comments below
    _answer(env, tid, version)
    handoff.refresh(env.api, env.store, env.clock.now + 10)
    assert env.store.handoff("default", tid, version)["ack_at"] is None  # our own comment is no receipt
    with env.api.connect("default") as conn:
        kb.add_comment(conn, tid, "ops", "on it")
    handoff.refresh(env.api, env.store, env.clock.now + 20)
    row = env.store.handoff("default", tid, version)
    assert row["ack_kind"] == "comment" and row["closed_at"] is None
    with env.api.connect("default") as conn:
        assert kb.complete_task(conn, tid, result="done in the session")
    handoff.refresh(env.api, env.store, env.clock.now + 30)
    assert env.store.handoff("default", tid, version)["closed_at"] is not None
    assert env.store.handoffs() == []


def test_an_unpicked_handoff_alerts_then_repeats(env):
    from ke import handoff

    tid, version = _capability_card(env)
    _answer(env, tid, version)
    t0 = env.clock.now
    assert handoff.due_alerts(env.store, env.settings, t0 + env.settings.handoff_alert_s - 1) == []
    (due,) = handoff.due_alerts(env.store, env.settings, t0 + env.settings.handoff_alert_s)
    env.store.mark_handoff_alerted("default", tid, version, int(t0 + env.settings.handoff_alert_s))
    assert handoff.due_alerts(env.store, env.settings, t0 + env.settings.handoff_alert_s + 60) == []
    later = t0 + env.settings.handoff_alert_s + env.settings.handoff_repeat_s
    assert len(handoff.due_alerts(env.store, env.settings, later)) == 1
    text = handoff.render_alert(due, "Matrix", "operator step", later)
    assert tid in text and "operator step" in text


def test_the_coordinator_sends_the_alert_once_per_period(env):
    from ke.coordinator import Coordinator

    tid, version = _capability_card(env)
    _answer(env, tid, version)
    coord = Coordinator(env.settings, env.store, env.api, telegram=env.telegram, clock=env.clock)
    sends = env.telegram.count("send")
    coord._handoffs_step(env.clock.now + env.settings.handoff_alert_s)
    assert env.telegram.count("send") == sends + 1
    coord._handoffs_step(env.clock.now + env.settings.handoff_alert_s + 60)
    assert env.telegram.count("send") == sends + 1


def test_reminders_stop_once_the_block_was_handed_off(env):
    from ke.waits import WaitTracker

    tid, version = _capability_card(env)
    tracker = WaitTracker(env.settings, env.store, env.api)
    tracker.sync(env.clock.now)
    assert tracker.collect_due(env.clock.now + 3600)
    _answer(env, tid, version)
    assert tracker.collect_due(env.clock.now + 3600) == []


# -- overlapping cards are not added up ---------------------------------------------------------------
def test_union_counts_overlapping_stalls_once():
    from ke.flow import union_s

    assert union_s([(0, 100), (50, 150), (300, -1)], 0, 400) == 250
    assert union_s([(10, 20), (12, 18)], 0, 100) == 10
    assert union_s([], 0, 100) == 0


def test_flow_reports_clock_time_next_to_the_summed_time(kanban_home):
    import time

    from ke import flow, hermes_api
    from test_conditions import _raw_event
    from test_flow import _NoStore, _settings

    now = int(time.time())
    with hermes_api.connect("default") as conn:
        for title in ("a", "b"):
            tid = create_task(conn, title=title, assignee="dev")
            _raw_event(conn, tid, "blocked", {"kind": "needs_input"}, ts=now - 3600)
            conn.execute("UPDATE tasks SET status='blocked' WHERE id=?", (tid,))
        conn.execute("UPDATE task_events SET created_at=? WHERE kind='created'", (now - 7200,))
        conn.commit()
    data = flow.compute(hermes_api, _NoStore(), _settings(), now, ["default"], 7)
    st = data["stalled"]
    assert 3600 <= st["wall_s"] < 3700 and st["summed_s"] >= 7200
    from ke.messages import natural_age

    assert any(natural_age(st["summed_s"]) in line for line in data["audit"])


# -- installation-agnostic details -------------------------------------------------------------------
@pytest.mark.parametrize("url", [
    "https://github.com/o/r/pull/12",
    "https://gitlab.example.com/group/sub/proj/-/merge_requests/7",
    "https://bitbucket.org/team/repo/pull-requests/3",
    "https://git.example.org/owner/repo/pulls/9",
])
def test_pull_requests_of_any_forge_are_recognized(url):
    from ke.guards_watch import _pr_url

    assert _pr_url(f"see {url} for the change") == url


def test_the_default_owner_is_generic_but_an_old_sponsor_config_keeps_working():
    from ke.settings import Settings

    assert Settings.from_mapping({}).default_owner == "owner"
    assert Settings.from_mapping({"telegram": {"owner_ids": {"sponsor": 1}}}).default_owner == "sponsor"
    explicit = Settings.from_mapping({"telegram": {"owner_ids": {"sponsor": 1}}, "waits": {"default_owner": "me"}})
    assert explicit.default_owner == "me"


def test_a_locale_can_bring_its_own_ask_labels(monkeypatch):
    from ke import asks, messages

    extra = {"ask.labels.need": "necesito", "ask.labels.why": "por qué", "ask.labels.reply": "cómo responder"}
    monkeypatch.setattr(messages, "active_language", lambda: "es-test")
    real_t = messages.t
    monkeypatch.setattr(messages, "t", lambda key, **kw: extra.get(key) or real_t(key, **kw))
    asks._PARSERS.pop("es-test", None)
    ask = asks.parse_ask("Necesito: aprobar\nPor qué: falta\nCómo responder: ok")
    assert ask is not None and ask.need == "aprobar"
    asks._PARSERS.pop("es-test", None)
