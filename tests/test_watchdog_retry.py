from dataclasses import replace

import pytest

from heartbeat2.model import agent_authored
from heartbeat2.policy import owner_class
from test_backend_wakes import ARM, CHAT, bind, hosts, notice_sends
from test_engine import KEY, arm, engine

WATCHDOG = 'interrupted_by_system(turn_liveness_watchdog)'
WATCHDOG_API = 'interrupted_during_api_call(turn_liveness_watchdog)'
NOTICE = "Reminder didn't run; say 'again' in its {surface} chat to retry"

def start(engine, chat=CHAT, turn='wake'):
    engine.tick()
    engine.intake.pre_llm_call(session_id=chat, turn_id=turn, user_message=engine.ctx.calls[-1][0])

@pytest.fixture
def reminder(hosts, monkeypatch, notice_sends):
    _, backend = hosts

    def run(*, owner=True, urgent=False, source='desktop', title='Reminder', start_turn=True, **fields):
        bind(monkeypatch, backend, CHAT, source=source)
        result = backend.tool.handle({**ARM, 'urgent': urgent, **fields})
        assert result['armed'], result
        wake = backend.store.get_wake(result['wake']['id'])
        backend.store.cas_wake(wake.id, wake.status, expected_version=wake.version, owner_requested=owner, title=title)
        sends = notice_sends(backend)
        backend.clock.advance(wake.next_due_at - backend.clock.now() + 601)
        if start_turn: start(backend)
        return backend, wake.id, sends

    return run

@pytest.mark.parametrize('case,reason', [
    ('W1', WATCHDOG), ('W2', WATCHDOG_API), ('W3', WATCHDOG), ('W5', WATCHDOG),
    ('W4', 'interrupted_by_user'), ('W4', 'interrupted_during_api_call'), ('W4', 'stop_command'), ('W4', 'shutdown'),
    ('W4', 'session_interrupt'), ('watchdog-provider', WATCHDOG_API),
    ('W7', 'provider'), ('W8-owner', 'provider'), ('W8-urgent', 'provider'),
])
def test_watchdog(reminder, case, reason):
    tui = reason in {'shutdown', 'session_interrupt'} or case=='W8-urgent'
    e, wid, sends = reminder(owner=case not in {'W7', 'W8-urgent'}, urgent=case=='W8-urgent',
                            source='tui' if tui else 'desktop', until={'max_fires': 1})
    o, = e.store.list_occurrences(wid)
    if case=='W3': e.intake.post_api_request(session_id=CHAT, turn_id='wake', usage={'input_tokens': 1})
    assert e.store.get_occurrence(wid, o.dedupe_key).api_calls == int(case=='W3')
    if reason=='provider' or case=='watchdog-provider': e.store.set_meta('provider_error:'+o.id, 'auth')
    if reason=='provider':
        e.intake.on_session_end(session_id=CHAT, failed=True)
    elif reason.startswith('interrupted'):
        e.intake.on_session_end(session_id=CHAT, interrupted=True, turn_exit_reason=reason)
    else:
        e.intake.agent_loop_stopped(session_key=CHAT, invalidation_reason=reason)
    if case=='watchdog-provider':
        settled = e.store.get_occurrence(wid, o.dedupe_key)
        assert (settled.state, settled.error, settled.attempt) == ('interrupted', 'provider_error:auth', 1)
    resent=case in {'W1','W2','W5'}
    if resent:
        e.clock.advance(e.policy.wake_spacing_minutes * 60)
        start(e, turn='retry')
        assert '(held by a closed app window) (late by ' in e.ctx.calls[-1][0]
        assert e.store.backend_reinject_state(o.id)['count'] == 1
        assert e.store.get_wake(wid).status == 'active' and sends == []
        e.intake.on_session_end(session_id=CHAT, turn_id='retry', interrupted=case=='W5', turn_exit_reason=reason)
    for _ in range(2):
        e.tick()
        assert e.notifications.idle.wait(2)
    w = e.store.get_wake(wid)
    assert (len(e.ctx.calls), w.fires) == (1 + resent, 1)
    if case in {'W1','W2','W3','W5'}: assert w.error_streak == int(case in {'W3','W5'})
    if case=='W4': assert w.status == ('failed' if tui else 'cancelled')
    if case in {'W1','W2'}: assert w.status == 'active' and w.next_due_at > e.clock.now()  # No `respond`: it comes back (#408).
    notified=case in {'W3','W5','W8-owner','W8-urgent','watchdog-provider'}
    if notified: assert w.status == 'failed'
    expected = ("Reminder may not have finished; say 'again' in its Desktop chat to run it again"
                if case=='W3' else NOTICE.format(surface='TUI' if tui else 'Desktop'))
    assert sends == ([('owner', expected)] if notified else [])

