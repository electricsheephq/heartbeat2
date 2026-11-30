"""Provider holds through the real poller and intake, with synthetic turns."""
from dataclasses import replace
from datetime import datetime, timezone
import json

import pytest

from heartbeat2 import commands
from heartbeat2.model import Session, Wake
from heartbeat2.store import FAILURE_NOTICE_PREFIX
from test_app_sessions import bind
from test_backend_wakes import CHAT, arm_backend_wake, hosts
from test_commands import runtime
from test_engine import KEY, admit, arm, engine, session, start


def health(e):
    return json.loads(e.store.get_meta('provider_health') or '{}')


def fail(e, reason='quota', *, sid='sid', turn='turn'):
    e.intake.api_request_error(session_id=sid, turn_id=turn, reason=reason)
    e.intake.on_session_end(session_id=sid, turn_id=turn, failed=True)


def recover(e):
    e.intake.post_api_request(session_id='human-sid', turn_id='human-turn')


def queued_notices(e, key=KEY):
    return json.loads(e.store.get_meta('notice:' + key) or '[]')


def test_owner_reminder_bypasses_hold_without_taking_trial(runtime):
    e = runtime.get_engine()
    e.provider_failure('quota')
    reminder = arm(e, creator='user', title='Water the plants')
    agent = arm(e, 'every')
    e.tick()
    assert len(e.ctx.calls) == 1
    assert reminder.id in e.ctx.calls[0][0]
    held, = e.store.list_occurrences(agent.id)
    assert (held.state, held.error) == ('pending', 'provider_unavailable')
    assert 'trial' not in health(e)
    status = commands.handle('status', runtime)
    assert 'one-time reminders you asked for and urgent wakes (not roles) still get one try each' in status


def test_exempt_failure_during_hold_keeps_step_and_notifies_once(engine):
    e = engine
    e.clock.wall = datetime(2026, 11, 30, 9, tzinfo=timezone.utc).timestamp()
    reminder = arm(e, owner_requested=True, title='Water the plants')
    e.provider_failure('quota')
    before = health(e)
    e.tick()
    assert e.ctx.calls
    start(e)
    fail(e)
    assert {k: health(e)[k] for k in ('step', 'until')} == {k: before[k] for k in ('step', 'until')}
    assert e.store.get_wake(reminder.id).status == 'failed'
    assert queued_notices(e) == []
    recover(e)
    expected = f"A wake ({reminder.id}: Water the plants, due Mon 30 Nov 09:00) couldn't run while the model provider was unavailable."
    assert queued_notices(e) == [expected]
    admit(e)
    turn = e.intake.pre_llm_call(session_id='sid', turn_id='owner', user_message='hello', platform='telegram')
    assert turn['context'].splitlines().count(expected) == 1
    assert queued_notices(e) == []
    recover(e)
    assert queued_notices(e) == []
    assert len(e.ctx.calls) == 1


def test_urgent_recurring_wake_gets_one_attempt_during_hold(engine):
    e = engine
    e.policy = replace(e.policy, wake_spacing_minutes=0)
    e.provider_failure('quota')
    urgent = arm(e, 'every', urgent=True)
    e.tick()
    assert len(e.ctx.calls) == 1 and 'trial' not in health(e)
    start(e)
    fail(e)
    e.clock.advance(e.store.get_wake(urgent.id).next_due_at - e.clock.now())
    e.tick()
    assert len(e.ctx.calls) == 2
    claimed, = e.store.list_occurrences(urgent.id, state='claimed')
    assert health(e)['trial'] == claimed.id
    start(e)
    fail(e)
    assert (health(e)['step'], health(e)['until'] - e.clock.now()) == (1, 3600)


