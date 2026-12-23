"""A repeating wake whose summary is worded like the last one: the owner's own reminder speaks, and an agent's wake says that it won't (#425)."""
import pytest
from heartbeat2.model import RECURRING_KINDS
from test_engine import engine, session, arm, start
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
    assert not said and 'Sun 12:00' in result['not_sent'] and 'respond again' in result['not_sent']


def test_other_words_in_the_same_turn_are_sent(engine):
    arm(engine, 'every'); run(engine); engine.clock.advance(3600)
    session(engine, unanswered_count=0, last_wake_turn_at=None); engine.tick(); start(engine)
    respond = lambda summary: engine.tool.handle({'action': 'respond', 'outcome': 'progress', 'notify': True, 'summary': summary}, session_id='sid')
    assert 'not_sent' in respond('Time for the tablet.')
    assert 'not_sent' not in respond('Time for the evening tablet.')
    assert finish(engine)


def test_nothing_is_said_about_it_when_the_turn_is_silent_or_a_day_has_passed(engine):
    w = arm(engine, 'every'); run(engine); engine.clock.advance(3600)
    result, said = run(engine, notify=False); assert not said and 'not_sent' not in result
    first = next(o for o in engine.store.list_occurrences(w.id) if o.delivered)
    with engine.store.atomic(): engine.store.connection.execute('UPDATE occurrences SET ended_at=? WHERE wake_id=? AND dedupe_key=?', (engine.clock.now() - 86401, w.id, first.dedupe_key))
    engine.clock.advance(3600)
    result, said = run(engine); assert said and 'not_sent' not in result


def test_a_reminder_the_agent_edited_is_the_agents(engine):
    arm(engine, 'every', creator='user', agent_edited=True); run(engine); engine.clock.advance(3600)
    result, said = run(engine); assert not said and 'not_sent' in result
