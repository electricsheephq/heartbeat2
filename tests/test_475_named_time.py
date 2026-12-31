"""A recurring reminder of the owner's comes at the time they named, also in quiet hours (#475). Quiet hours here: 22:00-08:00 UTC."""
from dataclasses import replace
from datetime import datetime
from types import SimpleNamespace

import pytest

from heartbeat2 import commands
from test_engine import engine, start, session, KEY
from test_408_later import respond, close
from conftest import clock
from heartbeat2.schedule import next_cron


def at(text):
    return datetime.fromisoformat(f'2026-10-{text}:00+00:00').timestamp()


@pytest.fixture
def e(engine, monkeypatch):
    monkeypatch.setattr(commands, 'session_env', lambda name: KEY if name == 'HERMES_SESSION_KEY' else '')
    engine.policy = replace(engine.policy, quiet_hours='22:00-08:00', timezone='UTC', ignored_pause_after=99); engine.clock.wall = at('14T12:00')
    return engine


def pulse(e, text):
    return commands.handle(text, SimpleNamespace(get_engine=lambda: e))


def add(e, text):
    old = {w.id for w in e.store.list_wakes()}; cron = text.split('"')[1] if text.startswith('cron') else ''
    reply = pulse(e, 'add ' + (text if not cron else 'every 1d at 09:00' + text.split('"')[2]))
    w, = [w for w in e.store.list_wakes() if w.id not in old]
    if cron:  # /pulse add takes no cron, but such a wake can be the owner's.
        w = e.store.cas_wake(w.id, 'active', kind='cron', trigger_json={'kind': 'cron', 'cron': cron}, eff_interval_s=None, base_interval_s=None,
                             next_due_at=next_cron(cron, now=e.clock.now(), timezone=e.policy.resolved_timezone())) and e.store.get_wake(w.id)
        reply = e.tool.receipt(w, e.store.get_session(KEY))
    return w, reply


def turns(e, w, until):
    """The local times at which its turns are sent until then."""
    came = []
    while e.clock.now() < at(until):
        n = len(e.ctx.calls); e.clock.advance(300); e.tick()
        if len(e.ctx.calls) == n: continue
        came.append(datetime.fromtimestamp(e.clock.now(), e.policy.resolved_timezone()).strftime('%dT%H:%M'))
        start(e); respond(e, outcome='progress', notify=True, summary='Take the tablet.'); close(e)
        session(e, busy_since=None, busy_epoch=None, unanswered_count=0)
    return came


def hours(came):
    return [int(x[3:5]) for x in came]


def times(came):
    return [x[3:] for x in came]


@pytest.mark.parametrize('schedule, want', [
    ('every 1d at 07:00', ['07:00'] * 3), ('every 1d at 22:30', ['22:30'] * 3), ('cron "0 7 * * *"', ['07:00'] * 3),
    ('cron "0 7,15,23 * * *"', ['15:00', '23:00', '07:00'] * 3), ('every 8h at 07:00', ['15:00', '23:00', '07:00'] * 3),
    ('every 4h at 08:00', ['16:00', '20:00', '00:00', '04:00', '08:00', '12:00'] * 3), ('every 1d at 09:00', ['09:00'] * 3),
    ('cron "0 */4 * * *"', ['16:00', '20:00', '00:00', '04:00', '08:00', '12:00'] * 3),
    ('every 12h at 19:00', ['19:00', '07:00'] * 3), ('every 6h at 08:00', ['14:00', '20:00', '02:00', '08:00'] * 3), ('every 8h at 09:00', ['17:00', '01:00', '09:00'] * 3),
    ('every 6h at 07:00', ['13:00', '19:00', '01:00', '07:00'] * 3),
])
def test_it_comes_at_its_time_every_day(e, schedule, want):
    e.policy = replace(e.policy, max_messages_per_day=9); w, _ = add(e, schedule + ' Take the tablet')
    came = times(turns(e, w, '17T12:00')); assert came[:10] == want[:10]  # after 12 without any reply it pauses and asks, at any hour
    assert {o.state for o in e.store.list_occurrences(w.id)} == {'done'}