def test_urgent_only_wake_trials_after_its_hold_expires_and_recovers(engine):
    e = engine
    e.policy = replace(e.policy, wake_spacing_minutes=0, min_interval_minutes=10)
    urgent = arm(e, 'every', urgent=True, creator='user', base_interval_s=600, eff_interval_s=600)
    e.tick()
    start(e)
    fail(e)
    until = health(e)['until']
    e.clock.advance(e.store.get_wake(urgent.id).next_due_at - e.clock.now())
    assert e.clock.now() < until
    e.tick()
    pending, = e.store.list_occurrences(urgent.id, state='pending')
    assert pending.error == 'provider_unavailable' and len(e.ctx.calls) == 1
    e.clock.advance(until - e.clock.now())
    e.tick()
    assert len(e.ctx.calls) == 2
    assert health(e)['trial'] == pending.id
    start(e)
    assert e.store.get_occurrence(urgent.id, pending.dedupe_key).state == 'started'
    e.intake.post_api_request(session_id='sid', turn_id='turn')
    assert not health(e)


def test_urgent_hourly_wake_records_only_the_early_provider_miss(engine):
    e = engine
    e.policy = replace(e.policy, wake_spacing_minutes=0)
    urgent = arm(e, 'every', urgent=True, title='Hourly check')
    e.provider_failure('quota')
    for index in range(3):
        e.tick()
        assert len(e.ctx.calls) == index + 1
        claimed, = e.store.list_occurrences(urgent.id, state='claimed')
        assert health(e).get('trial') == (claimed.id if index else None)
        start(e)
        fail(e)
        wake = e.store.get_wake(urgent.id)
        e.clock.advance(max(wake.next_due_at, health(e)['until']) - e.clock.now())

    recover(e)
    notice, = queued_notices(e)
    line, = notice.splitlines()
    assert f'{urgent.id}: Hourly check' in line


def test_roles_stay_held_even_if_flagged_urgent(engine):
    e = engine
    e.provider_failure('quota')
    role = arm(e, 'every', urgent=True, role=True)
    e.tick()
    occurrence, = e.store.list_occurrences(role.id)
    assert (occurrence.state, occurrence.error) == ('pending', 'provider_unavailable')
    assert not e.ctx.calls


@pytest.mark.parametrize('reason,delays', [
    ('quota', (900, 3600, 3600)), ('billing', (900, 3600, 3600)),
    ('server_error', (300, 900, 3600, 14400)),
])
def test_provider_ladder_uses_trial_failures(engine, reason, delays):
    e = engine
    e.policy = replace(e.policy, wake_spacing_minutes=0)
    for step, delay in enumerate(delays):
        trial = arm(e)
        e.tick()
        if step:
            assert health(e)['trial'].startswith(trial.id + '/')
        start(e)
        fail(e, reason)
        assert health(e)['step'] == min(step, 1 if reason in {'quota', 'billing'} else 3)
        assert health(e)['until'] - e.clock.now() == delay
        e.clock.advance(delay)


def test_owner_failure_starts_hold_and_gets_recovery_notice(engine):
    e = engine
    reminder = arm(e, creator='user')
    e.tick()
    start(e)
    fail(e, 'server_error')
    assert health(e)['step'] == 0 and health(e)['until'] == e.clock.now() + 300
    recover(e)
    notice, = queued_notices(e)
    assert reminder.id in notice


def test_recovery_before_exempt_settlement_queues_miss_without_reopening_hold(engine, monkeypatch):
    e = engine
    other_key = 'agent:telegram:dm:other'
    e.store.upsert_session(Session(other_key, 'telegram', 'dm', 'other', 'other-sid'))
    reminder = arm(e, creator='user')
    e.tick()
    start(e)
    e.intake.api_request_error(session_id='sid', turn_id='turn', reason='quota')
    assert health(e)['class'] == 'quota'
    with monkeypatch.context() as other:
        other.setattr(e.tool, 'session_key_fn', lambda: other_key)
        e.intake.pre_llm_call(session_id='other-sid', turn_id='owner', user_message='hello', platform='telegram')
        assert e.intake.bindings['other-sid'] == other_key
        e.intake.post_api_request(session_id='other-sid', turn_id='owner')
    assert not health(e) and queued_notices(e) == []

    e.intake.on_session_end(session_id='sid', turn_id='turn', failed=True)
    occurrence, = e.store.list_occurrences(reminder.id)
    assert (occurrence.state, occurrence.error) == ('interrupted', 'provider_error:quota')
    assert not health(e)
    queued = queued_notices(e)
    notice, = queued
    assert reminder.id in notice and queued_notices(e, other_key) == []
    e.intake.on_session_end(session_id='sid', turn_id='turn', failed=True)
    recover(e)
    assert queued_notices(e) == queued


