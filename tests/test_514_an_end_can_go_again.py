"""The end of a repeating reminder of the owner's can be taken away again, and is shown (#514)."""
import pytest

from heartbeat2.policy import is_owner, runs_until_stopped
from test_475_named_time import add, at, e, pulse  # noqa: F401
from test_engine import engine  # noqa: F401
from test_v0113 import create, finish, owner_turn


def asked(e, **until):
    owner_turn(e); w, r = create(e, kind='cron', trigger={'kind': 'cron', 'cron': '0 13 * * *'}, requested=True); finish(e)
    return change(e, w, **until) if until else (w, r)


def change(e, w, flag=True, **until):
    owner_turn(e); r = e.tool.handle({'action': 'update', 'id': w.id, 'until': until, **({'owner_asked': True} if flag else {})}, session_id='sid'); finish(e)
    assert r.get('ok'), r
    return e.store.get_wake(w.id), r


@pytest.mark.parametrize('how', ['chat', 'command'])
@pytest.mark.parametrize('end, gone, shown', [({'expires': '2026-11-01 00:00'}, {'expires': 'none'}, 'ends 2026-11-01'), ({'max_fires': 5}, {'max_fires': 0}, '5 more runs')])
def test_an_end_goes_again_and_it_stays_theirs(e, how, end, gone, shown):
    e.clock.wall = at('15T12:00'); w = asked(e)[0] if how == 'chat' else add(e, 'every 1d at 13:00 Tablet')[0]; due = w.next_due_at
    w, r = change(e, w, **end); assert 'Runs until you stop it' not in r['receipt'] and shown in pulse(e, 'list') and shown in pulse(e, f'why {w.id}')
    w, r = change(e, w, **gone)
    assert (w.expires_at, w.max_fires, w.next_due_at) == (None, None, due) and 'Runs until you stop it.' in r['receipt'] and shown not in pulse(e, 'list')
    assert runs_until_stopped(w) and (is_owner(w) if how == 'command' else w.owner_requested)


def test_a_day_instead_of_a_number(e):
    w, r = asked(e, max_fires=5); assert 'Stops after 5 more runs.' in r['receipt']
    w, r = change(e, w, expires='2026-11-01 00:00'); assert 'Stops after 5 more runs.' in r['receipt'] and 'Expires Sun 01 Nov 00:00.' in r['receipt']  # both count, and it says so
    w, r = change(e, w, expires='2026-11-01 00:00', max_fires=0); assert w.max_fires is None and w.expires_at and 'Stops after' not in r['receipt']


def test_an_end_on_the_old_automatic_day_is_kept(e):
    """Set at 12:00, to end after exactly max_lifetime_days: older versions gave that end by themselves (#452)."""
    w, _ = asked(e); w, _ = change(e, w, expires='in 14d'); assert abs(w.expires_at - w.created_at - 14 * 86400) < 5
    e.process_start = True; e.reconcile(); assert e.store.get_wake(w.id).expires_at == w.expires_at


def test_the_agents_own_never_loses_its_end(e):
    owner_turn(e); w, _ = create(e, kind='cron', trigger={'kind': 'cron', 'cron': '0 13 * * *'}, requested=False); finish(e); assert w.expires_at
    w, r = change(e, w, flag=False, expires='none'); assert w.expires_at and 'Expires' in r['receipt'] and 'ends' not in pulse(e, 'list')


@pytest.mark.parametrize('end, gone', [({'expires': '2026-11-01 00:00'}, {'expires': 'None'}), ({'max_fires': 5}, {'max_fires': 0})])
def test_only_the_owners_word_takes_it_away(e, end, gone):
    w, _ = asked(e, **end); owner_turn(e); r = e.tool.handle({'action': 'update', 'id': w.id, 'until': gone}, session_id='sid'); finish(e)
    assert r['error'] == 'owners_end' and 'owner_asked' in r['detail'] and e.store.get_wake(w.id) == w
