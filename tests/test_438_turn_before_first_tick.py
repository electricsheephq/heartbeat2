"""After a crash Hermes can run a queued wake before HeartBeat's first tick. That turn runs here; the crash didn't cut it off (#438)."""
import pytest

from conftest import clock  # noqa: F401
from test_engine import KEY, arm, engine, session, start  # noqa: F401
from test_promises_wait import restarted


@pytest.mark.parametrize('creator', ['agent', 'user'])
def test_a_queued_wake_started_before_the_first_tick_keeps_its_answer(engine, monkeypatch, creator):
    session(engine, busy_since=None, busy_epoch=None)
    w = arm(engine, creator=creator); engine.tick(); assert engine.store.list_occurrences(w.id)[-1].state == 'claimed'
    engine.store.connection.execute("UPDATE occurrences SET pid=1, epoch='1:0:dead.x'"); engine.store.connection.commit()
    new = restarted(engine)
    session(new, busy_since=None, busy_epoch=None)
    new.intake.bindings['sid'] = KEY
    start(new)  # Hermes runs the queued prompt.
    new.clock.advance(1); new.tick()
    assert new.store.list_occurrences(w.id)[-1].state == 'started'
    new.intake.post_api_request(session_id='sid', turn_id='turn', usage={})
    assert new.tool.handle({'action': 'respond', 'outcome': 'done', 'notify': True, 'summary': 'It is time.'}, session_id='sid')['ok']
    assert new.intake.transform_llm_output(response_text='It is time.', session_id='sid', turn_id='turn') is None
    new.intake.on_session_end(session_id='sid', turn_id='turn', completed=True, failed=False, interrupted=False)
    last = new.store.list_occurrences(w.id)[-1]
    assert (last.state, last.delivered, new.store.get_wake(w.id).status) == ('done', True, 'done')
    assert 'cut off' not in (new.store.get_meta('notice:' + KEY) or '')


def test_a_turn_the_crash_did_cut_off_is_still_settled(engine):
    session(engine, busy_since=None, busy_epoch=None)
    w = arm(engine); engine.tick(); start(engine)
    engine.store.connection.execute("UPDATE occurrences SET pid=1, epoch='1:0:dead.x'"); engine.store.connection.commit()
    new = restarted(engine); new.tick()
    assert (new.store.list_occurrences(w.id)[-1].state, new.store.list_occurrences(w.id)[-1].error) == ('interrupted', 'restart')


def test_an_invalid_flight_does_not_keep_the_turn(engine):
    session(engine, busy_since=None, busy_epoch=None)
    w = arm(engine); engine.tick(); start(engine)
    engine.store.connection.execute("UPDATE occurrences SET pid=1, epoch='1:0:dead.x'"); engine.store.connection.commit()
    for flight in engine.intake.flights.values(): flight.invalid = True  # a resume note replayed the prompt
    engine.process_start = True; engine.reconcile()
    assert (engine.store.list_occurrences(w.id)[-1].state, engine.store.list_occurrences(w.id)[-1].error) == ('interrupted', 'restart')
