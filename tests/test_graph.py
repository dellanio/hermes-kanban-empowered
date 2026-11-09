"""The project map (``ke/graph.py``): which cards are shown, their levels, periods and lanes."""
from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace

import pytest

from conftest import create_task
from ke import graph
from test_waits import pt_br  # noqa: F401 (a fixture)


def T(id, status, created=0, completed=None, who="dev"):
    return SimpleNamespace(id=id, status=status, assignee=who, created_at=created, completed_at=completed)


def test_select_open_first_in_status_order_then_newest():
    ids = [c.id for c in graph.select_cards([
        T("d", "done", completed=90), T("t", "todo", created=5), T("x", "scheduled", created=9),
        T("r", "ready", created=1), T("rv", "review", created=2), T("b", "blocked", created=3),
        T("tr", "triage", created=4),
    ])]
    assert ids == ["tr", "b", "rv", "r", "t", "x", "d"]


def test_select_fills_with_latest_done_and_never_passes_the_limit():
    tasks = [T(f"o{i}", "todo", created=i) for i in range(3)] + [T(f"d{i}", "done", completed=i) for i in range(200)]
    picked = graph.select_cards(tasks)
    assert len(picked) == 100 and picked[3].id == "d199" and picked[-1].id == "d103"


def test_select_done_without_completed_at_uses_created_at():
    assert [c.id for c in graph.select_cards([T("a", "done", completed=5), T("b", "done", created=9)])] == ["b", "a"]


def test_select_tolerates_missing_dates():
    assert len(graph.select_cards([T("a", "todo", created=None), T("b", "done", created=None),
                                   T("c", "todo", created=3)])) == 3


def test_levels_longest_path():
    assert graph.compute_levels(["a", "b", "c", "d"], {"c": ["a", "b"], "b": ["a"], "d": ["c"]}) == {
        "a": 0, "b": 1, "c": 2, "d": 3}


def test_levels_survive_a_cycle():
    levels = graph.compute_levels(["a", "b", "c"], {"a": ["b"], "b": ["a"], "c": ["b"]})
    assert set(levels) == {"a", "b", "c"} and all(0 <= v < 3 for v in levels.values())


@pytest.mark.parametrize("span,unit", [(0, "hour"), (48 * 3600, "hour"), (48 * 3600 + 1, "day"),
                                       (60 * 86400, "day"), (60 * 86400 + 1, "week")])
def test_period_unit(span, unit):
    assert graph.period_unit(1000, 1000 + span) == unit


def test_bucket_keys_are_local_and_week_starts_on_monday():
    ts = int(datetime(2026, 11, 7, 14, 30).timestamp())  # a Saturday
    assert graph.bucket_key(ts, "hour") == "2026-11-07T14"
    assert graph.bucket_key(ts, "day") == "2026-11-07"
    assert graph.bucket_key(ts, "week") == "w2026-11-02"


def test_bucket_labels_follow_the_language(pt_br):  # noqa: F811
    assert graph.bucket_label("2026-11-07T14", "hour") == "07/11 14h"
    assert graph.bucket_label("2026-11-07", "day") == "07/11"
    assert graph.bucket_label("w2026-11-02", "week") == "sem. 02/11"


def test_lane_order_by_open_cards_then_name_and_no_agent_last_on_ties():
    tasks = [T("1", "todo", who="zeta"), T("2", "ready", who="zeta"), T("3", "todo", who="ana"),
             T("4", "todo", who=None), T("5", "done", who="bia")]
    assert graph.lane_order(tasks) == ["zeta", "ana", "", "bia"]


# -- the graph of a real board --------------------------------------------------------------------
NOW = 1_794_130_000.0


@pytest.fixture(autouse=True)
def _fresh_cache():
    graph.clear_cache()
    yield
    graph.clear_cache()


@pytest.fixture
def board(kanban_home, tmp_path):
    from conftest import settings_for_test
    from ke import hermes_api

    with hermes_api.connect("default") as conn:
        yield SimpleNamespace(conn=conn, api=hermes_api, settings=settings_for_test(tmp_path, owner_ids={"owner": 111}))


