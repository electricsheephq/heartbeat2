"""Gateway replies reconciled against a real SQLite table without running Hermes."""
from contextlib import closing
import json
import logging
import sqlite3
import sys
from types import SimpleNamespace

import pytest

from heartbeat2 import commands, delivery, governor
from heartbeat2.model import Session, Wake
from heartbeat2.poller import Poller
from heartbeat2.store import Store
from test_engine import KEY, arm, end, engine, session, start  # noqa: F401 (fixture)


# Hermes v1.0.2, persistence/sqlite/gateway/_delivery_ledger.py:_ensure_obligations_table.
DDL = """CREATE TABLE IF NOT EXISTS delivery_obligations (
            obligation_id TEXT PRIMARY KEY,
            session_key TEXT NOT NULL,
            platform TEXT NOT NULL,
            chat_id TEXT NOT NULL,
            thread_id TEXT,
            content TEXT NOT NULL,
            state TEXT NOT NULL,
            attempts INTEGER NOT NULL DEFAULT 0,
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL,
            owner_pid INTEGER,
            owner_started_at INTEGER,
            last_error TEXT,
            adapter_profile TEXT
        )"""
BODY = 'private synthetic reply'
DETAIL = 'private synthetic error detail'


@pytest.fixture
def ledger(engine, monkeypatch):
    # Older Hermes has no process-home accessor. Never resolve a real home in these tests.
    monkeypatch.setitem(sys.modules, 'hermes_constants', SimpleNamespace())
    session(engine, last_human_at=engine.clock.now()-60)
    return engine.ctx._manager.home_path / 'state.db'


def insert(path, o, *, key=KEY, offset=0, state='failed', error='', oid=None, content=BODY):
    at = o.ended_at + offset
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(DDL)
        db.execute("""INSERT INTO delivery_obligations
            (obligation_id,session_key,platform,chat_id,content,state,created_at,updated_at,last_error)
            VALUES (?,?,'telegram','unit',?,?,?,?,?)""",
            (oid or o.id, key, content, state, at, at, error))


def set_state(path, o, state):
    with closing(sqlite3.connect(path)) as db, db:
        db.execute('UPDATE delivery_obligations SET state=? WHERE obligation_id=?', (state, o.id))


def stored(e, o):
    return e.store.get_occurrence(o.wake_id, o.dedupe_key)


def receipt(e, o):
    return json.loads(e.store.get_meta('undelivered:'+o.id) or '{}')


def wake_reply(e, *, during=None, **changes):
    w = arm(e, **changes)
    e.tick()
    start(e)
    if during:
        during(e)
    assert end(e, 'progress', True, 'build ready') is None
    o, = e.store.list_occurrences(w.id)
    assert o.state == 'done' and o.delivered
    return o


def seed(e, *, wake=None, dedupe='t:fixture', held_reason='', **finished):
    s = e.store
    w = wake or arm(e, next_due_at=None)
    assert s.add_occurrence(w.id, dedupe)
    assert s.claim(w.id, dedupe, epoch=e.epoch, pid=1)
    assert s.start(w.id, dedupe, attempt=1)
    if held_reason:
        assert s.update_occurrence(w.id, dedupe, 'started', attempt=1, held_reason=held_reason)
    assert s.finish(w.id, dedupe, attempt=1, **({'notify': True, 'delivered': True, 'outcome': 'progress',
                                               'summary': 'build ready'} | finished))
    return s.get_occurrence(w.id, dedupe)


def advance(e, seconds=300):
    e.clock.advance(seconds)
    e.tick()


def command(e, monkeypatch, action, key=KEY):
    monkeypatch.setattr(commands, 'session_env', lambda name: key if name == 'HERMES_SESSION_KEY' else '')
    return commands.handle(action, SimpleNamespace(get_engine=lambda: e))


