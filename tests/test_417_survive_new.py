"""One-time and recurring reminders go along when a new conversation starts in the same one-to-one chat, also after /new (#417)."""
from dataclasses import replace
from types import SimpleNamespace
import json

import pytest

from heartbeat2 import commands
from heartbeat2.poller import ACK_TIMEOUT_S
from test_engine import engine, arm, start, admit, session, KEY
from test_408_later import respond
from conftest import clock

ORPHANED = 'Wakes from the old conversation were orphaned after /new.'


@pytest.fixture(params=['/new', 'a reset by Hermes'])
def renew(request, engine):
    """The owner starts a new conversation: with /new, or by writing after Hermes reset the chat by itself (it reports no reset then)."""
    def go(sid='new', old='sid'):
        if request.param == '/new': engine.intake.on_session_reset(old_session_id=old, new_session_id=sid)
        return owner(engine, sid)
    return go


def new(e, old='sid', sid='new'): e.intake.on_session_reset(old_session_id=old, new_session_id=sid)


def owner(e, sid='new', n=[0]):
    n[0] += 1; admit(e, mid=f'o{n[0]}')
    out = e.intake.pre_llm_call(session_id=sid, turn_id=f'owner{n[0]}', user_message='hello', platform='telegram')
    e.intake.on_session_end(session_id=sid, turn_id=f'owner{n[0]}', completed=True, failed=False, interrupted=False)
    return (out or {}).get('context', '')


def deliver(e, sid='new', text=None, outcome='done'):
    """Hermes runs the wake's prompt in this conversation. The reply, or None if the turn was told to stand down."""
    text = text or e.ctx.calls[-1][0]
    context = e.intake.pre_llm_call(session_id=sid, turn_id='wake', user_message=text, platform='telegram')
    e.intake.post_api_request(session_id=sid, turn_id='wake', usage={})
    answered = e.tool.handle({'action': 'respond', 'outcome': outcome, 'notify': True, 'summary': 'Told.'}, session_id=sid)
    silent = e.intake.transform_llm_output(response_text='Take the pills.', session_id=sid, turn_id='wake')
    e.intake.on_session_end(session_id=sid, turn_id='wake', completed=True, failed=False, interrupted=False)
    return (context or {}).get('context', '') if answered.get('ok') and silent is None else None


def status(e, w): return e.store.get_wake(w.id).status


@pytest.mark.parametrize('kind', ['at', 'every', 'cron', 'self'])
def test_a_reminder_due_after_new_arrives_once_in_the_new_conversation(engine, renew, kind):
    trigger = {'trigger_json': {'cron': '0 * * * *'}} if kind == 'cron' else {}
    w = arm(engine, kind, creator='user', next_due_at=engine.clock.now() + 3600, **trigger); renew()
    assert engine.store.get_wake(w.id).armed_session_id == 'new' and not engine.ctx.calls
    engine.clock.advance(3601); engine.tick(); assert len(engine.ctx.calls) == 1
    assert deliver(engine, outcome='done' if kind == 'at' else 'progress') is not None and engine.store.list_occurrences(w.id)[-1].delivered
    engine.tick(); assert len(engine.ctx.calls) == 1
    assert status(engine, w) == ('done' if kind == 'at' else 'active')


def test_one_line_says_how_many_moved_and_how_to_stop_them(engine, renew):
    for n in range(3): arm(engine, next_due_at=engine.clock.now() + 3600 + n)
    arm(engine, 'every', status='paused', status_reason='command', next_due_at=None)
    context = renew()
    line, = [x for x in context.splitlines() if 'moved to this one' in x]
    assert line.startswith('4 reminders ') and '/pulse list' in line and '/pulse off' in line and 'Tell the owner' in line
    assert ORPHANED not in context and 'were stopped' not in context
    assert 'moved to this one' not in owner(engine)


def test_two_new_conversations_in_a_row_count_each_reminder_once(engine):
    arm(engine, next_due_at=engine.clock.now() + 3600); new(engine); new(engine, 'new', 'newer')
    assert '1 reminder from' in owner(engine, 'newer')