@pytest.mark.parametrize('schedule', ['every 2h', 'every 3h at 07:00', 'cron "0 */3 * * *"', 'cron "0 6,7,20 * * *"'])
def test_one_that_comes_more_often_still_pauses_at_night(e, schedule):
    w, reply = add(e, schedule + ' Stretch')
    came = hours(turns(e, w, '16T12:00')); assert came and all(8 <= h < 22 for h in came), came
    assert 'comes anyway' not in reply


@pytest.mark.parametrize('schedule', ['every 1d', 'every 4h', 'every 8h'])
def test_without_a_time_of_day_quiet_hours_skip_it(e, schedule):
    """Nobody named that time: it wanders through the day."""
    e.clock.wall = at('14T18:30'); w, reply = add(e, schedule + ' Drink water'); assert 'comes anyway' not in reply
    e.store.cas_wake(w.id, 'active', next_due_at=at('15T02:20'))
    assert turns(e, w, '15T07:55') == [] and e.store.list_occurrences(w.id)[-1].error == 'quiet_hours'


def test_a_time_the_agent_or_a_pause_in_the_work_chose_is_not_the_owners(e):
    for schedule in ('every 1d at 09:00', 'every 2h at 08:00'):
        w, _ = add(e, schedule + ' Look at the build')
        e.store.cas_wake(w.id, 'active', next_due_at=at('15T02:00'), eff_interval_s=6 * 3600)  # next_check, or idling
        w = e.store.get_wake(w.id); due = at('15T02:00')
        assert commands.wake_quiet_until(e, w, due, now=due) == at('15T08:00')


def test_idling_does_not_turn_every_two_hours_into_every_four(e):
    w, _ = add(e, 'every 2h at 08:00 Look at the build'); e.store.cas_wake(w.id, 'active', eff_interval_s=4 * 3600)
    w, due = e.store.get_wake(w.id), at('15T00:00')
    assert commands.named_times(e, w, due) and commands.wake_quiet_until(e, w, due, now=due) == at('15T08:00')


@pytest.mark.parametrize('schedule', ['every 1d at 09:00', 'cron "0 7 * * *"'])
def test_a_run_queued_by_hand_keeps_the_usual_checks(e, schedule):
    w, _ = add(e, schedule + ' Take the tablet'); e.clock.wall = at('15T02:10'); pulse(e, f'run {w.id}')
    n = len(e.ctx.calls); e.tick(); assert len(e.ctx.calls) == n


@pytest.mark.parametrize('day, schedule', [('2026-10-22', 'every 1d at 08:00'), ('2026-10-20', 'every 7d at 08:00'), ('2026-03-26', 'every 1d at 21:30')])
def test_the_confirmation_is_not_an_hour_off_before_a_clock_change(e, day, schedule):
    e.policy = replace(e.policy, timezone='Europe/Berlin'); e.clock.wall = datetime.fromisoformat(day + 'T10:00:00+00:00').timestamp()
    assert 'comes anyway' not in add(e, schedule + ' Take the tablet')[1]


@pytest.mark.parametrize('schedule', ['cron "0 2,6,20 * * *"', 'every 1d at 02:30', 'cron "30 2 * * *"', 'every 1d at 07:00', 'cron "0 7 * * *"', 'cron "0 */4 * * *"'])
@pytest.mark.parametrize('day', ['2026-03-27', '2026-10-23'])
def test_a_clock_change_loses_none(e, day, schedule):
    """Europe/Berlin changes its clocks two nights later."""
    e.policy = replace(e.policy, timezone='Europe/Berlin', max_messages_per_day=9)
    e.clock.wall = datetime.fromisoformat(day + 'T12:00:00+00:00').timestamp(); w, _ = add(e, schedule + ' Take the tablet')
    if '*/4' in schedule: e.clock.wall += 86400
    for _ in range(11 if schedule.startswith('cron "0 ') else 4):
        w = e.store.get_wake(w.id); e.clock.wall = w.next_due_at + 1; e.clock.elapsed += 3600; calls = len(e.ctx.calls); e.tick()
        assert len(e.ctx.calls) == calls + 1, datetime.fromtimestamp(w.next_due_at, e.policy.resolved_timezone())
        start(e); respond(e, outcome='progress', notify=True, summary='Take it.'); close(e)
        session(e, busy_since=None, busy_epoch=None, unanswered_count=0)


