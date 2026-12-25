"""Turning HeartBeat off for a chat says what that covers, what is lost and how to turn it on again (#485)."""
import pytest

from test_475_named_time import at, e, pulse  # noqa: F401
from test_engine import engine  # noqa: F401
from test_v0113 import create, finish, owner_turn


def off(e):
    owner_turn(e); r = e.tool.handle({'action': 'off'}, session_id='sid'); finish(e); return r


def once(e, n):
    owner_turn(e); got = [create(e, kind='at', trigger={'kind': 'at', 'at': f'in {30 + i}m'}, requested=True)[0] for i in range(n)]; finish(e); return got


@pytest.mark.parametrize('n, words', [(0, 'A one-time reminder that comes due meanwhile is lost.'), (1, '1 one-time item is set here; one that comes due while it is off is lost. '),
                                      (2, '2 one-time items are set here; one that comes due while it is off is lost. ')])
def test_the_agent_can_tell_them(e, n, words):
    once(e, n); r = off(e)
    assert r['ok'] and r['enabled'] is False and words in r['receipt'] and 'this chat only' in r['receipt'] and '/pulse on' in r['receipt']


def test_the_sentence_is_true(e):
    w, = once(e, 1); off(e)
    for _ in range(90): e.clock.advance(30); e.tick()
    assert e.store.get_wake(w.id).status == 'cancelled'; pulse(e, 'on')
    for _ in range(30): e.clock.advance(30); e.tick()
    assert not e.ctx.calls


def test_a_reminder_asked_for_while_it_is_off(e):
    w, = once(e, 1); off(e); owner_turn(e)
    for args in ({'action': 'create', 'note': 'Call', 'trigger': {'kind': 'at', 'at': 'in 1h'}}, {'action': 'update', 'id': w.id, 'trigger': {'kind': 'at', 'at': 'in 1h'}}):
        r = e.tool.handle(args, session_id='sid'); assert r['error'] == 'session_off' and '/pulse on' in r['detail']


def test_the_command(e):
    assert pulse(e, 'off') == 'HeartBeat 2.0 off for this chat. Repeating ones stay set and go on after /pulse on.'; assert pulse(e, 'on') == 'HeartBeat 2.0 on for this chat.'
    once(e, 1); assert pulse(e, 'off') == ('HeartBeat 2.0 off for this chat. 1 one-time item is set here; one that comes due while it is off is lost. '
                                           'Repeating ones stay set and go on after /pulse on.')
    assert pulse(e, 'on') == 'HeartBeat 2.0 on for this chat.'


def test_one_that_waits_now_is_lost_at_once_and_it_says_so(e):
    e.clock.wall = at('14T20:00'); owner_turn(e); w, _ = create(e, kind='at', trigger={'kind': 'at', 'at': 'in 10h'}, requested=True); finish(e); e.clock.wall = at('15T05:59')
    for _ in range(20): e.clock.advance(30); e.tick()  # Due at 06:00, held until 08:00.
    assert not e.ctx.calls and 'lost, and 1 waiting now is lost at once.' in pulse(e, 'off'); e.clock.advance(30); e.tick(); pulse(e, 'on')
    for _ in range(400): e.clock.advance(30); e.tick()
    assert not e.ctx.calls and e.store.get_wake(w.id).status == 'cancelled'


def test_heartbeats_own_turn_is_not_counted(e):
    w, = once(e, 1); e.store.cas_wake(w.id, 'active', trigger_json={**w.trigger_json, 'builtin': True, 'report_back': True}); assert 'one-time item' not in pulse(e, 'off')


def test_a_repeating_one_goes_on_afterwards(e):
    owner_turn(e); w, _ = create(e, kind='cron', trigger={'kind': 'cron', 'cron': '0 * * * *'}, requested=True); finish(e); off(e)
    for _ in range(300): e.clock.advance(30); e.tick()
    assert not e.ctx.calls and e.store.get_wake(w.id).status == 'active'; pulse(e, 'on')
    for _ in range(130): e.clock.advance(30); e.tick()
    assert e.ctx.calls


def test_in_a_group_it_does_not_speak_for_the_others(e):
    owner_turn(e); s, = e.store.list_sessions(); e.store.cas_session(s.session_key, {'chat_type': s.chat_type}, chat_type='group')
    r = e.tool.handle({'action': 'off'}, session_id='sid')
    assert r.get('ok') and "other people's own reminders can still come" in r['receipt'] and 'this chat only' not in r['receipt'], r
