"""With one wake turn every ten minutes, a busy agent's own wakes form a queue. What the owner set or asked for doesn't wait at its end."""
import pytest

from test_427_room_for_the_owner import at, day, e, full, limits, own_work  # noqa: F401
from test_475_named_time import pulse
from test_engine import KEY, engine  # noqa: F401
from test_v0113 import create, finish, owner_turn


@pytest.fixture
def queue(full):
    """Twelve of the agent's own wakes come due from 01:00 on, one a minute: work for two hours."""
    limits(full, max_model_wakes_per_day=80, max_messages_per_day=40, max_unanswered=99); owner_turn(full)
    for n in range(12): create(full, kind='at', trigger={'kind': 'at', 'at': f'in {59 + n}m'}, requested=False)
    finish(full); return full


def when(got, wake): return [t for t, i, _ in got if i == wake.id]


def test_a_reminder_asked_for_in_chat_goes_first(queue):
    e = queue; owner_turn(e); w, _ = create(e, kind='at', trigger={'kind': 'at', 'at': 'in 74m'}, requested=True); finish(e)
    got = day(e, '15T06:00', step=60); assert '15T01:15' <= when(got, w)[0] <= '15T01:26' and len(got) == 13, got  # at 03:01 before


@pytest.mark.parametrize('text', ['add in 74m Tablet', 'add every 1d at 01:15 Tablet'])
def test_so_does_one_set_with_pulse_add(queue, text):
    e = queue; w = add(e, text); got = day(e, '15T06:00', step=60); assert '15T01:15' <= when(got, w)[0] <= '15T01:26', got


def test_several_of_the_owners_keep_their_order(queue):
    e = queue; owner_turn(e); mine = [create(e, kind='at', trigger={'kind': 'at', 'at': f'in {m}m'}, requested=True)[0] for m in (70, 71, 72)]; finish(e)
    times = [when(day_, w)[0] for day_ in [day(e, '15T06:00', step=60)] for w in mine]; assert times == sorted(times) and times[-1] <= '15T01:42', times


def add(e, text):
    before = {x.id for x in e.store.list_wakes()}; pulse(e, text); return next(x for x in e.store.list_wakes() if x.id not in before)


def test_an_hourly_one_comes_every_hour(queue):
    e = queue; w = add(e, 'add every 1h Drink'); mine = when(day(e, '15T05:00', step=60), w)
    assert len(mine) == 4 and all(t[6:] <= '11' for t in mine), mine  # one was lost before


def test_a_very_frequent_one_waits_its_turn(queue):
    """In chat a rhythm is at most hourly; /pulse add allows every 15 minutes."""
    e = queue; w = add(e, 'add every 10m Drink'); got = day(e, '15T05:00', step=60); assert w.base_interval_s == 900
    assert sum(i != w.id for _, i, _ in got) == 12 and len(when(got, w)) >= 12, got


@pytest.mark.parametrize('kind', ['roles', 'promises'])
def test_a_very_frequent_one_stays_within_the_daily_limits(full, kind):
    e = full; w = add(e, 'add every 10m Drink'); own_work(e, kind); got = day(e, '15T23:59')
    assert len(got) <= 24 and sum(s for *_, s in got) <= 6 and sum(i != w.id for _, i, _ in got) >= 2


def test_the_agents_own_keep_their_order(queue):
    e = queue; got = [i for _, i, _ in day(e, '15T06:00', step=60)]
    due = [o.wake_id for o in sorted((o for o in e.store.list_occurrences() if o.dedupe_key.startswith('t:')), key=lambda o: float(o.dedupe_key[2:]))]; assert got == due
