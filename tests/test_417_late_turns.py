"""A turn of the conversation left behind can start after its reminders moved; it must not take them back (#417)."""
from dataclasses import replace
from datetime import datetime
from types import SimpleNamespace
import json

import pytest

from heartbeat2 import commands
from heartbeat2.intake import VOID_TURN
from test_engine import engine, arm, start, admit, session, KEY
from test_408_later import respond
from test_417_survive_new import cut, deliver, new, owner, running, status
from conftest import clock

DONE = {'at': 'done', 'every': 'progress'}


def prompt(e): return e.ctx.calls[-1][0]


def again(e, seconds=601):
    e.clock.advance(seconds); n = len(e.ctx.calls); e.tick(); return len(e.ctx.calls) - n


def late(e, text, end, sid='sid', turn='late'):
    """The old turn starts now. It gets nothing to do, whatever it does then."""
    out = e.intake.pre_llm_call(session_id=sid, turn_id=turn, user_message=text, platform='telegram')
    assert out == {'context': VOID_TURN} and e.intake.flights[sid].invalid
    if end in {'answers', 'responds'}: e.intake.post_api_request(session_id=sid, turn_id=turn, usage={})
    if end == 'responds': assert not e.tool.handle({'action': 'respond', 'outcome': 'done', 'notify': True, 'summary': 'Told.'}, session_id=sid).get('ok')
    if end in {'answers', 'responds'}: assert e.intake.transform_llm_output(response_text='Take the pills.', session_id=sid, turn_id=turn) == '[SILENT]'
    if end != 'no end':
        e.intake.on_session_end(session_id=sid, turn_id=turn, completed=end in {'answers', 'responds'}, failed=end == 'fails', interrupted=end == 'interrupted',
                                turn_exit_reason='interrupted_by_user' if end == 'interrupted' else '')


def once(e, w, kind='at', sid='new'):
    """It comes once, in the new conversation, and nothing it doesn't deserve is counted."""
    assert again(e) == 1 and deliver(e, sid=sid, outcome=DONE[kind]) is not None
    got = e.store.get_wake(w.id); occurrences = e.store.list_occurrences(w.id)
    assert got.armed_session_id == sid and got.status == ('done' if kind == 'at' else 'active') and (got.fires, got.model_turns, got.error_streak) == (1, 1, 0)
    assert [o.state for o in occurrences if o.delivered] == ['done'] and not [o for o in occurrences if o.state in {'failed', 'dead', 'interrupted', 'superseded'}]


@pytest.mark.parametrize('kind', ['at', 'every'])
@pytest.mark.parametrize('end', ['answers', 'responds', 'interrupted', 'fails', 'no end'])
@pytest.mark.parametrize('hook', [True, False], ids=['stop hook', 'no stop hook'])
def test_an_old_turn_that_starts_late_does_nothing(engine, kind, end, hook):
    w = arm(engine, kind, creator='user'); engine.tick(); old = prompt(engine)
    if hook: engine.intake.agent_loop_stopped(session_key=KEY, platform='telegram', invalidation_reason='new_command')
    new(engine); late(engine, old, end)
    assert engine.store.get_wake(w.id).armed_session_id == 'new' and engine.store.get_session(KEY).current_session_id == 'new'
    once(engine, w, kind)


@pytest.mark.parametrize('end', ['answers', 'interrupted', 'no end'])
@pytest.mark.parametrize('first', ['the owner', 'the new prompt'])
def test_an_old_turn_that_starts_even_later(engine, end, first):
    w = arm(engine, creator='user'); engine.tick(); old = prompt(engine); new(engine)
    if first == 'the owner': owner(engine); late(engine, old, end); once(engine, w)
    else:
        assert again(engine) == 1; late(engine, old, end); assert deliver(engine) is not None and status(engine, w) == 'done'
        assert again(engine, 3600) == 0


