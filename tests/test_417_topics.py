"""`/new` in one topic of a private chat moves that topic's reminders and nobody else's (#417). The reset hook names no chat; the message did."""
from types import SimpleNamespace

import pytest

from heartbeat2.model import Session, Wake
from test_engine import engine, KEY
from test_417_survive_new import ORPHANED
from conftest import clock

A, B = KEY, KEY + ':77'
SOON = 60
MAP = {}  # which conversation each chat is in, as Hermes would say it; empty: this gateway can't say


@pytest.fixture
def e(engine):
    engine.store.upsert_session(Session(B, 'telegram', 'dm', 'unit', 'b0', engine.clock.now(), engine.clock.now(), 'ep', thread_id='77')); return engine


def arm(e, chat, sid, kind='at', **more):
    more = {'creator': 'user', 'next_due_at': e.clock.now() + SOON, **more}
    if kind != 'at': more.update(base_interval_s=3600, eff_interval_s=3600)
    return e.store.create_wake(Wake(chat, 'Check it.', kind, platform='telegram', chat_type='dm', chat_id='unit', thread_id='' if chat == A else '77',
                                    armed_session_id=sid, expires_at=e.clock.now() + 9e5, **more))


def write(e, chat, text, n=[0]):
    """The owner's message arrives in this topic, before Hermes does anything with it."""
    n[0] += 1; thread = None if chat == A else '77'
    source = SimpleNamespace(platform=SimpleNamespace(value='telegram'), chat_type='dm', chat_id='unit', thread_id=thread, message_id=f'w{n[0]}', is_bot=False)
    e.intake.pre_gateway_dispatch(event=SimpleNamespace(internal=False, source=source, message_id=f'w{n[0]}', text=text),
                                  gateway=SimpleNamespace(_session_key_for_source=lambda source: chat, **({'session_store': SimpleNamespace(peek_session_id=MAP.get)} if MAP else {})))


def begin(e, chat, sid, text='hello', turn='t'):
    was, e.tool.session_key_fn = e.tool.session_key_fn, lambda: chat
    try: return (e.intake.pre_llm_call(session_id=sid, turn_id=turn, user_message=text, platform='telegram') or {}).get('context', '')
    finally: e.tool.session_key_fn = was


def end(e, sid, turn='t'): e.intake.on_session_end(session_id=sid, turn_id=turn, completed=True, failed=False, interrupted=False)


def talk(e, chat, sid, n=[0]):
    n[0] += 1; write(e, chat, 'hello'); out = begin(e, chat, sid, turn=f'o{n[0]}'); end(e, sid, f'o{n[0]}'); return out


def reset(e, old, new): e.intake.on_session_reset(old_session_id=old, new_session_id=new, session_id=new, platform='telegram')


def slash_new(e, chat, old, new, text='/new'): write(e, chat, text); e.clock.advance(1); reset(e, old, new)


def prompt(e): return e.ctx.calls[-1][0]


def fire(e, seconds=601): e.clock.advance(seconds); n = len(e.ctx.calls); e.tick(); return len(e.ctx.calls) - n


def answer(e, chat, sid):
    void = 'turn is void' in begin(e, chat, sid, prompt(e), 'wake'); e.intake.post_api_request(session_id=sid, turn_id='wake', usage={})
    e.tool.handle({'action': 'respond', 'outcome': 'done', 'notify': True, 'summary': 'Told.'}, session_id=sid)
    silent = e.intake.transform_llm_output(response_text='Check it.', session_id=sid, turn_id='wake'); end(e, sid, 'wake'); return not void and silent is None


def state(e, w):
    """All of this topic a /new elsewhere must leave alone."""
    chat = e.store.get_session(w.session_key)
    return (e.store.get_wake(w.id), e.store.list_occurrences(w.id), chat.current_session_id, chat.busy_since,
            [e.store.get_meta(k + w.session_key) for k in ('moved_notice:', 'left:', 'notice:', 'switched_notice:')], e.store.get_meta('moved:' + w.id))


def left_by_a(e, stage):
    """Topic A has left 'sid' for 'new'; its reminder is there, at this stage. Topic B then takes 'sid' with /resume."""
    w = arm(e, A, 'sid'); talk(e, A, 'sid'); slash_new(e, A, 'sid', 'new'); talk(e, A, 'new')
    if stage != 'waiting': assert fire(e, SOON) == 1
    if stage in {'running', 'answered', 'put off'}: begin(e, A, 'new', prompt(e), 'wake')
    if stage in {'answered', 'put off'}:
        e.intake.post_api_request(session_id='new', turn_id='wake', usage={})
        more = dict(outcome='no_change', notify=False, next_check='30m') if stage == 'put off' else dict(outcome='done', notify=True)
        assert e.tool.handle({'action': 'respond', 'summary': 'x', **more}, session_id='new')['ok']
    write(e, B, '/resume sid'); return w


