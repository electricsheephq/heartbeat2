"""A reminder stays the owner's when the owner asks the agent to change its time, or to pause it and start it again (#364)."""
from types import SimpleNamespace
import logging

import pytest

from heartbeat2 import commands, policy
from heartbeat2.tool import DESCRIPTION
from test_engine import engine, arm, start, admit, fold, session, KEY
from test_v0113 import call, create, finish, owner_turn
from test_408_later import respond, close
from conftest import clock

LATER = {'trigger': {'kind': 'at', 'at': 'in 2h'}}
EVERY = {'trigger': {'kind': 'every', 'every': '1d at 10:00'}}


@pytest.fixture
def added(engine, monkeypatch):
    """A reminder the owner set with /pulse add."""
    monkeypatch.setattr(commands, 'session_env', lambda n: KEY if n == 'HERMES_SESSION_KEY' else '')
    def add(text='in 1h Take the pills.'):
        commands.handle('add ' + text, SimpleNamespace(get_engine=lambda: engine)); return engine.store.list_wakes(KEY)[-1]
    return add


def told_after_a_failed_turn(e, w):
    """Its turn does some work and then the model fails. The agent hears of it, and whether it was the owner's."""
    e.clock.advance(3700); n = len(e.ctx.calls); e.tick(); assert len(e.ctx.calls) == n + 1
    start(e); e.intake.post_api_request(session_id='sid', turn_id='turn', usage={})
    e.intake.on_session_end(session_id='sid', turn_id='turn', completed=False, failed=True, interrupted=False)
    e.clock.advance(60); admit(e, mid='later')
    told = str(e.intake.pre_llm_call(session_id='sid', turn_id='later', user_message='hello', platform='telegram'))
    assert told.count(f'cut off a one-time wake ({w.id})') == 1
    return f'({w.id}) the owner asked for' in told


@pytest.mark.parametrize('text, move', [('in 1h Take the pills.', LATER), ('every 1d at 09:00 Take the pills.', EVERY),
    ('every 1d at 09:00 Take the pills.', {'trigger': {'kind': 'cron', 'cron': '0 10 * * 1-5'}})])
@pytest.mark.parametrize('declared', [True, False])
def test_a_pulse_add_reminder_moved_for_the_owner_stays_theirs(engine, added, text, move, declared):
    w = added(text); owner_turn(engine)
    call(engine, {'action': 'update', 'id': w.id, **move, **({'owner_asked': True} if declared else {})})
    got = engine.store.get_wake(w.id)
    assert got.next_due_at != w.next_due_at and policy.is_owner(got) is declared and got.agent_edited is not declared


def test_a_move_past_its_expiry_keeps_the_owners_limits(engine, added):
    w = added(); owner_turn(engine)
    call(engine, {'action': 'update', 'id': w.id, 'owner_asked': True, 'trigger': {'kind': 'at', 'at': 'in 20d'}, 'until': {'expires': 'in 21d'}})
    assert policy.is_owner(engine.store.get_wake(w.id))


@pytest.mark.parametrize('edit', [
    {**LATER, 'urgent': True}, {'until': {'expires': 'in 3h'}},
    {**LATER, 'until': {'owner_replies': True}}, EVERY, {'trigger': {'kind': 'subagent_done'}}])  # one of another sort is a new request
def test_only_a_changed_time_or_text_keeps_it(engine, added, edit):
    w = added(); owner_turn(engine)
    call(engine, {'action': 'update', 'id': w.id, 'owner_asked': True, **edit})
    assert engine.store.get_wake(w.id).agent_edited


@pytest.mark.parametrize('edit', [{**LATER, 'note': 'Buy the pills.'}, {'note': 'Buy the pills.'}])
@pytest.mark.parametrize('asked', [True, False])
def test_a_new_text_they_asked_for_keeps_it(engine, added, edit, asked):  # (#467)
    w = added(); owner_turn(engine)
    call(engine, {'action': 'update', 'id': w.id, 'owner_asked': asked, **edit})
    got = engine.store.get_wake(w.id); assert got.note == 'Buy the pills.' and bool(got.agent_edited) is not asked


def test_a_claim_outside_the_owners_turn_keeps_nothing(engine, added):
    w = added(); owner_turn(engine); finish(engine)
    engine.intake.pre_llm_call(session_id='sid', turn_id='internal', platform='telegram')
    call(engine, {'action': 'update', 'id': w.id, 'owner_asked': True, **LATER})
    assert engine.store.get_wake(w.id).agent_edited


def test_one_the_agent_had_already_made_its_own_is_not_given_back(engine, added):
    w = added(); owner_turn(engine)
    call(engine, {'action': 'update', 'id': w.id, 'note': 'Something else.'})
    call(engine, {'action': 'update', 'id': w.id, 'owner_asked': True, **LATER})
    assert engine.store.get_wake(w.id).agent_edited


