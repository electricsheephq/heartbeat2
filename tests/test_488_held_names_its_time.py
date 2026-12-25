"""An owner's reminder that was held tells the agent when it was due (#488). Quiet hours here: 22:00-08:00 UTC."""
import pytest

from test_475_named_time import at, e, pulse  # noqa: F401
from test_408_later import close, respond
from test_engine import engine, session, start  # noqa: F401
from test_v0113 import create, finish, owner_turn

LINE = "name the time it was for"


def sent(e, until):
    """The first wake text sent until then, in steps of 30 seconds: a longer gap would count as an outage."""
    n = len(e.ctx.calls)
    while e.clock.now() < at(until):
        e.clock.advance(30); e.tick()
        if len(e.ctx.calls) > n: return e.ctx.calls[-1][0]


def once(e, when, requested=True):
    owner_turn(e); w, _ = create(e, kind='at', trigger={'kind': 'at', 'at': when}, requested=requested); finish(e); return w


def test_held_by_quiet_hours(e):
    e.clock.wall = at('14T20:00'); once(e, 'in 10h'); e.clock.wall = at('15T05:59')
    text = sent(e, '15T09:00')
    assert 'held by quiet hours' in text and 'This reminder was due Thu 15 Oct 06:00 and is 2h' in text and LINE in text


def test_held_by_a_busy_chat(e):
    e.clock.wall = at('15T12:00'); once(e, 'in 30m'); e.clock.wall = at('15T12:20')
    session(e, busy_since=e.clock.now(), busy_epoch=e.epoch)
    e.clock.wall = at('15T12:29'); assert sent(e, '15T13:00') is None
    session(e, busy_since=None, busy_epoch=None)
    text = sent(e, '15T13:30'); assert 'due Thu 15 Oct 12:30' in text and LINE in text


def test_a_few_minutes_are_not_worth_a_word(e):
    e.clock.wall = at('15T12:00'); once(e, 'in 30m'); e.clock.wall = at('15T12:29')
    session(e, busy_since=e.clock.now(), busy_epoch=e.epoch); sent(e, '15T12:40'); session(e, busy_since=None, busy_epoch=None)
    assert LINE not in sent(e, '15T13:00')


def test_on_time_says_nothing(e):
    e.clock.wall = at('15T12:00'); once(e, 'in 30m'); assert LINE not in sent(e, '15T13:00')


def test_the_agents_own_wake_gets_no_extra_line(e):
    e.clock.wall = at('14T20:00'); once(e, 'in 10h', requested=False); e.clock.wall = at('15T05:59')
    assert LINE not in (sent(e, '15T09:00') or '')


def test_after_an_outage_it_is_said_once(e):
    e.clock.wall = at('15T12:00'); once(e, 'in 30m'); e.clock.wall = at('15T14:00')
    text = sent(e, '15T15:00'); assert text.count('This reminder was due') == 1


def test_after_a_put_off_the_agents_own_time_is_not_named(e):
    e.clock.wall = at('15T12:00'); once(e, 'in 30m'); sent(e, '15T13:00'); start(e)
    respond(e, outcome='progress', notify=False, next_check='45m'); close(e)
    session(e, busy_since=e.clock.now(), busy_epoch=e.epoch); assert sent(e, '15T13:45') is None; session(e, busy_since=None, busy_epoch=None)
    text = sent(e, '15T14:30'); assert 'you put it off 1' in text and 'held by a busy chat' in text and LINE not in text


@pytest.mark.parametrize('trigger, named', [({'kind': 'every', 'every': '2h'}, False), ({'kind': 'every', 'every': '1d', 'at': '13:00'}, True), ({'kind': 'cron', 'cron': '0 13 * * *'}, True)])
def test_a_repeating_one_only_with_a_time_of_day(e, trigger, named):
    e.clock.wall = at('15T11:00'); owner_turn(e); create(e, kind=trigger['kind'], trigger=trigger, requested=True); finish(e); e.clock.wall = at('15T12:55')
    session(e, busy_since=e.clock.now(), busy_epoch=e.epoch); assert sent(e, '15T13:40') is None; session(e, busy_since=None, busy_epoch=None)
    text = sent(e, '15T14:10'); assert text and 'held by a busy chat' in text and (LINE in text) == named
