"""A one-time reminder asked for and due in the same quiet hours comes on time (#418). Quiet hours here: 22:00-08:00 UTC."""
from dataclasses import replace
from datetime import datetime
from types import SimpleNamespace
import json

import pytest

from heartbeat2 import commands
from test_engine import engine, arm, start, session, KEY
from test_v0113 import create, finish, owner_turn
from test_408_later import respond, close
from conftest import clock


def at(text):
    return datetime.fromisoformat(f'2026-10-{text}:00+00:00').timestamp()


@pytest.fixture
def e(engine):
    engine.policy = replace(engine.policy, quiet_hours='22:00-08:00')
    return engine


def ask(e, asked, due, **args):
    """The owner asks for it in chat, as "in 40 minutes" (a clock time they name comes at night anyway, #487); the agent arms it in that turn."""
    e.clock.wall = at(asked); owner_turn(e, 'ask' + asked)
    w, result = create(e, trigger={'kind': 'at', 'at': f'in {round((at(due) - at(asked)) / 60)}m'}, **args); finish(e)
    return w, result['receipt']


def runs(e, w, when):
    """Whether the wake's turn is sent at this moment."""
    e.clock.wall = at(when); e.clock.elapsed += 3600; n = len(e.ctx.calls); e.tick()
    return len(e.ctx.calls) == n + 1


@pytest.mark.parametrize('asked, due, on_time', [
    ('14T23:00', '14T23:20', True),    # tonight
    ('14T23:50', '15T00:10', True),    # across midnight
    ('15T00:30', '15T07:59', True),    # the last minute
    ('14T22:00', '14T22:20', True),    # asked as they begin
    ('14T21:59', '14T22:20', False),   # asked just before they begin
    ('14T15:00', '14T23:00', False),   # asked in the afternoon
    ('14T23:00', '15T22:30', False),   # the next night
    ('15T07:30', '15T23:30', False),   # asked in the morning, due in the next night
])
def test_only_the_same_stretch_of_quiet_hours_lets_it_through(e, asked, due, on_time):
    w, receipt = ask(e, asked, due)
    assert ('Quiet hours hold it' in receipt) is not on_time, receipt
    assert runs(e, w, due) is on_time
    if not on_time:
        o, = e.store.list_occurrences(w.id); assert (o.state, o.error) == ('pending', 'quiet_hours')
        end = due[:2] if due[3:] < '08:00' else f'{int(due[:2]) + 1}'
        assert not runs(e, w, end + 'T07:59') and runs(e, w, end + 'T08:00')
    assert len(e.store.list_occurrences(w.id)) == 1


def test_due_as_quiet_hours_end_is_on_time_either_way(e):
    w, receipt = ask(e, '14T15:00', '15T08:00')
    assert 'Quiet hours' not in receipt and runs(e, w, '15T08:00')


def test_a_reminder_from_pulse_add_counts_too(e, monkeypatch):
    monkeypatch.setattr(commands, 'session_env', lambda n: KEY if n == 'HERMES_SESSION_KEY' else '')
    e.clock.wall = at('14T23:00')
    out = commands.handle('add in 20m Take the pills.', SimpleNamespace(get_engine=lambda: e)); w, = e.store.list_wakes(KEY)
    assert w.creator == 'user' and 'Quiet hours' not in out and runs(e, w, '14T23:20')


@pytest.mark.parametrize('kind', ['its own wake', 'moved by itself', 'recurring'])
def test_the_agents_own_wakes_and_recurring_ones_still_wait(e, kind):
    e.clock.wall = at('14T23:00')
    due = dict(next_due_at=at('14T23:20'))
    w = (arm(e, 'every', creator='user', **due) if kind == 'recurring' else
         arm(e, creator='user', agent_edited=True, **due) if kind == 'moved by itself' else arm(e, **due))
    assert 'Quiet hours' in e.tool.receipt(w, e.store.get_session(KEY)) and not runs(e, w, '14T23:20')