@pytest.mark.parametrize(('state', 'error', 'reason'), [
    ('failed', 'Chat not found', "the chat wasn't found"),
    ('failed', 'Forbidden: bot was blocked by the user', 'the bot is blocked or was removed'),
    ('abandoned', '', 'Hermes gave up after several tries'),
    ('failed', 'HTTP 403', 'the platform refused it'),
])
def test_refused_reply_reports_fixed_reason(engine, ledger, monkeypatch, state, error, reason):
    e = engine
    o = wake_reply(e)
    assert e.store.get_session(KEY).unanswered_count == 1
    insert(ledger, o, state=state, error=f'{error} {DETAIL}')
    advance(e)
    assert not stored(e, o).delivered
    assert receipt(e, o) == {'at': e.clock.now(), 'reason': reason, 'uncounted': True}
    assert e.store.get_session(KEY).unanswered_count == 0
    why = command(e, monkeypatch, f'why {o.wake_id}')
    assert f'delivered no ({reason})' in why
    status = command(e, monkeypatch, 'status')
    assert status.splitlines().count(f'Last message not delivered: {reason}.') == 1
    assert BODY not in why + status and DETAIL not in why + status
    assert e.store.get_wake(o.wake_id).delivered == e.daily(KEY)['delivered'] == 1
    assert 'messages 1/' in status
    assert 'messages today 1/' in command(e, monkeypatch, 'desk')
    assert 'unanswered 0' in command(e, monkeypatch, 'desk')


def test_status_only_latest_finished_wake_in_visible_chat(engine, ledger, monkeypatch):
    e = engine
    o = wake_reply(e)
    insert(ledger, o)
    advance(e)
    assert 'Last message not delivered:' in command(e, monkeypatch, 'status')
    foreign = 'agent:telegram:dm:other'
    e.store.upsert_session(Session(foreign, 'telegram', 'dm', 'other'))
    assert 'Last message not delivered:' not in command(e, monkeypatch, 'status', foreign)
    seed(e, delivered=False, notify=False)
    assert 'Last message not delivered:' not in command(e, monkeypatch, 'status')
    assert 'delivered no (' in command(e, monkeypatch, f'why {o.wake_id}')


@pytest.mark.parametrize(('offset', 'settles'), [(-1, False), (0, True), (60, True), (61, False)])
def test_matching_window_includes_its_endpoints(engine, ledger, offset, settles):
    o = wake_reply(engine)
    insert(ledger, o, offset=offset)
    advance(engine)
    assert stored(engine, o).delivered is not settles


@pytest.mark.parametrize('conflict', ['two rows', 'owner', 'other turn', 'other wake', 'foreign ledger row'])
def test_ambiguous_match_leaves_original_delivery_intact(engine, ledger, conflict, caplog):
    e = engine
    o = wake_reply(e)
    insert(ledger, o, key='a different session' if conflict == 'foreign ledger row' else KEY)
    e.clock.advance(59)
    if conflict == 'two rows':
        insert(ledger, o, offset=59, state='delivered', oid='second-obligation')
    elif conflict == 'owner':
        # A count in the window stays ambiguous even if a more recent owner message overwrites last_human_at.
        e.intake.human(KEY, 'telegram')
        e.clock.advance(2)
        e.intake.human(KEY, 'telegram')
    elif conflict == 'other turn':
        e.intake.pre_llm_call(session_id='sid', turn_id='another', user_message='another turn', platform='telegram')
        e.intake.on_session_end(session_id='sid', turn_id='another', completed=True)
    elif conflict == 'other wake':
        seed(e)
    with caplog.at_level(logging.DEBUG, logger='heartbeat2'):
        advance(e)
    assert not receipt(e, o) and stored(e, o).delivered
    assert 'Hermes delivery ledger unavailable' not in caplog.text


@pytest.mark.parametrize('initial', [None, 'pending', 'attempting'])
def test_unknown_rows_are_revisited(engine, ledger, initial):
    o = wake_reply(engine)
    if initial is None:
        with closing(sqlite3.connect(ledger)) as db:
            db.execute(DDL)
    else:
        insert(ledger, o, state=initial)
    advance(engine)
    assert stored(engine, o).delivered and not receipt(engine, o)
    assert engine.store.get_session(KEY).unanswered_count == 1
    if initial is None:
        insert(ledger, o)
    else:
        set_state(ledger, o, 'failed')
    advance(engine, 60)
    assert not stored(engine, o).delivered


