"""The Indicators tab: replaying card states from events, the indicators, the audit and ``GET /flow``."""
from __future__ import annotations

import types

import pytest

from conftest import create_task
from test_conditions import _raw_event

DAY = 86400


def _ev(name, ts, **payload):
    return types.SimpleNamespace(kind=name, created_at=ts, payload=payload or None)


def _settings():
    from ke.settings import Settings

    return Settings.from_mapping({})


class _NoStore:
    def __init__(self, messages=()):
        self.messages = list(messages)

    def recent_sent_messages(self, kinds, limit=20, board=None):
        return self.messages


# -- replay -------------------------------------------------------------------------------------
def test_replay_walks_queue_running_human_and_back():
    from ke.flow import replay

    events = [
        _ev("created", 0, status="ready"), _ev("claimed", 100), _ev("blocked", 400, kind="needs_input"),
        _ev("unblocked", 1000), _ev("claimed", 1100), _ev("completed", 1500),
    ]
    assert replay(events, _settings()) == [
        ("queue", 0, 100), ("running", 100, 400), ("human", 400, 1000), ("queue", 1000, 1100), ("running", 1100, 1500),
    ]


def test_replay_guard_only_while_queued_and_non_human_block_is_dep():
    from ke.flow import replay

    events = [
        _ev("created", 0, status="ready"), _ev("respawn_guarded", 50), _ev("respawn_guarded", 60),
        _ev("claimed", 200), _ev("respawn_guarded", 250), _ev("blocked", 300, kind="dependency_extra"),
    ]
    assert replay(events, _settings()) == [("queue", 0, 50), ("guard", 50, 200), ("running", 200, 300), ("dep", 300, -1)]


def test_replay_breaker_park_is_failure_and_capability_waits_on_a_person():
    from ke.flow import replay

    events = [_ev("created", 0, status="ready"), _ev("claimed", 10), _ev("gave_up", 20), _ev("unblocked", 30),
              _ev("claimed", 40), _ev("blocked", 50, kind="capability")]
    assert [s for s, *_ in replay(events, _settings())] == ["queue", "running", "failure", "queue", "running", "human"]


# -- indicators on a real board -----------------------------------------------------------------
def _board(now):
    from ke import hermes_api

    with hermes_api.connect("default") as conn:
        waiting = create_task(conn, title="waits on me", assignee="diretor")
        _raw_event(conn, waiting, "blocked", {"kind": "needs_input"}, ts=now - 3600)
        conn.execute("UPDATE tasks SET status='blocked' WHERE id=?", (waiting,))
        answered = create_task(conn, title="answered", assignee="devops")
        _raw_event(conn, answered, "blocked", {"kind": "needs_input"}, ts=now - 7200)
        _raw_event(conn, answered, "unblocked", None, ts=now - 3600)
        _raw_event(conn, answered, "crashed", {"error": "Gateway connection failed", "exit_kind": "nonzero_exit"}, ts=now - 600)
        queued = create_task(conn, title="queued", assignee="revisor")
        conn.execute("UPDATE tasks SET created_at=? WHERE id=?", (now - 5 * DAY, queued))
        # the cards existed before the events written above
        conn.execute("UPDATE task_events SET created_at=? WHERE kind='created'", (now - 3 * 3600,))
        conn.execute("UPDATE task_events SET created_at=? WHERE kind='created' AND task_id=?", (now - 5 * DAY, queued))
        conn.commit()
    return waiting, answered, queued


def test_compute_names_queues_waits_failures_and_ages(kanban_home):
    import time

    from ke import flow, hermes_api

    now = int(time.time())
    _board(now)
    data = flow.compute(hermes_api, _NoStore(), _settings(), now, ["default"], 7)
    (row,) = data["time_by_board"]
    assert row["seconds"]["human"] >= 2 * 3600
    assert any(q["profile"] == "revisor" and q["count"] == 1 for q in data["queue"])
    assert data["human"]["answered"] == 1 and data["human"]["avg_response_s"] == 3600 and data["human"]["open"] == 1
    devops = next(f for f in data["failures"] if f["profile"] == "devops")
    assert devops["by_type"]["infra"] == 1
    assert data["aging"][2] == 1 and data["old_open"] == 1
    assert any("devops" in line for line in data["audit"])


def test_reminders_per_wait_counts_items_in_the_window(kanban_home):
    import time

    from ke import flow, hermes_api

    now = int(time.time())
    msgs = [{"created_at": now - 10, "items": [{"board": "default", "task_id": "t_1"}]},
            {"created_at": now - 20, "items": [{"board": "default", "task_id": "t_1"}, {"board": "default", "task_id": "t_2"}]},
            {"created_at": now - 30 * DAY, "items": [{"board": "default", "task_id": "t_9"}]}]
    data = flow.compute(hermes_api, _NoStore(msgs), _settings(), now, ["default"], 7)
    assert data["human"]["reminders_per_wait"] == 1.5


def test_quiet_board_has_a_calm_audit(kanban_home):
    import time

    from ke import flow, hermes_api

    data = flow.compute(hermes_api, _NoStore(), _settings(), time.time(), ["default"], 7)
    assert data["audit"] == [flow.t("ui.flow.audit.calm")]


# -- GET /flow ----------------------------------------------------------------------------------
def test_flow_route(client):
    from ke import flow

    flow.clear_cache()
    body = client.get("/api/plugins/kanban-empowered/flow", params={"days": 30}).json()
    assert body["days"] == 30 and body["board"] == "all" and "audit" in body
    assert client.get("/api/plugins/kanban-empowered/flow", params={"days": 9}).status_code == 422
    assert client.get("/api/plugins/kanban-empowered/flow", params={"board": "nope"}).status_code == 404


@pytest.fixture
def client(kanban_home):
    from test_dashboard_api import _load_router_module, MODULE
    import sys

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    mod = _load_router_module()
    app = FastAPI()
    app.include_router(mod.router, prefix="/api/plugins/kanban-empowered")
    with TestClient(app) as c:
        yield c
    mod.close_stores()
    sys.modules.pop(MODULE, None)
