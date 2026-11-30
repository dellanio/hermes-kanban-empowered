"""Upcoming cards (``ke/upcoming.py``): the next cards Hermes' dispatcher is expected to run on one board."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from conftest import create_task
from ke import upcoming


def T(id, status, created=0, priority=0, who="dev", claim=None, title=None):
    return SimpleNamespace(id=id, status=status, assignee=who, created_at=created, priority=priority,
                           claim_lock=claim, title=title or id.upper())


def ids(data):
    return [e["id"] for e in data["next"]]


def test_ready_follows_hermes_dispatch_order_priority_then_oldest():
    data = upcoming.forecast([T("a", "ready", created=3), T("b", "ready", created=1),
                              T("c", "ready", created=9, priority=5)], {})
    assert ids(data) == ["c", "b", "a"]
    assert {e["reason"] for e in data["next"]} == {"ready"}


def test_review_comes_before_ready():
    data = upcoming.forecast([T("r", "ready", created=1), T("v", "review", created=5)], {})
    assert ids(data) == ["v", "r"] and data["next"][0]["reason"] == "review"


def test_claimed_cards_are_not_upcoming():
    data = upcoming.forecast([T("r", "ready", claim="host:1"), T("s", "ready")], {})
    assert ids(data) == ["s"]


def test_running_cards_are_listed_apart():
    data = upcoming.forecast([T("x", "running", who="builder"), T("r", "ready")], {})
    assert [e["id"] for e in data["running"]] == ["x"] and ids(data) == ["r"]


def test_todo_waits_after_its_unfinished_parent_nearest_first():
    tasks = [T("p", "running", title="Build home"), T("c1", "todo", created=1), T("c2", "todo", created=0),
             T("r", "ready", created=9)]
    data = upcoming.forecast(tasks, {"c1": ["p"], "c2": ["c1"]})
    assert ids(data) == ["r", "c1", "c2"]
    assert data["next"][1]["reason"] == "after" and data["next"][1]["after"] == "Build home"
    assert data["next"][2]["after"] == "C1"


def test_todo_with_all_parents_done_is_due_now():
    data = upcoming.forecast([T("p", "done"), T("c", "todo")], {"c": ["p"]})
    assert ids(data) == ["c"] and data["next"][0]["reason"] == "ready"


def test_todo_behind_a_blocked_card_is_only_counted():
    tasks = [T("b", "blocked"), T("c", "todo"), T("d", "todo"), T("r", "ready")]
    data = upcoming.forecast(tasks, {"c": ["b"], "d": ["c"]})
    assert ids(data) == ["r"] and data["behind_blocked"] == 2
    assert data["blockers"] == ["B"]


def test_blockers_are_named_once_even_through_a_running_sibling():
    tasks = [T("b", "blocked", title="Fix token"), T("x", "running"), T("c", "todo"), T("d", "todo")]
    data = upcoming.forecast(tasks, {"c": ["b", "x"], "d": ["c"]})
    assert data["behind_blocked"] == 2 and data["blockers"] == ["Fix token"]


def test_blocked_and_done_cards_never_show():
    data = upcoming.forecast([T("b", "blocked"), T("t", "triage"), T("d", "done"), T("s", "scheduled")], {})
    assert ids(data) == [] and data["running"] == []


def test_limit_and_the_count_of_the_rest():
    data = upcoming.forecast([T(f"r{i}", "ready", created=i) for i in range(8)], {})
    assert ids(data) == ["r0", "r1", "r2", "r3", "r4"] and data["more"] == 3


def test_parent_outside_the_board_does_not_hold_a_card():
    data = upcoming.forecast([T("c", "todo")], {"c": ["gone"]})
    assert ids(data) == ["c"]


def test_a_cycle_does_not_hang_and_shows_nothing_from_it():
    data = upcoming.forecast([T("a", "todo"), T("b", "todo")], {"a": ["b"], "b": ["a"]})
    assert ids(data) == []


def test_missing_priority_and_dates_are_tolerated():
    data = upcoming.forecast([T("a", "ready", created=None, priority=None), T("b", "ready", created=2)], {})
    assert set(ids(data)) == {"a", "b"}


def test_upcoming_on_a_real_hermes_board(kanban_home):
    from ke import hermes_api

    with hermes_api.connect("default") as conn:
        first = create_task(conn, title="Primeiro", assignee="builder")
        create_task(conn, title="Depois", assignee="builder", parents=[first])
    upcoming.clear_cache()
    data = upcoming.upcoming(None, 1000.0, "default")
    assert [e["title"] for e in data["next"]] == ["Primeiro", "Depois"]
    assert data["next"][1]["reason"] == "after" and data["next"][1]["after"] == "Primeiro"
    assert data["board"] == "default"


def test_unknown_board_is_a_lookup_error(kanban_home):
    upcoming.clear_cache()
    with pytest.raises(LookupError):
        upcoming.upcoming(None, 1000.0, "no-such-board")
