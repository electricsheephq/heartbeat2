"""A one-time reminder the owner asked for at a clock time they named comes at that time, also in quiet hours (#487). Quiet hours here: 22:00-08:00 UTC."""
from dataclasses import replace
import json

import pytest

from heartbeat2.schedule import names_a_clock_time
from test_475_named_time import add, at, e, pulse  # noqa: F401
from test_418_quiet_asked import runs
from test_408_later import respond, close
from test_engine import KEY, engine, start  # noqa: F401
from test_v0113 import create, finish, owner_turn


def ask(e, when, **args):
    owner_turn(e, 'ask'); w, result = create(e, trigger={'kind': 'at', 'at': when}, **args); finish(e)
    return w, result['receipt']


@pytest.mark.parametrize('when, due', [('2026-10-15T06:00', '15T06:00'), ('2026-10-15T06:00:00+00:00', '15T06:00'), ('tomorrow 06:00', '15T06:00'),
                                       ('23:00', '14T23:00'), ('2026-10-17T22:00', '17T22:00'), ('2026-10-15T00:00', '15T00:00')])
def test_a_named_time_comes_in_the_night_and_the_receipt_says_so(e, when, due):
    w, receipt = ask(e, when)
    assert w.next_due_at == at(due) and f'{due[3:]} is in your quiet hours; it comes anyway.' in receipt and 'Quiet hours hold' not in receipt
    assert runs(e, w, due)


@pytest.mark.parametrize('when, due', [('in 18h', '15T06:00'), ('+18h', '15T06:00'), ('2026-10-15', '15T00:00'), ('2026-10-15T06:00:20', '15T06:00')])
def test_a_span_or_a_bare_date_waits(e, when, due):
    w, receipt = ask(e, when)
    assert 'comes anyway' not in receipt and 'Quiet hours hold it until' in receipt
    assert not runs(e, w, due[:-1] + '1') and runs(e, w, '15T08:00')


def test_the_agents_own_one_waits(e):
    w, receipt = ask(e, '2026-10-15T06:00', owner_asked=False)
    assert 'comes anyway' not in receipt and not runs(e, w, '15T06:00')


def test_pulse_add_with_a_time_counts_too(e):
    w, receipt = add(e, '23:00 Put the bin out')
    assert '23:00 is in your quiet hours; it comes anyway.' in receipt and runs(e, w, '14T23:00')


def test_in_the_day_nothing_is_said(e):
    assert 'quiet hours' not in ask(e, '2026-10-15T15:00')[1].lower()


def test_quiet_for_still_holds_it(e):
    w, _ = ask(e, '2026-10-14T23:00'); e.clock.wall = at('14T21:30')
    assert 'Still coming' not in pulse(e, 'quiet for 3h')
    assert not runs(e, w, '14T23:00') and not runs(e, w, '15T00:31') and runs(e, w, '15T08:00')  # An hour and a half late: not in the night any more.


@pytest.mark.parametrize('when, until', [('2026-10-14T23:00', '08:00'), ('2026-10-14T23:45', '00:30')])
def test_the_receipt_during_quiet_for_says_when_it_really_comes(e, when, until):
    e.clock.wall = at('14T21:30'); pulse(e, 'quiet for 3h'); w, receipt = ask(e, when)
    assert f'Quiet hours hold it until Thu 15 Oct {until}' in receipt, receipt
    if until == '08:00': assert not runs(e, w, '15T00:31')
    assert runs(e, w, '15T' + until)


@pytest.mark.parametrize('when, comes', [('15T06:55', True), ('15T07:05', False)])
def test_one_that_is_over_an_hour_late_waits(e, when, comes):
    w, _ = ask(e, '2026-10-15T06:00'); assert runs(e, w, when) is comes
    assert comes or runs(e, w, '15T08:00')


def test_a_put_off_in_the_same_night_comes_and_one_into_the_next_waits(e):
    w, _ = ask(e, '2026-10-15T06:00'); assert runs(e, w, '15T06:00'); start(e)
    respond(e, outcome='progress', notify=False, summary='Not yet.', next_check='20m'); close(e)
    assert e.store.get_wake(w.id).next_due_at < at('15T06:30') and runs(e, w, '15T06:30'); start(e)
    respond(e, outcome='progress', notify=False, summary='Not yet.', next_check='17h'); close(e)
    assert not runs(e, w, '15T23:40') and runs(e, w, '16T08:00')


def test_one_the_agent_moves_by_itself_is_no_longer_named_by_the_owner(e):
    w, _ = ask(e, '2026-10-15T15:00'); e.store.connection.execute('UPDATE wakes SET owner_requested=0 WHERE id=?', (w.id,))
    e.store.cas_wake(w.id, 'active', next_due_at=at('15T06:00'), trigger_json={'kind': 'at', 'at': '2026-10-15T06:00', 'named_at': at('15T06:00')})
    assert not runs(e, w, '15T06:00')


