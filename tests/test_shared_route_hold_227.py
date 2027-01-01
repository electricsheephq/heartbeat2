"""Accepted gateway injections can wait for input in their own shared route."""
from dataclasses import replace
import json
from types import SimpleNamespace

import pytest

from heartbeat2 import commands, notifier, tool
from heartbeat2.model import Wake
from test_backend_wakes import arm_backend_wake, hosts
from test_engine import KEY, arm, end, engine, pending, start


TOPIC = 'agent:telegram:group:unit:topic:7'
OTHER_TOPIC = 'agent:telegram:group:unit:topic:8'
HOLD = 'held_awaiting_owner'
DEAD_NOTICE = 'never began: Hermes did not confirm its turn after three attempts'
WAIT_NOTICE = 'A wake is waiting for your next message in this chat; it runs right after.'


@pytest.fixture
def topic(engine, monkeypatch):
    chat = replace(engine.store.get_session(KEY), session_key=TOPIC, chat_type='group')
    engine.store.upsert_session(chat)
    engine.store.upsert_session(replace(chat, session_key=OTHER_TOPIC, current_session_id='other'))
    engine.policy = replace(engine.policy, dm_only=False)
    engine.tool.session_key_fn = lambda: TOPIC
    bindings = {'KEY': TOPIC, 'PLATFORM': 'telegram', 'CHAT_TYPE': 'group', 'CHAT_ID': 'unit', 'ID': 'sid'}
    env = lambda name: bindings.get(name.removeprefix('HERMES_SESSION_'), '')
    monkeypatch.setattr(tool, 'session_env', env)
    monkeypatch.setattr(commands, 'session_env', env)
    return engine


def write(e, key, mid):
    source = SimpleNamespace(platform=SimpleNamespace(value='telegram'), chat_type='group', chat_id='unit')
    event = SimpleNamespace(source=source, message_id=mid, text='Hello')
    gateway = SimpleNamespace(_session_key_for_source=lambda source: key)
    e.intake.pre_gateway_dispatch(event=event, gateway=gateway)
    assert e.store.get_session(key).last_human_at == e.clock.now()


def topic_wake(e, **fields):
    return e.store.create_wake(Wake(
        TOPIC, 'Check the task.', 'at', platform='telegram', chat_type='group', chat_id='unit',
        armed_session_id='sid', next_due_at=e.clock.now(), **fields
    ))


def only_row(e, w):
    row, = e.store.list_occurrences(w.id)
    return row


def inject_three(e, w, *, human_after_first=False, first_attempt=1):
    e.tick()
    o = only_row(e, w)
    for attempt in range(1, 4):
        assert (o.state, o.attempt) == ('claimed', first_attempt + attempt - 1)
        assert e.store.get_meta('accepted:' + o.id) == str(attempt)
        if attempt < 3:
            e.clock.advance(601)
            if attempt == 1 and human_after_first:
                write(e, TOPIC, 'first-reply')
            e.tick()
            o = only_row(e, w)
    return o


def notices(e, key):
    return [DEAD_NOTICE if DEAD_NOTICE in line else line for line in json.loads(e.store.get_meta('notice:' + key) or '[]')]


