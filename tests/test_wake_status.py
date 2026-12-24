"""wake_status on the pulse handler: another plugin asks what became of wakes it knows by id. It reads and never guesses."""
from concurrent.futures import ThreadPoolExecutor
import sqlite3
import time

import pytest

from heartbeat2.model import Session, Wake
from heartbeat2.registration import Runtime, _register_surfaces
from test_backend_wakes import CHAT, hosts  # noqa: F401 (fixture)
from test_engine import GatewayCtx, KEY, arm, pending, session, start
from test_v014a import bind

ZONE = {'quiet_hours': '', 'timezone': 'Asia/Bangkok'}
NOON = 1760270400.0  # 2025-10-12 12:00 UTC, 19:00 in Bangkok


@pytest.fixture
def rt(tmp_path, clock):
    rt = Runtime(GatewayCtx(tmp_path, settings=dict(ZONE)), clock=clock)
    bind(rt)
    yield rt
    rt.close()


def handler(rt):
    """What registry.get_entry('pulse').handler is: Hermes keeps the function it was given."""
    found = {}
    class Ctx:
        def register_tool(self, name, handler, **_): found[name] = handler
        def register_hook(self, *args): pass
        def register_command(self, **_): pass
    _register_surfaces(Ctx(), rt)
    return found['pulse']


def test_the_handler_answers_for_a_wake_that_is_ahead(rt):
    e = rt.get_engine()
    w = arm(e, next_due_at=NOON + 3600)
    assert handler(rt).wake_status([w.id]) == {
        w.id: {'status': 'active', 'due': '2025-10-12T20:00:00+07:00', 'reason': None, 'running': False}}


@pytest.mark.parametrize('status,reason', [('active', ''), ('paused', 'agent'), ('proposed', ''), ('done', 'completed'), ('cancelled', 'command'),
                                           ('expired', 'expired'), ('failed', 'interrupted:failed'), ('orphaned', 'session_switched')])
def test_every_status_keeps_its_own_word_and_reason(rt, status, reason):
    w = arm(rt.get_engine(), status=status, status_reason=reason, next_due_at=None)
    assert rt.wake_status([w.id])[w.id] == {'status': status, 'due': None, 'reason': reason or None, 'running': False}


def test_a_held_wake_says_why_and_keeps_its_time(rt):
    rt.ctx.settings['max_model_wakes_per_day'] = 0
    e = rt.get_engine()
    e.policy = rt.policy()
    w = arm(e)
    e.tick()
    assert e.store.get_wake(w.id).next_due_at is None
    assert rt.wake_status([w.id])[w.id] == {'status': 'active', 'due': '2025-10-12T19:00:00+07:00', 'reason': 'held_daily_cap', 'running': False}


@pytest.mark.parametrize('more', [{}, dict(creator='user')])
def test_one_paused_while_it_waits_keeps_its_time(rt, more):
    rt.ctx.settings['max_model_wakes_per_day'] = 0
    e = rt.get_engine(); e.policy = rt.policy()
    w = arm(e, **more)
    if more: pending(e, w, f't:{NOON:.17g}'); e.store.cas_wake(w.id, 'active', next_due_at=None)
    else: e.tick()
    assert e.tool.handle({'action': 'pause', 'id': w.id}, session_id='sid')['ok']
    assert rt.wake_status([w.id])[w.id] == {'status': 'paused', 'due': '2025-10-12T19:00:00+07:00', 'reason': 'agent', 'running': False}


@pytest.mark.parametrize('changes, reason', [({}, 'stale_turn'), (dict(next_due_at=NOON + 60), None), (dict(status='cancelled', status_reason='agent'), 'agent')])
def test_one_whose_turn_was_void_says_so_while_nothing_is_ahead(rt, changes, reason):
    e = rt.get_engine(); w = arm(e, **{'next_due_at': None, **changes}); pending(e, w, f't:{NOON}')
    e.store.connection.execute("UPDATE occurrences SET state='superseded', error='stale_turn' WHERE wake_id=?", (w.id,))
    assert rt.wake_status([w.id])[w.id]['reason'] == reason


def test_one_paused_after_its_turn_has_no_time_left(rt):
    e = rt.get_engine(); w = arm(e); answered(e, w, notify=False)
    e.store.connection.execute("UPDATE wakes SET status='paused' WHERE id=?", (w.id,))
    assert rt.wake_status([w.id])[w.id]['due'] is None


