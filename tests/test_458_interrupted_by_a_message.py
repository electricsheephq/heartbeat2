"""A voice note or photo from the owner makes Hermes interrupt the running turn: a reminder's turn isn't lost without a word (#458)."""
import pytest

from test_417_survive_new import owner
from test_engine import KEY, admit, arm, engine, session, start  # noqa: F401

BY_USER = dict(session_id='sid', turn_id='turn', completed=False, failed=False, interrupted=True)


def running(engine, *, worked=False, **changes):
    engine.policy = engine.policy.__class__.from_settings(dict(quiet_hours='', timezone='UTC', wake_spacing_minutes=0), clock=engine.clock)
    session(engine, busy_since=None, busy_epoch=None)
    w = arm(engine, creator='user', note='Take the pills.', **changes)
    engine.tick(); start(engine)
    engine.store.set_meta('hermes_tools:' + engine.store.list_occurrences(w.id)[-1].id, '1')
    if worked: engine.intake.post_api_request(session_id='sid', turn_id='turn', usage={})
    engine.clock.advance(3)
    return w


def end(engine, reason='interrupted_by_user'):
    engine.intake.on_session_end(turn_exit_reason=reason, **BY_USER)


def stop(engine, why='stop_command'):
    engine.intake.agent_loop_stopped(session_key=KEY, platform='telegram', invalidation_reason=why)


def got(engine, w):
    w = engine.store.get_wake(w.id)
    return w.status, w.status_reason


@pytest.mark.parametrize('reason', ['interrupted_by_user', 'interrupted_during_api_call'])
@pytest.mark.parametrize('text', ['', 'look at this', '/status'])
def test_a_reminder_interrupted_before_its_first_answer_comes_again(engine, reason, text):
    w = running(engine)
    admit(engine, mid='voice', text='' if text == '/status' else text)
    if text == '/status': admit(engine, mid='status', text=text)
    end(engine, reason)
    again = engine.store.get_wake(w.id)
    assert again.status == 'active' and engine.clock.now() < again.next_due_at <= engine.clock.now() + 600 and not again.error_streak
    session(engine, busy_since=None, busy_epoch=None)
    engine.clock.advance(601); engine.tick(); assert len(engine.ctx.calls) == 2


def test_one_that_had_begun_its_work_is_named_once(engine):
    w = running(engine, worked=True)
    admit(engine, mid='voice', text=''); end(engine)
    assert got(engine, w) == ('failed', 'interrupted:owner_message')
    told = owner(engine); assert told.count(w.id) == 1 and 'A message from the owner cut off a one-time wake' in told
    assert w.id not in owner(engine)


@pytest.mark.parametrize('worked', [False, True])
def test_a_repeating_reminder_is_named_and_keeps_its_next_time(engine, worked):
    w = running(engine, worked=worked, kind='every', trigger_json={'every': '1d'}, base_interval_s=86400, eff_interval_s=86400)
    due = engine.store.get_wake(w.id).next_due_at
    admit(engine, mid='voice', text=''); end(engine)
    after = engine.store.get_wake(w.id); assert (after.status, after.next_due_at, after.error_streak) == ('active', due, 0)
    assert owner(engine).count(w.id) == 1 and w.id not in owner(engine)


@pytest.mark.parametrize('order', ['message, stop, end', 'message, stop button, end', 'message, stop sent, end', 'message, end, stop', 'stop, end', 'end', 'earlier message, end', 'message, new, end', "a bot's message, end"])
def test_a_turn_the_owner_really_stopped_stays_silent(engine, order):
    if order.startswith('earlier'): admit(engine, mid='early', text='hello')
    w = running(engine, worked=True)
    for step in order.split(', '):
        if step == 'message': admit(engine, mid='voice', text='')
        if step in {'stop', 'stop sent'}: admit(engine, mid='s', text='/stop')  # Hermes can report the stop after the turn's end
        if step in {'stop', 'stop button'}: stop(engine)
        if step == 'new': admit(engine, mid='n', text='/new')
        if step == "a bot's message":
            from types import SimpleNamespace as N
            engine.intake.pre_gateway_dispatch(event=N(internal=False, message_id='b', text='x', source=N(platform=N(value='telegram'), chat_type='dm', chat_id='unit', message_id='b', is_bot=True)))
        if step == 'end': end(engine)
    if order != 'message, end, stop':  # Stop sent after the turn was interrupted stops the next one.
        assert got(engine, w)[1] in {'interrupted:owner_interrupted', 'interrupted:interrupted'}
        if 'new' not in order: assert 'cut off' not in owner(engine)


def test_a_repeating_one_that_already_gave_its_answer_is_not_named(engine):
    w = running(engine, worked=True, kind='every', trigger_json={'every': '1d'}, base_interval_s=86400, eff_interval_s=86400)
    engine.tool.handle({'action': 'respond', 'outcome': 'progress', 'notify': False, 'summary': 'Checked it.'}, session_id='sid')
    admit(engine, mid='voice', text=''); end(engine)
    assert w.id not in owner(engine) and got(engine, w)[0] == 'active'


def test_one_that_already_gave_its_answer_is_not_repeated(engine):
    w = running(engine, worked=True)
    engine.tool.handle({'action': 'respond', 'outcome': 'done', 'notify': False, 'summary': 'Nothing to say.'}, session_id='sid')
    admit(engine, mid='voice', text=''); end(engine)
    assert got(engine, w)[0] == 'failed' and 'cut off' not in owner(engine) and engine.store.get_wake(w.id).next_due_at is None
