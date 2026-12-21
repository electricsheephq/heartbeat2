"""Stall recovery restarts the scheduler once per stall, profile-wide, and tells the owner once (#385)."""
import pytest

from heartbeat2.intake import GOAL_PREFIXES, STALLED
from heartbeat2.model import Session
from test_engine import KEY, admit, engine

GOAL = GOAL_PREFIXES[0] + '\nGoal: ship the release'
OTHER = 'agent:telegram:dm:other'
POLLER_LATE = 'Some wakes were late / scheduler was stalled.'


def stall(e):
    e.store.set_meta('last_tick_at', str(e.clock.now() - 200))
    e.store.set_meta('last_tick_monotonic', str(e.clock.monotonic() - 200))
    restarts = []
    e.restart = lambda: restarts.append(True)
    return restarts


def goal_turn(e, sid='sid', turn_id='goal'):
    result = e.intake.pre_llm_call(session_id=sid, turn_id=turn_id, user_message=GOAL, platform='telegram',
                                   conversation_history=[{'role': 'user', 'content': GOAL}])
    e.intake.on_session_end(session_id=sid, turn_id=turn_id, completed=True)
    return (result or {}).get('context', '')


def owner_turn(e, mid='back', text="I'm back."):
    admit(e, mid=mid, text=text)
    result = e.intake.pre_llm_call(session_id='sid', turn_id=mid, user_message=text, platform='telegram',
                                   conversation_history=[{'role': 'user', 'content': text,
                                                          'platform_message_id': mid}])
    e.intake.on_session_end(session_id='sid', turn_id=mid, completed=True)
    return (result or {}).get('context', '')


def in_chat(e, key, sid):
    e.store.upsert_session(Session(key, 'telegram', 'dm', key.rsplit(':', 1)[1], sid, e.clock.now(),
                                   e.clock.now(), 'episode'))
    e.tool.session_key_fn = lambda: key


def test_two_chats_during_one_stall_restart_the_scheduler_once(engine):
    e = engine
    restarts = stall(e)
    assert 'scheduler was stalled' in owner_turn(e, mid='h1', text='hello')
    in_chat(e, OTHER, 'sid2')
    e.store.set_meta('human_context:' + OTHER, '1')   # the other chat's owner wrote too
    goal_turn(e, sid='sid2')
    assert restarts == [True]
    in_chat(e, KEY, 'sid')
    owner_turn(e, mid='h2', text='hello again')
    assert restarts == [True]


def test_a_goal_turn_with_no_owner_context_restarts_a_stalled_scheduler(engine):
    e = engine
    restarts = stall(e)
    assert not e.store.get_meta('human_context:' + KEY)
    assert 'stalled' not in goal_turn(e)
    assert restarts == [True]


@pytest.mark.parametrize('poller_noticed', [False, True], ids=['stall_only', 'poller_also_noticed'])
def test_the_owners_later_turn_shows_exactly_one_stall_line(engine, poller_noticed):
    e = engine
    admit(e, mid='early', text='hi')                    # owner context is pending while the goal turn runs
    restarts = stall(e)
    goal_turn(e)
    assert restarts == [True]
    if poller_noticed:                                  # the restarted thread found its wakes late
        e.notice(KEY, POLLER_LATE)
    context = owner_turn(e)
    assert context.count('scheduler was stalled') == 1
    assert 'stalled' not in owner_turn(e, mid='later', text='and again')


def test_the_owner_hears_of_the_stall_after_many_other_notices(engine):
    e = engine
    admit(e, mid='early', text='hi')
    stall(e)
    goal_turn(e)
    for i in range(25):
        e.notice(KEY, f'Other notice {i}.')
    context = owner_turn(e)
    assert context.count(STALLED) == 1
    assert 'Other notice 24.' in context
    assert 'stalled' not in owner_turn(e, mid='later', text='and again')


def test_a_healthy_scheduler_is_never_restarted(engine):
    e = engine
    e.store.set_meta('last_tick_at', str(e.clock.now() - 5))
    e.store.set_meta('last_tick_monotonic', str(e.clock.monotonic() - 5))
    restarts = []
    e.restart = lambda: restarts.append(True)
    goal_turn(e)
    context = owner_turn(e)
    in_chat(e, OTHER, 'sid2')
    goal_turn(e, sid='sid2')
    assert restarts == []
    assert 'stalled' not in context


def test_a_restart_that_never_ticks_is_tried_again_after_ten_minutes(engine):
    # Review: with one profile-wide stamp, a failed restart must not leave the scheduler stalled for good.
    e = engine
    restarts = stall(e)
    goal_turn(e, turn_id='g1')
    assert restarts == [True]
    e.clock.advance(300)
    e.store.set_meta('last_tick_monotonic', str(e.clock.monotonic() - 500))  # still stalled, same last tick
    goal_turn(e, turn_id='g2')
    assert restarts == [True]                    # too soon to try again
    e.clock.advance(301)
    e.store.set_meta('last_tick_monotonic', str(e.clock.monotonic() - 800))
    goal_turn(e, turn_id='g3')
    assert restarts == [True, True]


def test_the_restart_limit_belongs_to_the_process_not_the_shared_database(engine):
    # Review: an idle process that shares the profile's database must not hold back the live process's restart.
    e = engine
    restarts = stall(e)
    goal_turn(e, turn_id='g1')
    assert restarts == [True] and not e.store.get_meta('stall_restart_tick')
    del e.stall_restart  # another process: its own limit, same database
    goal_turn(e, turn_id='g2')
    assert restarts == [True, True]
