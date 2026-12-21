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