def test_watchdog_W6_recurring_and_gateway(engine, reminder):
    e, _, sends = reminder(trigger={'kind': 'every', 'every': '10m'})
    e.intake.on_session_end(session_id=CHAT, interrupted=True, turn_exit_reason=WATCHDOG)
    e.tick()
    assert len(e.ctx.calls) == 1 and sends == []
    w = arm(engine, 'at', armed_session_id=KEY)
    start(engine, KEY)
    engine.intake.on_session_end(session_id=KEY, interrupted=True, turn_exit_reason=WATCHDOG)
    engine.tick()
    o, = engine.store.list_occurrences(w.id)
    assert (o.state, o.error, len(engine.ctx.calls)) == ('interrupted', 'interrupted', 1)

@pytest.mark.parametrize('message,age,rearm', [('  AgAiN  ', 86399, True), ('again', 86400, False), ('again please', 0, False)])
def test_again_rearms_once(reminder, message, age, rearm):
    e, _, sends = reminder(title='A\n reminder')
    e.intake.on_session_end(session_id=CHAT, failed=True)
    e.tick()
    assert e.notifications.idle.wait(2) and len(sends) == 1
    e.clock.advance(age)
    for turn in ('owner', 'duplicate'):
        result = e.intake.pre_llm_call(session_id=CHAT, turn_id=turn, user_message=message)
        context = "HeartBeat re-queued 'A reminder'; it runs as its own turn next, so only acknowledge."
        assert result == ({'context': context} if rearm and turn=='owner' else None)
        e.intake.on_session_end(session_id=CHAT, turn_id=turn)
        e.tick()
    assert len(e.store.list_occurrences(session_key=CHAT)) == len(e.ctx.calls) == 1 + rearm


def test_again_rearms_once_at_compression_tip(reminder):
    e, wid, sends = reminder()
    e.intake.on_session_end(session_id=CHAT, failed=True)
    e.tick()
    assert e.notifications.idle.wait(2) and len(sends) == 1
    # A fresh intake has no binding for the old session, but the failed wake persists.
    e.intake.bindings.pop(CHAT)
    e.compression_tip = lambda sid: 'tip' if sid == CHAT else sid

    result = e.intake.pre_llm_call(session_id='tip', turn_id='owner', user_message='again')
    assert result == {'context': "HeartBeat re-queued 'Reminder'; it runs as its own turn next, so only acknowledge."}
    rearmed, = e.store.list_wakes(CHAT, status='active')
    assert rearmed.armed_session_id == 'tip'
    assert e.store.get_wake(wid).armed_session_id == CHAT

    e.intake.on_session_end(session_id='tip', turn_id='owner')
    assert e.intake.pre_llm_call(session_id='tip', turn_id='duplicate', user_message='again') is None
    assert {wake.id for wake in e.store.list_wakes(CHAT)} == {wid, rearmed.id}


def test_again_rearms_at_final_compression_tip(reminder):
    e, wid, sends = reminder()
    e.intake.on_session_end(session_id=CHAT, failed=True)
    e.tick()
    assert e.notifications.idle.wait(2) and len(sends) == 1
    e.intake.bindings.pop(CHAT)
    e.compression_tip = lambda sid: 'tip2' if sid in {CHAT, 'tip1'} else sid

    assert e.intake.pre_llm_call(session_id='tip1', turn_id='intermediate', user_message='again') is None
    assert [wake.id for wake in e.store.list_wakes(CHAT)] == [wid]
    e.intake.on_session_end(session_id='tip1', turn_id='intermediate')

    result = e.intake.pre_llm_call(session_id='tip2', turn_id='owner', user_message='again')
    assert result == {'context': "HeartBeat re-queued 'Reminder'; it runs as its own turn next, so only acknowledge."}
    rearmed, = e.store.list_wakes(CHAT, status='active')
    assert rearmed.armed_session_id == 'tip2'


def test_again_skips_compression_lookup_for_old_notices(reminder):
    e, wid, sends = reminder()
    e.intake.on_session_end(session_id=CHAT, failed=True)
    e.tick()
    assert e.notifications.idle.wait(2) and len(sends) == 1
    e.intake.bindings.pop(CHAT)
    looked_up = []
    e.compression_tip = lambda sid: looked_up.append(sid) or 'tip'
    e.clock.advance(86400)

    assert e.intake.pre_llm_call(session_id='tip', turn_id='late', user_message='again') is None
    assert looked_up.count(CHAT) == 0
    assert [wake.id for wake in e.store.list_wakes(CHAT)] == [wid]