@pytest.mark.parametrize('during_wake', [False, True])
def test_owner_activity_preserves_unrelated_unanswered_count(engine, ledger, during_wake):
    e = engine
    def owner_during(e):
        e.clock.advance(1)
        e.intake.human(KEY, 'telegram')
        e.clock.advance(30)
    o = wake_reply(e, during=owner_during if during_wake else None)
    if not during_wake:
        e.clock.advance(61)
        e.intake.human(KEY, 'telegram')
    assert e.store.get_session(KEY).unanswered_count == 0
    session(e, unanswered_count=1)  # A newer wake can raise the count for the current episode.
    insert(ledger, o)
    advance(e)
    assert not stored(e, o).delivered
    assert e.store.get_session(KEY).unanswered_count == 1


def test_zero_unanswered_stays_zero(engine, ledger):
    o = seed(engine)
    insert(ledger, o)
    advance(engine)
    assert not stored(engine, o).delivered
    assert engine.store.get_session(KEY).unanswered_count == 0


def test_failed_accounting_write_rolls_back_delivery(engine, ledger, monkeypatch):
    e = engine
    o = wake_reply(e)
    insert(ledger, o)
    original = e.store.set_meta
    def fail_receipt(key, value):
        if key == 'undelivered:'+o.id:
            raise RuntimeError('fixture write interrupted')
        return original(key, value)
    with monkeypatch.context() as patch:
        patch.setattr(e.store, 'set_meta', fail_receipt)
        advance(e)
    assert stored(e, o).delivered and not receipt(e, o)
    assert e.store.get_meta('delivery_obligation:'+o.id) is None
    assert e.store.get_session(KEY).unanswered_count == 1
    advance(e, 60)
    assert not stored(e, o).delivered and receipt(e, o)


def test_delivered_row_is_never_rechecked(engine, ledger, monkeypatch):
    from heartbeat2 import delivery
    o = wake_reply(engine)
    insert(ledger, o, state='delivered')
    advance(engine)
    assert stored(engine, o).delivered and not receipt(engine, o)
    def unexpected_read(*_):
        pytest.fail('settled obligation checked again')
    monkeypatch.setattr(delivery, '_read_ledger', unexpected_read)
    advance(engine, 60)


def test_idempotence_and_redelivery_settle_the_original_row(engine, ledger, monkeypatch):
    from heartbeat2 import delivery
    e = engine
    o = wake_reply(e)
    insert(ledger, o)
    session(e, unanswered_count=2)
    advance(e)
    first = receipt(e, o)
    advance(e, 60)
    assert first and first == receipt(e, o)
    assert e.store.get_session(KEY).unanswered_count == 1
    # Simulate the runner restarting while wake and obligation metadata survive.
    e.close()
    runner = Poller(e.ctx, e.store, e.policy, e.clock, paused=lambda: False)
    try:
        set_state(ledger, o, 'delivered')
        runner.tick()
        assert stored(runner, o).delivered and not receipt(runner, o)
        assert e.store.get_session(KEY).unanswered_count == 2  # It reached the owner after all.
        set_state(ledger, o, 'failed')
        monkeypatch.setattr(delivery, '_read_ledger', lambda *_: pytest.fail('settled obligation checked again'))
        advance(runner, 60)
        assert stored(runner, o).delivered and not receipt(runner, o)
    finally:
        runner.close()


def test_recovery_does_not_follow_a_replacement_obligation(engine, ledger):
    e = engine
    o = wake_reply(e)
    insert(ledger, o)
    advance(e)
    with closing(sqlite3.connect(ledger)) as db, db:
        db.execute('DELETE FROM delivery_obligations WHERE obligation_id=?', (o.id,))
    insert(ledger, o, state='delivered', oid='different-obligation')
    advance(e, 60)
    assert not stored(e, o).delivered and receipt(e, o)


@pytest.mark.parametrize('age', [299, 300, 86400, 86401])
def test_only_read_occurrences_aged_five_minutes_to_a_day(engine, ledger, age):
    o = seed(engine)
    insert(ledger, o)
    advance(engine, age)
    assert stored(engine, o).delivered is (age in {299, 86401})


def test_undelivered_expired_before_recovery(engine, ledger):
    o = wake_reply(engine)
    insert(ledger, o)
    advance(engine)
    set_state(ledger, o, 'delivered')
    advance(engine, 86401-300)
    assert not stored(engine, o).delivered and receipt(engine, o)


