"""A one-time wake the agent puts off from its own silent turn comes back as the same wake (#364, #407)."""
import pytest
from heartbeat2.poller import LATER_MAX
from test_engine import engine, session, arm, start, KEY
from conftest import clock


def respond(e, **args):
    e.intake.post_api_request(session_id='sid', turn_id='turn', usage={})
    return e.tool.handle({'action': 'respond', 'outcome': 'progress', 'notify': False, 'summary': 'Not now.', **args}, session_id='sid')


def close(e, text='text'):
    out = e.intake.transform_llm_output(response_text=text, session_id='sid', turn_id='turn')
    e.intake.on_session_end(session_id='sid', turn_id='turn', completed=True, failed=False, interrupted=False)
    return out


def fire(e, w, **args):
    n = len(e.ctx.calls); e.tick(); assert len(e.ctx.calls) == n + 1
    start(e); result = respond(e, **args); assert result['ok']; out = close(e)
    return e.store.get_wake(w.id), result, out


def test_a_put_off_reminder_comes_back_as_the_same_owner_reminder(engine):
    w = arm(engine, owner_requested=True)
    got, result, out = fire(engine, w, next_check='45m', scratch='The pharmacy closes at 17:00.')
    assert out == '[SILENT]' and 'comes back about' in result['later'] and result['clamped'] == {}
    assert got.status == 'active' and got.owner_requested and got.next_due_at == engine.clock.now() + 45*60
    engine.clock.advance(44*60); engine.tick(); assert len(engine.ctx.calls) == 1  # Not before its time.
    engine.clock.advance(61); engine.tick(); assert len(engine.ctx.calls) == 2
    text = engine.ctx.calls[-1][0]
    assert 'you put it off 1×' in text and 'fire 2 of 2' in text and 'The pharmacy closes at 17:00.' in text and "at the owner's request" in text
    start(engine); respond(engine, outcome='done', notify=True); assert close(engine) is None
    assert engine.store.get_wake(w.id).status == 'done'


@pytest.mark.parametrize('args, why', [({'outcome': 'done'}, 'ends this wake'), ({'notify': True}, 'telling the owner now')])
def test_a_finished_or_spoken_turn_is_not_put_off(engine, args, why):
    got, result, _ = fire(engine, arm(engine), next_check='45m', **args)
    assert why in result['clamped']['next_check'] and 'later' not in result and got.status == 'done'


def test_put_off_is_bounded_in_time_and_number(engine):
    w = arm(engine)
    for n in range(LATER_MAX):
        got, result, _ = fire(engine, w, next_check='1m' if n == 0 else '10m')
        assert ('300' in result['clamped'].get('next_check', '')) == (n == 0) and got.status == 'active'
        engine.clock.advance(601)
    got, result, _ = fire(engine, w, next_check='10m')
    assert 'already put off' in result['clamped']['next_check'] and got.status == 'done'


def test_put_off_never_outlives_the_wake(engine):
    w = arm(engine, expires_at=engine.clock.now() + 3600)
    got, result, _ = fire(engine, w, next_check='6h')
    assert got.next_due_at < got.expires_at and 'before it expires' in result['clamped']['next_check']


def test_a_wake_about_to_expire_is_not_put_off(engine):
    got, result, _ = fire(engine, arm(engine, expires_at=engine.clock.now() + 400), next_check='10m')
    assert 'expires first' in result['clamped']['next_check'] and got.status == 'done'


def test_the_last_respond_decides(engine):
    w = arm(engine); engine.tick(); start(engine)
    assert 'later' in respond(engine, next_check='45m'); assert 'later' not in respond(engine, outcome='done')
    close(engine); assert engine.store.get_wake(w.id).status == 'done'


def test_a_wake_cancelled_or_paused_mid_turn_does_not_run_again_by_itself(engine):
    for status in ('cancelled', 'paused'):
        w = arm(engine, id='w_' + status); engine.tick(); start(engine); respond(engine, next_check='10m')
        engine.store.cas_wake(w.id, 'active', status=status, status_reason='owner'); close(engine)
        assert engine.store.get_wake(w.id).status == status
        n = len(engine.ctx.calls); engine.clock.advance(3600); engine.tick(); assert len(engine.ctx.calls) == n


def test_the_one_shot_sweep_leaves_a_put_off_wake_alone(engine):
    w = arm(engine); engine.tick(); start(engine); respond(engine, next_check='10m'); close(engine)
    engine.terminal_one_shot(engine.store.get_wake(w.id))
    assert engine.store.get_wake(w.id).status == 'active'


def test_an_earlier_check_on_an_every_wake_says_it_is_ignored(engine):
    w = arm(engine, 'every', role=True, base_interval_s=86400, eff_interval_s=86400)
    got, result, _ = fire(engine, w, next_check='2h')
    assert 'own interval or later' in result['clamped']['next_check'] and got.next_due_at - engine.clock.now() > 80000
