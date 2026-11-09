"""A block whose request opens by addressing another Hermes profile ("Diretor, abra um FIX…") asks that agent,
not the owner: it is not a human wait, even when Hermes parks it in triage for a block loop."""
from __future__ import annotations

import pytest

from conftest import block_task, create_task, settings_for_test

OWNER = 111

AGENT_ASK = (
    "Need: Diretor, abra um FIX no coletor: a tela tem 2 botões iguais.\n"
    "Why: a carga falha fechada e eu não posso mudar código.\n"
    'How to reply: responda "fix pronto" com o sha novo'
)


@pytest.fixture
def env(kanban_home, tmp_path):
    import types

    from ke import hermes_api

    settings = settings_for_test(tmp_path, owner_ids={"sponsor": OWNER})
    return types.SimpleNamespace(settings=settings, api=hermes_api, home=kanban_home)


def _profile(env, name):
    (env.home / "profiles" / name).mkdir(parents=True, exist_ok=True)


def _blocked(env, reason, times=1):
    from hermes_cli import kanban_db as kb

    with env.api.connect("default") as conn:
        tid = create_task(conn, title="coleta", assignee="devops")
        for i in range(times):
            if i:
                assert kb.unblock_task(conn, tid)
            assert kb.claim_task(conn, tid) is not None
            assert block_task(conn, tid, reason=reason, kind="needs_input")
        task = env.api.task(conn, tid)
        events = env.api.events(conn, tid)
    return task, events


def test_a_request_addressed_to_another_profile_is_not_a_human_wait(env):
    from ke.waits import addressed_agent, human_block

    _profile(env, "diretor")
    task, events = _blocked(env, AGENT_ASK)
    assert addressed_agent(AGENT_ASK, env.settings) == "diretor"
    assert human_block(task, events, env.settings) is None


def test_the_same_request_in_triage_for_a_block_loop_is_not_a_human_wait(env):
    from ke.waits import human_block

    _profile(env, "diretor")
    task, events = _blocked(env, AGENT_ASK, times=2)
    assert task.status == "triage"
    assert human_block(task, events, env.settings) is None


def test_a_name_that_is_no_profile_keeps_the_wait(env):
    from ke.waits import addressed_agent, human_block

    task, events = _blocked(env, AGENT_ASK)
    assert addressed_agent(AGENT_ASK, env.settings) is None
    assert human_block(task, events, env.settings) is not None


def test_a_request_addressed_to_the_owner_role_keeps_the_wait_even_if_a_profile_has_that_name(env):
    from ke.waits import addressed_agent, human_block

    _profile(env, "sponsor")
    reason = AGENT_ASK.replace("Diretor,", "Sponsor,")
    task, events = _blocked(env, reason)
    assert addressed_agent(reason, env.settings) is None
    assert human_block(task, events, env.settings) is not None


@pytest.mark.parametrize("reason", [
    "Diretor precisa revisar o PR",  # no vocative comma: a statement about the agent, not an address
    "Need: abra o app, diretor.\nWhy: x\nHow to reply: ok",
    "",
])
def test_only_an_opening_address_counts(env, reason):
    from ke.waits import addressed_agent

    _profile(env, "diretor")
    assert addressed_agent(reason, env.settings) is None


def test_an_unstructured_reason_and_an_at_mention_count(env):
    from ke.waits import addressed_agent

    _profile(env, "diretor")
    assert addressed_agent("@diretor: preciso do sha novo", env.settings) == "diretor"
    assert addressed_agent("DIRETOR, preciso do sha novo", env.settings) == "diretor"


def test_explain_says_whom_the_card_asks(env):
    from ke import conditions
    from ke.store import Store

    _profile(env, "diretor")
    task, _ = _blocked(env, AGENT_ASK)
    store = Store(env.settings.shared_state_dir / "state.db")
    try:
        with env.api.connect("default") as conn:
            cc = conditions.explain(conn, "default", task.id, store, 0.0, env.settings)
    finally:
        store.close()
    wait = next(c for c in cc.conditions if c.name == "wait")
    assert "diretor" in wait.text
