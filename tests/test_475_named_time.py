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
                             next_due_at=next_cron(cron, now=e.clock.now(), timezone='UTC')) and e.store.get_wake(w.id)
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


@pytest.mark.parametrize('schedule, want', [
    ('every 1d at 07:00', [7, 7, 7]), ('every 1d at 22:30', [22, 22, 22]), ('cron "0 7 * * *"', [7, 7, 7]),
    ('cron "0 7,15,23 * * *"', [15, 23, 7, 15, 23, 7, 15, 23, 7]), ('every 1d at 09:00', [9, 9, 9]),
])
def test_it_comes_at_its_time_every_day(e, schedule, want):
    w, _ = add(e, schedule + ' Take the tablet')
    assert hours(turns(e, w, '17T12:00')) == want
    assert {o.state for o in e.store.list_occurrences(w.id)} == {'done'}


@pytest.mark.parametrize('schedule', ['every 2h', 'cron "0 */3 * * *"', 'cron "0 6,7,20 * * *"'])
def test_one_that_comes_more_often_still_pauses_at_night(e, schedule):
    w, reply = add(e, schedule + ' Stretch')
    came = hours(turns(e, w, '16T12:00')); assert came and all(8 <= h < 22 for h in came), came
    assert 'comes anyway' not in reply


def test_the_confirmation_says_so(e):
    assert '07:00 is in your quiet hours; it comes anyway.' in add(e, 'every 1d at 07:00 Take the tablet')[1]
    assert '23:00 is in your quiet hours; it comes anyway.' in add(e, 'cron "0 7,15,23 * * *" Take the tablet')[1]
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
    w, _ = add(e, 'every 1d at 22:30 Lock the door'); e.clock.wall = at('16T03:00'); e.tick(); assert len(e.ctx.calls) == n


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
