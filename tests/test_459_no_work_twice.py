"""A reminder whose turn ran a tool and never answered comes back once, to look and report, not to do the work again (#459)."""
import json
from types import SimpleNamespace as N

import pytest

from heartbeat2.poller import UNANSWERED_MAX
from test_408_later import close, respond
from test_engine import KEY, arm, engine, session, start  # noqa: F401

AGAIN = 'Do not do that work again'


def call(name, **arguments):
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
def test_after_a_turn_that_ran_a_tool_it_comes_once_more_only_to_report(engine, calls):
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
    for route in ({'platform': 'subagent'}, {'turn_id': 'other'}):
        engine.intake.post_api_request(**{'session_id': 'sid', 'turn_id': 'turn', 'usage': {}, 'assistant_message': N(tool_calls=[call('terminal')]), 'assistant_tool_call_count': 1, **route})
    engine.intake.post_api_request(session_id='sid', turn_id='turn', usage={}, assistant_message=N(tool_calls=None), assistant_tool_call_count=0)
    close(engine); session(engine, busy_since=None, busy_epoch=None); later(engine)
    assert AGAIN not in turn(engine)