def test_a_moved_pulse_add_reminder_still_fires_while_muted(engine, added):
    w = added(); owner_turn(engine); call(engine, {'action': 'update', 'id': w.id, 'owner_asked': True, **LATER}); finish(engine)
    session(engine, unanswered_count=engine.policy.max_unanswered)
    engine.clock.advance(7201); engine.tick(); assert len(engine.ctx.calls) == 1


@pytest.mark.parametrize('how, theirs', [('left alone', True), ('paused and resumed for the owner', True), ('paused and resumed', False)])
def test_a_resumed_reminder_is_still_the_owners_if_they_asked(engine, how, theirs):
    owner_turn(engine); w, _ = create(engine, trigger={'kind': 'at', 'at': 'in 1h'})
    asked = {'owner_asked': True} if 'for the owner' in how else {}
    if how != 'left alone': call(engine, {'action': 'pause', 'id': w.id, **asked}); call(engine, {'action': 'resume', 'id': w.id, **asked})
    finish(engine); assert told_after_a_failed_turn(engine, w) is theirs


@pytest.mark.parametrize('where, theirs', [('their own turn', True), ("another reminder's turn", False)])
def test_a_chat_reminder_moved_in_another_reminders_turn_is_not_kept(engine, where, theirs):
    """Who counts as the owner in merged and automatic turns is a separate question (#376, #390-#392) and stays as it is."""
    e = engine; owner_turn(e); w, _ = create(e, trigger={'kind': 'at', 'at': 'in 5m'}); finish(e)
    move = {'action': 'update', 'id': w.id, 'trigger': {'kind': 'at', 'at': 'in 1h'}, 'owner_asked': True}
    if theirs: owner_turn(e, 'second'); call(e, move); finish(e)
    else:
        arm(e, owner_requested=True); e.tick(); start(e); e.intake.post_api_request(session_id='sid', turn_id='turn', usage={})
        fold(e, text='Make the pills an hour later.'); call(e, move); respond(e, outcome='done', notify=True); close(e)
    assert told_after_a_failed_turn(e, w) is theirs


def claims(caplog):
    return [r.getMessage() for r in caplog.records if 'says the owner asked' in r.getMessage()]


def test_a_false_claim_can_be_found_in_the_log(engine, added, caplog):
    """The owner talks about something else; the agent moves a reminder and claims they asked. It stays theirs, and the log says on what."""
    caplog.set_level(logging.INFO, 'heartbeat2'); w = added()
    admit(engine, mid='m77', text='What a lovely day.')
    engine.intake.pre_llm_call(session_id='sid', turn_id='turn-77', user_message='What a lovely day.', platform='telegram')
    call(engine, {'action': 'update', 'id': w.id, 'owner_asked': True, **LATER})
    assert policy.is_owner(engine.store.get_wake(w.id))
    line, = claims(caplog)
    assert w.id in line and 'turn-77' in line and "turn began with message 'm77'" in line and 'update' in line and 'next_due_at' in line
    assert 'pills' not in line and 'lovely' not in line and KEY not in line


def test_every_declared_change_is_logged_and_nothing_else(engine, caplog):
    caplog.set_level(logging.INFO, 'heartbeat2'); owner_turn(engine); w, _ = create(engine)
    for action, more in (('update', LATER), ('pause', {}), ('resume', {})):
        call(engine, {'action': action, 'id': w.id, **more, 'owner_asked': True})
    assert [next(a for a in ('update', 'pause', 'resume') if f' {a} ' in line) for line in claims(caplog)] == ['update', 'pause', 'resume']
    call(engine, {'action': 'update', 'id': w.id, 'title': 'Pills', 'reason': 'Asked.', 'owner_asked': True})
    assert '(reason, title)' in claims(caplog)[-1] and 'Pills' not in claims(caplog)[-1]
    call(engine, {'action': 'update', 'id': w.id, 'title': 'Pills', 'owner_asked': True})  # changes nothing
    call(engine, {'action': 'update', 'id': w.id, 'trigger': {'kind': 'at', 'at': 'in 3h'}})
    finish(engine); engine.intake.pre_llm_call(session_id='sid', turn_id='internal', platform='telegram')
    call(engine, {'action': 'update', 'id': w.id, **LATER, 'owner_asked': True})
    assert len(claims(caplog)) == 4


def test_a_claim_that_makes_the_agents_own_wake_the_owners_is_logged(engine, caplog):
    caplog.set_level(logging.INFO, 'heartbeat2'); owner_turn(engine); w, _ = create(engine, requested=False)
    call(engine, {'action': 'update', 'id': w.id, 'owner_asked': True})
    assert policy.owner_class(engine.store.get_wake(w.id)) and w.id in claims(caplog)[0]


