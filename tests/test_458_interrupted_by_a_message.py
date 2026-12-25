"""A voice note or photo from the owner makes Hermes interrupt the running turn: a reminder's turn isn't lost without a word (#458)."""
from types import SimpleNamespace as N

import pytest

from heartbeat2 import intake
from test_417_survive_new import owner
from test_engine import KEY, admit, arm, engine, session, start  # noqa: F401

HIDDEN = intake.interrupter_hidden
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


@pytest.fixture(autouse=True)
def hidden(monkeypatch):
    """Hermes 0.21, unless a test says otherwise."""
    monkeypatch.setattr(intake, 'interrupter_hidden', lambda: True)


def follow(engine, mid='voice'):
    """Hermes answers the message that interrupted, in the same run: before 0.23 only this turn shows it to us."""
    engine.clock.advance(2)
    out = engine.intake.pre_llm_call(session_id='sid', turn_id='follow', user_message='Hm?', platform='telegram',
                                     conversation_history=[{'role': 'user', 'content': 'Hm?', 'platform_message_id': mid}])
    engine.intake.on_session_end(session_id='sid', turn_id='follow', completed=True, failed=False, interrupted=False)
    return (out or {}).get('context', '')


def cut(engine, seen, reason='interrupted_by_user', text=''):
    if seen: admit(engine, mid='voice', text=text)
    end(engine, reason)
    return follow(engine)


@pytest.mark.parametrize('seen', [True, False])
@pytest.mark.parametrize('reason', ['interrupted_by_user', 'interrupted_during_api_call'])
@pytest.mark.parametrize('text', ['', 'look at this', '/etc/hosts ok?', '/status'])
def test_a_reminder_interrupted_before_its_first_answer_comes_again(engine, seen, reason, text):
    w = running(engine)
    if seen and text == '/status': admit(engine, mid='first', text=''); engine.clock.advance(1)
    told = cut(engine, seen, reason, text)
    assert w.id not in told
    again = engine.store.get_wake(w.id)
    assert again.status == 'active' and engine.clock.now() < again.next_due_at <= engine.clock.now() + 600 and not again.error_streak
    session(engine, busy_since=None, busy_epoch=None)
    engine.clock.advance(601); engine.tick(); assert len(engine.ctx.calls) == 2


@pytest.mark.parametrize('seen', [True, False])
def test_one_that_had_begun_its_work_is_named_once(engine, seen):
    w = running(engine, worked=True); told = cut(engine, seen)
    assert got(engine, w) == ('failed', 'interrupted:owner_message')
    assert told.count(w.id) == 1 and 'A message from the owner cut off a one-time wake' in told
    assert w.id not in owner(engine)


@pytest.mark.parametrize('seen', [True, False])
@pytest.mark.parametrize('worked', [False, True])
def test_a_repeating_reminder_is_named_and_keeps_its_next_time(engine, worked, seen):
    w = running(engine, worked=worked, kind='every', trigger_json={'every': '1d'}, base_interval_s=86400, eff_interval_s=86400)
    due = engine.store.get_wake(w.id).next_due_at
    told = cut(engine, seen)
    after = engine.store.get_wake(w.id); assert (after.status, after.next_due_at, after.error_streak) == ('active', due, 0)
    assert told.count(w.id) == 1 and w.id not in owner(engine)


@pytest.mark.parametrize('order', ['message, stop, end', 'message, stop button, end', 'message, stop sent, end', 'message, end, stop', 'stop, end', 'end, later', 'stop button, end', 'end, stop button', 'stop sent, end', ' /stop, end', 'earlier message, end, later', 'message, new, end', 'new, end', 'message, end, new hook', 'end, new hook', "a bot's message, end, later"])
def test_a_turn_the_owner_really_stopped_stays_silent(engine, order):
    if order.startswith('earlier'): admit(engine, mid='early', text='hello')
    w = running(engine, worked=True)
    for step in [' /stop', 'end'] if order.startswith(' ') else order.split(', '):
        if step == 'message': admit(engine, mid='voice', text='')
        if step in {'stop', 'stop sent'}: admit(engine, mid='s', text='/stop')  # Hermes can report the stop after the turn's end
        if step in {'stop', 'stop button'}: stop(engine)
        if step == ' /stop': admit(engine, mid='s', text='voice'); admit(engine, mid='s2', text=' /stop')  # Hermes takes it for the command
        if step == 'later': engine.clock.advance(61)
        if step == 'new': admit(engine, mid='n', text='/new')
        if step == 'new hook': stop(engine, 'new_command')
        if step == "a bot's message":
            engine.intake.pre_gateway_dispatch(event=N(internal=False, message_id='b', text='x', source=N(platform=N(value='telegram'), chat_type='dm', chat_id='unit', message_id='b', is_bot=True)))
        if step == 'end': end(engine)
    if order in {'message, end, stop', 'message, end, new hook'}: assert got(engine, w)[1] == 'interrupted:owner_message'  # That one ends the next turn.
    else:
        assert got(engine, w)[1] in {'interrupted:owner_interrupted', 'interrupted:interrupted'}
        told = follow(engine, 'next')
        assert 'A message from the owner' not in told and ('new' in order or 'cut off' not in told)
        assert got(engine, w)[1] != 'interrupted:owner_message'


