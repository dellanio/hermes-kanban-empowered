"""A card created already blocked with no reason: the item says so instead of passing its title off as a task."""
from __future__ import annotations

import pytest

from conftest import block_task, create_task, settings_for_test

OWNER = 111


@pytest.fixture
def env(kanban_home, tmp_path, clock):
    import types

    from ke import hermes_api
    from ke.store import Store

    settings = settings_for_test(tmp_path, owner_ids={"owner": OWNER})
    store = Store(settings.shared_state_dir / "state.db")
    yield types.SimpleNamespace(settings=settings, store=store, api=hermes_api, clock=clock)
    store.close()


def _item(env, tid):
    from ke import dashboard

    with env.api.connect("default") as conn:
        env.clock.now = float(max(e.created_at for e in env.api.events(conn, tid))) + 60
    return dashboard.item(env.settings, env.store, env.clock.now, "default", tid, api=env.api)


def test_a_parked_card_names_its_creator_and_whose_worker_a_reply_feeds(env):
    with env.api.connect("default") as conn:
        tid = create_task(conn, title="WP-1 — Build the collector", body="DELIVERY-ID: x-20261107. Long spec.",
                          assignee="builder", created_by="director", initial_status="blocked")
    entry = _item(env, tid)
    assert entry["parked_by"] == "director"
    assert entry["need"] == "Created already blocked by director, without saying what it needs from you."
    assert "builder worker" in entry["reply_line"]
    assert entry["context"] == "Card: WP-1 — Build the collector"
    text = entry["reminder_text"]
    assert "Created already blocked by director" in text
    assert "builder worker" in text
    assert "Card: WP-1 — Build the collector" in text
    assert "DELIVERY-ID" not in text
    assert "Reply to this message when it's done" not in text


def test_a_park_by_a_person_or_unknown_creator_has_no_name(env):
    with env.api.connect("default") as conn:
        tid = create_task(conn, title="manual step", initial_status="blocked")  # Hermes records actor "user"
    entry = _item(env, tid)
    assert entry["parked_by"] == ""
    assert entry["need"] == "Created already blocked, without saying what it needs from you."
    assert entry["reply_line"] == "A reply unblocks it. Not sure what is missing? Ask whoever created it."


def test_a_later_block_without_reason_keeps_the_usual_item(env):
    """Only the creation block is a park: a worker's block with no reason is not "created already blocked"."""
    from hermes_cli import kanban_db as kb

    with env.api.connect("default") as conn:
        tid = create_task(conn, title="Ship the report", assignee="dev")
        assert kb.claim_task(conn, tid) is not None
        assert block_task(conn, tid, reason="")
    entry = _item(env, tid)
    assert entry["parked_by"] is None
    assert entry["need"] == "Ship the report"
    assert entry["reply_line"] == "Reply to this message when it's done, or say what's missing."


def test_the_telegram_reminder_of_a_parked_card(env):
    from ke import messages
    from ke.waits import WaitTracker

    with env.api.connect("default") as conn:
        tid = create_task(conn, title="WP-1 — Build the collector", assignee="builder", created_by="director",
                          initial_status="blocked")
        start = max(e.created_at for e in env.api.events(conn, tid))
    tracker = WaitTracker(env.settings, env.store, env.api)
    tracker.sync(float(start))
    dues = tracker.collect_due(float(start) + 31 * 60)
    assert [d.task_id for d in dues] == [tid]
    assert dues[0].parked_by == "director" and dues[0].assignee == "builder"
    text = messages.render_waits("owner", dues)
    assert "Created already blocked by director" in text
    assert "Card: WP-1 — Build the collector" in text


# -- the creator explains the wait in a comment ---------------------------------------------------
NOTE = "Waiting on the sponsor: create the Stripe test account and say \"sandbox created\". Then the operator unblocks it."


def _parked_with_note(env, author="director", note=NOTE):
    from hermes_cli import kanban_db as kb

    with env.api.connect("default") as conn:
        tid = create_task(conn, title="BILL — Stripe sandbox", body="Long spec.", assignee="builder",
                          created_by="director", initial_status="blocked")
        kb.add_comment(conn, tid, author, note)
    return tid


def test_the_creators_first_comment_is_the_ask_of_a_parked_card(env):
    """Agents create a card blocked and explain the wait in a comment right after: that is the request."""
    tid = _parked_with_note(env)
    entry = _item(env, tid)
    assert entry["parked_by"] is None
    assert entry["need"].startswith("Waiting on the sponsor: create the Stripe test account")
    assert "without saying what it needs" not in entry["need"]
    assert "without saying what it needs" not in entry["reminder_text"]


def test_the_telegram_reminder_uses_the_creators_comment(env):
    from ke import messages
    from ke.waits import WaitTracker

    tid = _parked_with_note(env)
    with env.api.connect("default") as conn:
        start = max(e.created_at for e in env.api.events(conn, tid))
    tracker = WaitTracker(env.settings, env.store, env.api)
    tracker.sync(float(start))
    dues = tracker.collect_due(float(start) + 31 * 60)
    assert [d.task_id for d in dues] == [tid] and dues[0].parked_by is None
    text = messages.render_waits("owner", dues)
    assert "create the Stripe test account" in text
    assert "without saying what it needs" not in text


def test_a_comment_by_someone_else_is_not_the_creators_ask(env):
    tid = _parked_with_note(env, author="builder")
    entry = _item(env, tid)
    assert entry["parked_by"] == "director"
    assert entry["need"] == "Created already blocked by director, without saying what it needs from you."


def test_a_creator_comment_that_is_only_a_marker_is_not_an_ask(env):
    tid = _parked_with_note(env, note="t_1234abcd")
    entry = _item(env, tid)
    assert entry["parked_by"] == "director"


def test_a_bold_label_in_front_of_the_creators_comment_is_dropped(env):
    tid = _parked_with_note(env, note="**Why it is blocked (director, 11/08 ~11:15):** only item 5 is missing. "
                                      "The sponsor creates the **test** account.")
    entry = _item(env, tid)
    assert entry["need"].startswith("Only item 5 is missing.")
    assert "**" not in entry["need"] and "Why it is blocked" not in entry["need"]