@pytest.mark.parametrize('text', ['/new', '/reset', '/New@some_bot trip'])
@pytest.mark.parametrize('turn_in_b', [True, False])
@pytest.mark.parametrize('stage', ['waiting', 'queued', 'running', 'answered', 'put off'])
def test_new_in_topic_b_leaves_topic_a_alone(e, stage, turn_in_b, text):
    w = left_by_a(e, stage); b = arm(e, B, 'b0', next_due_at=e.clock.now() + 9000)
    if turn_in_b: talk(e, B, 'sid')
    before = state(e, w)
    for old, new in (('sid', 'y1'), ('y1', 'y2'), ('y2', 'y3')): slash_new(e, B, old, new, text)
    assert state(e, w) == before and e.store.get_wake(b.id).armed_session_id == 'y3' and e.store.get_session(B).current_session_id == 'y3'
    if stage in {'running', 'answered'}:
        assert (e.intake.transform_llm_output(response_text='Check it.', session_id='new', turn_id='wake') is None) is (stage == 'answered')
        end(e, 'new', 'wake'); assert e.store.list_occurrences(w.id)[-1].state == 'done'
    elif stage == 'queued': assert answer(e, A, 'new')
    elif stage == 'waiting': assert fire(e) == 1 and answer(e, A, 'new')
    else: end(e, 'new', 'wake'); assert fire(e) == 0 and fire(e, 1801) == 1 and answer(e, A, 'new')


@pytest.mark.parametrize('kind', ['at', 'every', 'role', 'watcher'])
def test_a_conversation_both_topics_are_in_ends_only_where_new_was_sent(e, kind):
    """B resumed the conversation A is still in. A's stays: nothing was reset there."""
    w = arm(e, A, 'sid', {'role': 'every', 'watcher': 'subagent_done'}.get(kind, kind), role=kind == 'role'); talk(e, A, 'sid'); write(e, B, '/resume sid'); talk(e, B, 'sid')
    begin(e, A, 'sid', prompt(e), 'wake') if kind == 'at' and fire(e, SOON) else None
    before = state(e, w); slash_new(e, B, 'sid', 'y'); assert state(e, w) == before
    if kind == 'at':
        e.intake.post_api_request(session_id='sid', turn_id='wake', usage={}); assert e.tool.handle({'action': 'respond', 'outcome': 'done', 'notify': True, 'summary': 'x'}, session_id='sid')['ok']
        assert e.intake.transform_llm_output(response_text='Check it.', session_id='sid', turn_id='wake') is None


@pytest.mark.parametrize('first', [A, B])
def test_new_in_both_topics_at_nearly_the_same_time(e, first):
    a, b = arm(e, A, 'sid'), arm(e, B, 'b0'); write(e, A, '/new'); write(e, B, '/new')
    for old, new in ((('sid', 'a1'), ('b0', 'b1')) if first == A else (('b0', 'b1'), ('sid', 'a1'))): reset(e, old, new)
    assert [e.store.get_wake(w.id).armed_session_id for w in (a, b)] == ['a1', 'b1']
    assert [e.store.get_session(k).current_session_id for k in (A, B)] == ['a1', 'b1']


@pytest.mark.parametrize('why', ['used up', 'too old', 'none seen', 'another word'])
def test_a_reset_without_a_message_moves_only_what_names_that_conversation(e, why):
    a, b = arm(e, A, 'sid', next_due_at=e.clock.now() + 9000), arm(e, B, 'b0', next_due_at=e.clock.now() + 9000)
    if why == 'used up': slash_new(e, B, 'b0', 'b1')
    if why == 'too old': write(e, B, '/new'); e.clock.advance(301)
    if why == 'another word': write(e, B, '/newest')
    before = state(e, b); reset(e, 'sid', 'a1')
    assert state(e, b) == before and e.store.get_wake(a.id).armed_session_id == 'a1'


@pytest.mark.parametrize('how', ['compressed', 'resumed'])
@pytest.mark.parametrize('seen', [True, False])
def test_a_reminder_that_names_another_conversation_of_its_topic(e, how, seen):
    """No turn ran since the compression or /resume. With the message seen it moves at once, else at the owner's next turn."""
    w = arm(e, A, 'sid'); assert fire(e, SOON) == 1; old = prompt(e)
    if how == 'compressed': e.compression_tip = lambda sid: 'tip' if sid == 'sid' else sid
    if seen: write(e, A, '/new')
    reset(e, 'tip', 'new'); assert e.store.get_wake(w.id).armed_session_id == ('new' if seen else 'sid')
    if not seen: assert '1 reminder from' in talk(e, A, 'new')
    assert 'turn is void' in begin(e, A, 'tip', old, 'late')
    if not seen and how == 'resumed': end(e, 'tip', 'late')  # HeartBeat never knew that conversation, so its turn marks the chat busy until it ends
    assert fire(e) == 1 and answer(e, A, 'new')