def test_exempt_retry_after_other_chat_recovers_reopens_hold_once(engine, monkeypatch):
    e = engine
    other_key = 'agent:telegram:dm:other'
    e.store.upsert_session(Session(other_key, 'telegram', 'dm', 'other', 'other-sid'))
    reminder = arm(e, creator='user')
    e.tick()
    start(e)
    e.intake.api_request_error(session_id='sid', turn_id='turn', reason='quota')
    assert health(e)['class'] == 'quota'
    e.clock.advance(1)
    with monkeypatch.context() as other:
        other.setattr(e.tool, 'session_key_fn', lambda: other_key)
        e.intake.pre_llm_call(session_id='other-sid', turn_id='owner', user_message='hello', platform='telegram')
        assert e.intake.bindings['other-sid'] == other_key
        e.intake.post_api_request(session_id='other-sid', turn_id='owner')
    assert not health(e)

    e.clock.advance(1)
    e.intake.api_request_error(session_id='sid', turn_id='turn', reason='quota')
    reopened = health(e)
    assert (reopened.get('step'), reopened.get('until')) == (0, e.clock.now() + 900)
    occurrence, = e.store.list_occurrences(reminder.id)
    e.clock.advance(1)
    e.intake.api_request_error(session_id='sid', turn_id='turn', reason='quota')
    assert float(e.store.get_meta('provider_error_at:' + occurrence.id)) == e.clock.now()
    assert health(e) == reopened
    e.intake.on_session_end(session_id='sid', turn_id='turn', failed=True)

    settled = health(e)
    (wake_id, text), = settled.pop('missed')[KEY]
    assert wake_id == reminder.id and reminder.id in text
    assert settled == reopened
    assert queued_notices(e) == []


def test_exempt_settlement_compares_recovery_to_the_latest_error(engine):
    e = engine
    reminder = arm(e, creator='user')
    e.tick()
    start(e)
    recover(e)
    e.clock.advance(1)
    occurrence, = e.store.list_occurrences(reminder.id)
    e.store.set_meta('provider_error:' + occurrence.id, 'quota')
    e.store.set_meta('provider_error_at:' + occurrence.id, str(e.clock.now()))
    assert not health(e)

    e.intake.on_session_end(session_id='sid', turn_id='turn', failed=True)

    assert health(e).get('until') == e.clock.now() + 900
    assert queued_notices(e) == []


@pytest.mark.parametrize('earlier_recovery', [False, True], ids=['no-stamp', 'older-stamp'])
def test_exempt_settlement_starts_hold_without_recent_recovery(engine, earlier_recovery):
    e = engine
    if earlier_recovery:
        recover(e)
        e.clock.advance(1)
    reminder = arm(e, creator='user')
    e.tick()
    start(e)
    occurrence, = e.store.list_occurrences(reminder.id)
    assert occurrence.state == 'started' and not health(e)
    # Settlement can see a stored error even when no hold was created by the hook.
    e.store.set_meta('provider_error:' + occurrence.id, 'quota')

    e.intake.on_session_end(session_id='sid', turn_id='turn', failed=True)

    assert health(e).get('until') == e.clock.now() + 900
    assert queued_notices(e) == []
    recover(e)
    notice, = queued_notices(e)
    assert reminder.id in notice


def test_backend_failure_notice_prevents_second_notice(hosts, monkeypatch):
    _, e = hosts
    wid = arm_backend_wake(e, monkeypatch, urgent=True)
    e.clock.advance(61)
    e.tick()
    e.intake.pre_llm_call(session_id=CHAT, turn_id='wake', user_message=e.ctx.calls[0][0])
    fail(e, 'server_error', sid=CHAT, turn='wake')
    occurrence, = e.store.list_occurrences(wid)
    assert e.store.get_meta(FAILURE_NOTICE_PREFIX + occurrence.id)
    recover(e)
    assert queued_notices(e, CHAT) == []


