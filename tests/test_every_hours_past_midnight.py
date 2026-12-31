"""`every 8h at 22:00` has three times a day: after midnight it goes on from the evening before."""
from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from heartbeat2 import commands
from heartbeat2.schedule import next_every
from test_475_named_time import add, at, e, hours, pulse, turns  # noqa: F401
from test_engine import KEY, engine  # noqa: F401


def day(every, clock, *, zone='UTC', begin='2026-06-01T12:00', days=3):
    """The local times a wake set at `begin` is due at, each planned from the one before."""
    tz = ZoneInfo(zone); now = datetime.fromisoformat(begin).replace(tzinfo=tz).timestamp(); end = now + days * 86400
    due, out = next_every(now, every, anchor=clock, timezone=zone), []
    while due < end:
        out.append(datetime.fromtimestamp(due, tz).strftime('%d %H:%M')); due = next_every(due + 30, every, anchor=clock, timezone=zone, since=due)
    return out


@pytest.mark.parametrize('every, clock, times', [
    ('8h', '22:00', '06:00 14:00 22:00'), ('8h', '16:15', '00:15 08:15 16:15'), ('8h', '07:00', '07:00 15:00 23:00'), ('6h', '20:00', '02:00 08:00 14:00 20:00'),
    ('12h', '21:00', '09:00 21:00'), ('4h', '18:00', '02:00 06:00 10:00 14:00 18:00 22:00'), ('8h', '00:00', '00:00 08:00 16:00'), ('12h', '23:59', '11:59 23:59'),
    ('7h', '20:00', '03:00 10:00 20:00'), ('5h', '20:00', '01:00 06:00 11:00 16:00 20:00'), ('1d', '22:00', '22:00')])
def test_every_day_has_all_its_times(every, clock, times):
    got = day(every, clock, days=4)
    assert [x[3:] for x in got if x.startswith('03')] == times.split()


def test_a_new_one_begins_at_its_time():
    assert day('8h', '22:00')[0] == '01 22:00' and day('6h', '20:00')[0] == '01 20:00' and day('8h', '07:00')[0] == '01 15:00'


def test_every_half_hour_goes_on_through_the_night():
    assert len(day('30m', '18:00', days=2)) == 48 + 36


@pytest.mark.parametrize('zone, begin', [('Europe/Berlin', '2026-10-23T12:00'), ('Europe/Berlin', '2027-03-26T12:00'), ('America/New_York', '2026-10-30T12:00'),
                                         ('Australia/Lord_Howe', '2027-04-02T12:00')])
def test_a_changed_clock_costs_no_time_and_adds_none(zone, begin):
    got = day('8h', '22:00', zone=zone, begin=begin, days=5)
    assert len(got) == 14, got
    assert [x[3:] for x in got][-3:] == ['14:00', '22:00', '06:00'] and [x[3:] for x in got].count('22:00') == 5


def test_an_owners_reminder_comes_three_times_a_day(e):
    w, _ = add(e, 'every 8h at 21:00 Take the tablet')
    assert sorted(set(hours(turns(e, w, '17T12:30')))) == [5, 13, 21]


def test_the_confirmation_names_the_first_time_in_quiet_hours(e):
    _, reply = add(e, 'every 8h at 21:00 Take the tablet')
    assert '05:00 is in your quiet hours; it comes anyway.' in reply


@pytest.mark.parametrize('slowed', [False, True])  # after silent runs it came once a day; the answer to this run ends that
def test_a_run_by_hand_leaves_its_next_time_alone(e, slowed):
    w, _ = add(e, 'every 8h at 21:00 Take the tablet'); turns(e, w, '16T06:00')
    if slowed: e.store.cas_wake(w.id, 'active', noop_streak=4, eff_interval_s=86400)
    due = e.store.get_wake(w.id).next_due_at; assert due == at('16T13:00')
    e.clock.wall = at('16T10:00'); assert w.id in pulse(e, f'run {w.id}')
    assert sorted(set(hours(turns(e, w, '16T21:30')))) == [10, 13, 21]
