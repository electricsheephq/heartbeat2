"""Cron minimums follow scheduled fires, with a guard for late starts."""
import random
from datetime import datetime, timezone

import pytest

from heartbeat2 import schedule
from test_engine import arm, end, engine, session, start


TEN = datetime(2026, 11, 30, 10, tzinfo=timezone.utc).timestamp()
QUARTER_HOURLY = '*/15 * * * *'
HOURLY = '0 * * * *'


@pytest.mark.parametrize(('expr', 'minimum', 'start_delay', 'now_delay', 'next_delay'), [
    pytest.param(QUARTER_HOURLY, 900, 5, 5, 900, id='poll-lag'),
    pytest.param(QUARTER_HOURLY, 900, 5, 60, 900, id='minute-turn'),
    pytest.param(HOURLY, 3300, 2, 600, 3600, id='hourly-at-agent-floor'),
    pytest.param(HOURLY, 3600, 2, 600, 3600, id='hourly-at-period'),
    pytest.param(QUARTER_HOURLY, 900, 600, 600, 1800, id='late-start'),
    pytest.param(QUARTER_HOURLY, 900, 0, 1200, 1800, id='long-turn'),
    pytest.param(QUARTER_HOURLY, 900, 0, 900, 1800, id='tick-at-now'),
])
def test_next_cron_after(expr, minimum, start_delay, now_delay, next_delay):
    assert schedule.next_cron_after(
        expr, scheduled=TEN, started=TEN + start_delay, now=TEN + now_delay,
        timezone='UTC', minimum_interval_s=minimum,
    ) == TEN + next_delay


def test_daily_cron_next_fire_is_unchanged():
    scheduled = TEN - 3600
    now = scheduled + 300
    expr = '0 9 * * *'
    assert schedule.next_cron_after(
        expr, scheduled=scheduled, started=now, now=now, timezone='UTC', minimum_interval_s=3300,
    ) == schedule.next_cron(expr, now=now, timezone='UTC', minimum_interval_s=3300) == scheduled + 86400


@pytest.mark.parametrize('minimum', [0, None])
def test_next_cron_after_without_minimum_uses_now(minimum):
    now = TEN + 600
    assert schedule.next_cron_after(
        QUARTER_HOURLY, scheduled=TEN, started=now, now=now, timezone='UTC', minimum_interval_s=minimum,
    ) == schedule.next_cron(QUARTER_HOURLY, now=now, timezone='UTC') == TEN + 900


def run_cadence(engine, creator, expr, minimum, turn_length, hours):
    clock = engine.clock
    first = schedule.next_cron(expr, now=clock.now(), timezone='UTC')
    pause_start = first - 5
    until = pause_start + hours * 3600
    wake = arm(engine, 'cron', creator=creator, trigger_json={'cron': expr},
               base_interval_s=minimum, eff_interval_s=minimum, next_due_at=first)
    assert engine.policy.interval_floor(wake) == minimum
    fires, poller_next = [], []
    due = first
    while due + 5 <= until:
        clock.advance(due + 5 - clock.now())
        engine.tick()
        poller_next.append(engine.store.get_wake(wake.id).next_due_at)
        start(engine)
        key = f't:{due:.17g}'
        assert engine.store.get_occurrence(wake.id, key).started_at == due + 5
        clock.advance(turn_length)
        end(engine, outcome='progress')
        assert engine.store.get_occurrence(wake.id, key).state == 'done'
        fires.append(due)
        due = engine.store.get_wake(wake.id).next_due_at
        assert due > clock.now()
    return wake, pause_start, until, fires, poller_next


@pytest.mark.parametrize(('creator', 'expr', 'minimum', 'turn_length', 'hours', 'count', 'period'), [
    pytest.param('user', QUARTER_HOURLY, 900, 60, 2, 8, 900, id='owner'),
    pytest.param('agent', HOURLY, 3300, 600, 6, 6, 3600, id='agent'),
])
def test_poller_and_governor_keep_cron_cadence(engine, creator, expr, minimum, turn_length, hours, count, period):
    wake, _, _, fires, poller_next = run_cadence(engine, creator, expr, minimum, turn_length, hours)
    expected = [wake.next_due_at + step * period for step in range(count)]
    assert fires == expected
    assert poller_next == [due + period for due in expected]


def test_pause_count_agrees_with_owner_cron_cadence(engine):
    wake, pause_start, until, fires, _ = run_cadence(engine, 'user', QUARTER_HOURLY, 900, 60, 2)
    assert schedule.skipped_fires(wake, pause_start, until, timezone='UTC') == (len(fires), fires[0])


def arm_cron(engine, creator, expr, minimum):
    first = schedule.next_cron(expr, now=engine.clock.now(), timezone='UTC')
    wake = arm(engine, 'cron', creator=creator, trigger_json={'cron': expr},
               base_interval_s=minimum, eff_interval_s=minimum, next_due_at=first)
    return wake, first


