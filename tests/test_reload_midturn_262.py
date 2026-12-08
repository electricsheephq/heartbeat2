"""Gateway Intake state across in-process reloads (#262)."""
from contextlib import ExitStack
import sys

import pytest

from heartbeat2.poller import Poller
from heartbeat2.store import Store
from heartbeat2.tool import NOT_IN_FLIGHT
from test_engine import KEY, arm, engine, pending, start  # noqa: F401 (fixture)


TURN_STATE = ('flights', 'children', 'bindings', 'turns', 'anchors', 'inbounds', 'owner_turns')
RESPOND = dict(action='respond', outcome='no_change', notify=False, summary='same')


@pytest.fixture
def reopen(engine):
    with ExitStack() as stack:
        def open_engine(*, path=engine.store.path, backend=False):
            store = stack.enter_context(Store(path, engine.clock, backend=backend))
            e = Poller(engine.ctx, store, engine.policy, engine.clock, session_key_fn=lambda: KEY,
                       paused=lambda: False, jitter=lambda: 0, compression_tip=lambda sid: sid)
            stack.callback(e.close)
            return e
        yield open_engine


def _start(e):
    w = arm(e)
    o = pending(e, w)
    e.dispatch(o)
    start(e)
    o = e.store.get_occurrence(w.id, o.dedupe_key)
    assert (o.state, o.attempt) == ('started', 1)
    return o


def test_same_resolved_gateway_db_shares_all_turn_state_and_one_lock(engine, reopen, tmp_path):
    _start(engine)
    engine.intake.subagent_start(parent_session_id='sid', child_session_id='child')
    alias = tmp_path / 'alias'
    alias.symlink_to(engine.store.path.parent, target_is_directory=True)
    reloaded = reopen(path=alias / engine.store.path.name)
    assert reloaded.store.thread_lock is engine.store.thread_lock
    for name in TURN_STATE:
        assert getattr(reloaded.intake, name) is getattr(engine.intake, name), name
    assert reloaded.intake.children['child'] is engine.intake.flights['sid']


def test_other_profile_and_backend_view_cannot_see_gateway_flight(engine, reopen, tmp_path):
    _start(engine)
    other = reopen(path=tmp_path / 'other-profile' / 'pulse.db')
    backend = reopen(backend=True)
    second_backend = reopen(backend=True)
    for isolated in (other, backend, second_backend):
        assert isolated.store.thread_lock is not engine.store.thread_lock
        for name in TURN_STATE:
            assert getattr(isolated.intake, name) is not getattr(engine.intake, name), name
        assert isolated.intake.flight_for('sid', KEY) is None
    assert backend.intake.flights is not second_backend.intake.flights
    assert backend.store.thread_lock is not second_backend.store.thread_lock


@pytest.mark.parametrize('reloads', [1, 2])
def test_carried_flight_responds_and_finishes_after_reconcile(engine, reopen, reloads):
    o = _start(engine)
    f = engine.intake.flights['sid']
    for _ in range(reloads):
        reloaded = reopen()
        reloaded.reconcile()
        assert reloaded.intake.flights['sid'] is f
        assert reloaded.store.get_occurrence(o.wake_id, o.dedupe_key).state == 'started'
    assert reloaded.tool.handle(RESPOND, session_id='sid')['ok']
    reloaded.intake.on_session_end(session_id='sid', turn_id='turn', completed=True)
    final = reloaded.store.get_occurrence(o.wake_id, o.dedupe_key)
    assert (final.state, final.attempt, final.outcome) == ('done', 1, 'no_change')
    assert reloaded.store.get_meta('recovered:'+o.id) is None
    assert 'sid' not in engine.intake.flights


def test_pre_bridge_registry_flight_survives_reload(engine, reopen, monkeypatch):
    o = _start(engine)
    store = engine.store
    state = store.turn_state
    flight = state.flights['sid']
    vars(flight).pop('bridge_touches', None)
    # Model the registry and flight inherited from the pre-bridge plugin.
    monkeypatch.setattr(sys, '_heartbeat2_gateway_turn_state_v1',
                        {(store.path.resolve(), 'gateway'): (store.thread_lock, state)}, raising=False)
    monkeypatch.setattr(sys, '_heartbeat2_gateway_turn_state_v2', {}, raising=False)

    reloaded = reopen()
    reloaded.reconcile()
    assert reloaded.store.get_occurrence(o.wake_id, o.dedupe_key).state == 'started'
    assert reloaded.intake.flights['sid'] is flight
    assert reloaded.tool.handle(RESPOND, session_id='sid')['ok']
    reloaded.intake.on_session_end(session_id='sid', turn_id='turn', completed=True)
    finished = reloaded.store.get_occurrence(o.wake_id, o.dedupe_key)
    assert (finished.state, finished.attempt, finished.outcome) == ('done', 1, 'no_change')


@pytest.mark.parametrize(('field', 'mismatch'), [('attempt', 2), ('dedupe_key', 't:other')])
def test_carried_flight_with_wrong_attempt_or_dedupe_is_refused(engine, reopen, field, mismatch):
    o = _start(engine)
    reloaded = reopen()
    f = reloaded.intake.flights['sid']
    setattr(f, field, mismatch)
    assert reloaded.tool.handle(RESPOND, session_id='sid') == NOT_IN_FLIGHT
    current = reloaded.store.get_occurrence(o.wake_id, o.dedupe_key)
    assert (current.state, current.attempt, current.outcome) == ('started', 1, None)


def test_fresh_process_starts_empty_and_interrupts_old_started_row(engine, reopen, monkeypatch):
    o = _start(engine)
    monkeypatch.delattr(sys, '_heartbeat2_gateway_turn_state_v1')
    monkeypatch.delattr(sys, '_heartbeat2_process_nonce')
    restarted = reopen()
    assert all(not getattr(restarted.intake, name) for name in TURN_STATE)
    assert restarted.store.thread_lock is not engine.store.thread_lock
    restarted.reconcile()
    final = restarted.store.get_occurrence(o.wake_id, o.dedupe_key)
    assert (final.state, final.attempt, final.error) == ('interrupted', 1, 'restart')


def test_acks_settles_carried_row_if_turn_end_is_lost(engine, reopen, monkeypatch):
    monkeypatch.setenv('HERMES_AGENT_TIMEOUT', '1800')
    o = _start(engine)
    reloaded = reopen()
    reloaded.reconcile()
    assert reloaded.store.get_occurrence(o.wake_id, o.dedupe_key).state == 'started'
    engine.clock.advance(18000)
    with reloaded.store.atomic():
        reloaded.acks()
    final = reloaded.store.get_occurrence(o.wake_id, o.dedupe_key)
    assert (final.state, final.error) == ('interrupted', 'no_session_end')
