"""Timed pauses report the recurring fires inside their pause window."""
from dataclasses import asdict, replace
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from test_v038 import arm, command, engine, pause


FIRST = 'Mon 30 Nov 09:00'
SINGLE = f'This pause skips 1 scheduled fire at {FIRST}.'


def daily_cron(engine):
    tz = ZoneInfo('Asia/Seoul')
    engine.policy = replace(engine.policy, timezone=tz.key)
    engine.clock.wall = datetime(2026, 11, 29, 23, tzinfo=tz).timestamp()
    return arm(engine, 'cron', role=True, title='Daily role',
               trigger_json={'kind': 'cron', 'cron': '0 9 * * *'},
               next_due_at=engine.clock.now() + 10 * 3600)


def assert_original_tool_reply(engine, wake, result, reason):
    stored = engine.store.get_wake(wake.id)
    assert (stored.status, stored.status_reason) == ('paused', reason)
    assert result == {'ok': True, 'armed': False, 'wake': asdict(stored), 'clamped': {}, 'cache': ''}


def test_tool_cron_counts_a_fire_at_the_pause_end(engine):
    wake = daily_cron(engine)
    result = pause(engine, wake.id, pause_for='10h')
    assert result.get('skips') == {'fires': 1, 'first': FIRST}
    assert result['receipt'] == SINGLE


def test_tool_pause_before_next_fire_keeps_original_reply(engine):
    wake = daily_cron(engine)
    assert_original_tool_reply(engine, wake, pause(engine, wake.id, pause_for='2h'), 'agent_timed')


@pytest.mark.parametrize(('due_in', 'duration', 'count'), [(3600, '5h', 3), (0, '2h', 1)])
def test_tool_every_counts_stored_cadence_inside_window(engine, due_in, duration, count):
    wake = arm(engine, 'every', trigger_json={'kind': 'every', 'every': '1h'},
               eff_interval_s=7200, next_due_at=engine.clock.now() + due_in)
    result = pause(engine, wake.id, pause_for=duration)
    assert result.get('skips', {}).get('fires') == count


@pytest.mark.parametrize('limits', [{'expires_in': 3 * 3600 + 60}, {'max_fires': 5, 'fires': 3}])
def test_tool_count_stops_at_expiry_and_max_fires(engine, limits):
    now = engine.clock.now()
    fields = {'expires_at': now + limits['expires_in']} if 'expires_in' in limits else {
        'max_fires': limits['max_fires'], 'fires': limits['fires']}
    wake = arm(engine, 'every', trigger_json={'kind': 'every', 'every': '1h'},
               eff_interval_s=3600, next_due_at=now + 3600, **fields)
    result = pause(engine, wake.id, pause_for='10h')
    assert result.get('skips', {}).get('fires') == (3 if 'expires_in' in limits else 2)


def test_tool_overdue_every_counts_from_the_pause_start_like_the_poller(engine):
    # Due 30 min ago, 2 h cadence, paused for 1 h 45 min: the poller would run the overdue tick now and the next one
    # 2 h from now, after the pause ends, so no scheduled fire falls inside the pause.
    now = engine.clock.now()
    wake = arm(engine, 'every', trigger_json={'kind': 'every', 'every': '2h'},
               eff_interval_s=7200, next_due_at=now - 1800)
    result = pause(engine, wake.id, pause_for='1h45m')
    assert result.get('ok') and engine.store.get_wake(wake.id).status == 'paused', result
    assert 'skips' not in result


def test_tool_every_count_is_labelled_an_estimate(engine):
    # Each later fire of a plain every wake carries the poller's jitter, so the count is "about"; cron stays exact.
    wake = arm(engine, 'every', trigger_json={'kind': 'every', 'every': '2h'},
               eff_interval_s=7200, next_due_at=engine.clock.now() + 3600)
    result = pause(engine, wake.id, pause_for='4h')
    assert result['skips'] == {'fires': 2, 'first': result['skips']['first'], 'approx': True}
    assert result['receipt'].startswith('This pause skips about 2 scheduled fires (first at ')


def test_tool_anchored_every_keeps_wall_time_over_dst(engine):
    tz = ZoneInfo('America/New_York')
    engine.policy = replace(engine.policy, timezone=tz.key)
    engine.clock.wall = datetime(2026, 3, 7, tzinfo=tz).timestamp()
    wake = arm(engine, 'every', trigger_json={'kind': 'every', 'every': '1d', 'at': '09:00'},
               eff_interval_s=86400, next_due_at=datetime(2026, 3, 7, 9, tzinfo=tz).timestamp())
    result = pause(engine, wake.id, pause_for='32h')
    assert result.get('skips') == {'fires': 2, 'first': 'Sat 07 Mar 09:00'}


def test_tool_pause_reports_at_least_when_the_count_is_capped(engine):
    wake = arm(engine, 'every', trigger_json={'kind': 'every', 'every': '2h'},
               eff_interval_s=7200, next_due_at=engine.clock.now() + 7200)
    result = pause(engine, wake.id, pause_for='5d')
    assert result.get('skips', {}).get('fires') == 50
    assert 'at least 50 scheduled fires' in result['receipt']


@pytest.mark.parametrize('duration', ['10h', 'for 10h'])
def test_owner_cron_counts_a_fire_at_the_pause_end(engine, command, duration):
    wake = daily_cron(engine)
    assert command(f'pause {wake.id} {duration}').endswith('\n' + SINGLE)


def test_owner_pause_before_next_fire_keeps_original_reply(engine, command):
    wake = daily_cron(engine)
    expected = (f'{wake.id} paused · Daily role · role · cron · paused · '
                'resumes 2026-11-30 01:00 KST or on resume · today 0/6 · command')
    assert command(f'pause {wake.id} for 2h') == expected


def test_tool_one_time_pause_keeps_original_reply(engine):
    wake = arm(engine, next_due_at=engine.clock.now() + 3600)
    assert_original_tool_reply(engine, wake, pause(engine, wake.id, pause_for='2h'), 'agent_timed')


def test_tool_untimed_pause_keeps_original_reply(engine):
    wake = daily_cron(engine)
    assert_original_tool_reply(engine, wake, pause(engine, wake.id), 'agent')


def test_bad_schedule_does_not_break_the_pause(engine):
    wake = arm(engine, 'cron', trigger_json={'kind': 'cron', 'cron': 'invalid'},
               next_due_at=engine.clock.now())
    assert_original_tool_reply(engine, wake, pause(engine, wake.id, pause_for='2h'), 'agent_timed')