@pytest.mark.parametrize('order', ['old first', 'new first'])
@pytest.mark.parametrize('sent', ['before', 'after'])
def test_a_copy_hermes_carries_over_is_void_there_too(engine, order, sent):
    if order == 'new first' and sent == 'after': return
    w = arm(engine, creator='user'); engine.tick(); old = prompt(engine); new(engine)
    if sent == 'after': assert deliver(engine, text=old) is None; once(engine, w); return
    assert again(engine) == 1; fresh = prompt(engine)
    seen = [deliver(engine, text=t) is not None for t in ((old, fresh) if order == 'old first' else (fresh, old))]
    assert seen == ([False, True] if order == 'old first' else [True, False]) and status(engine, w) == 'done'
    assert again(engine, 3600) == 0 and sum(o.delivered for o in engine.store.list_occurrences(w.id)) == 1


def test_two_new_conversations_and_an_old_turn_of_the_first(engine):
    w = arm(engine, creator='user'); engine.tick(); old = prompt(engine); new(engine); new(engine, 'new', 'newer')
    late(engine, old, 'no end'); once(engine, w, sid='newer')


def test_ten_new_conversations_while_it_waits_cost_it_nothing(engine):
    w = arm(engine, creator='user'); engine.tick(); sids = ['sid', *(f's{n}' for n in range(10))]
    for old, sid in zip(sids, sids[1:]):
        new(engine, old, sid); o, = engine.store.list_occurrences(w.id)
        assert o.state == 'pending' and engine.daily(KEY)['model_turns'] == 0 and again(engine) == 1
    engine.clock.advance(599); engine.tick(); assert engine.store.list_occurrences(w.id)[0].state == 'claimed'
    assert deliver(engine, sid='s9') is not None and status(engine, w) == 'done' and engine.store.get_wake(w.id).error_streak == 0


def test_the_compressed_old_conversation_is_left_too(engine):
    w = arm(engine, creator='user'); engine.tick(); old = prompt(engine); new(engine)
    engine.compression_tip = lambda sid: 'tip' if sid == 'sid' else sid
    late(engine, old, 'no end', sid='tip'); once(engine, w)


@pytest.mark.parametrize('starts_in', ['sid', 'tip'])
@pytest.mark.parametrize('kind', ['at', 'every'])
def test_new_right_after_a_compression_finds_a_reminder_from_before_it(engine, kind, starts_in):
    """`/new` names the compressed conversation; no turn has run there yet, so the reminder still names the one before."""
    w = arm(engine, kind, creator='user'); engine.tick(); old = prompt(engine)
    engine.compression_tip = lambda sid: 'tip' if sid == 'sid' else sid; admit(engine, mid='n', text='/new'); engine.clock.advance(1); new(engine, 'tip', 'new')
    assert engine.store.get_wake(w.id).armed_session_id == 'new'; late(engine, old, 'interrupted', sid=starts_in); once(engine, w, kind)


@pytest.mark.parametrize('restarted', [False, True])
def test_new_right_after_a_resume_finds_a_reminder_that_names_the_other_conversation(engine, restarted):
    """/resume, and /new before any turn ran there: the prompt was sent into the resumed conversation, and starts there only after /new."""
    w = arm(engine, creator='user', next_due_at=engine.clock.now() + 60); new(engine); engine.clock.advance(5)
    if restarted: engine.intake.bindings.clear()
    admit(engine, mid='r', text='/resume'); assert again(engine) == 1; old = prompt(engine)
    admit(engine, mid='n', text='/new'); engine.clock.advance(1); new(engine, 'sid', 'newer'); late(engine, old, 'interrupted', sid='sid')
    assert engine.store.get_session(KEY).current_session_id == 'newer'; once(engine, w, sid='newer')


def test_a_reset_reported_after_the_owner_wrote_changes_nothing(engine):
    w = arm(engine, creator='user', next_due_at=engine.clock.now() + 60); owner(engine, 'sid'); owner(engine)
    assert again(engine) == 1; engine.intake.pre_llm_call(session_id='new', turn_id='wake', user_message=prompt(engine), platform='telegram')
    admit(engine, mid='n', text='/new'); new(engine); assert engine.store.list_occurrences(w.id)[0].state == 'started' and engine.store.get_wake(w.id).armed_session_id == 'new'


def test_a_restart_before_the_old_turn_starts(engine):
    from heartbeat2.poller import Poller
    e = engine; w = arm(e, creator='user'); e.tick(); old = prompt(e); new(e); e.close()
    e2 = Poller(e.ctx, e.store, e.policy, e.clock, session_key_fn=lambda: KEY, paused=lambda: False, jitter=lambda: 0, compression_tip=lambda sid: sid)
    try: late(e2, old, 'no end'); once(e2, w)
    finally: e2.close()