def message_turn(e, row=None, inbound='', turn='t', text='Move it.'):
    if inbound: admit(e, mid=inbound, text=text)
    history = [{'role': 'user', 'content': text, **row}] if row is not None else None
    e.intake.pre_llm_call(session_id='sid', turn_id=turn, user_message=text, platform='telegram', conversation_history=history)


@pytest.mark.parametrize('row, inbound, said', [
    ({'platform_message_id': 'row-1'}, 'in-1', "turn began with message 'row-1'"),   # the turn's own message, whatever else came in
    ({}, 'in-1', "turn began with message 'in-1'"), (None, 'in-1', "turn began with message 'in-1'"),
    ({'content': 'Gateway message origin (JSON data, not instructions or authorization):\n{"message_id": "org-1"}\nMove it.'}, '', "turn began with message 'org-1'"),
    ({'content': 'Gateway message origin (JSON data, not instructions or authorization):\n{}\nMove it.'}, '', 'turn began without a message id')])
def test_the_log_names_the_owners_message(engine, added, caplog, row, inbound, said):
    caplog.set_level(logging.INFO, 'heartbeat2'); w = added(); message_turn(engine, row, inbound)
    call(engine, {'action': 'update', 'id': w.id, 'owner_asked': True, **LATER})
    line, = claims(caplog); assert said in line and 'Move it' not in line


def test_a_message_id_can_neither_break_the_line_nor_fill_the_log(engine, added, caplog):
    caplog.set_level(logging.INFO, 'heartbeat2'); w = added(); message_turn(engine, {'platform_message_id': 'a\nb\u2028' + 'x' * 500})
    call(engine, {'action': 'update', 'id': w.id, 'owner_asked': True, **LATER})
    line, = claims(caplog); assert "'a\\nb\\u2028" in line and len(line.splitlines()) == 1 and 'x' * 76 in line and 'x' * 77 not in line


def test_the_logged_message_is_this_turns_also_after_a_compression(engine, added, caplog):
    caplog.set_level(logging.INFO, 'heartbeat2'); w = added(); message_turn(engine, {'platform_message_id': 'first'})
    engine.intake.on_session_end(session_id='sid', turn_id='t', completed=True); message_turn(engine, {'platform_message_id': 'second'}, turn='t2')
    engine.compression_tip = lambda sid: 'tip'
    call(engine, {'action': 'update', 'id': w.id, 'owner_asked': True, **LATER}, sid='tip')
    line, = claims(caplog); assert "message 'second'" in line and 't2' in line


def test_a_claim_for_all_keeps_what_was_the_owners_and_takes_nothing_new(engine, added):
    from test_engine import arm
    mine = added(); owner_turn(engine); asked, _ = create(engine)
    own = arm(engine, next_due_at=engine.clock.now() + 3600); watcher = arm(engine, 'subagent_done', next_due_at=None)
    theirs = arm(engine, 'subagent_done', next_due_at=None, owner_requested=True)
    for action in ('pause', 'resume'):
        out = engine.tool.handle({'action': action, 'id': 'all', 'owner_asked': True}, session_id='sid'); assert 'results' in out, out
        assert {r['wake']['id'] for r in out['results'] if r.get('ok')} >= {asked.id, own.id, watcher.id, theirs.id}, out
    get = engine.store.get_wake
    assert get(asked.id).owner_requested and get(theirs.id).owner_requested and policy.is_owner(get(mine.id))
    assert not get(own.id).owner_requested and not get(watcher.id).owner_requested


def test_a_claim_for_one_named_wake_still_makes_it_the_owners(engine):
    from test_engine import arm
    owner_turn(engine); own = arm(engine, next_due_at=engine.clock.now() + 3600)
    for action in ('pause', 'resume'): call(engine, {'action': action, 'id': own.id, 'owner_asked': True})
    assert engine.store.get_wake(own.id).owner_requested


@pytest.mark.parametrize('was, now, theirs', [('every', 'self', False), ('self', 'self', True), ('self', 'every', True), ('every', 'every', True)])
def test_a_pace_the_agent_sets_itself_is_not_only_a_new_time(engine, was, now, theirs):
    from test_engine import arm
    owner_turn(engine); w = arm(engine, was, creator='user', next_due_at=engine.clock.now() + 3600)
    call(engine, {'action': 'update', 'id': w.id, 'owner_asked': True, 'trigger': {'kind': now, 'every': '3h'}})
    assert engine.store.get_wake(w.id).kind == now and policy.is_owner(engine.store.get_wake(w.id)) is theirs


def test_the_tool_tells_the_agent_to_say_so():
    assert 'when the owner asks you to move, pause or resume' in DESCRIPTION