@pytest.mark.parametrize(('creator', 'expr', 'minimum', 'start_late', 'turn_length', 'period'), [
    pytest.param('user', QUARTER_HOURLY, 900, 240, 60, 900, id='owner-4min-late'),
    pytest.param('agent', HOURLY, 3300, 600, 300, 3600, id='agent-10min-late'),
])
def test_a_late_start_does_not_skip_the_next_tick(engine, creator, expr, minimum, start_late, turn_length, period):
    # Chat spacing or a busy chat can start a turn minutes after the poller took up its tick; the next tick still runs.
    wake, first = arm_cron(engine, creator, expr, minimum)
    engine.clock.advance(first + 5 - engine.clock.now())
    engine.tick()
    engine.clock.advance(first + start_late - engine.clock.now())
    start(engine)
    engine.clock.advance(turn_length)
    end(engine, outcome='progress')
    assert engine.store.get_wake(wake.id).next_due_at == first + period


def tick_until_injected(engine, limit, step=5):
    calls = len(engine.ctx.calls)
    while engine.clock.now() < limit:
        engine.clock.advance(step)
        engine.tick()
        if len(engine.ctx.calls) > calls:
            return engine.clock.now()
    return None


def test_a_tick_during_a_late_gateway_turn_waits_for_wake_spacing(engine):
    # The gateway accepts the 10:00 turn at once but starts it at 10:09:55, behind an owner turn, and it runs past
    # 10:15. The 10:15 tick is kept and waits for the turn; wake spacing counts from the real start, not the hand-off.
    wake, first = arm_cron(engine, 'user', QUARTER_HOURLY, 900)
    engine.clock.advance(first + 5 - engine.clock.now())
    engine.tick()
    engine.clock.advance(first + 595 - engine.clock.now())
    start(engine)
    assert engine.store.get_session(wake.session_key).last_wake_turn_at == first + 595
    engine.clock.advance(first + 905 - engine.clock.now())
    engine.tick()
    assert engine.store.get_occurrence(wake.id, f't:{first + 900:.17g}').state == 'pending'
    engine.clock.advance(first + 995 - engine.clock.now())
    end(engine, outcome='progress')
    spacing = engine.policy.wake_spacing_minutes * 60
    assert tick_until_injected(engine, first + 1800) == first + 595 + spacing
    assert engine.store.get_wake(wake.id).next_due_at == first + 1800


def test_a_tick_queued_behind_an_interrupted_turn_still_runs(engine):
    # The 10:00 turn is still running at 10:15, then ends interrupted: the 10:15 tick that waited for it still runs.
    wake, first = arm_cron(engine, 'user', QUARTER_HOURLY, 900)
    engine.clock.advance(first + 5 - engine.clock.now())
    engine.tick()
    start(engine)
    engine.clock.advance(first + 905 - engine.clock.now())
    engine.tick()
    key = f't:{first + 900:.17g}'
    assert engine.store.get_occurrence(wake.id, key).state == 'pending'
    engine.clock.advance(30)
    engine.intake.on_session_end(session_id='sid', turn_id='turn', completed=False, failed=False, interrupted=True)
    assert engine.store.get_occurrence(wake.id, f't:{first:.17g}').state == 'interrupted'
    assert tick_until_injected(engine, first + 1800) is not None
    assert engine.store.get_occurrence(wake.id, key).state == 'claimed'


def test_an_older_turn_end_does_not_move_a_queued_ticks_schedule_back(engine):
    # An owner */5 cron keeps its expression at the 15-minute floor. The gateway starts the 10:00 turn at 10:09:55;
    # at 10:15:05 the poller queues 10:15 and schedules 10:30. The 10:00 turn ending at 10:16:35 must not bring 10:20 back.
    wake, first = arm_cron(engine, 'user', '*/5 * * * *', 900)
    engine.clock.advance(first + 5 - engine.clock.now())
    engine.tick()
    engine.clock.advance(first + 595 - engine.clock.now())
    start(engine)
    engine.clock.advance(first + 905 - engine.clock.now())
    engine.tick()
    assert engine.store.get_wake(wake.id).next_due_at == first + 1800
    engine.clock.advance(first + 995 - engine.clock.now())
    end(engine, outcome='progress')
    assert engine.store.get_wake(wake.id).next_due_at == first + 1800
    assert tick_until_injected(engine, first + 1800) == first + 1195
    start(engine)
    engine.clock.advance(first + 1205 - engine.clock.now())
    engine.tick()
    assert engine.store.get_occurrence(wake.id, f't:{first + 1200:.17g}') is None
    engine.clock.advance(30)
    end(engine, outcome='progress')
    assert engine.store.get_wake(wake.id).next_due_at == first + 1800


