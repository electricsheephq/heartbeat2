"""A turn Hermes starts itself never carries owner evidence, even right after a queued owner message (#373)."""
import pytest

from heartbeat2.intake import GOAL_PREFIXES, HB_PREFIX
from test_engine import engine, admit
from test_v0113 import owner_turn, create, flag

BLOCKER = '[Checking the blocker on your paused goal]\nGoal: send the invoice'
ASK = 'Remind me to send the invoice.'


def synthetic_turn(e, prompt, turn='goal'):
    e.intake.pre_llm_call(session_id='sid', turn_id=turn, user_message=prompt,
                          conversation_history=[{'role': 'user', 'content': prompt}], platform='telegram')


@pytest.mark.parametrize('prompt', [GOAL_PREFIXES[0], BLOCKER, HB_PREFIX + ', fires every 30m]\nCheck.'])
def test_a_synthetic_turn_after_a_queued_owner_message_is_not_an_owner_turn(engine, prompt):
    admit(engine, mid='q1', text=ASK)                 # queued while the agent is busy
    synthetic_turn(engine, prompt)                    # Hermes runs its own turn first
    w, result = create(engine)
    assert flag(w) is False and result['owner_asked_ignored'] == 'not_owner_turn'


def test_the_owners_own_turn_still_counts(engine):
    owner_turn(engine)
    w, result = create(engine)
    assert flag(w) is True and 'owner_asked_ignored' not in result


def test_the_queued_owner_message_still_counts_in_its_own_turn(engine):
    admit(engine, mid='q1', text=ASK)
    synthetic_turn(engine, GOAL_PREFIXES[0])
    engine.intake.pre_llm_call(session_id='sid', turn_id='owner', user_message=ASK, platform='telegram',
                               conversation_history=[{'role': 'user', 'content': ASK, 'platform_message_id': 'q1'}])
    w, result = create(engine)
    assert flag(w) is True and 'owner_asked_ignored' not in result