@pytest.mark.parametrize('excluded', ['silent', 'no notify', 'never delivered', 'started', 'local gateway', 'app backend'])
def test_only_notifying_completed_gateway_attempts_are_checked(engine, ledger, excluded, monkeypatch):
    from heartbeat2 import delivery
    e = engine
    if excluded == 'app backend':
        with Store(e.store.path, e.clock, backend=True) as backend:
            assert backend.stamp_backend(KEY)
            backend.upsert_session(Session(KEY, 'telegram', 'dm', 'unit'))
            runner = Poller(e.ctx, backend, e.policy, e.clock, paused=lambda: False)
            try:
                o = seed(runner)
                insert(ledger, o)
                e.clock.advance(300)
                monkeypatch.setattr(delivery, '_read_ledger', lambda *_: pytest.fail('backend read the gateway ledger'))
                delivery.reconcile(runner)
                assert stored(runner, o).delivered
            finally:
                runner.close()
        return
    o = seed(e, force_silent=excluded == 'silent', notify=excluded != 'no notify',
             delivered=excluded != 'never delivered')
    if excluded == 'local gateway':
        session(e, platform='desktop')
    elif excluded == 'started':
        with e.store.atomic():
            e.store.connection.execute("UPDATE occurrences SET state='started' WHERE wake_id=?", (o.wake_id,))
    insert(ledger, o)
    e.clock.advance(300)
    monkeypatch.setattr(delivery, '_read_ledger', lambda *_: pytest.fail('ineligible occurrence reached the ledger'))
    delivery.reconcile(e)
    assert not receipt(e, o)


def test_poll_budget_rotates_past_fifty_unresolved_candidates(engine, ledger):
    e = engine
    for i in range(51):
        key = f'agent:telegram:dm:unit-{i}'
        e.store.upsert_session(Session(key, 'telegram', 'dm', str(i)))
        o = seed(e, wake=e.store.create_wake(Wake(key, 'fixture', 'at', platform='telegram')))
    insert(ledger, o, key=key)
    advance(e)
    assert stored(e, o).delivered
    e.clock.wall += 60
    e.tick()
    assert stored(e, o).delivered
    advance(e, 60)
    assert not stored(e, o).delivered


@pytest.mark.parametrize('problem', ['missing file', 'missing table', 'missing column', 'locked'])
def test_unreadable_ledger_is_unknown_and_logs_once(engine, ledger, problem, caplog):
    e = engine
    o = wake_reply(e)
    if problem == 'locked':
        insert(ledger, o)
    with closing(sqlite3.connect(':memory:' if problem == 'missing file' else ledger)) as writer:
        if problem == 'missing column':
            writer.execute('CREATE TABLE delivery_obligations (session_key, created_at, obligation_id, state)')
        elif problem == 'locked':
            writer.execute('BEGIN EXCLUSIVE')
        with caplog.at_level(logging.DEBUG, logger='heartbeat2'):
            advance(e)
        assert stored(e, o).delivered and not receipt(e, o)
        assert e.store.get_session(KEY).unanswered_count == 1
        assert caplog.text.count('Hermes delivery ledger unavailable') == 1
        assert DETAIL not in caplog.text and BODY not in caplog.text
        if problem == 'locked':
            writer.rollback()
        elif problem == 'missing column':
            writer.execute('DROP TABLE delivery_obligations')
    if problem == 'missing file':
        assert not ledger.exists()
    if problem != 'locked':
        insert(ledger, o)
    advance(e, 60)
    assert not stored(e, o).delivered


def test_ledger_reads_launch_home_readonly_without_content_or_write_lock(engine, ledger, monkeypatch, tmp_path):
    e = engine
    o = wake_reply(e)
    insert(ledger, o, state='delivered')
    launch = tmp_path / 'launch home'
    launch.mkdir()
    insert(launch/'state.db', o)
    monkeypatch.setitem(sys.modules, 'hermes_constants', SimpleNamespace(get_process_hermes_home=lambda: launch))
    connect = sqlite3.connect
    seen = []
    def checked_connect(path, **kwargs):
        db = connect(path, **kwargs)
        if str(path).startswith('file:'):
            assert not e.store.connection.in_transaction and '?mode=ro' in path
            seen.append(path)
            def authorize(action, table, column, *_):
                assert (action, table, column) != (sqlite3.SQLITE_READ, 'delivery_obligations', 'content')
                return sqlite3.SQLITE_OK
            db.set_authorizer(authorize)
        return db
    monkeypatch.setattr(sqlite3, 'connect', checked_connect)
    advance(e)
    assert len(seen) == 1 and not stored(e, o).delivered