@pytest.mark.parametrize('by', ['the owner writing', 'the reminder itself'])
def test_switching_back_with_resume_still_works(engine, by):
    """What tells it apart from a late turn: a prompt sent after the move, or a message the owner wrote after it."""
    w = arm(engine, creator='user', next_due_at=engine.clock.now() + 600); new(engine); engine.clock.advance(5)
    if by == 'the owner writing':
        assert '1 reminder from' in owner(engine, 'sid'); assert engine.store.get_wake(w.id).armed_session_id == 'sid'
        late_new = engine.intake.pre_llm_call(session_id='new', turn_id='x', user_message='[Continuing toward your standing goal] go', platform='telegram')
        assert not late_new and engine.store.get_wake(w.id).armed_session_id == 'sid'
    assert again(engine) == 1 and 'earlier conversation' not in deliver(engine, 'sid')
    assert ('earlier conversation' in prompt(engine)) is (by != 'the owner writing') and status(engine, w) == 'done'
    assert engine.store.get_wake(w.id).armed_session_id == 'sid' and engine.store.get_session(KEY).current_session_id == 'sid'


@pytest.mark.parametrize('text', ['And one more thing.', '[Continuing toward your standing goal] go'], ids=['owner', 'goal'])
def test_a_late_turn_without_a_reminder_leaves_the_running_one_alone(engine, text):
    w = arm(engine, creator='user', next_due_at=engine.clock.now() + 60); admit(engine, mid='before'); engine.clock.advance(1); new(engine)
    assert again(engine) == 1; engine.intake.pre_llm_call(session_id='new', turn_id='wake', user_message=prompt(engine), platform='telegram')
    assert not engine.intake.pre_llm_call(session_id='sid', turn_id='late', user_message=text, platform='telegram')
    o, = engine.store.list_occurrences(w.id); assert o.state == 'started' and engine.store.get_wake(w.id).armed_session_id == 'new'
    assert engine.store.get_session(KEY).current_session_id == 'new'
    engine.intake.on_session_end(session_id='new', turn_id='wake', completed=True); assert engine.store.get_session(KEY).busy_since is None
    assert '1 reminder from' in str(engine.store.get_meta('moved_notice:' + KEY)) or w.id in engine.store.get_meta('moved_notice:' + KEY)


@pytest.mark.parametrize('text', ['And one more thing.', None], ids=['owner', "a reminder's"])
def test_a_late_turn_that_never_ends_does_not_hold_the_next_reminder(engine, text):
    first = arm(engine, creator='user'); engine.tick(); old = prompt(engine); new(engine)
    engine.intake.pre_llm_call(session_id='sid', turn_id='late', user_message=text or old, platform='telegram')
    assert engine.store.get_session(KEY).busy_since is None; once(engine, first)


@pytest.mark.parametrize('what', ['role', 'own time', 'report back'])
def test_only_reminders_open_a_new_conversation(engine, what):
    """After a reset Hermes made itself, a role's or a built-in's first turn is void, as before, and it comes at its next time."""
    more = dict(role=True, creator='user') if what == 'role' else dict(trigger_json={'builtin': True, 'own_time' if what == 'own time' else 'report_back': True})
    w = arm(engine, 'at' if what == 'report back' else 'every', **more); o = engine.store.add_occurrence(w.id, 't:1') or engine.store.list_occurrences(w.id)[0]
    assert engine.store.claim(w.id, 't:1', epoch=engine.epoch, pid=1)
    out = engine.intake.pre_llm_call(session_id='new', turn_id='t', user_message=f'⟦pulse o:{w.id}/t:1 a:1⟧ go', platform='telegram')
    assert out == {'context': VOID_TURN} and engine.intake.flights['new'].invalid
    assert (engine.store.get_occurrence(w.id, 't:1').state, engine.store.get_wake(w.id).armed_session_id) == ('superseded', 'new')


