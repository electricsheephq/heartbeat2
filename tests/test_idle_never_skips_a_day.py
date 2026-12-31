"""Silent runs never make a reminder of the owner's skip a day without a word."""
from datetime import datetime, timezone

import pytest

from test_engine import KEY, engine, session, start  # noqa: F401
from test_v0113 import create, finish, owner_turn


def days(e, w, n, silent):
    """The days and hours at which its turns run; the first is answered, then `silent` ones have nothing to say, the rest are answered."""
    out, end = [], e.clock.now() + n * 86400
    while (x := e.store.get_wake(w.id)).status == 'active' and x.next_due_at < end:
        e.clock.wall = x.next_due_at + 1; sent = len(e.ctx.calls); e.tick(); assert len(e.ctx.calls) == sent + 1
        out.append(datetime.fromtimestamp(e.clock.now(), timezone.utc)); quiet = 1 <= len(out) - 1 <= silent
        start(e); e.intake.post_api_request(session_id='sid', turn_id='turn', usage={})
        assert e.tool.handle({'action': 'respond', 'outcome': 'no_change' if quiet else 'progress', 'notify': not quiet, 'summary': 'x'}, session_id='sid')['ok']
        e.intake.on_session_end(session_id='sid', turn_id='turn', completed=True, failed=False, interrupted=False)
        session(e, busy_since=None, busy_epoch=None, unanswered_count=0)
    return out


def ask(e, cron, requested=True):
    e.clock.wall = datetime(2027, 6, 1, 13, tzinfo=timezone.utc).timestamp(); owner_turn(e)
    w, _ = create(e, kind='cron', trigger={'kind': 'cron', 'cron': cron}, requested=requested); finish(e); return w


@pytest.mark.parametrize('silent', [1, 3, 5])
@pytest.mark.parametrize('cron, want', [('0 9 * * *', 14), ('30 8 * * 1-5', 10), ('0 9 * * 1', 2), ('0 9 */3 * *', 4)])
def test_one_that_comes_once_a_day_or_less_misses_none(engine, cron, want, silent):
    w = ask(engine, cron); came = days(engine, w, 14, silent)
    assert len(came) == want and not engine.store.list_occurrences(w.id, state='skipped')


def test_one_that_comes_hourly_slows_down_but_comes_every_day(engine):
    w = ask(engine, '0 * * * *'); came = days(engine, w, 3, 5); gaps = [(b - a).total_seconds() / 3600 for a, b in zip(came, came[1:])]
    assert 1 < max(gaps) <= 24 and engine.store.list_occurrences(w.id, state='skipped')


def test_the_agents_own_one_still_slows_down(engine):
    w = ask(engine, '0 9 * * *', requested=False); days(engine, w, 6, 4)
    assert engine.store.list_occurrences(w.id, state='skipped')
