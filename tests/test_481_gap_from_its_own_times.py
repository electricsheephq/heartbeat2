"""An owner's reminder at fixed times never loses one because it was set, resumed or run shortly before (#481, #498), nor one it just promised (#497)."""
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from heartbeat2 import commands
from test_another_rhythm import change, cron
from test_engine import KEY, engine, session, start  # noqa: F401
from test_idle_never_skips_a_day import days
from test_v0113 import create, finish, owner_turn


def ts(text): return datetime.fromisoformat(f'2027-06-{text}:00+00:00').timestamp()


@pytest.fixture(autouse=True)
def here(monkeypatch): monkeypatch.setattr(commands, 'session_env', lambda name: KEY if name == 'HERMES_SESSION_KEY' else '')


def ask(e, when, trigger=cron('0 9 * * *'), requested=True):
    e.clock.wall = ts(when); owner_turn(e); w, _ = create(e, kind='cron', trigger=trigger, requested=requested); finish(e); return w


def tool(e, **args):
    owner_turn(e); r = e.tool.handle({'owner_asked': True, **args}, session_id='sid'); finish(e); assert r['ok'], r; return r


def due(e, w): return datetime.fromtimestamp(e.store.get_wake(w.id).next_due_at, timezone.utc).strftime('%d %H:%M')
def pulse(e, text): return commands.handle(text, SimpleNamespace(get_engine=lambda: e))


@pytest.mark.parametrize('when, first', [('02T08:04', '02 09:00'), ('02T08:10', '02 09:00'), ('02T08:59', '02 09:00'), ('02T09:00', '03 09:00')])
def test_it_starts_at_its_next_time(engine, when, first):
    assert due(engine, ask(engine, when)) == first


def test_a_short_pause_drops_nothing(engine):
    w = ask(engine, '01T13:00'); days(engine, w, .9, 0); assert due(engine, w) == '03 09:00'
    engine.clock.wall = ts('03T07:50'); r = tool(engine, action='pause', id=w.id, pause_for='1h'); assert 'skips' not in r
    engine.clock.wall = ts('03T08:50') + 1; engine.tick()
    assert engine.store.get_wake(w.id).status == 'active' and due(engine, w) == '03 09:00'


@pytest.mark.parametrize('how', ['tool', 'command'])
def test_resumed_just_before_it_comes(engine, how):
    w = ask(engine, '01T13:00'); pulse(engine, f'pause {w.id}'); engine.clock.wall = ts('02T08:30')
    tool(engine, action='resume', id=w.id) if how == 'tool' else pulse(engine, f'resume {w.id}')
    assert due(engine, w) == '02 09:00'


@pytest.mark.parametrize('after', [0, 2])  # also after silent runs
def test_a_run_by_hand_just_before_leaves_its_time(engine, after):
    w = ask(engine, '01T13:00'); days(engine, w, 3, after); assert due(engine, w) == '05 09:00'
    engine.clock.wall = ts('05T08:30'); assert w.id in pulse(engine, f'run {w.id}')
    came = []
    for _ in range(40):
        n = len(engine.ctx.calls); engine.tick()
        if len(engine.ctx.calls) > n:
            came.append(datetime.fromtimestamp(engine.clock.now(), timezone.utc).strftime('%d %H')); start(engine); engine.intake.post_api_request(session_id='sid', turn_id='turn', usage={})
            engine.tool.handle({'action': 'respond', 'outcome': 'progress', 'notify': True, 'summary': 'x'}, session_id='sid')
            engine.intake.on_session_end(session_id='sid', turn_id='turn', completed=True, failed=False, interrupted=False); session(engine, busy_since=None, busy_epoch=None, unanswered_count=0)
        engine.clock.advance(60)
    assert came == ['05 08', '05 09'] and due(engine, w) == '06 09:00'


def test_the_gap_between_two_of_its_times_stays(engine):
    w = ask(engine, '02T08:10', cron('*/20 9 * * *')); assert due(engine, w) == '02 09:00'
    assert [f'{x:%d %H:%M}' for x in days(engine, w, 2, 0)] == ['02 09:00', '03 09:00']
    engine.clock.wall = ts('03T09:05'); pulse(engine, f'pause {w.id}'); pulse(engine, f'resume {w.id}')
    assert due(engine, w) == '04 09:00'


def test_the_agents_own_one_keeps_the_gap_from_now(engine):
    assert due(engine, ask(engine, '02T08:10', requested=False)) == '03 09:00'


@pytest.mark.parametrize('how', ['pause and resume', 'keep', 'another time'])
def test_it_comes_at_the_time_the_reply_names(engine, how):
    w = ask(engine, '01T13:00', cron('0 9,21 * * *')); days(engine, w, 40 if how == 'keep' else 2.3, 6 if how == 'keep' else 3)
    assert engine.store.list_occurrences(w.id, state='skipped')
    if how == 'keep': assert engine.store.get_wake(w.id).status == 'paused'; pulse(engine, f'keep {w.id}')
    elif how == 'another time': change(engine, w, trigger=cron('0 21 * * *'))
    else: pulse(engine, f'pause {w.id}'); pulse(engine, f'resume {w.id}')
    promised = due(engine, w); came = days(engine, w, 2.1, 0)
    assert f'{came[0]:%d %H:%M}' == promised


def test_a_row_left_by_an_older_version_does_not_swallow_it(engine):
    w = ask(engine, '01T13:00'); key = f"t:{ts('02T09:00'):.17g}"
    engine.store.add_occurrence(w.id, key, state='skipped'); engine.store.connection.execute("UPDATE occurrences SET error='governor' WHERE dedupe_key=?", (key,))
    assert f'{days(engine, w, 1, 0)[0]:%d %H:%M}' == '02 09:00'