def test_one_that_has_ended_since_is_not_counted(engine):
    a, b = (arm(engine, next_due_at=engine.clock.now() + 3600) for _ in range(2)); new(engine)
    engine.store.cas_wake(a.id, 'active', status='cancelled'); assert '1 reminder from' in owner(engine)
    new(engine, 'new', 'newer'); engine.store.cas_wake(b.id, 'active', status='cancelled'); assert 'moved to this one' not in owner(engine, 'newer')


@pytest.mark.parametrize('text', ['off', 'cancel all', 'cancel ID'])
def test_pulse_off_and_cancel_still_stop_it(engine, monkeypatch, text):
    monkeypatch.setattr(commands, 'session_env', lambda n: KEY if n == 'HERMES_SESSION_KEY' else '')
    w = arm(engine, creator='user', next_due_at=engine.clock.now() + 3600); new(engine); assert status(engine, w) == 'active'
    out = commands.handle(text.replace('ID', w.id), SimpleNamespace(get_engine=lambda: engine)); assert 'Error' not in out
    engine.clock.advance(3601); engine.tick(); assert not engine.ctx.calls


def test_paused_proposed_and_governor_pauses_stay_as_they_were(engine, renew):
    before = [arm(engine, 'every', status=s, status_reason=r, next_due_at=None)
              for s, r in (('paused', 'command'), ('paused', 'governor:noop'), ('proposed', ''))]
    renew()
    for w in before:
        got = engine.store.get_wake(w.id); assert (got.status, got.status_reason, got.armed_session_id) == (w.status, w.status_reason, 'new')


@pytest.mark.parametrize('reported', [True, False])
@pytest.mark.parametrize('chat', [dict(chat_type='group'), dict(platform='slack', chat_id='G1'), dict(platform='matrix'), dict(platform='desktop')])
def test_groups_and_app_chats_behave_as_before(engine, chat, reported):
    engine.policy = replace(engine.policy, dm_only=False); session(engine, **chat)
    w = arm(engine, next_due_at=engine.clock.now() + 3600)
    if reported: new(engine)
    else: engine.intake.pre_llm_call(session_id='new', turn_id='next', user_message='hello', platform=chat.get('platform', 'telegram'))
    assert engine.store.get_session(KEY).platform == chat.get('platform', 'telegram') and status(engine, w) == 'orphaned'


@pytest.mark.parametrize('kind', ['file', 'subagent_done', 'owner_silent'])
def test_watchers_stay_with_the_old_conversation_and_only_they_are_reported_as_stopped(engine, kind):
    watcher = arm(engine, kind, next_due_at=None); w = arm(engine, next_due_at=engine.clock.now() + 3600); new(engine)
    assert status(engine, watcher) == 'orphaned' and status(engine, w) == 'active'
    context = owner(engine); assert ORPHANED in context and '1 reminder from' in context


def test_cancel_on_reply_goes_by_the_owners_message(engine):
    w = arm(engine, cancel_on_reply=True, next_due_at=engine.clock.now() + 3600); engine.clock.advance(5)
    admit(engine, text='/new'); new(engine); assert status(engine, w) == 'cancelled'  # `/new` is a message from the owner, as before
    kept = arm(engine, armed_session_id='new', cancel_on_reply=True, next_due_at=engine.clock.now() + 3600); engine.clock.advance(5)
    new(engine, 'new', 'newer'); assert status(engine, kept) == 'active'
    assert 'moved to this one' not in owner(engine, 'newer') and status(engine, kept) == 'cancelled'


def test_a_held_reminder_arrives_after_the_hold(engine):
    w = arm(engine, creator='user'); engine.store.set_meta('quiet:' + KEY, json.dumps({'until': engine.clock.now() + 3600}))
    engine.tick(); new(engine); engine.tick(); assert not engine.ctx.calls
    engine.clock.advance(3601); engine.tick(); assert len(engine.ctx.calls) == 1 and deliver(engine) is not None and status(engine, w) == 'done'