def test_the_latest_time_in_a_compression_line_counts(e):
    """The chat left 'sid', came back to it with /resume, it was compressed, and the chat left it again: a late turn there is late."""
    w = arm(e, A, 'sid', next_due_at=e.clock.now() + 9000); slash_new(e, A, 'sid', 'x'); e.clock.advance(5)
    e.compression_tip = lambda sid: 'tip' if sid == 'sid' else sid; write(e, A, '/resume'); e.clock.advance(5); slash_new(e, A, 'tip', 'y')
    begin(e, A, 'tip', 'And one more thing.', 'late'); assert e.store.get_wake(w.id).armed_session_id == 'y'


@pytest.mark.parametrize('chat, sid', [(A, 'sid'), (B, 'b0')])
def test_a_reminder_made_right_after_new_belongs_to_the_new_conversation(e, monkeypatch, chat, sid):
    """/pulse add before the first message there: it is new, so nothing says that it moved."""
    from heartbeat2 import commands
    monkeypatch.setattr(commands, 'session_env', lambda n: chat if n == 'HERMES_SESSION_KEY' else '')
    slash_new(e, chat, sid, 'new'); commands.handle('add in 1h Take the pills.', SimpleNamespace(get_engine=lambda: e))
    w, = e.store.list_wakes(chat); assert w.armed_session_id == 'new' and 'moved to this one' not in talk(e, chat, 'new')
    other = B if chat == A else A; assert e.store.get_session(other).current_session_id == {A: 'sid', B: 'b0'}[other]


def test_a_reset_reported_late_leaves_a_running_turn_busy(e):
    write(e, A, '/new'); talk(e, A, 'x'); write(e, A, 'hello'); begin(e, A, 'new', turn='o'); reset(e, 'sid', 'new')
    chat = e.store.get_session(A); assert chat.current_session_id == 'new' and chat.busy_since is not None


@pytest.fixture
def hermes(monkeypatch):
    monkeypatch.setitem(MAP, A, 'sid'); monkeypatch.setitem(MAP, B, 'b0'); return MAP


def confirmed(e, chat, new): old, MAP[chat] = MAP[chat], new; reset(e, old, new)


@pytest.mark.parametrize('how', ['confirmed in B two minutes later', 'typed in an attached terminal', 'both in one conversation'])
def test_a_new_nobody_confirmed_is_not_spent_on_another_reset(e, hermes, how):
    """Hermes asks before it carries out /new in an idle chat. In A nobody answers; the reset is another one's, and A's running reminder stays."""
    w = arm(e, A, 'sid'); b = arm(e, B, 'b0', next_due_at=e.clock.now() + 9000); talk(e, A, 'sid'); talk(e, B, 'b0')
    if how == 'both in one conversation': hermes[B] = 'sid'; talk(e, B, 'sid')
    if how == 'confirmed in B two minutes later': write(e, B, '/new'); e.clock.advance(100)
    write(e, A, '/new'); assert fire(e, SOON) == 1; begin(e, A, 'sid', prompt(e), 'wake')
    if how == 'both in one conversation': write(e, B, '/new')
    before = state(e, w)
    if how == 'typed in an attached terminal': reset(e, 'local', 'new')
    else: confirmed(e, B, 'new')
    assert state(e, w) == before and e.store.get_wake(b.id).armed_session_id == ('b0' if how == 'typed in an attached terminal' else 'new')


@pytest.mark.parametrize('wait', [5, 290])
@pytest.mark.parametrize('was', ['resumed', 'compressed since'])
def test_new_right_after_a_change_nobody_reported(e, hermes, monkeypatch, was, wait):
    """The chat's own conversation counts, not the one its reminder names, for as long as Hermes waits for the answer."""
    w = arm(e, A, 'sid'); talk(e, A, 'sid')
    if was == 'resumed': hermes[A] = 'older'
    write(e, A, '/new'); e.clock.advance(wait)
    if was == 'compressed since': hermes[A] = 'child'; monkeypatch.setattr(e, 'compression_tip', lambda sid: 'child' if sid in {'sid', 'child'} else sid)
    confirmed(e, A, 'new'); assert e.store.get_wake(w.id).armed_session_id == 'new'