def test_a_non_numeric_tick_key_schedules_from_now(engine):
    # Only test helpers write such keys; the turn end falls back to measuring from now instead of raising.
    wake, first = arm_cron(engine, 'user', QUARTER_HOURLY, 900)
    engine.store.cas_wake(wake.id, 'active', next_due_at=None)
    engine.store.add_occurrence(wake.id, 't:test')
    engine.tick()
    start(engine)
    engine.clock.advance(60)
    end(engine, outcome='progress')
    now = engine.clock.now()
    assert engine.store.get_wake(wake.id).next_due_at == schedule.next_cron(
        QUARTER_HOURLY, now=now, timezone='UTC', minimum_interval_s=900)


SIM_CRONS = [('*/5 * * * *', 'user'), ('*/15 * * * *', 'user'), ('*/30 * * * *', 'agent'), ('0 * * * *', 'agent'),
             ('*/15 * * * *', 'agent'), ('*/10 * * * *', 'user')]


def simulate(engine, seed, hours=4, step=15):
    """One seeded timeline through the real poller: gateway start delays, short and long turns, interrupted turns and
    owner busy holds. Returns (expr, minimum, starts) with starts as (time, dedupe_key) for every wake turn."""
    r = random.Random(seed)
    expr, creator = SIM_CRONS[seed % len(SIM_CRONS)]
    turns = []
    for _ in range(60):
        delay = 0 if r.random() < 0.5 else r.choice([r.uniform(5, 120), r.uniform(120, 560)])
        length = r.choice([r.uniform(10, 90), r.uniform(90, 600), r.uniform(600, 1500)])
        turns.append((round(delay / 15) * 15, round(length / 15) * 15, r.random() < 0.1))
    holds = sorted((r.uniform(0, hours * 3600), r.uniform(60, 1200)) for _ in range(r.randint(0, 4)))
    minimum = 900 if creator == 'user' else 3300
    wake, first = arm_cron(engine, creator, expr, minimum)
    assert engine.policy.interval_floor(wake) == minimum
    t0 = first - 5
    engine.clock.advance(t0 - engine.clock.now())
    starts, injections, queued, turn_end, interrupt, hold_until, next_hold = [], 0, None, None, False, None, 0
    while engine.clock.now() < t0 + hours * 3600:
        engine.clock.advance(step)
        now = engine.clock.now()
        if hold_until is not None and now >= hold_until:
            session(engine, busy_since=None)
            hold_until = None
        while next_hold < len(holds) and t0 + holds[next_hold][0] <= now:
            if hold_until is None and queued is None and turn_end is None:
                session(engine, busy_since=now)
                hold_until = now + holds[next_hold][1]
            next_hold += 1
        calls = len(engine.ctx.calls)
        engine.tick()
        if len(engine.ctx.calls) > calls:
            delay, length, interrupt = turns[injections % len(turns)]
            injections += 1
            queued = (now + delay, length)
        if queued is not None and now >= queued[0]:
            start(engine)
            starts.append((now, engine.intake.flights['sid'].dedupe_key))
            turn_end, queued = now + queued[1], None
        if turn_end is not None and now >= turn_end:
            if interrupt:
                engine.intake.on_session_end(session_id='sid', turn_id='turn', completed=False, failed=False, interrupted=True)
            else:
                end(engine, outcome='progress')
            turn_end = None
    return expr, minimum, starts


@pytest.mark.parametrize('seed', [0, 1, 3, 5, 53, 54])
def test_seeded_timelines_keep_the_minimum_and_the_spacing(engine, seed):
    # Two scheduled ticks that both run are at least the minimum apart, and two wake turns start at least the chat's
    # wake spacing apart, however late the gateway starts a turn, how long it runs or whether it is interrupted.
    expr, minimum, starts = simulate(engine, seed)
    ticks = sorted(float(key[2:]) for _, key in starts if key.startswith('t:'))
    assert len(ticks) >= 4
    assert [b - a for a, b in zip(ticks, ticks[1:]) if b - a < minimum] == []
    spacing = engine.policy.wake_spacing_minutes * 60
    assert [b[0] - a[0] for a, b in zip(starts, starts[1:]) if b[0] - a[0] < spacing] == []


def test_pause_count_includes_the_tick_after_an_overdue_cron():
    # Paused 5 s after 10:00 with 10:00 still due: the poller would schedule 10:15, which the pause to 10:20 skips.
    from heartbeat2.model import Wake
    wake = Wake('agent:main:telegram:dm:unit', 'Check.', 'cron', next_due_at=TEN, eff_interval_s=900,
                trigger_json={'cron': QUARTER_HOURLY})
    assert schedule.skipped_fires(wake, TEN + 5, TEN + 1200, timezone='UTC') == (1, TEN + 900)