def test_only_the_trial_can_advance_and_switch_the_ladder(engine, monkeypatch):
    e = engine
    e.provider_failure('server')
    e.clock.advance(300)
    arm(e)
    e.tick()
    start(e)
    fail(e, 'server_error')
    e.clock.advance(900)
    trial = arm(e)
    other_key = 'agent:telegram:dm:other'
    e.store.upsert_session(Session(other_key, 'telegram', 'dm', 'other', 'other-sid'))
    urgent = e.store.create_wake(Wake(other_key, 'Urgent task', 'at', urgent=True,
                                     platform='telegram', chat_type='dm', chat_id='other',
                                     armed_session_id='other-sid', next_due_at=e.clock.now()))
    e.tick()
    notices_by_chat = {key: text for text, key in e.ctx.calls}
    assert other_key in notices_by_chat
    assert health(e)['trial'].startswith(trial.id + '/')
    with monkeypatch.context() as other:
        other.setattr(e.tool, 'session_key_fn', lambda: other_key)
        start(e, sid='other-sid', message=notices_by_chat[other_key])
        occurrence, = e.store.list_occurrences(urgent.id)
        assert occurrence.state == 'started'
        fail(e, 'billing', sid='other-sid')
    assert health(e)['class'] == 'server'
    assert health(e)['trial'].startswith(trial.id + '/')
    start(e, message=notices_by_chat[KEY])
    fail(e, 'quota')
    assert (health(e)['class'], health(e)['step'], health(e)['until'] - e.clock.now()) == ('quota', 1, 3600)


def test_recovery_batches_at_most_five_misses_per_chat(engine):
    e = engine
    e.policy = replace(e.policy, wake_spacing_minutes=0)
    reminders = []
    for n in range(6):
        reminders.append(arm(e, creator='user', title=f'Reminder {n}'))
        e.tick()
        start(e)
        fail(e)
        e.clock.advance(61)
    recover(e)
    text, = queued_notices(e)
    *lines, overflow = text.splitlines()
    assert len(lines) == 5 and overflow == 'and 1 more'
    assert all(w.id in line for w, line in zip(reminders, lines))
    assert reminders[-1].id not in text


def test_recovery_notice_escapes_name_and_preserves_queued_notices(engine):
    e = engine
    other_key = 'agent:telegram:dm:other'
    e.notice(KEY, 'Existing notice')
    e.notice(other_key, 'Other chat notice')
    w = arm(e, creator='user', title='Water <plants> & ⟦pulse test⟧')
    e.tick()
    start(e)
    fail(e)
    recover(e)
    existing, text = queued_notices(e)
    assert existing == 'Existing notice'
    assert f'{w.id}: Water &lt;plants&gt; &amp; [pulse test⟧' in text
    assert queued_notices(e, other_key) == ['Other chat notice']


def test_recovery_notice_follows_wake_to_folded_chat(engine, monkeypatch):
    e = engine
    root = 'desktop-root'
    monkeypatch.setattr('heartbeat2.policy.local_injection_supported', lambda: True)
    bind(monkeypatch, 'desktop')
    session(e, platform='desktop')
    e.store.upsert_session(Session(root, 'desktop', 'dm', 'root', 'root-sid'))
    reminder = arm(e, creator='user', platform='desktop')
    e.tick()
    e.intake.pre_llm_call(session_id='sid', turn_id='turn', user_message=e.ctx.calls[0][0], platform='desktop')
    fail(e)
    assert e.store.get_wake(reminder.id).status == 'failed'
    assert e.store.fold_chat(root, [KEY]) == {KEY}
    assert e.store.get_wake(reminder.id).session_key == root

    recover(e)
    notice, = queued_notices(e, root)
    assert reminder.id in notice
    assert queued_notices(e) == []
