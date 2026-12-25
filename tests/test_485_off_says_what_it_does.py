"""Turning HeartBeat off for a chat says what that covers, what is lost and how to turn it on again (#485)."""
import pytest

from test_475_named_time import at, e, pulse  # noqa: F401
from test_engine import engine  # noqa: F401
from test_v0113 import create, finish, owner_turn


def off(e):
    owner_turn(e); r = e.tool.handle({'action': 'off'}, session_id='sid'); finish(e); return r


def once(e, n):
    owner_turn(e); got = [create(e, kind='at', trigger={'kind': 'at', 'at': f'in {30 + i}m'}, requested=True)[0] for i in range(n)]; finish(e); return got


@pytest.mark.parametrize('n, words', [(0, 'A one-time reminder that comes due meanwhile is lost.'), (1, '1 one-time reminder is set here; if it comes due while it is off, it is lost.'),
                                      (2, '2 one-time reminders are set here; any that comes due while it is off is lost.')])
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
    assert pulse(e, 'off') == 'HeartBeat 2.0 off for this chat.'; assert pulse(e, 'on') == 'HeartBeat 2.0 on for this chat.'
    once(e, 1); assert pulse(e, 'off') == ('HeartBeat 2.0 off for this chat. 1 one-time reminder is set here; if it comes due while it is off, it is lost. '
                                           '/pulse on turns it on again.')
    assert pulse(e, 'on') == 'HeartBeat 2.0 on for this chat.'
