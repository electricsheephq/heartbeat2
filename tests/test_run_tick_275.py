"""A recurring tick keeps its own retry budget after an unstarted /pulse run."""
import json
from types import SimpleNamespace

import pytest

from heartbeat2 import commands, policy
from heartbeat2.model import Wake
from heartbeat2.poller import ACK_QUEUED_MAX_S
from test_app_sessions import bind
from test_engine import KEY, arm, engine, session
from test_shared_route_hold_227 import HOLD, TOPIC, WAIT_NOTICE, inject_three, notices, only_row, topic
from test_v039 import command, snapshot


@pytest.fixture
def accepted_run(engine, command):
    wake = arm(engine, 'every', creator='user', role=True,
               next_due_at=engine.clock.now()+600)
    assert command('run '+wake.id).startswith('Queued ')
    engine.tick()
    run, = engine.store.list_occurrences(wake.id)
    assert (run.state, run.attempt, run.started_at) == ('claimed', 1, None)
    assert engine.store.get_meta('accepted:'+run.id) == '1'
    return wake, run


@pytest.fixture
def tick_during_refund(engine, accepted_run):
    wake, run = accepted_run
    advance_to_due(engine, wake)
    # Keep dispatch from spending attempt one before we can inspect the new row.
    session(engine, busy_since=engine.clock.now(), busy_epoch=engine.epoch)
    engine.tick()
    return wake, run


def advance_to_due(engine, wake):
    engine.clock.advance(wake.next_due_at-engine.clock.now())
    # The run was accepted longer ago than a busy DM may stretch the wait (#327), so this poll refunds it.
    engine.store.connection.execute('UPDATE occurrences SET claimed_at=claimed_at-? WHERE state=?',
                                    (ACK_QUEUED_MAX_S, 'claimed'))


def scheduled_key(wake):
    return f't:{wake.next_due_at:.17g}'


def test_due_tick_supersedes_run_refunded_in_the_same_poll(engine, tick_during_refund):
    wake, run = tick_during_refund
    retired = engine.store.get_occurrence(wake.id, run.dedupe_key)
    assert (retired.state, retired.error, retired.force_silent, retired.attempt) == (
        'superseded', 'superseded_by_tick', True, 1)
    assert retired.started_at is None and retired.ended_at == engine.clock.now()
    assert engine.store.get_meta('accepted:'+retired.id) == '1'

    scheduled, = engine.store.list_occurrences(wake.id, state='pending')
    assert (scheduled.dedupe_key, scheduled.attempt, scheduled.payload_json) == (scheduled_key(wake), 0, [])
    assert engine.store.get_meta('accepted:'+scheduled.id) is None
    assert engine.store.get_wake(wake.id).next_due_at > engine.clock.now()


def test_scheduled_tick_gets_all_three_attempts(engine, tick_during_refund):
    wake, run = tick_during_refund
    session(engine, busy_since=None, busy_epoch=None)
    key = scheduled_key(wake)
    for attempt in (1, 2, 3):
        engine.tick()
        scheduled = engine.store.get_occurrence(wake.id, key)
        assert scheduled is not None, 'scheduled occurrence was swallowed by the manual run'
        assert (scheduled.state, scheduled.attempt) == ('claimed', attempt)
        assert engine.store.get_meta('accepted:'+scheduled.id) == str(attempt)
        assert f'⟦pulse o:{scheduled.id} a:{attempt}⟧' in engine.ctx.calls[-1][0]
        engine.clock.advance(600)
    engine.tick()
    scheduled = engine.store.get_occurrence(wake.id, key)
    assert (scheduled.state, scheduled.error, scheduled.attempt) == ('dead', 'ack_timeout', 3)
    assert engine.store.get_occurrence(wake.id, run.dedupe_key).state == 'superseded'
    assert len(engine.ctx.calls) == 4  # One manual accept, then three scheduled accepts.
    assert 'A wake was not acknowledged after three attempts.' in json.loads(engine.store.get_meta('notice:'+KEY))


def test_due_tick_keeps_manual_run_waiting_for_topic_owner(topic):
    e = topic
    wake = e.store.create_wake(Wake(
        TOPIC, 'Check the task.', 'every', platform='telegram', chat_type='group', chat_id='unit',
        armed_session_id='sid', next_due_at=e.clock.now()+3600,
        base_interval_s=3600, eff_interval_s=3600,
    ))
    ctx = SimpleNamespace(get_engine=lambda: e)
    assert commands.handle('run '+wake.id, ctx).startswith('Queued ')
    run = inject_three(e, wake)
    assert run.dedupe_key.startswith('r:') and run.started_at is None
    e.clock.advance(601)
    e.tick()
    held = only_row(e, wake)
    assert (held.state, held.attempt, held.held_reason) == ('pending', 3, HOLD)
    assert held.held_since is not None
    assert notices(e, TOPIC) == [WAIT_NOTICE]

    advance_to_due(e, wake)
    e.clock.advance(1)
    e.tick()

    assert e.store.get_occurrence(wake.id, run.dedupe_key) == held
    assert e.store.get_occurrence(wake.id, scheduled_key(wake)) is None
    assert e.store.get_wake(wake.id).next_due_at > e.clock.now()
    assert len(e.ctx.calls) == 3
    assert notices(e, TOPIC) == [WAIT_NOTICE]


