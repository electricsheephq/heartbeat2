"""A turn Hermes starts itself never consumes or acknowledges the owner's held reports (#379)."""
import pytest

from heartbeat2.intake import GOAL_PREFIXES, HB_PREFIX
from test_engine import KEY, admit, engine
from test_v037 import OWNER_HEADER, SUMMARY, held_turn

GOAL = GOAL_PREFIXES[0] + '\nGoal: ship the release'
HEARTBEAT = HB_PREFIX + ', fires every 30m]\nCheck the build.'


def synthetic(e, prompt, turn_id='goal', **row):
    return e.intake.pre_llm_call(session_id='sid', turn_id=turn_id, user_message=prompt, platform='telegram',
                                 conversation_history=[{'role': 'user', 'content': prompt, **row}])


@pytest.mark.parametrize('prompt,row', [(GOAL, {}), (HEARTBEAT, {}),
                                         ('Background task finished.', {'display_kind': 'internal_notification'})])
def test_a_synthetic_turn_after_a_queued_owner_message_leaves_held_reports(engine, prompt, row):
    e = engine
    _, o = held_turn(e)
    e.clock.advance(1)
    admit(e, mid='back', text="I'm back.")            # queued while the agent is busy
    result = synthetic(e, prompt, **row)               # Hermes runs its own turn first
    assert OWNER_HEADER not in (result or {}).get('context', '')
    assert not e.store.get_meta('owner_report:sid')
    e.intake.on_session_end(session_id='sid', turn_id='goal', completed=True)
    assert e.store.held_reports(KEY) == [e.store.get_occurrence(o.wake_id, o.dedupe_key)]
    assert e.store.get_occurrence(o.wake_id, o.dedupe_key).held_reason == 'message_held:quiet_hours'


def test_the_owners_own_turn_then_receives_them(engine):
    e = engine
    _, o = held_turn(e)
    e.clock.advance(1)
    admit(e, mid='back', text="I'm back.")
    synthetic(e, GOAL)
    e.intake.on_session_end(session_id='sid', turn_id='goal', completed=True)
    result = e.intake.pre_llm_call(session_id='sid', turn_id='back', user_message="I'm back.", platform='telegram',
                                   conversation_history=[{'role': 'user', 'content': "I'm back.",
                                                          'platform_message_id': 'back'}])
    assert OWNER_HEADER in result['context'] and SUMMARY in result['context']
    e.intake.on_session_end(session_id='sid', turn_id='back', completed=True)
    assert not e.store.held_reports(KEY)
    assert e.store.get_occurrence(o.wake_id, o.dedupe_key).held_reason == 'reported:quiet_hours'