def test_a_restart_changes_nothing(e):
    """Only the stored wake and its queued turn decide, not what this process remembers."""
    from heartbeat2.poller import Poller
    w, _ = ask(e, '14T23:00', '14T23:20')
    e.store.set_meta('injections', '[]'); session(e, busy_since=at('14T23:19'), busy_epoch=e.epoch)
    assert not runs(e, w, '14T23:20') and e.store.list_occurrences(w.id)[0].error == 'busy' and e.store.get_wake(w.id).next_due_at is None
    session(e, busy_since=None, busy_epoch=None); e.close()
    again = Poller(e.ctx, e.store, e.policy, e.clock, session_key_fn=lambda: KEY, paused=lambda: False, jitter=lambda: 0,
                   compression_tip=lambda sid: sid)
    try: assert runs(again, w, '14T23:25')
    finally: again.close()


def test_one_overdue_since_last_night_waits_out_the_next_night(e):
    w, _ = ask(e, '14T23:00', '14T23:20')
    assert not runs(e, w, '15T22:30') and e.store.list_occurrences(w.id)[0].error == 'quiet_hours'


@pytest.mark.parametrize('later, back, held', [('30m', '14T23:50', False), ('24h', '16T08:00', True)])
def test_a_put_off_goes_by_its_new_time_and_says_so(e, later, back, held):
    w, _ = ask(e, '14T23:00', '14T23:20', until={'expires': 'in 5d'}); assert runs(e, w, '14T23:20')
    start(e); result = respond(e, next_check=later); close(e)
    assert ('quiet hours hold it until Fri 08:00' in result['later']) is held, result
    assert e.store.get_wake(w.id).next_due_at == at(back)
    if held: assert not runs(e, w, '15T23:20')
    assert runs(e, w, back)


def test_an_afternoon_reminder_put_off_into_the_night_still_waits(e):
    w, _ = ask(e, '14T15:00', '14T21:50'); assert runs(e, w, '14T21:50')
    start(e); result = respond(e, next_check='30m'); close(e)
    assert 'quiet hours hold it until Thu 08:00' in result['later'] and e.store.get_wake(w.id).next_due_at == at('15T08:00')


def test_a_timed_quiet_still_holds_it_and_only_for_its_time(e, monkeypatch):
    """`/pulse quiet for` is the owner asking for silence now; when it was sent isn't stored, so it holds the reminder until it ends."""
    w, _ = ask(e, '14T23:00', '14T23:20')
    e.store.set_meta('quiet:' + KEY, json.dumps({'until': at('15T00:30')}))
    assert f"Quiet hours hold it until {'Thu 15 Oct 00:30'}" in e.tool.receipt(e.store.get_wake(w.id), e.store.get_session(KEY))
    assert not runs(e, w, '14T23:20') and not runs(e, w, '15T00:29') and runs(e, w, '15T00:30')


def test_a_turn_queued_for_long_still_starts(e):
    """Quiet hours are checked again when a turn starts after a long wait in Hermes's queue (#327)."""
    from heartbeat2.poller import LONG_WAIT_PREFIX
    w, _ = ask(e, '14T23:00', '14T23:20'); assert runs(e, w, '14T23:20')
    o, = e.store.list_occurrences(w.id); e.store.set_meta(LONG_WAIT_PREFIX + o.id, str(o.claimed_at))
    e.clock.advance(900); start(e)
    assert e.store.list_occurrences(w.id)[0].state == 'started'


def test_the_desk_says_it_still_arrives(e):
    from test_v03_u3 import desk
    line = 'reminders due in these quiet hours at a time the owner chose still arrive'
    ask(e, '14T15:00', '14T23:30'); e.clock.wall = at('14T23:00')
    assert 'Messages held now: quiet hours' in desk(e) and line not in desk(e)
    ask(e, '14T23:00', '14T23:40'); assert line in desk(e)
    e.store.set_meta('quiet:' + KEY, json.dumps({'until': at('15T00:30')})); assert line not in desk(e)