def test_due_tick_keeps_manual_run_waiting_for_closed_app(engine, monkeypatch):
    monkeypatch.setattr(policy, 'local_injection_supported', lambda: True)
    session(engine, platform='desktop')
    bind(monkeypatch, 'desktop')
    wake = arm(engine, 'every', platform='desktop', next_due_at=engine.clock.now()+30)
    engine.ctx.accept = False
    ctx = SimpleNamespace(get_engine=lambda: engine)
    assert commands.handle('run '+wake.id, ctx).startswith('Queued ')
    engine.tick()
    run, = engine.store.list_occurrences(wake.id)
    assert run.dedupe_key.startswith('r:')
    assert (run.state, run.error, run.attempt) == ('pending', 'app_closed', 1)
    retry_at = float(engine.store.get_meta('not_before:'+run.id))
    assert engine.clock.now() < wake.next_due_at < retry_at == engine.clock.now()+60
    assert len(engine.ctx.calls) == 1

    advance_to_due(engine, wake)
    engine.tick()

    assert engine.store.get_occurrence(wake.id, run.dedupe_key) == run
    assert engine.store.get_occurrence(wake.id, scheduled_key(wake)) is None
    assert engine.store.get_wake(wake.id).next_due_at > engine.clock.now()
    assert float(engine.store.get_meta('not_before:'+run.id)) == retry_at
    assert len(engine.ctx.calls) == 1


def test_untried_busy_run_still_coalesces_the_tick(engine, command):
    wake = arm(engine, 'every', next_due_at=engine.clock.now()+60)
    session(engine, busy_since=engine.clock.now(), busy_epoch=engine.epoch)
    assert command('run '+wake.id).startswith('Queued ')
    engine.tick()
    run, = engine.store.list_occurrences(wake.id)
    assert run.dedupe_key.startswith('r:')
    assert (run.state, run.error, run.attempt) == ('pending', 'busy', 0)
    advance_to_due(engine, wake)
    engine.tick()
    assert engine.store.list_occurrences(wake.id) == [run]
    assert engine.store.get_wake(wake.id).next_due_at > engine.clock.now()
    assert not engine.ctx.calls


def test_in_flight_manual_run_stays_claimed_when_tick_is_due(engine, accepted_run):
    wake, run = accepted_run
    # The manual claim is only five minutes old when the scheduled tick arrives.
    earlier_due = engine.clock.now()+300
    assert engine.store.cas_wake(wake.id, 'active', next_due_at=earlier_due)
    engine.clock.advance(300)
    engine.tick()
    assert engine.store.get_occurrence(wake.id, run.dedupe_key) == run
    scheduled, = engine.store.list_occurrences(wake.id, state='pending')
    assert (scheduled.dedupe_key, scheduled.attempt) == (f't:{earlier_due:.17g}', 0)
    assert scheduled.error == 'wake_spacing'
    assert len(engine.ctx.calls) == 1


def test_superseded_run_history_desk_and_preview(engine, command, tick_during_refund):
    wake, run = tick_during_refund
    before = snapshot(engine)
    history = command('why '+wake.id)
    assert f'{run.dedupe_key} · superseded · superseded by tick ·' in history
    assert f'{scheduled_key(wake)} · pending · busy ·' in history
    desk = command('desk')
    role_line, = [line for line in desk.splitlines() if line.startswith(f'- role {wake.id} ')]
    assert '· last: none · next ' in role_line and '· today 0/' in role_line
    preview = command('test '+wake.id)
    assert 'Would run now: no — chat is busy' in preview
    assert f'⟦pulse o:{wake.id}/{scheduled_key(wake)} a:1⟧' in preview
    assert '/pulse run).' not in preview
    assert snapshot(engine) == before
    assert len(engine.ctx.calls) == 1


@pytest.mark.parametrize('other_key, accepted, add_tick', [
    ('r:older', True, True),
    ('r:untried', False, False),
    ('t:older', True, False),
])
def test_all_pending_rows_must_be_accepted_manual_runs(engine, accepted_run, other_key, accepted, add_tick):
    wake, run = accepted_run
    assert engine.store.add_occurrence(wake.id, other_key)
    if accepted:
        assert engine.store.claim(wake.id, other_key, epoch=engine.epoch, pid=1)
        other = engine.store.get_occurrence(wake.id, other_key)
        engine.store.set_meta('accepted:'+other.id, '1')
        assert engine.store.refund(wake.id, other_key, attempt=1)
    advance_to_due(engine, wake)
    session(engine, busy_since=engine.clock.now(), busy_epoch=engine.epoch)
    engine.tick()
    scheduled = engine.store.get_occurrence(wake.id, scheduled_key(wake))
    assert (scheduled is not None) == add_tick
    for key in (run.dedupe_key, other_key):
        row = engine.store.get_occurrence(wake.id, key)
        assert row.state == ('superseded' if add_tick else 'pending')


def test_existing_tick_key_does_not_retire_a_refunded_run(engine, accepted_run):
    wake, run = accepted_run
    assert engine.store.add_occurrence(wake.id, scheduled_key(wake), state='skipped')
    advance_to_due(engine, wake)
    session(engine, busy_since=engine.clock.now(), busy_epoch=engine.epoch)
    engine.tick()
    run = engine.store.get_occurrence(wake.id, run.dedupe_key)
    assert (run.state, run.error, run.attempt) == ('pending', 'busy', 1)
    assert engine.store.get_occurrence(wake.id, scheduled_key(wake)).state == 'skipped'
    assert engine.store.get_wake(wake.id).next_due_at > engine.clock.now()
