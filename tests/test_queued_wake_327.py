"""A wake Hermes accepted can wait behind other turns in a busy DM; it is not lost (#327)."""
import json

import pytest

from heartbeat2.poller import ACK_QUEUED_MAX_S, ACK_TIMEOUT_S
from test_engine import KEY, arm, end, engine, start
from test_shared_route_hold_227 import TOPIC, only_row, topic, topic_wake


def other_turn(e, tid, seconds):
    """Another queued message runs as its own turn in the same chat."""
    e.intake.pre_llm_call(session_id='sid', turn_id=tid, user_message='[board] card moved', platform='telegram')
    assert e.store.get_session(KEY).busy_since is not None
    while seconds > 0:
        step = min(seconds, 300)
        e.clock.advance(step)
        e.tick()
        seconds -= step
    e.intake.on_session_end(session_id='sid', turn_id=tid, completed=True, failed=False, interrupted=False)
    assert e.store.get_session(KEY).busy_since is None


def row(e, w):
    o, = e.store.list_occurrences(w.id)
    return o


def test_a_wake_queued_behind_long_turns_is_sent_once_and_settles(engine):
    e = engine
    w = arm(e, 'every')
    e.tick()
    assert (row(e, w).state, row(e, w).attempt, len(e.ctx.calls)) == ('claimed', 1, 1)
    for n in range(3):
        other_turn(e, f'other-{n}', ACK_TIMEOUT_S + 60)
        assert (row(e, w).state, row(e, w).attempt, len(e.ctx.calls)) == ('claimed', 1, 1)
    start(e)
    assert row(e, w).state == 'started'
    end(e)
    assert (row(e, w).state, row(e, w).attempt, row(e, w).outcome) == ('done', 1, 'no_change')
    assert not json.loads(e.store.get_meta('notice:' + KEY) or '[]')


def test_a_chat_that_goes_quiet_without_starting_the_wake_retries(engine):
    e = engine
    w = arm(e, 'every')
    e.tick()
    other_turn(e, 'other', ACK_TIMEOUT_S + 60)
    e.clock.advance(ACK_TIMEOUT_S - 1)
    e.tick()
    assert (row(e, w).attempt, len(e.ctx.calls)) == (1, 1)
    e.clock.advance(1)
    e.tick()
    assert (row(e, w).state, row(e, w).attempt, len(e.ctx.calls)) == ('claimed', 2, 2)


def test_an_idle_chat_keeps_the_plain_limit(engine):
    e = engine
    other_turn(e, 'before', 30)  # Activity before the claim buys no extra time.
    w = arm(e, 'every')
    e.tick()
    claimed = row(e, w).claimed_at
    assert claimed is not None
    e.clock.advance(ACK_TIMEOUT_S)
    e.tick()
    assert (row(e, w).attempt, len(e.ctx.calls)) == (2, 2)


@pytest.mark.parametrize('busy', [True, False], ids=['running', 'between-turns'])
def test_a_busy_chat_stretches_the_wait_only_up_to_the_cap(engine, busy):
    e = engine
    w = arm(e, 'every')
    e.tick()
    o = row(e, w)
    now = o.claimed_at + ACK_QUEUED_MAX_S - 1
    e.clock.advance(ACK_QUEUED_MAX_S - 1)
    session = e.store.get_session(KEY)
    assert e.store.cas_session(KEY, {'current_session_id': session.current_session_id}, last_activity_at=now,
                               busy_since=now if busy else None, busy_epoch=e.epoch if busy else None)
    e.acks()
    assert (row(e, w).state, row(e, w).attempt) == ('claimed', 1)
    e.clock.advance(1)
    e.acks()
    assert (row(e, w).state, row(e, w).error) == ('pending', 'ack_timeout')


def keep_active(e, key):
    session = e.store.get_session(key)
    assert e.store.cas_session(key, {'current_session_id': session.current_session_id},
                               last_activity_at=e.clock.now())


def test_a_lost_wake_gets_the_long_wait_once(engine):
    # Hermes lost the wake, and the DM never goes quiet.
    e = engine
    w = arm(e, 'every')
    e.tick()
    for attempt, wait in ((1, ACK_QUEUED_MAX_S), (2, ACK_TIMEOUT_S), (3, ACK_TIMEOUT_S)):
        assert (row(e, w).state, row(e, w).attempt) == ('claimed', attempt)
        e.clock.advance(wait - 1)
        keep_active(e, KEY)
        e.acks()
        assert (row(e, w).state, row(e, w).attempt) == ('claimed', attempt)
        e.clock.advance(1)
        e.tick()
    assert (row(e, w).state, row(e, w).error) == ('dead', 'ack_timeout')


