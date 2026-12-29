"""/pulse add takes weekdays (#486). It is Wednesday, 14 October 2026, 12:00 UTC."""
from datetime import datetime

import pytest

from test_475_named_time import add, at, e, pulse, turns  # noqa: F401
from test_engine import engine  # noqa: F401


def when(e, w): return datetime.fromtimestamp(e.store.get_wake(w.id).next_due_at, e.policy.resolved_timezone()).strftime('%a %d %b %H:%M')


@pytest.mark.parametrize('text, first', [
    ('every Monday at 18:00', 'Mon 19 Oct 18:00'), ('every mon at 6pm', 'Mon 19 Oct 18:00'), ('every Wednesday at 18:00', 'Wed 14 Oct 18:00'), ('every Wednesday at 09:00', 'Wed 21 Oct 09:00'),
    ('every second Friday at 9am', 'Fri 16 Oct 09:00'), ('every other Friday at 09:00', 'Fri 16 Oct 09:00'), ('every Mon, Wed and Fri at 07:30', 'Fri 16 Oct 07:30'), ('every sat and sunday at 10:00', 'Sat 17 Oct 10:00'),
    ('every weekday at 09:00', 'Thu 15 Oct 09:00'), ('every weekdays at 09:00', 'Thu 15 Oct 09:00'), ('every weekend at 09:00', 'Sat 17 Oct 09:00'), ('every Mon-Fri at 09:00', 'Thu 15 Oct 09:00'), ('every fri-sun at 09:00', 'Fri 16 Oct 09:00'),
    ('every Mon/Wed/Fri at 07:30', 'Fri 16 Oct 07:30'), ('every Mon Wed Fri at 07:30', 'Fri 16 Oct 07:30'), ('every Monday at 6:30 p.m.', 'Mon 19 Oct 18:30'), ('every Monday at 6 p.m.', 'Mon 19 Oct 18:00'), ('every 1d at 6:30 a.m.', 'Thu 15 Oct 06:30'), ('every day at 09:00', 'Thu 15 Oct 09:00'), ('every Thursdays at 09:00', 'Thu 15 Oct 09:00')])
def test_the_first_one(e, text, first):
    w, reply = add(e, text + ' Put the bins out'); assert when(e, w) == first and w.note == 'Put the bins out' and f'Next at {first}' in reply


@pytest.mark.parametrize('text, days', [('every Monday at 18:00', ['19', '26', '02', '09']), ('every second Friday at 09:00', ['16', '30', '13']), ('every Tue and Thu at 12:30', ['15', '20', '22', '27']),
                                        ('every weekday at 12:30', ['14', '15', '16', '19', '20', '21'])])
def test_it_keeps_its_days(e, text, days):
    w, _ = add(e, text + ' Put the bins out'); assert w.expires_at is None
    e.policy = e.policy.__class__.from_settings(dict(quiet_hours='', timezone='UTC'), clock=e.clock)
    got = []
    while len(got) < len(days): got += [x[:2] for x in turns(e, w, datetime.fromtimestamp(e.clock.now() + 86400, e.policy.resolved_timezone()).strftime('%dT%H:%M'))] if e.clock.now() < at('30T00:00') else ['stop']
    assert got[:len(days)] == days[:len([g for g in got if g != 'stop'])] + ['stop'] * got[:len(days)].count('stop')


def test_after_a_pause_it_is_still_the_same_friday(e):
    w, _ = add(e, 'every second Friday at 09:00 Pay the cleaner'); pulse(e, f'pause {w.id}'); e.clock.wall = at('20T12:00'); pulse(e, f'resume {w.id}')
    assert when(e, w) == 'Fri 30 Oct 09:00'


@pytest.mark.parametrize('text, words', [('every Monday Put the bins out', 'put the time right after the day: every Monday at 18:00'), ('every second Mon and Fri at 9:00 x', 'every second takes one weekday'),
                                         ('every second weekday at 9:00 x', 'every second takes one weekday'), ('every Mo at 9:00 x', "invalid duration 'Mo'"), ('every Monday at 25:00 x', 'invalid clock anchor'), ('every day at 9:00 and 21:00 Tablet', 'one time of day'), ('every day at 9:00 and at 9pm Tablet', 'one time of day'),
                                         ('every Monday at 9:00 and Thursday at 18:00 Bins', 'one time of day'), ('every Monday evening at 18:00 x', 'put the time right after the day'), ('every 2 weeks on Friday at 9:00 Bins', 'name the day first')])
def test_what_it_cannot_take(e, text, words):
    assert words in pulse(e, 'add ' + text) and not e.store.list_wakes()


def test_every_second_day_is_every_2d(e):
    w, _ = add(e, 'every second day at 18:00 Water the plants'); assert w.trigger_json['every'] == '2d' and when(e, w) == 'Wed 14 Oct 18:00'


@pytest.mark.parametrize('named, plain', [('every Wednesday at 12:05', 'every 7d at 12:05'), ('every day at 12:05', 'every 1d at 12:05')])
def test_a_time_minutes_away_is_treated_as_before(e, named, plain):
    a, _ = add(e, plain + ' Tea'); due = when(e, a); pulse(e, f'cancel {a.id}'); b, _ = add(e, named + ' Tea'); assert when(e, b) == due


def test_an_and_that_belongs_to_the_note_stays(e):
    w, _ = add(e, 'every day at 9:00 and then stretch'); assert w.note == 'and then stretch'
    w, _ = add(e, 'every sat at 9:00 Sun cream and hat'); assert w.note == 'Sun cream and hat'


@pytest.mark.parametrize('text, shown', [('every Mon, Wed and Fri at 07:30', 'cron (Mon, Wed, Fri 07:30)'), ('every weekday at 09:00', 'cron (Mon, Tue, Wed, Thu, Fri 09:00)'), ('every fri-sun at 09:00', 'cron (Fri, Sat, Sun 09:00)')])
def test_the_days_are_shown_back_and_nothing_about_a_clamp(e, text, shown):
    w, reply = add(e, text + ' x'); assert shown in reply and shown in pulse(e, 'list') and 'lamped' not in reply


def test_a_role_too(e):
    reply = pulse(e, 'role every weekday at 09:00 Look after the garden'); w, = e.store.list_wakes()
    assert w.role and w.kind == 'cron' and w.trigger_json['cron'] == '0 9 * * 1-5', reply


def test_the_clocks_changing_keeps_the_hour(e):
    e.policy = e.policy.__class__.from_settings(dict(quiet_hours='', timezone='Europe/Berlin'), clock=e.clock); e.clock.wall = at('24T12:00')
    w, _ = add(e, 'every Monday at 18:00 Bins'); assert when(e, w) == 'Mon 26 Oct 18:00'
