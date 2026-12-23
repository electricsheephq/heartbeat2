"""A repeating wake whose summary is worded like the last one: the owner's own reminder speaks, and an agent's wake says that it won't (#425)."""
from dataclasses import replace
import pytest
from test_engine import engine, session, arm, start, fold
from conftest import clock


def run(e, summary='Time for the tablet.', notify=True, **args):
    """One turn; what respond answers, and whether the reply reached the chat."""
    for w in e.store.list_wakes(): e.store.cas_wake(w.id, 'active', next_due_at=e.clock.now())
    session(e, unanswered_count=0, last_wake_turn_at=None)
    n = len(e.ctx.calls); e.tick(); assert len(e.ctx.calls) == n + 1
    start(e); e.intake.post_api_request(session_id='sid', turn_id='turn', usage={})
    result = e.tool.handle({'action': 'respond', 'outcome': 'progress', 'notify': notify, 'summary': summary, **args}, session_id='sid'); assert result['ok']
    return result, finish(e)


def finish(e):
    said = e.intake.transform_llm_output(response_text='Your tablet!', session_id='sid', turn_id='turn') is None
    e.intake.on_session_end(session_id='sid', turn_id='turn', completed=True, failed=False, interrupted=False)
    return said


@pytest.mark.parametrize('kind, trigger', [('every', {}), ('cron', {'cron': '0 * * * *'}), ('self', {})])
def test_the_owners_own_repeating_reminder_speaks_every_time(engine, kind, trigger):
    w = arm(engine, kind, creator='user', trigger_json=trigger)
    for n in range(3):
        result, said = run(engine)
        assert said and 'not_sent' not in result, n
        engine.clock.advance(3600)
    assert engine.store.get_wake(w.id).delivered == 3


def test_the_agent_is_told_that_the_same_words_are_not_sent(engine):
    arm(engine, 'every'); assert run(engine) == ({'ok': True, 'clamped': {}}, True)
    engine.clock.advance(3600)
    result, said = run(engine)
    assert not said and 'Sun 12:00' in result['not_sent'] and 'respond again' in result['not_sent'] and 'SILENT' not in result['not_sent']


def test_other_words_in_the_same_turn_are_sent(engine):
    arm(engine, 'every'); run(engine); engine.clock.advance(3600)
    session(engine, unanswered_count=0, last_wake_turn_at=None); engine.tick(); start(engine)
    respond = lambda summary: engine.tool.handle({'action': 'respond', 'outcome': 'progress', 'notify': True, 'summary': summary}, session_id='sid')
    assert 'not_sent' in respond('Time for the tablet.')
    assert 'not_sent' not in respond('Time for the evening tablet.')
    assert finish(engine)


def test_nothing_is_said_about_it_when_the_turn_is_silent(engine):
    arm(engine, 'every'); run(engine); engine.clock.advance(3600)
    result, said = run(engine, notify=False); assert not said and 'not_sent' not in result


def test_the_same_words_count_for_a_day(engine):
    w = arm(engine, 'every'); run(engine)
    first, = engine.store.list_occurrences(w.id); w = engine.store.get_wake(w.id)
    engine.clock.advance(86400); assert engine.said_already(w, first) == first
    engine.clock.advance(1); assert engine.said_already(w, first) is None


def test_a_reminder_the_agent_edited_is_the_agents(engine):
    arm(engine, 'every', creator='user', agent_edited=True); run(engine); engine.clock.advance(3600)
    result, said = run(engine); assert not said and 'not_sent' in result


@pytest.mark.parametrize('extra', [dict(role='care'), dict(kind='file', trigger_json={'path': '/x'}), dict(kind='owner_silent', trigger_json={'after': 7200})])
def test_other_wakes_of_the_owner_keep_the_rule(engine, extra):
    w = arm(engine, 'every', creator='user'); run(engine)
    first, = engine.store.list_occurrences(w.id); w = replace(engine.store.get_wake(w.id), **extra)
    assert engine.said_already(w, first) == first


def test_a_report_back_always_speaks(engine):
    w = arm(engine, 'every'); run(engine)
    first, = engine.store.list_occurrences(w.id)
    assert engine.said_already(replace(w, trigger_json={'report_back': True}), first) is None


def test_a_message_that_never_arrived_does_not_count(engine):
    w = arm(engine, 'every'); run(engine)
    first, = engine.store.list_occurrences(w.id)
    with engine.store.atomic(): engine.store.connection.execute('UPDATE occurrences SET delivered=0 WHERE wake_id=?', (w.id,))
    assert engine.said_already(w, first) is None


def second_turn(e, between=lambda: None):
    """The same words an hour later; `between` happens after the turn began and before respond."""
    arm(e, 'every'); run(e); e.clock.advance(3600)
    session(e, unanswered_count=0, last_wake_turn_at=None); e.tick(); start(e); between()
    result = e.tool.handle({'action': 'respond', 'outcome': 'progress', 'notify': True, 'summary': 'Time for the tablet.'}, session_id='sid')
    return result, finish(e)


def test_an_answer_to_the_owner_in_the_same_turn_is_sent_and_nothing_else_is_said(engine):
    result, said = second_turn(engine, lambda: fold(engine))
    assert said and 'not_sent' not in result


def test_held_messages_have_their_own_explanation(engine):
    def hold():
        with engine.store.atomic(): engine.store.connection.execute("UPDATE occurrences SET force_silent=1 WHERE state='started'")
    result, said = second_turn(engine, hold)
    assert not said and 'not_sent' not in result


def test_in_an_app_window_the_agent_is_asked_for_silent(engine):
    result, _ = second_turn(engine, lambda: [engine.store.cas_wake(w.id, 'active', platform='tui') for w in engine.store.list_wakes()])
    assert result['not_sent'].endswith('reply with exactly [SILENT]: this app window shows anything you write.')