@pytest.mark.parametrize('site', ['acks', 'claim_barrier'])
def test_shared_route_holds_then_starts_after_its_own_human_turn(topic, monkeypatch, site):
    e = topic
    w = topic_wake(e)
    first_accept = e.clock.now()
    o = inject_three(e, w, human_after_first=True)
    last_claim = o.claimed_at
    assert e.store.update_occurrence(w.id, o.dedupe_key, 'claimed', attempt=o.attempt, held_matches=2)

    def pulse(args):
        return commands.handle(args, SimpleNamespace(get_engine=lambda: e))

    if site == 'acks':
        write(e, TOPIC, 'same-time')
    e.clock.advance(601)
    if site == 'claim_barrier':
        # Startup can refund an unstarted claim without resetting its accepted count.
        assert e.refund_claimed(o, 'restart_refund')
        preview = pulse('test ' + w.id)
        e.dispatch(only_row(e, w))
    else:
        e.acks()

    o = only_row(e, w)
    assert (o.state, o.error, o.attempt) == ('pending', HOLD, 3)
    if site == 'claim_barrier':
        assert '(held; it would wait)' in preview
    assert e.store.get_meta('first_accepted_at:' + o.id) == str(first_accept)
    stamp = e.store.get_meta('held_since:' + o.id)
    assert float(stamp) == o.held_since == (last_claim if site == 'acks' else e.clock.now())
    assert o.claimed_at is None and o.epoch is None and o.pid is None
    note, = notices(e, TOPIC)
    assert note == WAIT_NOTICE
    assert e.store.get_wake(w.id).error_streak == 0
    for args in ('status', 'list', 'why ' + w.id):
        assert 'held: waiting for your next message in this chat' in pulse(args)

    if site == 'claim_barrier':
        write(e, TOPIC, 'same-time')
    e.tick()
    e.clock.advance(601)
    write(e, OTHER_TOPIC, 'other-topic')
    e.tick()
    assert len(e.ctx.calls) == 3 and only_row(e, w).attempt == 3
    assert e.store.get_meta('held_since:' + o.id) == stamp
    assert notices(e, TOPIC) == [note] and not notices(e, OTHER_TOPIC)

    write(e, TOPIC, 'this-topic')
    e.intake.pre_llm_call(session_id='sid', turn_id='human', user_message='Hello', platform='telegram')
    e.tick()
    assert len(e.ctx.calls) == 3 and only_row(e, w).error == 'busy'
    assert e.store.get_meta('accepted:' + o.id) == '3'
    e.intake.on_session_end(session_id='sid', turn_id='human', completed=True)
    assert 'Would run now: yes' in pulse('test ' + w.id)
    assert e.store.get_meta('accepted:' + o.id) == '3'

    inject = e.ctx.inject_message

    def check_reset(text, *, session_key):
        assert session_key == TOPIC
        assert e.store.get_meta('accepted:' + o.id) == '0'
        assert not e.store.get_meta('first_accepted_at:' + o.id)
        assert not e.store.get_meta('held_since:' + o.id)
        return inject(text, session_key=session_key)

    monkeypatch.setattr(e.ctx, 'inject_message', check_reset)
    e.tick()
    assert len(e.ctx.calls) == 4 and only_row(e, w).state == 'claimed'
    assert 'waiting for a message in this chat; 2 matches merged.' in e.ctx.calls[-1][0]
    assert e.store.get_meta('accepted:' + o.id) == '1'
    assert float(e.store.get_meta('first_accepted_at:' + o.id)) == e.clock.now()
    start(e)
    assert only_row(e, w).state == 'started'
    end(e)
    assert only_row(e, w).state == 'done'


def test_dm_keeps_the_ack_timeout_cap(engine):
    w = arm(engine)
    o = inject_three(engine, w)
    engine.clock.advance(601)
    engine.acks()
    assert (only_row(engine, w).state, only_row(engine, w).error) == ('dead', 'ack_timeout')
    assert notices(engine, KEY) == [DEAD_NOTICE]
    assert not engine.store.get_meta('held_since:' + o.id)
    assert engine.store.get_meta('first_accepted_at:' + o.id) is None


def test_dm_pending_at_the_cap_dies_at_the_claim_barrier(engine):
    w = arm(engine)
    o = pending(engine, w)
    engine.store.set_meta('accepted:' + o.id, '3')
    engine.dispatch(o)
    assert (only_row(engine, w).state, only_row(engine, w).error) == ('dead', 'ack_timeout')
    assert notices(engine, KEY) == [DEAD_NOTICE] and not engine.ctx.calls


def test_topic_releases_immediately_if_the_owner_wrote_after_the_last_claim(topic):
    w = topic_wake(topic)
    o = inject_three(topic, w)
    topic.clock.advance(1)
    write(topic, TOPIC, 'before-timeout')
    topic.clock.advance(600)
    topic.acks()
    assert (only_row(topic, w).state, only_row(topic, w).error) == ('pending', HOLD)
    assert not notices(topic, TOPIC)
    topic.tick()
    assert (only_row(topic, w).state, only_row(topic, w).attempt) == ('claimed', 4)
    assert topic.store.get_meta('accepted:' + o.id) == '1'
    assert topic.store.get_meta('owner_holds:' + o.id) == '1'
    assert len(topic.ctx.calls) == 4 and not notices(topic, TOPIC)


