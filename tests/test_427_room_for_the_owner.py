"""The agent's own work leaves the owner's repeating reminders the turns and messages they still need that day (#427). The limits stay as they are."""
from datetime import datetime, timezone

import pytest

from heartbeat2.policy import is_promise
from test_475_named_time import at, e, pulse  # noqa: F401
from test_engine import KEY, engine, session, start  # noqa: F401
from test_v0113 import create, finish, owner_turn


def ask(e, cron='0 18 * * *'):
    owner_turn(e); w, _ = create(e, kind='cron', trigger={'kind': 'cron', 'cron': cron}, requested=True); finish(e); return w


def own_work(e, kind):
    """The agent's own work, more than a day has room for."""
    if kind == 'roles':
        for n in range(6): pulse(e, f'role every 1h at 0{n}:{n}5 Look after thing {n}')
    else:
        owner_turn(e)
        for n in range(45): create(e, kind='at', trigger={'kind': 'at', 'at': f'in {20 * n + 5}m'}, requested=False)
        finish(e)


def day(e, until, notify=True):
    """Every turn answers with a message; returns (when, wake id, whether it was sent)."""
    out = []
    while e.clock.now() < at(until):
        n = len(e.ctx.calls); e.clock.advance(60); e.tick()
        if len(e.ctx.calls) == n: continue
        start(e); f = e.intake.flights['sid']; e.intake.post_api_request(session_id='sid', turn_id='turn', usage={})
        e.tool.handle({'action': 'respond', 'outcome': 'progress', 'notify': notify, 'summary': f'Done {len(out)}.'}, session_id='sid')
        sent = e.intake.transform_llm_output(response_text='Here it is.', session_id='sid', turn_id='turn') != '[SILENT]'
        e.intake.on_session_end(session_id='sid', turn_id='turn', completed=True, failed=False, interrupted=False)
        out.append((datetime.fromtimestamp(e.clock.now(), timezone.utc).strftime('%dT%H:%M'), f.wake_id, sent)); session(e, busy_since=None, busy_epoch=None, unanswered_count=0)
    return out


@pytest.fixture
def full(e):
    e.policy = e.policy.__class__.from_settings(dict(quiet_hours='', timezone='UTC', max_active=100, max_active_profile=200), clock=e.clock); e.clock.wall = at('15T00:01'); return e


@pytest.mark.parametrize('kind', ['roles', 'promises'])
def test_the_daily_reminder_comes_on_a_full_day(full, kind):
    e = full; w = ask(e); own_work(e, kind); got = day(e, '15T23:59')
    mine = [(t, sent) for t, i, sent in got if i == w.id]; assert len(mine) == 1 and mine[0][0] < '15T18:15' and mine[0][1], got
    assert len(got) <= 24 and sum(sent for *_, sent in got) <= 6 and len(got) >= (20 if kind == 'roles' else 12)  # the limits hold, and the agent uses what is left (silent follow-ups: half the turns)


@pytest.mark.parametrize('kind', ['roles', 'promises'])
def test_one_every_ten_minutes_neither_breaks_the_limit_nor_takes_everything(full, kind):
    e = full; w = ask(e, '*/10 * * * *'); own_work(e, kind); got = day(e, '15T23:59')
    assert len(got) <= 24 and sum(sent for *_, sent in got) <= 6
    # Its follow-ups can't speak once its one message is used, and then have no share; they wait for the next day.
    assert sum(i != w.id for _, i, _ in got) >= (4 if kind == 'roles' else 1) and sum(i == w.id for _, i, _ in got) >= 12


def test_without_a_reminder_the_agent_has_the_whole_day(full):
    e = full; own_work(e, 'roles'); got = day(e, '15T23:59'); assert len(got) == 24 and sum(sent for *_, sent in got) == 6


def test_after_the_reminder_the_rest_is_free_again(full):
    e = full; w = ask(e, '0 6 * * *'); own_work(e, 'roles'); got = day(e, '15T23:59'); assert w.id in [i for _, i, _ in got] and len(got) == 24 and sum(sent for *_, sent in got) == 6


def test_a_waiting_wake_is_written_once(full):
    e = full; own_work(e, 'promises'); day(e, '15T23:00'); waiting = [o for o in e.store.list_occurrences(state='pending')]; assert waiting
    e.tick(); before = e.store.connection.total_changes; e.tick(); assert e.store.connection.total_changes - before < len(waiting)