def test_a_put_off_reminder_comes_back_at_its_time(engine, renew):
    w = arm(engine, owner_requested=True); engine.tick(); start(engine); respond(engine, next_check='30m')
    engine.intake.on_session_end(session_id='sid', turn_id='turn', completed=True, failed=False, interrupted=False)
    due = engine.store.get_wake(w.id).next_due_at; renew(); assert engine.store.get_wake(w.id).next_due_at == due
    engine.clock.advance(1801); engine.tick(); assert len(engine.ctx.calls) == 2 and deliver(engine) is not None


@pytest.mark.parametrize('carried', [True, False], ids=['Hermes carries it over', 'Hermes drops it'])
def test_one_already_handed_to_hermes_arrives_once(engine, carried):
    w = arm(engine, creator='user'); engine.tick(); old = engine.ctx.calls[-1][0]; new(engine)
    if carried: assert deliver(engine, text=old) is not None
    else:
        engine.clock.advance(ACK_TIMEOUT_S - 5); owner(engine)  # talking on doesn't stretch the wait for a copy that is gone
        engine.clock.advance(6); engine.tick(); assert len(engine.ctx.calls) == 2 and deliver(engine, text=old) is None
        assert deliver(engine) is not None
    engine.clock.advance(3600); engine.tick()
    assert status(engine, w) == 'done' and sum(o.delivered for o in engine.store.list_occurrences(w.id)) == 1


def running(e, *, worked=False, **changes):
    w = arm(e, **{'owner_requested': True, **changes}); e.tick(); start(e); o, = e.store.list_occurrences(w.id)
    e.store.set_meta('hermes_tools:' + o.id, '1')
    if worked: e.intake.post_api_request(session_id='sid', turn_id='turn', usage={})
    return w


def cut(e, order, sid='new'):
    """/new while the turn runs. Hermes stops the turn first: it says so with its stop hook, and the turn's own end can come at any point."""
    stop = lambda: e.intake.on_session_end(session_id='sid', turn_id='turn', completed=False, failed=False, interrupted=True,
                                           turn_exit_reason='interrupted_by_user')
    if order == 'stop first': stop(); e.clock.advance(3)
    if order == 'stop hook': e.intake.agent_loop_stopped(session_key=KEY, platform='telegram', reason='Session reset requested', invalidation_reason='new_command')
    new(e, sid=sid)
    if order != 'stop first': stop()


ORDERS = pytest.mark.parametrize('order', ['stop hook', 'stop first', 'reset first'])


@ORDERS
def test_a_turn_cut_off_before_it_did_anything_comes_back_in_the_new_conversation(engine, order):
    w = running(engine); cut(engine, order)
    got = engine.store.get_wake(w.id); assert (got.status, got.armed_session_id, got.next_due_at) == ('active', 'new', engine.clock.now() + 600)
    assert '1 reminder from' in owner(engine)
    engine.clock.advance(601); engine.tick(); assert len(engine.ctx.calls) == 2 and 'ended without an answer (1×)' in engine.ctx.calls[-1][0]
    assert deliver(engine) is not None and status(engine, w) == 'done'


@ORDERS
def test_a_turn_that_may_have_done_its_work_is_not_run_again_but_reported(engine, order):
    w = running(engine, worked=True); cut(engine, order); assert status(engine, w) == 'failed'
    context = owner(engine); assert 'A new conversation cut off a one-time wake' in context and w.id in context and ORPHANED not in context
    engine.clock.advance(3600); engine.tick(); assert len(engine.ctx.calls) == 1


@ORDERS
@pytest.mark.parametrize('worked', [True, False])
def test_the_agents_own_cut_off_wake_is_not_run_again_but_it_hears_of_it(engine, order, worked):
    w = running(engine, worked=worked, owner_requested=False); cut(engine, order); assert status(engine, w) == 'failed'
    context = owner(engine); assert w.id in context and 'if it still matters' in context and 'the owner asked for' not in context