@pytest.mark.parametrize('how', ['/new', 'the owner wrote after a reset or /resume'])
def test_quiet_hours_that_began_meanwhile_hold_it(engine, how):
    engine.policy = replace(engine.policy, quiet_hours='22:00-08:00'); at = lambda t: datetime.fromisoformat(f'2026-10-{t}:00+00:00').timestamp()
    engine.clock.wall = at('14T21:55'); w = arm(engine, creator='user', created_at=at('14T20:00')); engine.tick(); old = prompt(engine)
    engine.clock.advance(1200)
    if how == '/new': new(engine)
    else: owner(engine)
    assert deliver(engine, text=old) is None and again(engine) == 0
    engine.clock.wall = at('15T08:01'); assert again(engine) == 1 and deliver(engine) is not None and status(engine, w) == 'done'


def test_after_a_switch_it_is_sent_again_at_the_next_free_moment(engine):
    """Not after the hour a prompt may wait behind other turns: its old copy is gone."""
    w = arm(engine, creator='user'); engine.tick(); owner(engine); once(engine, w)


def test_the_new_prompt_has_its_title_and_date(engine):
    arm(engine, creator='user', title='Pills'); engine.tick(); assert 'earlier conversation' not in prompt(engine)
    new(engine); assert again(engine) == 1 and '"Pills"' in prompt(engine) and 'in an earlier conversation' in prompt(engine)


@pytest.mark.parametrize('when', ['queued', 'running'])
def test_a_new_time_or_a_put_off_keeps_its_meaning(engine, when):
    w = arm(engine, owner_requested=True); engine.tick(); old = prompt(engine)
    if when == 'running': start(engine); respond(engine, next_check='30m')
    else:
        owner_turn = engine.intake.pre_llm_call; admit(engine, mid='mv'); owner_turn(session_id='sid', turn_id='mv', user_message='later', platform='telegram')
        assert engine.tool.handle({'action': 'update', 'id': w.id, 'owner_asked': True, 'trigger': {'kind': 'at', 'at': 'in 30m'}}, session_id='sid')['ok']
    due = engine.clock.now() + 1800; new(engine); got = engine.store.get_wake(w.id); assert (got.status, got.next_due_at, got.armed_session_id) == ('active', due, 'new')
    if when == 'queued': late(engine, old, 'no end')
    assert again(engine) == 0 and again(engine, 1200) == 1 and deliver(engine) is not None and status(engine, w) == 'done'


STOPS = ['stop_command', 'stop_command_handler', 'stop_command_pending', 'stop_command_thread_sibling', 'stop_command_chat_scope']


@pytest.mark.parametrize('why', STOPS)
@pytest.mark.parametrize('first', ['hook', 'end'])
def test_every_name_of_the_owners_stop_counts(engine, why, first):
    w = running(engine); steps = [lambda: engine.intake.agent_loop_stopped(session_key=KEY, platform='telegram', invalidation_reason=why),
        lambda: engine.intake.on_session_end(session_id='sid', turn_id='turn', completed=False, interrupted=True, turn_exit_reason='interrupted_by_user')]
    for step in steps if first == 'hook' else reversed(steps): step()
    engine.clock.advance(5); new(engine); assert engine.store.get_wake(w.id).status_reason == 'interrupted:owner_interrupted'


@pytest.mark.parametrize('before_hook, cleanup, back', [(0, 3, True), (1, 300, True), (20, 3, False), (None, 45, True), (None, 61, False)])
def test_a_turn_new_stopped_is_known_by_hermes_word_and_else_by_time(engine, before_hook, cleanup, back):
    w = running(engine)
    engine.intake.on_session_end(session_id='sid', turn_id='turn', completed=False, interrupted=True, turn_exit_reason='interrupted_by_user')
    if before_hook is not None:
        engine.clock.advance(before_hook); engine.intake.agent_loop_stopped(session_key=KEY, platform='telegram', invalidation_reason='new_command')
    engine.clock.advance(cleanup); new(engine); assert status(engine, w) == ('active' if back else 'failed')


def test_pulse_off_takes_the_waiting_line_along(engine, monkeypatch):
    monkeypatch.setattr(commands, 'session_env', lambda n: KEY if n == 'HERMES_SESSION_KEY' else '')
    arm(engine, creator='user', next_due_at=engine.clock.now() + 3600); new(engine)
    for text in ('off', 'on'): commands.handle(text, SimpleNamespace(get_engine=lambda: engine))
    assert 'moved to this one' not in owner(engine)
