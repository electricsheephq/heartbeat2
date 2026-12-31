"""A reminder whose turn ran a tool and never answered comes back once, to look first and not to do its work twice (#459)."""
import json
from types import SimpleNamespace as N

import pytest

from conftest import clock  # noqa: F401
from heartbeat2.model import Session
from heartbeat2.poller import UNANSWERED_MAX
from test_408_later import close, respond
from test_engine import KEY, admit, arm, engine, session, start  # noqa: F401

AGAIN = 'do not do that work twice'


def call(name, /, **arguments):
    return N(function=N(name=name, arguments=json.dumps(arguments)))


def turn(engine, *calls, answer=None, count=None):
    n = len(engine.ctx.calls); engine.tick(); assert len(engine.ctx.calls) == n + 1
    text = engine.ctx.calls[-1][0]
    start(engine)
    engine.intake.pre_api_request(session_id='sid', turn_id='turn', api_mode='chat_completions')
    message = {} if count is not None else {'assistant_message': N(tool_calls=list(calls) or None)}
    engine.intake.post_api_request(session_id='sid', turn_id='turn', usage={}, assistant_tool_call_count=len(calls) if count is None else count, **message)
    if answer: respond(engine, **answer)
    close(engine)
    session(engine, busy_since=None, busy_epoch=None)
    return text


def later(engine): engine.clock.advance(601)


def notices(engine): return engine.store.get_meta('notice:' + KEY) or ''


PULSE = call('pulse', action='list')
BRIDGED = call('tool_call', calls=[{'name': 'pulse', 'arguments': {'action': 'list'}}])


@pytest.mark.parametrize('calls', [[call('send_message', text='x')], [PULSE, call('terminal', command='x')], [call('tool_call', calls=[{'name': 'send_message'}])],
    [call('tool_call', calls=[{'name': 'pulse'}, {'name': 'terminal'}])], [N(function=N(name='tool_call', arguments='{broken'))], [N(function=None)]])
def test_after_a_turn_that_ran_a_tool_it_comes_once_more_to_look_first(engine, calls):
    w = arm(engine, creator='user', note='Send the report.')
    assert AGAIN not in turn(engine, *calls)
    later(engine)
    text = turn(engine)
    assert AGAIN in text and 'Do the work the note describes' not in text and 'Send the report.' in text and 'was settled after' not in text
    later(engine); engine.tick(); assert len(engine.ctx.calls) == 2
    assert engine.store.get_wake(w.id).status == 'done' and notices(engine).count(w.id) == 1


def test_an_older_hermes_that_only_counts_the_calls_is_on_the_safe_side(engine):
    arm(engine, creator='user'); turn(engine, count=1); later(engine)
    assert AGAIN in turn(engine)


@pytest.mark.parametrize('calls', [[], [PULSE], [BRIDGED], [call('tool_search', query='pulse'), PULSE]])
def test_a_turn_that_ran_no_tool_of_its_own_comes_back_for_the_work(engine, calls):
    w = arm(engine, creator='user')
    for n in range(UNANSWERED_MAX + 1):
        text = turn(engine, *calls); later(engine)
        assert AGAIN not in text and 'Do the work the note describes' in text
    engine.tick(); assert len(engine.ctx.calls) == UNANSWERED_MAX + 1 and engine.store.get_wake(w.id).status == 'done'


def test_a_provider_that_runs_its_own_tools_is_on_the_safe_side(engine):
    arm(engine, creator='user'); engine.tick(); start(engine)
    engine.intake.pre_api_request(session_id='sid', turn_id='turn', api_mode='codex_app_server')
    engine.intake.post_api_request(session_id='sid', turn_id='turn', usage={}); close(engine)
    session(engine, busy_since=None, busy_epoch=None); later(engine)
    assert AGAIN in turn(engine)


def test_a_tool_in_a_later_turn_counts_too(engine):
    arm(engine, creator='user')
    turn(engine); later(engine)
    assert AGAIN not in turn(engine, call('terminal')); later(engine)
    assert AGAIN in turn(engine); later(engine)
    engine.tick(); assert len(engine.ctx.calls) == 3


def test_the_report_ends_it(engine):
    w = arm(engine, creator='user'); turn(engine, call('terminal')); later(engine)
    turn(engine, answer={'outcome': 'done', 'notify': True, 'summary': 'The report went out.'}); later(engine)
    engine.tick(); assert len(engine.ctx.calls) == 2 and engine.store.get_wake(w.id).status == 'done' and w.id not in notices(engine)


def test_a_put_off_after_a_tool_still_does_its_work_later(engine):
    arm(engine, creator='user'); turn(engine, call('terminal'), answer={'next_check': '10m'}); later(engine)
    assert AGAIN not in turn(engine)


def test_a_child_agents_tools_or_another_turns_do_not_count(engine):
    arm(engine, creator='user'); engine.tick(); start(engine)
    engine.intake.pre_api_request(session_id='sid', turn_id='turn', api_mode='chat_completions')
    for route in ({'platform': 'subagent'}, {'turn_id': 'other'}):
        engine.intake.post_api_request(**{'session_id': 'sid', 'turn_id': 'turn', 'usage': {}, 'assistant_message': N(tool_calls=[call('terminal')]), 'assistant_tool_call_count': 1, **route})
    engine.intake.post_api_request(session_id='sid', turn_id='turn', usage={}, assistant_message=N(tool_calls=None), assistant_tool_call_count=0)
    close(engine); session(engine, busy_since=None, busy_epoch=None); later(engine)
    assert AGAIN not in turn(engine)