def test_again_ignores_unrelated_session(reminder):
    e, wid, sends = reminder()
    e.intake.on_session_end(session_id=CHAT, failed=True)
    e.tick()
    assert e.notifications.idle.wait(2) and len(sends) == 1
    e.compression_tip = lambda sid: 'tip' if sid == CHAT else sid

    assert e.intake.pre_llm_call(session_id='other', turn_id='unrelated', user_message='again') is None
    assert [wake.id for wake in e.store.list_wakes(CHAT)] == [wid]


def test_again_keeps_exact_match_with_unknown_compression_tip(reminder):
    e, wid, sends = reminder()
    e.intake.on_session_end(session_id=CHAT, failed=True)
    e.tick()
    assert e.notifications.idle.wait(2) and len(sends) == 1
    e.compression_tip = lambda sid: None

    assert e.intake.pre_llm_call(session_id='tip', turn_id='unknown', user_message='again') is None
    assert [wake.id for wake in e.store.list_wakes(CHAT)] == [wid]
    e.intake.on_session_end(session_id='tip', turn_id='unknown')

    result = e.intake.pre_llm_call(session_id=CHAT, turn_id='owner', user_message='again')
    assert result == {'context': "HeartBeat re-queued 'Reminder'; it runs as its own turn next, so only acknowledge."}
    rearmed, = e.store.list_wakes(CHAT, status='active')
    assert rearmed.armed_session_id == CHAT


@pytest.mark.parametrize('fields', [
    pytest.param({'creator': 'user', 'urgent': False}, id='user'),
    pytest.param({'creator': 'user', 'agent_edited': True}, id='agent-edited'),
    pytest.param({}, id='agent'),
    pytest.param({'owner_requested': True, 'urgent': False}, id='owner-requested'),
    pytest.param({'owner_requested': True, 'babysit': True}, id='babysit'),
    pytest.param({'owner_requested': True, 'parent_wake_id': 'parent', 'depth': 2}, id='child'),
])
def test_again_preserves_classification(reminder, fields):
    e, wid, sends = reminder(owner=False, urgent=True, start_turn=False)
    wake = e.store.get_wake(wid)
    assert e.store.cas_wake(wid, wake.status, expected_version=wake.version, **fields)
    start(e)
    e.intake.on_session_end(session_id=CHAT, failed=True)
    e.tick()
    assert e.notifications.idle.wait(2) and len(sends) == 1
    original = e.store.get_wake(wid)
    if original.agent_edited:
        e.policy = replace(e.policy, daily_cost_limit_usd=1)
        failed, = e.store.list_occurrences(wid)
        with e.store.atomic():
            e.store.add_agent_spend(original, failed.id, e.policy.resolved_timezone(), 2_000_000, 0)
    e.intake.pre_llm_call(session_id=CHAT, turn_id='owner', user_message='again')
    rearmed, = [wake for wake in e.store.list_wakes(CHAT) if wake.id != wid]
    if original.agent_edited:
        e.intake.on_session_end(session_id=CHAT, turn_id='owner')
        e.clock.advance(e.policy.wake_spacing_minutes * 60)
        e.tick()
        retry, = e.store.list_occurrences(rearmed.id)
        assert (retry.state, retry.error, len(e.ctx.calls)) == ('skipped', 'daily_cost_cap', 1)
    assert owner_class(rearmed) == owner_class(original)
    assert agent_authored(rearmed) == agent_authored(original)
    assert (rearmed.creator, rearmed.owner_requested) == (original.creator, original.owner_requested)
    assert (rearmed.parent_wake_id, rearmed.depth) == (original.parent_wake_id, original.depth)


def test_asleep_urgent_wake_skips_without_notice(reminder):
    e, wid, sends = reminder(owner=False, urgent=True, start_turn=False)
    e.policy = replace(e.policy, sleep_after_days=1)
    chat = e.store.get_session(CHAT)
    e.store.cas_session(CHAT, {'last_human_at': chat.last_human_at},
                        last_human_at=e.clock.now() - e.policy.sleep_after_days * 86400)
    e.tick()
    assert e.notifications.idle.wait(2)
    o, = e.store.list_occurrences(wid)
    assert (o.state, o.error) == ('skipped', 'asleep')
    assert sends == []


def test_dead_owner_wake_notifies_once(reminder, monkeypatch):
    e, wid, sends = reminder(start_turn=False, title='')

    def fail_inject(*args, **kwargs):
        raise RuntimeError('injection failed')

    monkeypatch.setattr(e.ctx, 'inject_message', fail_inject)
    for delay in (0, 30, 60, 300, 900, 0):
        e.clock.advance(delay)
        e.tick()
        assert e.notifications.idle.wait(2)
    o, = e.store.list_occurrences(wid)
    assert (o.state, o.error) == ('dead', 'inject_failed')
    assert sends == [('owner', "Check the task. didn't run; say 'again' in its Desktop chat to retry")]