@pytest.mark.parametrize('seen', [True, False])
def test_a_repeating_one_whose_answer_did_not_get_out_is_named(engine, seen):
    w = running(engine, worked=True, kind='every', trigger_json={'every': '1d'}, base_interval_s=86400, eff_interval_s=86400)
    engine.tool.handle({'action': 'respond', 'outcome': 'progress', 'notify': True, 'summary': 'Time for the pills.'}, session_id='sid')
    assert cut(engine, seen).count(w.id) == 1


@pytest.mark.parametrize('kind', ['at', 'every'])
def test_a_stop_in_the_app_and_then_a_message_there_stays_a_stop(engine, monkeypatch, kind):
    # From 0.23 on only what is typed in an app escapes the dispatch hook, and its row has an id of its own.
    monkeypatch.setattr(intake, 'interrupter_hidden', lambda: False)
    w = running(engine, worked=True, **({} if kind == 'at' else dict(kind='every', trigger_json={'every': '1d'}, base_interval_s=86400, eff_interval_s=86400)))
    end(engine); assert w.id not in follow(engine, 'admission-id') and 'owner_message' not in got(engine, w)[1]


def test_which_hermes_hides_the_message(monkeypatch):
    found = {'gateway.session_ingress': object()}
    monkeypatch.setattr(intake.importlib.util, 'find_spec', found.get); assert not HIDDEN()
    found.clear(); assert HIDDEN()
    monkeypatch.setattr(intake.importlib.util, 'find_spec', lambda name: __import__('no_gateway_here')); assert not HIDDEN()


@pytest.mark.parametrize('command', ['/status', '/queue and the milk'])
def test_a_command_before_the_photo_does_not_hide_it(engine, command):
    w = running(engine, worked=True); admit(engine, mid='c', text=command); end(engine)
    assert follow(engine).count(w.id) == 1 and got(engine, w)[1] == 'interrupted:owner_message'


def test_a_stop_nobody_reported_is_not_undone_by_the_next_message(engine):
    # The Stop button of an app that shows this chat sends no hook. Later messages reach the dispatch hook, the interrupting one never did.
    w = running(engine, worked=True); end(engine); engine.clock.advance(20); admit(engine, mid='thanks', text='Not needed, thanks.')
    assert w.id not in follow(engine, 'thanks') and got(engine, w) == ('failed', 'interrupted:owner_interrupted')


def test_a_stop_of_an_earlier_turn_is_no_stop_of_this_one(engine):
    engine.policy = engine.policy.__class__.from_settings(dict(quiet_hours='', timezone='UTC', wake_spacing_minutes=0), clock=engine.clock)
    session(engine, busy_since=None, busy_epoch=None); w = arm(engine, creator='user'); engine.tick()
    engine.clock.advance(1); engine.intake.owner_stops[KEY] = engine.clock.now()  # the owner's own turn, while the wake waits behind it
    engine.clock.advance(1); start(engine); engine.store.set_meta('hermes_tools:' + engine.store.list_occurrences(w.id)[-1].id, '1')
    engine.clock.advance(1); cut(engine, True)
    assert got(engine, w)[0] == 'active'


def test_a_repeating_one_stopped_by_new_is_not_named(engine):
    w = running(engine, worked=True, kind='every', trigger_json={'every': '1d'}, base_interval_s=86400, eff_interval_s=86400)
    end(engine); stop(engine, 'new_command')
    assert w.id not in follow(engine)


@pytest.mark.parametrize('turn', ['wake', 'goal'])
def test_only_a_turn_of_the_owner_proves_their_message(engine, turn):
    w = running(engine, worked=True); end(engine); engine.clock.advance(2)
    text = '[Continuing toward your standing goal]' if turn == 'goal' else '[IMPORTANT: Background process done]'
    engine.intake.pre_llm_call(session_id='sid', turn_id='x', user_message=text, platform='telegram', conversation_history=[{'role': 'user', 'content': text, 'display_kind': 'internal_notification'}])
    assert got(engine, w) == ('failed', 'interrupted:owner_interrupted')


def test_a_message_between_the_claim_and_the_start_counts(engine):
    engine.policy = engine.policy.__class__.from_settings(dict(quiet_hours='', timezone='UTC', wake_spacing_minutes=0), clock=engine.clock)
    session(engine, busy_since=None, busy_epoch=None); w = arm(engine, creator='user')
    engine.tick(); engine.clock.advance(1); admit(engine, mid='voice', text=''); engine.clock.advance(1); start(engine)
    engine.store.set_meta('hermes_tools:' + engine.store.list_occurrences(w.id)[-1].id, '1'); end(engine)
    assert got(engine, w)[0] == 'active'


def test_a_message_in_another_chat_changes_nothing(engine):
    w = running(engine)
    engine.intake.pre_gateway_dispatch(event=N(internal=False, message_id='v', text='', source=N(platform=N(value='telegram'), chat_type='dm', chat_id='other', message_id='v', is_bot=False)))
    end(engine)
    assert got(engine, w) == ('failed', 'interrupted:owner_interrupted')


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