def test_a_busy_topic_keeps_the_plain_limit(topic):
    e = topic
    w = topic_wake(e)
    e.tick()
    assert only_row(e, w).state == 'claimed'
    e.clock.advance(ACK_TIMEOUT_S)
    keep_active(e, TOPIC)
    e.acks()
    assert (only_row(e, w).state, only_row(e, w).error) == ('pending', 'ack_timeout')


def test_quiet_hours_that_begin_while_a_reminder_is_queued_hold_it(engine):
    # The owner sets quiet time after Hermes accepted a one-time reminder that is still queued.
    e = engine
    w = arm(e, 'at', creator='user')
    e.tick()
    other_turn(e, 'before', 2 * ACK_TIMEOUT_S)
    e.store.set_meta('quiet:' + KEY, json.dumps({'until': e.clock.now() + 3 * 3600}))
    start(e)  # Its turn starts before the next poll.
    assert e.intake.flights['sid'].invalid
    assert e.intake.transform_llm_output(response_text='Reminder text', session_id='sid', turn_id='turn') == '[SILENT]'
    e.intake.on_session_end(session_id='sid', turn_id='turn', completed=True, failed=False, interrupted=False)
    e.tick()
    assert (row(e, w).state, row(e, w).error, len(e.ctx.calls)) == ('pending', 'quiet_hours', 1)
    e.clock.advance(3 * 3600)
    e.tick()
    assert (row(e, w).state, len(e.ctx.calls)) == ('claimed', 2)
    # The DM is still busy after quiet time; the long wait was never used up, so this copy gets it.
    other_turn(e, 'after', 2 * ACK_TIMEOUT_S)
    assert (row(e, w).state, len(e.ctx.calls)) == ('claimed', 2)
    start(e)
    assert row(e, w).state == 'started'


@pytest.mark.parametrize('age', [ACK_TIMEOUT_S - 1, ACK_TIMEOUT_S + 1], ids=['before-the-limit', 'before-the-next-poll'])
@pytest.mark.parametrize('kind,creator', [('at', 'user'), ('every', 'user'), ('every', 'agent')])
def test_a_start_no_poll_kept_waiting_is_unchanged_in_quiet_hours(engine, kind, creator, age):
    # As before #327: one copy, one turn. Refusing it here would skip a recurring wake and run a task twice.
    e = engine
    w = arm(e, kind, creator=creator)
    e.tick()
    other_turn(e, 'before', ACK_TIMEOUT_S - 2)  # The last poll before the limit.
    e.store.set_meta('quiet:' + KEY, json.dumps({'until': e.clock.now() + 3 * 3600}))
    e.clock.advance(age - (ACK_TIMEOUT_S - 2))
    start(e)
    assert not e.intake.flights['sid'].invalid
    assert (row(e, w).state, row(e, w).force_silent) == ('started', False)
    end(e, 'progress')
    assert (row(e, w).state, row(e, w).attempt, len(e.ctx.calls)) == ('done', 1, 1)


def test_agent_work_queued_into_quiet_hours_runs_silently(engine):
    e = engine
    w = arm(e, 'every', creator='agent')
    e.tick()
    assert (row(e, w).state, row(e, w).force_silent) == ('claimed', False)
    other_turn(e, 'before', 2 * ACK_TIMEOUT_S)
    e.store.set_meta('quiet:' + KEY, json.dumps({'until': e.clock.now() + 8 * 3600}))
    start(e)
    assert end(e, 'progress', notify=True) == '[SILENT]'
    o = row(e, w)
    assert (o.state, o.attempt, o.force_silent, o.held_reason) == ('done', 1, True, 'message_held:quiet_hours')


def test_a_silent_agent_wake_keeps_waiting_in_quiet_hours(engine):
    # Agent recurring wakes run silently in quiet hours, so sending another copy is the #327 bug again.
    e = engine
    w = arm(e, 'every', creator='agent')
    e.store.set_meta('quiet:' + KEY, json.dumps({'until': e.clock.now() + 8 * 3600}))
    e.tick()
    o = row(e, w)
    assert (o.state, o.force_silent) == ('claimed', True)
    for n in range(3):
        other_turn(e, f'night-{n}', ACK_TIMEOUT_S + 60)
    assert (row(e, w).state, row(e, w).attempt, len(e.ctx.calls)) == ('claimed', 1, 1)
    start(e)
    assert end(e) == '[SILENT]'
    assert (row(e, w).state, row(e, w).attempt) == ('done', 1)