def _set(b, tid, **cols):
    sql = ", ".join(f"{k} = ?" for k in cols)
    b.conn.execute(f"UPDATE tasks SET {sql} WHERE id = ?", (*cols.values(), tid))
    b.conn.commit()


def _map(b):
    data = graph.compute(b.api, b.settings, NOW, "default")
    return data, {n["id"]: n for n in data["nodes"]}


def _parked(b, title, body="", **kw):
    kw.setdefault("assignee", "builder")
    return create_task(b.conn, title=title, body=body, initial_status="blocked", created_by="director", **kw)


def test_graph_shape_levels_and_edges(board):
    a = create_task(board.conn, title="a", assignee="dev")
    b = create_task(board.conn, title="b", parents=[a])
    c = create_task(board.conn, title="c", parents=[b])
    data, nodes = _map(board)
    assert (nodes[a]["level"], nodes[b]["level"], nodes[c]["level"]) == (0, 1, 2)
    assert sorted((e["from"], e["to"]) for e in data["edges"]) == sorted([(a, b), (b, c)])
    assert data["total"] == data["shown"] == 3 and data["generated_at"] == int(NOW)
    assert data["board"] == "default" and data["board_name"]
    assert nodes[b]["assignee"] == "" and set(data["profiles"]) == {"dev", ""}


def test_cut_links_become_before_and_after_counts(board, monkeypatch):
    monkeypatch.setattr(graph, "MAX_CARDS", 2)
    top = create_task(board.conn, title="top", assignee="dev")
    mid = create_task(board.conn, title="mid", parents=[top])
    low = create_task(board.conn, title="low", parents=[mid])
    _set(board, top, status="done", completed_at=100)
    _set(board, mid, status="running")
    _set(board, low, status="blocked")
    data, nodes = _map(board)
    assert set(nodes) == {mid, low} and data["total"] == 3 and data["shown"] == 2
    assert nodes[mid]["before"] == 1 and nodes[mid]["after"] == 0
    assert data["edges"] == [{"from": mid, "to": low}]
    monkeypatch.setattr(graph, "MAX_CARDS", 1)
    _, nodes = _map(board)
    assert set(nodes) == {low} and nodes[low]["before"] == 1


def test_a_cut_child_counts_as_after(board, monkeypatch):
    monkeypatch.setattr(graph, "MAX_CARDS", 1)
    top = create_task(board.conn, title="top")
    low = create_task(board.conn, title="low", parents=[top])
    _set(board, top, status="blocked")
    _set(board, low, status="todo")
    assert _map(board)[1][top]["after"] == 1


def test_archived_links_are_not_counted(board):
    from hermes_cli import kanban_db as kb

    gone = create_task(board.conn, title="gone")
    kid = create_task(board.conn, title="kid", parents=[gone])
    assert kb.archive_task(board.conn, gone)
    data, nodes = _map(board)
    assert nodes[kid]["before"] == 0 and data["total"] == 1
    assert graph.card_detail("default", kid, board.api)["parents"] == []


def test_buckets_now_next_and_past_periods(board):
    ids = {s: create_task(board.conn, title=s) for s in ("running", "review", "blocked", "triage", "todo", "ready", "scheduled")}
    for status, tid in ids.items():
        _set(board, tid, status=status)
    d1 = create_task(board.conn, title="d1")
    d2 = create_task(board.conn, title="d2")
    first = int(datetime(2026, 11, 2, 10).timestamp())
    last = int(datetime(2026, 11, 5, 10).timestamp())
    _set(board, d1, status="done", completed_at=last)
    _set(board, d2, status="done", completed_at=first)
    data, nodes = _map(board)
    assert {nodes[ids[s]]["bucket"] for s in ("running", "review", "blocked", "triage")} == {"now"}
    assert {nodes[ids[s]]["bucket"] for s in ("todo", "ready", "scheduled")} == {"next"}
    assert [b["key"] for b in data["buckets"]] == ["2026-11-02", "2026-11-05"]
    assert nodes[d1]["bucket"] == "2026-11-05"


def test_no_done_means_no_buckets(board):
    create_task(board.conn, title="open")
    assert _map(board)[0]["buckets"] == []


