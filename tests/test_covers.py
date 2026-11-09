"""Waits that only wait on another wait: cited by id in another open human wait (``ke.covers``)."""
from __future__ import annotations

import pytest

from conftest import create_task, settings_for_test

OWNER = 111


@pytest.fixture
def env(kanban_home, tmp_path, fake_tg, clock):
    import types

    from ke import hermes_api
    from ke.store import Store

    settings = settings_for_test(tmp_path, owner_ids={"owner": OWNER})
    store = Store(settings.shared_state_dir / "state.db")
    yield types.SimpleNamespace(settings=settings, store=store, api=hermes_api, clock=clock)
    store.close()


def _parked(conn, title, body="", **kw):
    """A card an agent creates blocked (``initial_status``, untyped): a human wait for Hermes."""
    kw.setdefault("assignee", "builder")
    return create_task(conn, title=title, body=body, initial_status="blocked", created_by="director", **kw)


def _operator_scenario(env):
    """The real case: an operator card cites the two cards its script unblocks / archives."""
    with env.api.connect("default") as conn:
        wp1 = _parked(conn, "WP-1 collector")
        old = _parked(conn, "WP-2 old")
        op = _parked(conn, "OPERATOR — run the script",
                     body=f"Run fin-wt-acquire.sh: archives {old} (superseded) and unblocks WP-1 {wp1}.",
                     assignee="default")
        started = max(e.created_at for t in (wp1, old, op) for e in env.api.events(conn, t))
    env.clock.now = float(started) + 60
    return wp1, old, op


def _covered(env):
    from ke import covers

    with env.api.connect("default") as conn:
        return covers.board_covered(env.api, conn, env.settings)


# -- the rule -----------------------------------------------------------------------------------------
def test_the_cited_waits_are_covered_by_the_citing_one(env):
    wp1, old, op = _operator_scenario(env)
    assert _covered(env) == {wp1: op, old: op}


def test_ids_inside_other_words_are_not_citations():
    from ke.covers import ID_RE

    assert ID_RE.findall("see t_72bb187f, and (t_21e0190e).") == ["t_72bb187f", "t_21e0190e"]
    assert ID_RE.findall("xt_72bb187f t_72bb187f9 t_72BB187F wt/t_72bb187fx") == []


def test_two_waits_citing_each_other_cover_neither(env):
    from hermes_cli import kanban_db as kb

    with env.api.connect("default") as conn:
        a = _parked(conn, "a")
        b = _parked(conn, "b", body=f"after {a}")
        kb.add_comment(conn, a, "director", f"after {b}")
    assert _covered(env) == {}


def test_a_chain_resolves_to_the_wait_nobody_covers_and_a_cycle_covers_nobody(env):
    from hermes_cli import kanban_db as kb

    with env.api.connect("default") as conn:
        c = _parked(conn, "c")
        b = _parked(conn, "b", body=f"then {c}")
        a = _parked(conn, "a", body=f"then {b}")
    assert _covered(env) == {b: a, c: a}
    with env.api.connect("default") as conn:
        kb.add_comment(conn, c, "director", f"loops back to {a}")
    assert _covered(env) == {}


def test_only_open_human_waits_cover(env):
    """A todo, running or done card citing a wait covers nothing: the wait is still the owner's."""
    from hermes_cli import kanban_db as kb

    with env.api.connect("default") as conn:
        w = _parked(conn, "waits on a person")
        other = _parked(conn, "unrelated")
        create_task(conn, title="todo", body=f"later {w}", assignee="dev", parents=[other])
        done = create_task(conn, title="done", body=f"see {w}", assignee="dev")
        assert kb.claim_task(conn, done) is not None
        assert kb.complete_task(conn, done, result="ok")
    assert _covered(env) == {}


def test_the_plugins_own_comments_are_not_read(env):
    from hermes_cli import kanban_db as kb

    from ke import hermes_api

    with env.api.connect("default") as conn:
        a = _parked(conn, "a")
        b = _parked(conn, "b")
        kb.add_comment(conn, b, hermes_api.COMMENT_AUTHOR, f"handed off; see {a}")
    assert _covered(env) == {}
    with env.api.connect("default") as conn:
        kb.add_comment(conn, b, "director", f"this one also unblocks {a}")
    assert _covered(env) == {a: b}


# -- where it shows ---------------------------------------------------------------------------------
def test_overview_shows_one_item_with_the_covered_cards_under_it(env):
    from ke import dashboard

    wp1, old, op = _operator_scenario(env)
    ov = dashboard.overview(env.settings, env.store, env.clock.now, api=env.api)
    waits = [e for e in ov["needs_you"] if e["kind"] == "human_wait"]
    assert [e["task_id"] for e in waits] == [op]
    assert {c["task_id"] for c in waits[0]["covers"]} == {wp1, old}
    assert waits[0]["held_behind_count"] == 2  # the two cards it unblocks along
    assert ov["metrics"]["needs_you"] == 1
    assert ov["metrics"]["impacted_cards"] == 2
    assert "_held" not in waits[0]
    assert dashboard.count(env.settings, env.clock.now, api=env.api, store=env.store)["needs_you"] == 1


def test_the_covered_card_drawer_and_explain_name_the_card_to_answer(env):
    from ke import conditions, dashboard
    from ke.waits import WaitTracker

    wp1, _old, op = _operator_scenario(env)
    WaitTracker(env.settings, env.store, env.api).sync(env.clock.now)
    entry = dashboard.item(env.settings, env.store, env.clock.now, "default", wp1, api=env.api)
    assert entry["covered_by"] == {"task_id": op, "title": "OPERATOR — run the script"}
    assert dashboard.item(env.settings, env.store, env.clock.now, "default", op, api=env.api)["covered_by"] is None
    with env.api.connect("default") as conn:
        cc = conditions.explain(conn, "default", wp1, env.store, env.clock.now, env.settings)
    wait = next(c for c in cc.conditions if c.name == "wait")
    assert op in wait.text


def test_fleet_status_and_the_telegram_panel_leave_the_covered_out(env):
    from ke import conditions, panel

    wp1, old, op = _operator_scenario(env)
    fs = conditions.fleet_status(env.store, env.clock.now, settings=env.settings, api=env.api)
    assert {w["task_id"]: w["covered_by"] for w in fs["human_waits"]} == {wp1: op, old: op, op: None}
    snap = panel.build_snapshot(env.store, env.api, env.clock.now, env.settings)
    assert [w["task_id"] for w in snap.human_waits] == [op]


def test_only_the_citing_card_is_reminded_until_it_is_resolved(env):
    from hermes_cli import kanban_db as kb

    from ke.waits import WaitTracker

    wp1, old, op = _operator_scenario(env)
    tracker = WaitTracker(env.settings, env.store, env.api)
    tracker.sync(env.clock.now)
    env.clock.now += 31 * 60
    assert [d.task_id for d in tracker.collect_due(env.clock.now)] == [op]
    with env.api.connect("default") as conn:  # the operator ran the script: the old card is archived,
        assert kb.archive_task(conn, old)
        assert kb.unblock_task(conn, op)  # and the operator card leaves the block
    tracker.sync(env.clock.now)
    assert [d.task_id for d in tracker.collect_due(env.clock.now)] == [wp1]  # still blocked: its own again