@pytest.mark.parametrize('stop, reason', [('chat', 'session_paused'), ('hermes', 'paused_all')])
def test_an_active_one_that_is_stopped_says_why(rt, monkeypatch, stop, reason):
    e = rt.get_engine(); w, runs = arm(e, next_due_at=NOON + 60), arm(e, next_due_at=None); pending(e, runs, f't:{NOON}')
    e.store.connection.execute("UPDATE occurrences SET state='started' WHERE wake_id=?", (runs.id,))
    if stop == 'chat': session(e, paused_until=NOON + 3600)
    else: monkeypatch.setattr('heartbeat2.poller.check_paused', lambda: True)
    got = rt.wake_status([w.id, runs.id])
    assert got == {w.id: {'status': 'active', 'due': '2025-10-12T19:01:00+07:00', 'reason': reason, 'running': False},
                   runs.id: {'status': 'active', 'due': '2025-10-12T19:00:00+07:00', 'reason': None, 'running': True}}
    if stop == 'chat': rt.clock.advance(3600); assert rt.wake_status([w.id])[w.id]['reason'] is None


@pytest.mark.parametrize('state', ['claimed', 'started'])
def test_running_is_the_wakes_own_turn(rt, state):
    e = rt.get_engine()
    w, other = arm(e, next_due_at=None), arm(e, next_due_at=NOON + 60)
    pending(e, w, f't:{NOON}')
    e.store.connection.execute('UPDATE occurrences SET state=? WHERE wake_id=?', (state, w.id))
    got = rt.wake_status([w.id, other.id])
    assert got[w.id]['running'] is True and got[other.id]['running'] is False
    assert got[w.id]['due'] == '2025-10-12T19:00:00+07:00'


def answered(e, w, **answer):
    """Its turn runs, answers (or not) and ends."""
    e.tick(); start(e); e.intake.post_api_request(session_id='sid', turn_id='turn', usage={})
    if answer: assert e.tool.handle({'action': 'respond', 'outcome': 'done', 'notify': True, 'summary': 'At the depot.', **answer}, session_id='sid')['ok']
    e.intake.transform_llm_output(response_text='text', session_id='sid', turn_id='turn')
    e.intake.on_session_end(session_id='sid', turn_id='turn', completed=True, failed=False, interrupted=False)


@pytest.mark.parametrize('answer, muted, reason', [
    ({'outcome': 'done'}, True, 'message_held'), ({'outcome': 'done'}, False, 'completed'), ({'notify': False}, True, 'completed'),
    ({}, True, 'unreported'), ({}, False, 'unreported')])
def test_done_says_whether_the_owner_can_have_heard(rt, answer, muted, reason):
    e = rt.get_engine()
    if muted: session(e, unanswered_count=5)
    w = arm(e); answered(e, w, **answer)
    assert rt.wake_status([w.id, w.id]) == {w.id: {'status': 'done', 'due': None, 'reason': reason, 'running': False}}
    if reason == 'message_held':
        e.store.mark_reported([(w.id, e.store.list_occurrences(w.id)[0].dedupe_key)])
        assert rt.wake_status([w.id])[w.id]['reason'] == 'completed'


def test_one_that_was_moved_and_then_answered_is_judged_by_its_last_turn(rt):
    e = rt.get_engine()
    w = arm(e, status='done', status_reason='completed', next_due_at=None)
    for key, outcome in (('t:1', 'unreported'), ('t:2', 'done')):
        pending(e, w, key)
        e.store.connection.execute("UPDATE occurrences SET state='done', outcome=?, delivered=1 WHERE dedupe_key=?", (outcome, key))
    assert rt.wake_status([w.id])[w.id]['reason'] == 'completed'


@pytest.mark.parametrize('changes, queued, says', [
    ({}, None, 'expired'), ({}, 'pending', 'expired'), ({}, 'claimed', 'expired'), ({}, 'started', 'active'), (dict(status='paused'), None, 'paused'),
    (dict(creator='user'), 'pending', 'active'), (dict(owner_requested=True), None, 'active'),  # the owner's still has its turn, late
    (dict(creator='user', next_due_at=NOON + 7200), None, 'expired'), (dict(creator='user', agent_edited=True), 'pending', 'expired')])
def test_past_its_expiry_it_is_not_active_unless_its_turn_still_comes(rt, changes, queued, says):
    e = rt.get_engine()
    w = arm(e, **{'expires_at': NOON + 3600, **changes, **({'next_due_at': None} if queued else {})})
    if queued:
        pending(e, w, f't:{NOON}')
        e.store.connection.execute('UPDATE occurrences SET state=? WHERE wake_id=?', (queued, w.id))
    assert rt.wake_status([w.id])[w.id]['status'] == changes.get('status', 'active')
    rt.clock.advance(3601)
    got = rt.wake_status([w.id])[w.id]
    assert got['running'] is (says == 'active' and queued == 'started')
    assert got['status'] == says and got.keys() == {'status', 'due', 'reason', 'running'} and (says != 'expired' or got['reason'] == 'expired')


def test_any_chat_of_the_profile_and_none_only_for_an_id_nobody_has(rt):
    e = rt.get_engine()
    e.store.upsert_session(Session(KEY + ':two', 'telegram', 'dm', 'two', 'sid2', NOON, NOON, 'episode'))
    far = e.store.create_wake(Wake(KEY + ':two', 'There.', 'at', platform='telegram', chat_type='dm', chat_id='two', next_due_at=NOON + 60))
    got = rt.wake_status([far.id, 'w_nobody'])
    assert got[far.id]['status'] == 'active' and got['w_nobody'] is None