def test_quiet_all_day_is_one_long_stretch(e):
    e.store.set_meta('quiet:' + KEY, json.dumps({'range': '00:00-12:00', 'ranges': ['12:00-00:00']}))
    w, receipt = ask(e, '14T15:00', '14T15:20'); assert 'Quiet hours' not in receipt and runs(e, w, '14T15:20')
    owner_turn(e, 'own')
    refused = e.tool.handle({'action': 'create', 'note': 'Look.', 'trigger': {'kind': 'at', 'at': 'in 20m'}}, session_id='sid')
    assert refused['error'] == 'invalid_request' and 'quiet hours all day' in refused['detail']


def test_a_receipt_for_one_already_queued_goes_by_its_own_time(e):
    w, _ = ask(e, '14T15:00', '14T23:00'); assert not runs(e, w, '14T23:00')
    receipt = e.tool.receipt(e.store.get_wake(w.id), e.store.get_session(KEY))
    assert 'Already due' in receipt and 'Quiet hours hold it' in receipt


@pytest.mark.parametrize('who', ["the owner's watcher", "the agent's wake"])
@pytest.mark.parametrize('then', ['nothing else', 'the provider is down', 'the chat is paused'])
def test_quiet_off_frees_what_quiet_hours_held_whatever_held_it_since(e, monkeypatch, who, then):
    """The end of the hold is stored; another reason to wait must not keep it until the morning."""
    monkeypatch.setattr(commands, 'session_env', lambda name: KEY if name == 'HERMES_SESSION_KEY' else '')
    e.clock.wall = at('14T23:00')
    if who == "the agent's wake": w = arm(e)
    else: w = arm(e, 'subagent_done', creator='user', next_due_at=None, note='The flight.'); e.store.add_occurrence(w.id, 'e:1')
    held = lambda: e.store.list_occurrences(w.id)[-1].error
    e.tick(); assert held() == 'quiet_hours'
    if then == 'the provider is down': e.provider_failure('quota'); e.tick(); assert held() == 'provider_unavailable'
    if then == 'the chat is paused': session(e, paused_until=e.clock.now() + 60); e.tick(); assert held() == 'session_paused'
    assert commands.handle('quiet off', SimpleNamespace(get_engine=lambda: e)) == 'Quiet for this chat: off.'
    e.provider_recovered(); assert runs(e, w, '15T00:00')


@pytest.mark.parametrize('then', ['nothing else', 'the provider is down', 'the chat is paused'])
def test_quiet_off_does_not_hurry_a_prompt_that_hermes_refused(e, monkeypatch, then):
    monkeypatch.setattr(commands, 'session_env', lambda name: KEY if name == 'HERMES_SESSION_KEY' else '')
    e.clock.wall = at('14T12:00'); w = arm(e); monkeypatch.setattr(e.ctx, 'inject_message', lambda *a, **k: False)
    e.tick(); o, = e.store.list_occurrences(w.id); later = e.store.get_meta('not_before:' + o.id); assert float(later) > e.clock.now()
    if then == 'the provider is down': e.provider_failure('quota')
    if then == 'the chat is paused': session(e, paused_until=e.clock.now() + 60)
    for _ in range(2):  # The first tick after it gives the row another reason.
        commands.handle('quiet off', SimpleNamespace(get_engine=lambda: e)); assert e.store.get_meta('not_before:' + o.id) == later
        e.tick()


def test_quiet_off_frees_one_held_until_the_end_of_quiet_for(e, monkeypatch):
    """`/pulse quiet for 1h` inside the usual quiet hours holds a reminder asked for then until that hour is over."""
    monkeypatch.setattr(commands, 'session_env', lambda name: KEY if name == 'HERMES_SESSION_KEY' else '')
    run = lambda word: commands.handle(word, SimpleNamespace(get_engine=lambda: e))
    e.clock.wall = at('14T23:00'); run('quiet for 1h'); w = arm(e); e.tick(); o, = e.store.list_occurrences(w.id)
    until = json.loads(e.store.get_meta('quiet:' + KEY))['until']; e.store.set_meta('not_before:' + o.id, str(until))
    session(e, paused_until=e.clock.now() + 60); e.tick(); assert e.store.list_occurrences(w.id)[-1].error == 'session_paused'
    run('quiet off'); assert not e.store.get_meta('not_before:' + o.id)