@pytest.mark.parametrize('site', ['acks', 'claim_barrier'])
def test_topic_dies_at_the_second_cap_after_release(topic, site):
    w = topic_wake(topic)
    inject_three(topic, w)
    topic.clock.advance(601)
    topic.acks()
    assert only_row(topic, w).error == HOLD
    topic.clock.advance(1)
    write(topic, TOPIC, 'release')
    o = inject_three(topic, w, first_attempt=4)
    topic.clock.advance(601)
    if site == 'claim_barrier':
        assert topic.refund_claimed(o, 'restart_refund')
        topic.dispatch(only_row(topic, w))
    else:
        topic.acks()
    assert (only_row(topic, w).state, only_row(topic, w).error) == ('dead', 'ack_timeout')
    assert notices(topic, TOPIC) == [WAIT_NOTICE, DEAD_NOTICE]
    assert topic.store.get_meta('owner_holds:' + o.id) == '1'
    wake = topic.store.get_wake(w.id)
    assert (wake.status, wake.error_streak) == ('failed', 1)


def test_legacy_topic_accepts_without_a_first_stamp_still_end_at_the_cap(topic):
    w = topic_wake(topic)
    o = pending(topic, w)
    topic.store.set_meta('accepted:' + o.id, '2')
    topic.dispatch(o)
    assert only_row(topic, w).state == 'claimed'
    assert topic.store.get_meta('accepted:' + o.id) == '3'
    assert topic.store.get_meta('first_accepted_at:' + o.id) is None
    topic.clock.advance(601)
    topic.acks()
    assert (only_row(topic, w).state, only_row(topic, w).error) == ('dead', 'ack_timeout')
    assert notices(topic, TOPIC) == [DEAD_NOTICE]
    assert not topic.store.get_meta('held_since:' + o.id)


def test_empty_chat_type_uses_the_existing_ack_timeout_cap(topic):
    assert topic.store.cas_session(TOPIC, {'chat_type': 'group'}, chat_type='')
    w = topic_wake(topic)
    o = inject_three(topic, w)
    topic.clock.advance(601)
    topic.acks()
    assert (only_row(topic, w).state, only_row(topic, w).error) == ('dead', 'ack_timeout')
    assert notices(topic, TOPIC) == [DEAD_NOTICE]
    assert topic.store.get_meta('first_accepted_at:' + o.id) is None


def test_backend_keeps_its_accepted_app_closed_hold(hosts, monkeypatch):
    _, backend = hosts
    wid = arm_backend_wake(backend, monkeypatch)
    w = backend.store.get_wake(wid)
    backend.clock.advance(61)
    backend.tick()
    for _ in range(3):
        backend.clock.advance(601)
        backend.tick()
    o = only_row(backend, w)
    assert (o.state, o.error, o.attempt) == ('claimed', 'app_closed', 1)
    assert len(backend.ctx.calls) == 1 and not notices(backend, w.session_key)
    assert backend.store.get_meta('held_since:' + o.id)
    assert backend.store.get_meta('accepted:' + o.id) == '1'
    assert backend.store.get_meta('first_accepted_at:' + o.id) is None


def test_messaging_hold_stays_out_of_closed_window_notices(topic, monkeypatch):
    e = topic
    e.policy = replace(e.policy, notify_via='fixture:owner')
    w = topic_wake(e)
    o = inject_three(e, w)
    e.clock.advance(601)
    e.acks()
    assert only_row(e, w).error == HOLD
    assert notifier.held_wakes(e, TOPIC) == [] and not notifier.stamped(e, TOPIC)
    stamp = e.store.get_meta('held_since:' + o.id)
    requests = []
    monkeypatch.setattr(notifier, 'notifier_for', lambda engine: requests.append(engine))
    # Cleanup of an old notification episode must leave the messaging hold intact.
    e.store.set_meta(notifier.EPISODE_PREFIX + TOPIC, '{}')
    e.clock.advance(notifier.NOTIFY_AFTER_S + 1)
    e.notifications.tick(e)
    assert not requests and e.notifications.job is None
    assert e.store.get_meta(notifier.EPISODE_PREFIX + TOPIC) is None
    assert e.store.get_meta('held_since:' + o.id) == stamp


def test_held_wake_expires_via_pending_expiry(topic):
    e = topic
    w = topic_wake(e, expires_at=e.clock.now() + 2000, creator='agent')
    inject_three(e, w)
    e.clock.advance(601)
    e.acks()
    assert (only_row(e, w).state, only_row(e, w).error) == ('pending', HOLD)
    e.clock.advance(198)
    e.tick()
    assert (only_row(e, w).state, only_row(e, w).error) == ('superseded', 'expired_held')
    assert e.store.get_wake(w.id).status == 'expired'
    assert len(e.ctx.calls) == 3