def test_a_wake_of_the_other_host_is_left_out(hosts):
    gateway, backend = hosts
    here = gateway.store.create_wake(Wake(KEY, 'Here.', 'at'))
    gateway.store.set_meta('host:' + CHAT, 'backend')
    there = backend.store.create_wake(Wake(CHAT, 'There.', 'at'))
    ask = lambda e: e.refresh_policy.__self__.wake_status([here.id, there.id, 'w_nobody'])  # that engine's runtime
    assert ask(gateway).keys() == {here.id, 'w_nobody'}
    # The app backend's process answers for its own, though its scheduler never ran here.
    assert ask(backend).keys() == {there.id, 'w_nobody'}


@pytest.mark.parametrize('off', ['chat', 'profile'])
def test_a_wake_where_heartbeat_is_off_reads_as_paused(rt, off):
    e = rt.get_engine()
    active, cancelled = arm(e, next_due_at=NOON + 60), arm(e, status='cancelled', status_reason='agent', next_due_at=None)
    if off == 'chat': session(e, enabled=False)
    else:
        rt.ctx.settings['enabled'] = False
        rt.policy()
    got = rt.wake_status([active.id, cancelled.id])
    assert e.store.get_wake(active.id).status == 'active'
    assert (got[active.id]['status'], got[active.id]['reason']) == ('paused', 'session_off' if off == 'chat' else 'setting_off')
    assert (got[cancelled.id]['status'], got[cancelled.id]['reason']) == ('cancelled', 'agent')


def test_two_hundred_ids_change_nothing_and_need_no_session(rt):
    e = rt.get_engine()
    ids = [arm(e, next_due_at=NOON + n).id for n in range(200)]
    dump = lambda: list(e.store.connection.iterdump())
    e.tool.session_key_fn = lambda: ''
    before = dump()
    assert set(rt.wake_status(ids + ids[:3])) == set(ids)
    assert dump() == before
    assert rt.wake_status([]) == {}


def test_our_own_lock_and_an_open_write_do_not_hold_it_up(rt):
    e = rt.get_engine()
    w = arm(e, next_due_at=NOON + 60)
    with ThreadPoolExecutor(1) as pool, e.store.atomic():  # Both the lock of this process and the write lock of the database.
        e.store.cas_wake(w.id, 'active', status='cancelled', status_reason='agent')
        assert pool.submit(rt.wake_status, [w.id]).result(timeout=5)[w.id]['status'] == 'active'  # as last committed
    assert rt.wake_status([w.id])[w.id]['status'] == 'cancelled'


def test_a_locked_database_raises_after_about_half_a_second(rt):
    w = arm(rt.get_engine())
    path = rt.home / 'plugin-data/heartbeat2/pulse.db'
    rt.get_engine().store.connection.close()
    holder = sqlite3.connect(path, isolation_level=None)
    try:
        holder.execute('PRAGMA locking_mode=EXCLUSIVE')
        holder.execute('BEGIN EXCLUSIVE')
        began = time.monotonic()
        with pytest.raises(sqlite3.OperationalError, match='locked'): rt.wake_status([w.id])
        assert .4 < time.monotonic() - began < 4
    finally: holder.close()


def test_it_opens_the_database_when_nothing_else_has(rt, clock):
    w = arm(rt.get_engine(), next_due_at=NOON + 60)
    rt.get_engine().store.close()
    cold = Runtime(GatewayCtx(rt.home, cli=True, settings=dict(ZONE)), clock=clock)
    try:
        assert cold.wake_status([w.id])[w.id]['due'] == '2025-10-12T19:01:00+07:00'
        assert cold._engine is None
    finally: cold.close()


def test_it_raises_when_it_cannot_tell(rt, tmp_path, clock):
    with pytest.raises(TypeError): rt.wake_status('w_one')  # not nine unknown ids
    with pytest.raises(TypeError): rt.wake_status([None])
    fresh = Runtime(GatewayCtx(tmp_path / 'fresh', settings=dict(ZONE)), clock=clock)
    try:
        with pytest.raises(sqlite3.OperationalError): fresh.wake_status(['w_one'])
        assert not (tmp_path / 'fresh/plugin-data').exists()
    finally: fresh.close()
    rt.close()
    with pytest.raises(RuntimeError): rt.wake_status(['w_one'])


def test_no_runtime_and_a_gateway_that_does_not_serve_the_profile_answer_nothing(tmp_path, clock):
    assert handler(None).wake_status(['w_one']) == {}
    ctx = GatewayCtx(tmp_path, settings=dict(ZONE))
    ctx.runner.served = False
    foreign = Runtime(ctx, clock=clock)
    try: assert foreign.wake_status(['w_one']) == {}
    finally: foreign.close()