def test_a_codex_app_server_turn_shows_no_request_at_all(engine):
    # Hermes runs it outside its own loop: neither pre_api_request nor post_api_request comes.
    arm(engine, creator='user'); engine.tick(); start(engine); close(engine)
    session(engine, busy_since=None, busy_epoch=None); later(engine)
    assert AGAIN in turn(engine)


def cut_off(engine):
    """A turn that an error ended before its first model answer."""
    engine.tick(); start(engine)
    engine.intake.pre_api_request(session_id='sid', turn_id='turn', api_mode='chat_completions')
    engine.interrupt(engine.store.list_occurrences(engine.store.list_wakes()[0].id)[-1], 'restart')
    engine.intake.flights.clear(); session(engine, busy_since=None, busy_epoch=None)


def test_a_look_that_never_ran_does_not_use_up_the_last_try(engine):
    w = arm(engine, creator='user', note='Take your pills.'); turn(engine, call('memory')); later(engine)
    cut_off(engine); later(engine)
    assert AGAIN in turn(engine); later(engine)
    engine.tick(); assert len(engine.ctx.calls) == 3 and engine.store.get_wake(w.id).status == 'done'


def test_all_the_tries_together_stay_limited(engine):
    arm(engine, creator='user'); turn(engine, call('memory')); later(engine)
    for _ in range(UNANSWERED_MAX): cut_off(engine); later(engine)
    assert len(engine.ctx.calls) == UNANSWERED_MAX + 1
    engine.tick(); assert len(engine.ctx.calls) == UNANSWERED_MAX + 1


def change(engine, w, **what):
    """The owner asks for something else in a turn of their own."""
    admit(engine, mid=f'm{engine.clock.now()}', text='Again later, please.')
    engine.intake.pre_llm_call(session_id='sid', turn_id='own', user_message='Again later, please.', platform='telegram')
    out = engine.tool.handle({'action': 'update', 'id': w.id, **what}, session_id='sid')
    engine.intake.on_session_end(session_id='sid', turn_id='own', completed=True, failed=False, interrupted=False)
    session(engine, busy_since=None, busy_epoch=None)
    assert out.get('ok'), out


@pytest.mark.parametrize('what', [{'trigger': {'at': 'in 20m'}}, {'note': 'Send the invoices to Bob.'}])
def test_a_new_time_or_note_is_new_work(engine, what):
    w = arm(engine, creator='user', note='Send the report.'); turn(engine, call('send_message'))
    change(engine, w, **what); engine.clock.advance(1201)
    text = turn(engine)
    assert AGAIN not in text and 'Do the work the note describes' in text


def test_a_move_in_the_same_turn_is_new_work(engine):
    w = arm(engine, owner_requested=True, note='Check the shop. If it is closed, look again later.')
    engine.tick(); start(engine); engine.intake.pre_api_request(session_id='sid', turn_id='turn', api_mode='chat_completions')
    used = lambda *calls: engine.intake.post_api_request(session_id='sid', turn_id='turn', usage={}, assistant_message=N(tool_calls=list(calls)), assistant_tool_call_count=len(calls))
    used(call('web_search')); used(PULSE)
    assert engine.tool.handle({'action': 'update', 'id': w.id, 'trigger': {'at': 'in 20m'}}, session_id='sid').get('ok')
    used(call('memory')); close(engine); session(engine, busy_since=None, busy_epoch=None); engine.clock.advance(1201)
    assert AGAIN not in turn(engine)


def test_another_change_keeps_what_is_known(engine):
    w = arm(engine, creator='user'); turn(engine, call('send_message')); change(engine, w, title='Report'); later(engine)
    assert AGAIN in turn(engine)


@pytest.mark.parametrize('arguments', [{'name': 'pulse'}, {'calls': {'name': 'pulse'}}, {'calls': '[{"name": "pulse"}]'}])
def test_every_form_hermes_accepts_of_pulse_through_the_bridge_is_no_work(engine, arguments):
    arm(engine, creator='user'); turn(engine, call('tool_call', **arguments)); later(engine)
    assert AGAIN not in turn(engine)


@pytest.mark.parametrize('late, window', [(1800, 3600), (7200, 3600)])
def test_a_late_or_missed_one_does_not_contradict_the_look(clock, late, window):
    from test_wake_live_thread import at_wake, render, setup
    setup(clock); wake = at_wake(clock, creator='agent', owner_requested=True); chat = Session('s')
    said = {worked: render(clock, wake, chat, late_by_s=late, late_window_s=window, downtime_s=late, unanswered=1, worked=worked) for worked in (False, True)}
    if late > window:
        assert 'if an earlier turn did it, say that instead' in said[True] and 'say that instead' not in said[False]
    else:
        assert 'deliver it now' in said[False] and 'deliver it now' not in said[True] and 'say that it is late' in said[True] and AGAIN in said[True]