def test_new_quiet_hours_name_what_still_comes(e):
    e.policy = e.policy.__class__.from_settings(dict(quiet_hours='', timezone='UTC', wake_spacing_minutes=0), clock=e.clock)
    ask(e, '2026-10-15T06:00', note='Leave for the airport'); add(e, 'every 1d at 07:00 Take the tablet'); add(e, 'every 1d at 12:30 Lunch')
    ask(e, 'in 18h', note='Look at the oven')
    told = pulse(e, 'quiet 22:00-08:00')
    assert told == 'Quiet for this chat: 22:00-08:00. Still coming then: "Leave for the airport" (Thu 15 Oct 06:00), "Take the tablet" (07:00).'
    add(e, 'every 1d at 07:00 Water'); add(e, 'every 1d at 06:30 Stretch')
    assert pulse(e, 'quiet 22:00-08:00').endswith(' and 1 more (/pulse list).')
    assert pulse(e, 'quiet off') == 'Quiet for this chat: off.'
    assert pulse(e, 'quiet default') == 'Quiet hours follow your settings again: none'


def test_one_asked_for_in_these_quiet_hours_and_an_urgent_one_are_named(e):
    e.clock.wall = at('14T23:00'); ask(e, 'in 2h', note='Oven')
    assert pulse(e, 'quiet 22:00-08:00') == 'Quiet for this chat: 22:00-08:00. Still coming then: "Oven" (Thu 15 Oct 01:00).'
    e.policy = e.policy.__class__.from_settings(dict(quiet_hours='22:00-08:00', quiet_hours_urgent=True, timezone='UTC', wake_spacing_minutes=0), clock=e.clock)
    w, _ = ask(e, 'in 30h', note='Server'); e.store.connection.execute('UPDATE wakes SET urgent=1 WHERE id=?', (w.id,))
    assert '"Server" (Fri 16 Oct 05:00)' in pulse(e, 'quiet 22:00-08:00')
    pulse(e, 'off'); assert pulse(e, 'quiet 22:00-08:00') == 'Quiet for this chat: 22:00-08:00.'


def test_the_settings_quiet_hours_name_them_too(e):
    ask(e, '2026-10-15T06:00', note='Leave for the airport')
    assert pulse(e, 'quiet default') == 'Quiet hours follow your settings again: 22:00-08:00. Still coming then: "Leave for the airport" (Thu 15 Oct 06:00).'


@pytest.mark.parametrize('text, named', [('23:00', True), ('today 6:00', True), ('Tomorrow 06:00', True), ('2026-10-15T06:00', True), ('2026-10-15 06:00:00', True),
    ('2026-10-15T06:00Z', True), ('2026-10-15T06:00:00+07:00', True), ('20261015T0600', True), (' 06:00 ', True), ('in 26h', False), ('+90m', False),
    ('2026-10-15', False), ('2026-10-15T06:00:20', False), ('in 1:30', False)])
def test_what_names_a_clock_time(text, named):
    assert names_a_clock_time(text) is named


@pytest.mark.parametrize('when', ['23:00', '2026-10-14T23:00'])
@pytest.mark.parametrize('how', ['put off', 'paused'])
def test_a_day_later_it_is_no_longer_the_named_time(e, when, how):
    w, _ = ask(e, when)
    if how == 'paused': pulse(e, f'pause {w.id} for 35h'); assert not runs(e, w, '15T23:05')
    else:
        assert runs(e, w, '14T23:00'); start(e); respond(e, outcome='progress', notify=False, summary='Later.', next_check='24h'); close(e)
        assert not runs(e, w, '15T23:10')
    assert runs(e, w, '16T08:00')


def test_a_new_home_time_zone_keeps_the_moment(e):
    w, _ = ask(e, '2026-10-15T06:00'); e.policy = replace(e.policy, timezone='America/New_York')  # 02:00 there
    assert runs(e, w, '15T06:00')


def test_one_named_just_before_quiet_hours_is_not_lost_to_them(e):
    w, _ = ask(e, '2026-10-14T21:55'); assert runs(e, w, '14T22:03')


def test_a_moved_one_and_one_read_back_from_the_list(e):
    w, _ = ask(e, '2026-10-15T15:00'); owner_turn(e, 'move')
    out = e.tool.handle({'action': 'update', 'id': w.id, 'owner_asked': True, 'trigger': {**e.store.get_wake(w.id).trigger_json, 'at': 'tomorrow 06:00'}}, session_id='sid'); finish(e)
    assert '06:00 is in your quiet hours; it comes anyway.' in out['receipt'], out
    owner_turn(e, 'span'); e.tool.handle({'action': 'update', 'id': w.id, 'owner_asked': True, 'trigger': {'kind': 'at', 'at': 'in 18h'}}, session_id='sid'); finish(e)
    assert 'named_at' not in e.store.get_wake(w.id).trigger_json and not runs(e, w, '15T06:01')


def test_an_older_one_whose_title_alone_changes_stays_the_owners(e):
    w, _ = ask(e, '2026-10-15T06:00'); old = {'kind': 'at', 'at': '2026-10-15T06:00'}
    e.store.connection.execute('UPDATE wakes SET trigger_json=? WHERE id=?', (json.dumps(old), w.id)); owner_turn(e, 'title')
    assert e.tool.handle({'action': 'update', 'id': w.id, 'title': 'Airport', 'trigger': old}, session_id='sid')['ok']; finish(e)
    assert e.store.get_wake(w.id).owner_requested


def test_a_receipt_given_over_an_hour_late_says_only_that_it_waits(e):
    w, _ = ask(e, '2026-10-15T06:00'); e.clock.wall = at('15T07:10')
    receipt = e.tool.receipt(e.store.get_wake(w.id), e.store.get_session(KEY))
    assert 'comes anyway' not in receipt and 'Quiet hours hold it until Thu 15 Oct 08:00' in receipt