def test_the_confirmation_says_so(e):
    assert '07:00 is in your quiet hours; it comes anyway.' in add(e, 'every 1d at 07:00 Take the tablet')[1]
    assert '23:00 is in your quiet hours; it comes anyway.' in add(e, 'cron "0 7,15,23 * * *" Take the tablet')[1]
    assert '07:00 is in your quiet hours; it comes anyway.' in add(e, 'every 12h at 19:00 Take the tablet')[1]
    reply = add(e, 'every 1d at 09:00 Take the tablet')[1]; assert 'quiet hours' not in reply.lower()
    for text in ('07:00', '22:30'):
        assert 'skip its ticks' not in add(e, f'every 1d at {text} Take the tablet')[1]


def test_quiet_for_some_hours_still_holds_it(e):
    w, _ = add(e, 'every 1d at 23:00 Take the tablet'); e.clock.wall = at('14T21:30'); pulse(e, 'quiet for 3h')
    assert turns(e, w, '15T08:30') == [] and e.store.list_occurrences(w.id)[-1].error == 'quiet_hours'
    assert hours(turns(e, w, '16T08:00')) == [23]


def test_after_an_outage_it_does_not_come_in_the_middle_of_the_night(e):
    w, _ = add(e, 'every 1d at 18:00 Take the tablet'); e.clock.wall = at('15T02:00')
    n = len(e.ctx.calls); e.tick(); assert len(e.ctx.calls) == n
    w, _ = add(e, 'every 1d at 22:30 Lock the door'); w = e.store.get_wake(w.id); due = at('15T22:30')
    assert commands.wake_quiet_until(e, w, due, now=due + 3600) is None
    assert commands.wake_quiet_until(e, w, due, now=due + 3601) == at('16T08:00')
    e.clock.wall = at('16T03:00'); e.tick(); assert len(e.ctx.calls) == n


def test_one_that_waited_a_moment_as_quiet_hours_began_is_not_lost(e):
    w, _ = add(e, 'every 1d at 21:58 Take the tablet'); e.clock.wall = at('14T21:58'); session(e, last_wake_turn_at=at('14T21:55'))
    assert hours(turns(e, w, '14T23:00')) == [22]


def test_what_the_agent_sets_or_changes_stays_silent(e):
    w, _ = add(e, 'every 1d at 07:00 Take the tablet')
    own = replace(w, creator='agent'); edited = replace(w, agent_edited=True)
    due = at('15T07:00')
    assert commands.wake_quiet_until(e, w, due, now=due) is None
    assert commands.wake_quiet_until(e, own, due, now=due) == commands.wake_quiet_until(e, edited, due, now=due) == at('15T08:00')


def test_the_desk_says_that_it_still_comes(e):
    from heartbeat2.desk import render_desk
    w, _ = add(e, 'every 1d at 07:00 Take the tablet'); e.clock.wall = at('15T01:00')
    s = e.store.get_session(KEY)
    assert 'reminders due in these quiet hours at a time the owner chose still arrive' in render_desk(e, s, clock=e.clock, timezone='UTC', policy=e.policy)
    e.clock.wall = at('15T07:30'); e.store.cas_wake(w.id, 'active', next_due_at=at('16T07:00'))
    assert 'still arrive' not in render_desk(e, s, clock=e.clock, timezone='UTC', policy=e.policy)  # that is the next night
