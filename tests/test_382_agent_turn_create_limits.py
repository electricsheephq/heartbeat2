"""A turn Hermes starts itself creates wakes under a wake turn's per-turn and role-budget limits (#382)."""
import pytest

import test_375_agent_turn_gates as gates
from test_375_agent_turn_gates import AGENT, TURNS, handle, turn
from test_engine import engine, KEY

ROLE = {'action': 'create', 'note': 'Keep the notes tidy.', 'role': True, 'title': 'Notes',
        'trigger': {'kind': 'every', 'every': '2h'}, 'budget': {'turns_per_day': 50}}


PROMPTS = {'goal': gates.GOAL_PREFIXES[0] + '\nGoal: send the invoice',
           'heartbeat': gates.HB_PREFIX + ', fires every 30m]\nCheck the inbox.', 'display_kind': gates.NOTICE}


def create(e, n):
    return handle(e, {'action': 'create', 'note': f'Check item {n}.', 'trigger': {'kind': 'every', 'every': '2h'}})


@pytest.mark.parametrize('kind', TURNS)
def test_a_role_created_in_an_agent_turn_gets_the_default_budget(engine, kind):
    turn(engine, kind)
    result = handle(engine, ROLE)
    assert result.get('ok'), result
    budget = engine.store.get_wake(result['wake']['id']).budget_turns_per_day
    if kind == 'owner':
        assert budget == engine.policy.role_turns_per_day_max  # the owner's turn: only the profile maximum applies
    else:
        default = engine.policy.role_turns_per_day_default
        assert budget == default
        assert result['clamped']['budget.turns_per_day'] == f'50 → {default} (agent turn cannot raise budget)', result


@pytest.mark.parametrize('kind', TURNS)
def test_an_agent_turn_creates_at_most_two_wakes(engine, kind):
    turn(engine, kind)
    results = [create(engine, n) for n in range(3)]
    assert all(r.get('ok') for r in results[:2]), results
    if kind == 'owner':
        assert results[2].get('ok'), results[2]
    else:
        assert results[2].get('error') == 'rearm_child', results[2]
        assert len(engine.store.list_wakes(KEY)) == 2


@pytest.mark.parametrize('kind', AGENT)
def test_the_next_agent_turn_has_its_own_limit(engine, kind):
    turn(engine, kind)
    assert all(create(engine, n).get('ok') for n in range(2))
    assert create(engine, 2).get('error') == 'rearm_child'
    engine.intake.on_session_end(session_id='sid', turn_id=kind, completed=True)
    prompt = PROMPTS[kind]
    row = {'role': 'user', 'content': prompt, **({'display_kind': 'internal_notification'} if kind == 'display_kind' else {})}
    engine.intake.pre_llm_call(session_id='sid', turn_id=kind + '-2', user_message=prompt, conversation_history=[row],
                               platform='telegram')
    assert engine.intake.span_agent_turns.get('sid') == kind + '-2'
    assert create(engine, 9).get('ok')


def create_in(e, sid, n):
    return e.tool.handle({'action': 'create', 'note': f'Check item {n}.', 'trigger': {'kind': 'every', 'every': '2h'}},
                         session_id=sid)


def test_a_goal_turn_and_its_delegates_share_one_limit(engine):
    # Review: each delegate had a limit of its own, so one goal turn and three delegates created 8 wakes.
    gates.agent_turn(engine, 'goal')
    assert create_in(engine, 'sid', 0).get('ok')
    for child in ('c1', 'c2', 'c3'):
        engine.intake.subagent_start(parent_session_id='sid', child_session_id=child)
    assert create_in(engine, 'c1', 1).get('ok')
    assert create_in(engine, 'c2', 2).get('error') == 'rearm_child'
    assert create_in(engine, 'c3', 3).get('error') == 'rearm_child'
    assert create_in(engine, 'sid', 4).get('error') == 'rearm_child'
    assert len(engine.store.list_wakes(KEY)) == 2


def test_a_nested_delegate_shares_the_goal_turns_limit(engine):
    gates.agent_turn(engine, 'goal')
    engine.intake.subagent_start(parent_session_id='sid', child_session_id='child')
    engine.intake.subagent_start(parent_session_id='child', child_session_id='grandchild')
    assert create_in(engine, 'grandchild', 0).get('ok')
    assert create_in(engine, 'child', 1).get('ok')
    assert create_in(engine, 'grandchild', 2).get('error') == 'rearm_child'
    assert create_in(engine, 'sid', 3).get('error') == 'rearm_child'
    assert len(engine.store.list_wakes(KEY)) == 2


def test_compressing_the_parent_mid_turn_keeps_the_count(engine):
    # Review: compression moved the turn to a new session id, and the count with it was lost.
    gates.agent_turn(engine, 'goal')
    assert create_in(engine, 'sid', 0).get('ok')
    engine.intake.subagent_start(parent_session_id='sid', child_session_id='child')
    engine.compression_tip = lambda sid: 'sid2' if sid == 'sid' else sid
    assert create_in(engine, 'sid2', 1).get('ok')
    assert create_in(engine, 'sid2', 2).get('error') == 'rearm_child'
    assert create_in(engine, 'child', 3).get('error') == 'rearm_child'
    assert len(engine.store.list_wakes(KEY)) == 2


def test_a_delegate_that_outlives_its_parents_turn_still_charges_it(engine):
    gates.agent_turn(engine, 'goal')
    assert create_in(engine, 'sid', 0).get('ok')
    engine.intake.subagent_start(parent_session_id='sid', child_session_id='child')
    engine.intake.on_session_end(session_id='sid', turn_id='goal', completed=True)
    prompt = PROMPTS['goal']
    engine.intake.pre_llm_call(session_id='sid', turn_id='goal-2', user_message=prompt,
                               conversation_history=[{'role': 'user', 'content': prompt}], platform='telegram')
    assert create_in(engine, 'child', 1).get('ok')
    assert create_in(engine, 'child', 2).get('error') == 'rearm_child'
    # The parent's next agent turn has a fresh limit of its own.
    assert all(create_in(engine, 'sid', n).get('ok') for n in (3, 4))
    assert create_in(engine, 'sid', 5).get('error') == 'rearm_child'
    assert len(engine.store.list_wakes(KEY)) == 4


def test_a_delegate_the_owner_continues_is_not_held_to_the_old_agent_turn(engine):
    # Review (Codex): continuing a failed delegate reuses its session id; the owner's start must clear the agent record.
    from test_v0113 import owner_turn
    e = engine
    turn(e, 'goal')
    assert all(create(e, n).get('ok') for n in range(2))
    e.intake.subagent_start(parent_session_id='sid', child_session_id='child')
    assert create_in(e, 'child', 2).get('error') == 'rearm_child'
    e.intake.subagent_stopped(child_session_id='child', child_status='failed')  # not completed: the record stays
    e.intake.on_session_end(session_id='sid', turn_id='goal', completed=True)
    owner_turn(e, turn='owner')
    e.intake.subagent_start(parent_session_id='sid', child_session_id='child')  # the owner continues the delegate
    assert not e.intake.agent_turn('child')
    assert create_in(e, 'child', 3).get('ok')