@pytest.mark.parametrize('consumer', ['held reports', 'gc'])
def test_failure_never_reenters_held_reports_or_pins_gc(engine, ledger, consumer):
    e = engine
    old = seed(e, held_reason='message_held:quiet_hours')
    insert(ledger, old)
    advance(e)
    assert not stored(e, old).delivered and receipt(e, old)
    newer = seed(e, wake=e.store.get_wake(old.wake_id), dedupe='new', delivered=False, force_silent=True,
                 held_reason='message_held:quiet_hours')
    if consumer == 'held reports':
        assert e.store.held_reports(KEY) == [newer]
    else:
        e.clock.advance(3*86400)
        e.store.gc(ledger_days=30, keep_occurrences=1)
        assert stored(e, old) is None and not receipt(e, old)
        assert stored(e, newer) == newer


@pytest.mark.parametrize('credit', ['engaged', 'ignored'])
def test_undelivered_reply_gains_neither_engagement_nor_ignored_credit(engine, ledger, credit):
    e = engine
    o = wake_reply(e)
    insert(ledger, o)
    advance(e)
    assert not stored(e, o).delivered
    if credit == 'engaged':
        e.intake.human(KEY, 'telegram')
        assert e.store.get_wake(o.wake_id).engaged == 0
    else:
        e.clock.advance(e.policy.engagement_window_hours*3600)
        governor.settle_ignored(e)
        assert e.store.get_wake(o.wake_id).ignored_streak == 0
    assert not e.store.get_meta(credit+':'+o.id)


def test_undelivered_summary_does_not_silence_repeat(engine, ledger):
    e = engine
    old = wake_reply(e, kind='every')
    insert(ledger, old)
    advance(e)
    assert not stored(e, old).delivered
    advance(e, 3300)
    start(e)
    assert end(e, 'progress', True, 'build ready') is None


def test_a_later_turn_leaves_the_check_alone(engine, ledger):
    e = engine
    o = wake_reply(e)
    insert(ledger, o)
    e.clock.advance(61)
    before = e.store.connection.execute('SELECT count(*) FROM events').fetchone()[0]
    e.intake.pre_llm_call(session_id='sid', turn_id='another', user_message='another turn', platform='telegram')
    e.intake.on_session_end(session_id='sid', turn_id='another', completed=True)
    assert e.store.connection.execute('SELECT count(*) FROM events').fetchone()[0] == before  # No row per turn.
    advance(e)
    assert receipt(e, o) and not stored(e, o).delivered


@pytest.mark.parametrize('error', ['send_path_degraded', 'flood_control:900', 'Flood control exceeded. Retry in 900 seconds'])
def test_a_reply_hermes_will_resend_itself_is_not_called_refused(engine, ledger, error):
    o = wake_reply(engine)
    insert(ledger, o, error=error)
    unanswered = engine.store.get_session(KEY).unanswered_count
    advance(engine)
    assert not receipt(engine, o) and stored(engine, o).delivered
    assert engine.store.get_session(KEY).unanswered_count == unanswered
    set_state(ledger, o, 'abandoned')  # Hermes gave up on it after all.
    advance(engine, 60)
    assert receipt(engine, o)['reason'] == 'Hermes gave up after several tries'


@pytest.fixture
def isolated_relay_reclaim():
    delivery._relay_reconnect_reclaim.cache_clear()
    yield
    delivery._relay_reconnect_reclaim.cache_clear()


