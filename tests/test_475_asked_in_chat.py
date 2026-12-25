"""A repeating reminder asked for in chat comes at the time the owner named, also in quiet hours (#475). Quiet hours here: 22:00-08:00 UTC."""
from datetime import datetime, timezone

import pytest

from heartbeat2.model import Occurrence
from test_475_named_time import at, e, pulse  # noqa: F401
from test_engine import engine, session, start  # noqa: F401
from test_v0113 import create, finish, owner_turn

SEVEN = {'kind': 'cron', 'cron': '0 7 * * *'}


def ask(e, trigger, requested=True, when='14T20:00'):
    e.clock.wall = at(when); owner_turn(e); w, r = create(e, kind=trigger['kind'], trigger=trigger, requested=requested); finish(e); return w, r['receipt']


def heard(e, w, until):
    """When its turns run until then, and whether the owner gets the message."""
    out = []
    while e.clock.now() < at(until):
        n = len(e.ctx.calls); e.clock.advance(60); e.tick()
        if len(e.ctx.calls) == n: continue
        start(e); e.intake.post_api_request(session_id='sid', turn_id='turn', usage={})
        assert e.tool.handle({'action': 'respond', 'outcome': 'progress', 'notify': True, 'summary': 'x'}, session_id='sid')['ok']
        silent = e.intake.transform_llm_output(response_text='Take your tablet', session_id='sid', turn_id='turn') == '[SILENT]'
        e.intake.on_session_end(session_id='sid', turn_id='turn', completed=True, failed=False, interrupted=False)
        session(e, busy_since=None, busy_epoch=None); out.append((datetime.fromtimestamp(e.clock.now(), timezone.utc).strftime('%dT%H:%M'), not silent))
    return out


@pytest.mark.parametrize('trigger', [SEVEN, {'kind': 'every', 'every': '1d', 'at': '07:00'}])
def test_every_morning_at_seven_comes_at_seven(e, trigger):
    w, receipt = ask(e, trigger)
    assert '07:00 is in your quiet hours; it comes anyway.' in receipt and 'hold' not in receipt.split('Wakes are')[0]
    assert heard(e, w, '17T12:00') == [('15T07:00', True), ('16T07:00', True), ('17T07:00', True)]


def test_the_agents_own_work_still_waits(e):
    w, receipt = ask(e, SEVEN, requested=False)
    assert 'Quiet hours hold its messages' in receipt and heard(e, w, '16T12:00') == [('15T07:00', False), ('16T07:00', False)]


def test_so_does_one_the_agent_changed_by_itself(e):
    w, _ = ask(e, SEVEN); e.store.cas_wake(w.id, 'active', agent_edited=True); assert heard(e, w, '15T12:00') == [('15T07:00', False)]


def test_one_that_comes_all_night_still_waits(e):
    w, receipt = ask(e, {'kind': 'cron', 'cron': '0 */2 * * *'}, when='14T21:30'); got = heard(e, w, '15T12:30')
    assert 'comes anyway' not in receipt and not any(spoke for t, spoke in got if t < '15T08:00') and [t for t, spoke in got if spoke] == ['15T08:00', '15T10:00', '15T12:00']


def test_a_quiet_command_still_holds_it(e):
    w, _ = ask(e, SEVEN); e.clock.wall = at('15T06:30'); pulse(e, 'quiet for 3h'); assert heard(e, w, '15T12:00') == [('15T07:00', False)]


def test_asked_for_during_a_quiet_command_the_receipt_says_only_that_it_waits(e):
    e.clock.wall = at('15T05:30'); pulse(e, 'quiet for 4h'); _, receipt = ask(e, SEVEN, when='15T05:31')
    assert 'comes anyway' not in receipt and 'Quiet hours hold its messages until Thu 15 Oct 09:30.' in receipt


def test_a_run_by_hand_is_not_at_the_named_time(e):
    w, _ = ask(e, SEVEN); e.clock.wall = at('15T03:00'); pulse(e, f'run {w.id}'); assert heard(e, w, '15T06:00')[0][1] is False


@pytest.mark.parametrize('when, held', [('15T03:00', 'quiet_hours'), ('15T06:59', 'quiet_hours'), ('15T07:00', ''), ('15T07:50', ''), ('15T09:00', '')])
def test_only_the_named_time_goes_through(e, when, held):
    """`/pulse test` asks the same question for a turn sent right now."""
    w, _ = ask(e, SEVEN); e.clock.wall = at(when); due = at('15T07:00') if when >= '15T07:00' else at(when)
    assert e.message_hold_reason(w, e.store.get_session(w.session_key), Occurrence(w.id, f't:{due:.17g}')) == held


def test_more_than_an_hour_late_it_waits(e):
    w, _ = ask(e, {'kind': 'cron', 'cron': '0 5 * * *'}); e.clock.wall = at('15T06:30')
    assert e.message_hold_reason(w, e.store.get_session(w.session_key), Occurrence(w.id, f"t:{at('15T05:00'):.17g}")) == 'quiet_hours'