def test_undated_done_gets_its_own_first_bucket(board):
    a = create_task(board.conn, title="a")
    b = create_task(board.conn, title="b")
    c = create_task(board.conn, title="c")
    _set(board, a, status="done", completed_at=int(NOW))
    _set(board, b, status="done", completed_at=int(NOW) - 3600)
    _set(board, c, status="done", completed_at=None, created_at=0)
    data, nodes = _map(board)
    assert nodes[c]["bucket"] == "undated"
    assert data["buckets"][0]["key"] == "undated" and len(data["buckets"]) == 3
    assert "T" in data["buckets"][1]["key"]  # one hour apart: the undated card did not stretch the period


def test_human_wait_needs_you(board):
    a = _parked(board, "a")
    _, nodes = _map(board)
    assert nodes[a]["needs_you"] is True and nodes[a]["covered"] is False


def test_a_covered_wait_does_not_need_you(board):
    wp = _parked(board, "wp")
    op = _parked(board, "op", body=f"Run the script and unblock {wp}.", assignee="default")
    _, nodes = _map(board)
    assert nodes[wp]["needs_you"] is False and nodes[wp]["covered"] is True
    assert nodes[op]["needs_you"] is True and nodes[op]["covered"] is False


def test_a_block_of_a_non_human_kind_does_not_need_you(board):
    from conftest import block_task
    from hermes_cli import kanban_db as kb

    tid = create_task(board.conn, title="x", assignee="dev")
    assert kb.claim_task(board.conn, tid) is not None
    assert block_task(board.conn, tid, reason="waiting", kind="transient")  # Hermes re-kinds "dependency" with no open parent to needs_input
    assert _map(board)[1][tid]["needs_you"] is False


def test_request_addressed_to_an_agent_is_not_needs_you(board, monkeypatch):
    from conftest import block_task
    from hermes_cli import kanban_db as kb

    monkeypatch.setattr(board.api, "profiles", lambda: ["diretor"])
    tid = create_task(board.conn, title="x", assignee="dev")
    assert kb.claim_task(board.conn, tid) is not None
    assert block_task(board.conn, tid, reason="Diretor, abra um FIX", kind="needs_input")
    assert _map(board)[1][tid]["needs_you"] is False


def test_title_keeps_role_words_and_loses_ids(board):
    tid = create_task(board.conn, title="OPERADOR/SPONSOR — t_abcd1234 ENV")
    title = _map(board)[1][tid]["title"]
    assert "OPERADOR/SPONSOR" in title and "t_abcd1234" not in title


def test_title_made_only_of_an_id_shows_the_id(board):
    tid = create_task(board.conn, title="t_abcd1234")
    assert _map(board)[1][tid]["title"] == tid


def test_cache_lasts_five_seconds_per_board(board):
    calls = []

    class Counting:
        def __getattr__(self, name):
            return getattr(board.api, name)

        def list_tasks(self, conn, status=None):
            if status is None:
                calls.append(1)
            return board.api.list_tasks(conn, status=status)

    create_task(board.conn, title="a")
    api = Counting()
    graph.graph(board.settings, NOW, "default", api)
    graph.graph(board.settings, NOW + 4.9, "default", api)
    assert len(calls) == 1
    graph.graph(board.settings, NOW + 5, "default", api)
    assert len(calls) == 2


def test_unknown_board_all_and_unknown_card_raise_lookup(board):
    for name in ("all", "nope"):
        with pytest.raises(LookupError):
            graph.graph(board.settings, NOW, name, board.api)
    with pytest.raises(LookupError):
        graph.card_detail("nope", "t_00000000", board.api)
    with pytest.raises(LookupError):
        graph.card_detail("default", "t_00000000", board.api)


def test_card_detail(board):
    top = create_task(board.conn, title="WP-1 — top")
    mid = create_task(board.conn, title="Middle card", body="First sentence here. Second one.", parents=[top], assignee="dev")
    low = create_task(board.conn, title="low", parents=[mid])
    d = graph.card_detail("default", mid, board.api)
    assert d["title"] == "Middle card" and d["summary"] == "First sentence here."
    assert d["assignee"] == "dev" and d["status"] == "todo"
    assert d["parents"] == [{"id": top, "short": "WP-1"}] and d["children"] == [{"id": low, "short": "low"}]
    assert graph.card_detail("default", top, board.api)["summary"] == ""