@pytest.mark.parametrize(('reclaim', 'state', 'error', 'reason'), [
    (True, 'failed', 'relay transport not connected', None),
    (False, 'failed', 'relay transport not connected', 'the platform refused it'),
    (True, 'abandoned', 'relay transport not connected', 'Hermes gave up after several tries'),
    (False, 'abandoned', 'relay transport not connected', 'Hermes gave up after several tries'),
    (True, 'failed', 'relay transport closed', 'the platform refused it'),
    (True, 'failed', 'relay transport not connected: details', 'the platform refused it'),
], ids=['reclaim', 'legacy', 'abandoned-reclaim', 'abandoned-legacy', 'closed', 'non-exact'])
def test_relay_disconnect_classification(engine, ledger, monkeypatch, isolated_relay_reclaim,
                                         reclaim, state, error, reason):
    replay = SimpleNamespace(RELAY_NOT_CONNECTED='relay transport not connected') if reclaim else None
    monkeypatch.setitem(sys.modules, 'gateway.relay.obligation_replay', replay)
    e = engine
    target = 'agent:telegram:dm:61'
    e.store.upsert_session(Session(target, 'telegram', 'dm', '61'))
    e.store.set_meta('fallback:telegram', json.dumps(dict(scope=target, session_key=target, one_to_one=True,
                                                         at=e.clock.now(), set_by='61', transport=None)))
    origin = SimpleNamespace(platform=SimpleNamespace(value='telegram'), chat_type='dm', chat_id='unit',
                             user_id='61', thread_id=None)
    e.ctx.runner.session_store = SimpleNamespace(lookup_by_session_key={KEY: origin}.get)
    e.ctx.runner._restored_source = lambda entry: entry

    o = wake_reply(e)
    assert e.store.get_session(KEY).unanswered_count == 1
    insert(ledger, o, state=state, error=error)
    advance(e)
    if reason is None:
        assert 'delivered no' not in command(e, monkeypatch, f'why {o.wake_id}')
        assert stored(e, o).delivered and not receipt(e, o)
        assert e.store.get_session(KEY).unanswered_count == 1
        assert not e.store.get_meta('fallback_pending:' + target)
        set_state(ledger, o, 'abandoned')
        advance(e, 60)
        reason = 'Hermes gave up after several tries'

    assert f'delivered no ({reason})' in command(e, monkeypatch, f'why {o.wake_id}')
    assert not stored(e, o).delivered and receipt(e, o)['reason'] == reason
    assert e.store.get_session(KEY).unanswered_count == 0
    assert [item['occ'] for item in json.loads(e.store.get_meta('fallback_pending:' + target))] == [o.id]


@pytest.mark.parametrize('marker_present', [True, False])
def test_relay_reclaim_caches_the_marker_result(monkeypatch, isolated_relay_reclaim, marker_present):
    error = 'relay transport not connected'
    module = 'gateway.relay.obligation_replay'
    present, absent = SimpleNamespace(RELAY_NOT_CONNECTED=error), SimpleNamespace()
    monkeypatch.setitem(sys.modules, module, present if marker_present else absent)
    expected_refused = not marker_present
    assert delivery._refused('failed', error) is expected_refused
    monkeypatch.setitem(sys.modules, module, absent if marker_present else present)
    assert delivery._refused('failed', error) is expected_refused


def test_a_failed_check_never_costs_a_tick(engine, ledger, monkeypatch, caplog):
    def locked(_):
        raise sqlite3.OperationalError('database is locked')

    monkeypatch.setattr(delivery, 'reconcile', locked)
    w = arm(engine)
    with caplog.at_level(logging.INFO, logger='heartbeat2'):
        engine.tick()
    assert engine.store.list_occurrences(w.id)[0].state == 'claimed'
    assert 'skipped a delivery check (OperationalError)' in caplog.text
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


@pytest.mark.parametrize('case', ['owner wrote since', 'never counted'])
def test_a_late_delivery_raises_the_count_only_if_the_refusal_lowered_it(engine, ledger, case):
    e = engine
    o = wake_reply(e)
    insert(ledger, o)
    if case == 'never counted':
        session(e, unanswered_count=0)
    advance(e)
    assert receipt(e, o)['uncounted'] is (case != 'never counted')
    if case == 'owner wrote since':
        e.intake.human(KEY, 'telegram')
    set_state(ledger, o, 'delivered')
    advance(e, 60)
    assert stored(e, o).delivered and e.store.get_session(KEY).unanswered_count == 0