@ORDERS
def test_a_turn_that_had_put_itself_off_keeps_its_time(engine, order):
    w = running(engine); respond(engine, next_check='30m'); due = engine.clock.now() + 1800; cut(engine, order)
    got = engine.store.get_wake(w.id); assert (got.status, got.armed_session_id, got.next_due_at) == ('active', 'new', due)


@ORDERS
def test_a_recurring_one_goes_on_with_its_next_time(engine, order):
    w = running(engine, kind='every'); cut(engine, order)
    got = engine.store.get_wake(w.id); assert (got.status, got.armed_session_id) == ('active', 'new') and got.next_due_at > engine.clock.now()
    assert not [o for o in engine.store.list_occurrences(w.id) if o.state in {'pending', 'claimed', 'started'}]


def test_a_turn_the_owner_stopped_earlier_stays_stopped(engine):
    w = running(engine); engine.intake.on_session_end(session_id='sid', turn_id='turn', completed=False, interrupted=True, turn_exit_reason='interrupted_by_user')
    engine.clock.advance(60); new(engine); assert status(engine, w) == 'failed'


@pytest.mark.parametrize('first', ['hook', 'end'])
def test_stop_and_then_new_at_once_leaves_it_stopped(engine, first):
    w = running(engine); steps = [lambda: engine.intake.agent_loop_stopped(session_key=KEY, platform='telegram', invalidation_reason='stop_command'),
        lambda: engine.intake.on_session_end(session_id='sid', turn_id='turn', completed=False, interrupted=True, turn_exit_reason='interrupted_by_user')]
    for step in steps if first == 'hook' else reversed(steps): step()
    engine.clock.advance(2); new(engine); assert (status(engine, w), engine.store.get_wake(w.id).status_reason) == ('failed', 'interrupted:owner_interrupted')


def test_new_in_a_group_ends_the_running_turn_as_before(engine):
    engine.policy = replace(engine.policy, dm_only=False); session(engine, chat_type='group'); w = arm(engine, creator='user')
    engine.tick(); start(engine); cut(engine, 'stop hook'); got = engine.store.get_wake(w.id)
    assert (got.status, got.status_reason, got.armed_session_id) == ('failed', 'interrupted:interrupted', 'sid') and 'cut off' not in owner(engine)


def test_a_reminder_that_opens_the_new_conversation_itself_is_said_there(engine):
    """Hermes resets an idle chat with the first turn that arrives, which can be the reminder's own."""
    w = arm(engine, creator='user', title='Pills', note='What we said about the blue ones.'); other = arm(engine, next_due_at=engine.clock.now() + 7200)
    engine.tick(); context = deliver(engine)
    assert 'Set on Sun 12 Oct' in context and '"Pills"' in context and status(engine, w) == 'done'
    assert '1 reminder from' in owner(engine) and engine.store.get_wake(other.id).armed_session_id == 'new'


def test_a_moved_reminder_carries_its_title_and_date(engine):
    w = arm(engine, title='Pills', note='What we said about the blue ones.', next_due_at=engine.clock.now() + 3 * 86400)
    stays = arm(engine, armed_session_id='new', title='Tea', next_due_at=engine.clock.now() + 4 * 86400); new(engine)
    engine.clock.advance(3 * 86400); engine.tick(); text = engine.ctx.calls[-1][0]
    assert 'Set on Sun 12 Oct' in text and '"Pills"' in text; deliver(engine)
    engine.clock.advance(86400); engine.tick(); assert stays.id in engine.ctx.calls[-1][0] and 'Set on' not in engine.ctx.calls[-1][0]


def test_a_restart_between_new_and_the_reminder_changes_nothing(engine):
    from heartbeat2.poller import Poller
    e = engine; w = arm(e, creator='user', next_due_at=e.clock.now() + 3600); new(e); e.close()
    again = Poller(e.ctx, e.store, e.policy, e.clock, session_key_fn=lambda: KEY, paused=lambda: False, jitter=lambda: 0, compression_tip=lambda sid: sid)
    try:
        e.clock.advance(3601); again.tick(); assert len(e.ctx.calls) == 1 and deliver(again) is not None and status(again, w) == 'done'
    finally: again.close()
