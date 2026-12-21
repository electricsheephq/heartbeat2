"""A turn Hermes starts itself never consumes or acknowledges the owner's held reports (#379)."""
from types import SimpleNamespace

import pytest

import json

from heartbeat2.intake import GOAL_PREFIXES, HB_PREFIX, ORIGIN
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


def bot_says(e, mid, text='Build finished.', origin_only=False):
    source = SimpleNamespace(platform=SimpleNamespace(value='telegram'), chat_type='dm', chat_id='unit',
                             message_id=mid, is_bot=True)
    e.intake.pre_gateway_dispatch(event=SimpleNamespace(internal=False, source=source, message_id=mid, text=text))
    if origin_only:  # A steer row that names the bot's message only in its ORIGIN header (#380).
        content = ORIGIN + '\n' + json.dumps({'platform': 'telegram', 'chat_id': 'unit', 'message_id': mid}) + '\n' + text
        row = {'role': 'user', 'content': content}
    else:
        content, row = text, {'role': 'user', 'content': text, 'platform_message_id': mid}
    return e.intake.pre_llm_call(session_id='sid', turn_id=mid, user_message=content, platform='telegram',
                                 conversation_history=[row])


@pytest.mark.parametrize('origin_only', [False, True], ids=['row_id', 'origin_only'])
def test_a_bot_turn_after_a_goal_turn_leaves_held_reports_for_the_owner(engine, origin_only):
    e = engine
    e.intake.gateway_platform_event(platform='telegram', event_type='reaction',
                                    payload={'chat_id': 'unit', 'message_id': 'r1', 'emoji': 'ok'})
    synthetic(e, GOAL)                                   # leaves the reaction's owner context in place
    e.intake.on_session_end(session_id='sid', turn_id='goal', completed=True)
    e.clock.advance(1)
    _, o = held_turn(e)                                  # a wake's report is held after the goal turn
    result = bot_says(e, 'bot1', origin_only=origin_only)
    assert OWNER_HEADER not in (result or {}).get('context', '')
    assert not e.store.get_meta('owner_report:sid')
    e.intake.on_session_end(session_id='sid', turn_id='bot1', completed=True)
    assert e.store.get_occurrence(o.wake_id, o.dedupe_key).held_reason == 'message_held:quiet_hours'
    e.clock.advance(1)
    admit(e, mid='back', text="I'm back.")
    result = e.intake.pre_llm_call(session_id='sid', turn_id='back', user_message="I'm back.", platform='telegram',
                                   conversation_history=[{'role': 'user', 'content': "I'm back.",
                                                          'platform_message_id': 'back'}])
    assert OWNER_HEADER in result['context'] and SUMMARY in result['context']
    e.intake.on_session_end(session_id='sid', turn_id='back', completed=True)
    assert e.store.get_occurrence(o.wake_id, o.dedupe_key).held_reason == 'reported:quiet_hours'


def test_a_goal_turn_restarts_a_stalled_scheduler_and_the_owner_still_hears_of_it(engine):
    e = engine
    admit(e, mid='back', text="I'm back.")              # the owner's signal sets the chat's owner context
    e.store.set_meta('last_tick_at', str(e.clock.now() - 200))
    e.store.set_meta('last_tick_monotonic', str(e.clock.monotonic() - 200))
    restarts = []
    e.restart = lambda: restarts.append(True)
    result = synthetic(e, GOAL)
    assert restarts == [True]
    assert 'stalled' not in (result or {}).get('context', '')
    e.intake.on_session_end(session_id='sid', turn_id='goal', completed=True)
    result = e.intake.pre_llm_call(session_id='sid', turn_id='back', user_message="I'm back.", platform='telegram',
                                   conversation_history=[{'role': 'user', 'content': "I'm back.",
                                                          'platform_message_id': 'back'}])
    assert restarts == [True]
    assert result['context'].count('scheduler was stalled') == 1
