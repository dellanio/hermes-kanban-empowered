"""Gate guard: a card with a ``Gate: required`` line needs a passing gate record for its current SHA.

The record lives at ``<git-common-dir>/kanban-gate/<sha>.json`` (written by the project's gate script).
``kanban_request_review`` without it is vetoed; ``kanban_complete`` by the implementer is allowed past the review
chain only when the card says ``auto allowed`` and the record says ``decision: auto``.
"""
import json
import subprocess

import pytest
from conftest import settings_for_test
from test_waits import pt_br  # noqa: F401 (pt_br is a fixture)

from ke import gate
from ke.worker_guard import pre_tool_call

FT = "Faça X.\nRevisões: verificador → devops.\nGate: obrigatório; auto permitido.\n"
REQ = "Faça X.\nRevisões: verificador.\nGate: obrigatório.\n"


@pytest.fixture
def S(tmp_path):
    return lambda **kw: settings_for_test(tmp_path, **kw)


def _ctx(body, profile):
    return lambda args: (body, profile)


def _rec(**kw):
    base = {"sha": "abc", "status": "pass", "decision": "reviewer"}
    base.update(kw)
    return lambda args: base


def test_parse_gate_line():
    assert gate.parse(REQ) == (True, False)
    assert gate.parse(FT) == (True, True)
    assert gate.parse("Gate: required; auto allowed") == (True, True)
    assert gate.parse("Gate: nenhum.") == (False, False)
    assert gate.parse("sem linha") == (False, False)
    assert gate.parse(None) == (False, False)


def test_request_review_without_record_is_vetoed(S):
    r = pre_tool_call("kanban_request_review", {"summary": "pronto"}, settings=S(enforce_gate=True),
                      task_context=_ctx(REQ, "builder"), gate_record=lambda args: None)
    assert r["action"] == "block"
    assert "gate" in r["message"].lower()


def test_request_review_with_red_record_is_vetoed_and_names_the_reason(S):
    r = pre_tool_call("kanban_request_review", {}, settings=S(enforce_gate=True), task_context=_ctx(REQ, "builder"),
                      gate_record=_rec(status="fail", reasons=["lint falhou (rc 1)"]))
    assert r["action"] == "block"
    assert "lint falhou" in r["message"]


@pytest.mark.parametrize("status", ["pass", "vazio"])
def test_request_review_with_green_record_passes(S, status):
    assert pre_tool_call("kanban_request_review", {}, settings=S(enforce_gate=True), task_context=_ctx(REQ, "builder"),
                         gate_record=_rec(status=status)) is None


def test_reviewer_handing_on_is_not_gated(S):
    # middle reviewers use request_changes; a reviewer in the chain calling request_review is not the implementer
    assert pre_tool_call("kanban_request_review", {}, settings=S(enforce_gate=True),
                         task_context=_ctx(REQ, "verificador"), gate_record=lambda args: None) is None


def test_cards_without_gate_line_and_setting_off_pass(S):
    assert pre_tool_call("kanban_request_review", {}, settings=S(enforce_gate=True),
                         task_context=_ctx("Revisões: verificador.\n", "builder"), gate_record=lambda a: None) is None
    assert pre_tool_call("kanban_request_review", {}, settings=S(), task_context=_ctx(REQ, "builder"),
                         gate_record=lambda a: None) is None


def test_auto_decision_lets_the_implementer_complete_past_the_chain(S):
    s = S(enforce_gate=True, enforce_review_chain=True)
    assert pre_tool_call("kanban_complete", {}, settings=s, task_context=_ctx(FT, "builder"),
                         gate_record=_rec(decision="auto")) is None


def test_auto_needs_card_permission_and_green_record(S):
    s = S(enforce_gate=True, enforce_review_chain=True)
    for body, rec in ((REQ, _rec(decision="auto")), (FT, _rec(decision="reviewer")),
                      (FT, _rec(decision="auto", status="fail")), (FT, lambda a: None)):
        r = pre_tool_call("kanban_complete", {}, settings=s, task_context=_ctx(body, "builder"), gate_record=rec)
        assert r and r["action"] == "block", (body, rec(None))


def test_gate_never_raises(S):
    def boom(args):
        raise RuntimeError("git missing")
    s = S(enforce_gate=True, enforce_review_chain=True)
    assert pre_tool_call("kanban_request_review", {}, settings=s, task_context=_ctx(REQ, "builder"), gate_record=boom) is None
    r = pre_tool_call("kanban_complete", {}, settings=s, task_context=_ctx(FT, "builder"), gate_record=boom)
    assert r["action"] == "block"  # the review chain still applies; only the auto shortcut is lost


def test_message_follows_the_language(S, pt_br):  # noqa: F811
    r = pre_tool_call("kanban_request_review", {}, settings=S(enforce_gate=True), task_context=_ctx(REQ, "builder"),
                      gate_record=lambda a: None)
    assert r["message"].startswith("kanban-empowered: este card exige gate")


def test_setting_parses_from_config():
    from ke.settings import Settings
    assert Settings.from_mapping({}).enforce_gate is False
    assert Settings.from_mapping({"guards": {"gate": True}}).enforce_gate is True


def _git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True).stdout.strip()


def test_record_reads_the_current_sha_and_refuses_dirty_or_stale(tmp_path):
    repo = tmp_path / "r"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "t@t")
    _git(repo, "config", "user.name", "t")
    (repo / "a.txt").write_text("1", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "a")
    sha = _git(repo, "rev-parse", "HEAD")
    assert gate.record(repo) is None
    d = repo / ".git" / "kanban-gate"
    d.mkdir()
    (d / f"{sha}.json").write_text(json.dumps({"sha": sha, "status": "pass", "decision": "auto"}), encoding="utf-8")
    assert gate.record(repo)["decision"] == "auto"
    (repo / "a.txt").write_text("2", encoding="utf-8")  # uncommitted change: the record no longer describes the tree
    assert gate.record(repo) is None
    _git(repo, "commit", "-qam", "b")  # new SHA without a record
    assert gate.record(repo) is None
    assert gate.record(tmp_path / "missing") is None


def test_git_never_inherits_the_callers_stdin(tmp_path, monkeypatch):
    """Inside a Hermes managed worker on Windows the inherited stdin is the worker's control pipe: git hangs on
    it, the 20 s timeout kills only the wrapper and ``subprocess.run`` then waits forever, so the ``pre_tool_call``
    hook never returns and every later tool call of the worker is refused. Seen on a real card, 2026-11-24."""
    seen = {}

    def fake_run(cmd, **kw):
        seen.update(kw)
        return subprocess.CompletedProcess(cmd, 0, stdout="x\n", stderr="")

    monkeypatch.setattr(gate.subprocess, "run", fake_run)
    assert gate._git(tmp_path, "rev-parse", "HEAD") == "x\n"
    assert seen.get("stdin") is subprocess.DEVNULL
