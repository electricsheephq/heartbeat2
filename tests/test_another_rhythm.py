"""A repeating reminder that is given other times comes at all of them: nothing of its old interval is left."""
from datetime import datetime, timezone

import pytest

from test_engine import engine, session, start  # noqa: F401
from test_idle_never_skips_a_day import days
from test_v0113 import create, finish, owner_turn

every = lambda n, at: {'kind': 'every', 'every': n, 'at': at}
cron = lambda text: {'kind': 'cron', 'cron': text}


def ask(e, old):
    e.clock.wall = datetime(2027, 6, 1, 13, tzinfo=timezone.utc).timestamp(); owner_turn(e)  # a Tuesday
    w, _ = create(e, kind=old['kind'], trigger=old, requested=True); finish(e); return w


def change(e, w, **what):
    owner_turn(e); r = e.tool.handle({'action': 'update', 'id': w.id, 'owner_asked': True, **what}, session_id='sid'); finish(e)
    assert r['ok'], r
    return e.store.get_wake(w.id)


@pytest.mark.parametrize('old, new, first, in_a_week', [
    (every('2d', '20:00'), cron('0 18 * * *'), 'Tue 18', 7), (every('7d', '20:00'), cron('0 18 * * *'), 'Tue 18', 7), (every('7d', '20:00'), cron('0 9 * * 1-5'), 'Wed 09', 5),
    (every('1d', '09:00'), cron('0 9,18 * * *'), 'Tue 18', 14), (cron('0 9 * * 1'), cron('0 9 * * *'), 'Wed 09', 7), (every('2d', '20:00'), every('1d', '18:00'), 'Tue 18', 7),
    (cron('0 18 * * *'), every('8h', '07:00'), 'Tue 15', 21)])
def test_it_comes_at_every_new_time(engine, old, new, first, in_a_week):
    w = change(engine, ask(engine, old), trigger=new); came = days(engine, w, 7, 0)
    assert came[0].strftime('%a %H') == first and len(came) == in_a_week


def test_another_text_leaves_a_slower_rhythm_alone(engine):
    w = ask(engine, cron('0 9 * * *')); slow = 48 * 3600
    engine.store.cas_wake(w.id, 'active', base_interval_s=slow, eff_interval_s=slow)
    assert change(engine, w, note='Take the blue tablet').base_interval_s == slow
    assert change(engine, w, note='Take the red tablet', trigger=cron('0 9 * * *')).base_interval_s == slow
