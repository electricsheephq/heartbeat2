"""A tick reads only the chats and wakes it needs while it holds the write lock: every row it steps gives up the GIL (#424)."""
from dataclasses import replace
import sqlite3
import threading

import pytest

from heartbeat2.model import Session
from test_engine import engine, arm, KEY
from conftest import clock


def crowd(e, chats=30, wakes=60):
    now = e.clock.now()
    for n in range(chats): e.store.upsert_session(Session(f'agent:main:telegram:dm:{n}', 'telegram', 'dm', str(n), f'sid{n}', now, now, f'ep{n}'))
    for _ in range(wakes): e.store.cas_wake(arm(e, 'every', next_due_at=now + 9e5).id, 'active', status='cancelled')


def rows_in_a_tick(e, monkeypatch):
    """Records built during one tick, by table."""
    from heartbeat2 import store
    rows, record = {}, store._record
    monkeypatch.setattr(store, '_record', lambda cls, row: (rows.__setitem__(cls.__name__, rows.get(cls.__name__, 0) + (row is not None)), record(cls, row))[1])
    e.clock.advance(5); e.tick()
    monkeypatch.setattr(store, '_record', record)
    return rows


def test_a_tick_does_not_read_finished_wakes(engine, monkeypatch):
    engine.tick(); small = rows_in_a_tick(engine, monkeypatch)
    crowd(engine); engine.tick(); big = rows_in_a_tick(engine, monkeypatch)
    assert big.get('Wake', 0) <= small.get('Wake', 0) + 5, (small, big)


def test_the_filters_find_what_the_full_list_finds(engine):
    e, s = engine, engine.store; crowd(e, 6, 6)
    e.store.upsert_session(Session('agent:main:tui:dm:x', 'tui', 'dm', 'x', 'app', e.clock.now(), e.clock.now(), 'ep'))
    chat = s.get_session(KEY); s.cas_session(KEY, {'busy_since': chat.busy_since}, busy_since=e.clock.now())
    own = arm(e, 'every', trigger_json={'own_time': True, 'builtin': True}); arm(e, 'every', trigger_json={'own_time': False})
    assert s.list_sessions(busy=True) == [x for x in s.list_sessions() if x.busy_since is not None] != []
    for names in ({'tui', 'desktop'}, {'telegram'}, {'telegram', 'tui'}, {'signal'}, set()):
        assert s.list_sessions(platforms=names) == [x for x in s.list_sessions() if x.platform in names]
    assert [w.id for w in s.list_wakes(own_time=True)] == [own.id]


def busy_settings(e):
    e.policy = replace(e.policy, own_time_hours=12, owner_silent_checkin=True)


def longest_transaction(e):
    """The most statements of one tick inside one write transaction."""
    c, held, outside = e.store.connection, [], []
    def count(sql):
        if sql.startswith('BEGIN'): held.append(0)
        if c.in_transaction or sql.startswith('BEGIN'): held[-1] += 1
        elif sql.lstrip().upper().startswith(('INSERT', 'UPDATE', 'DELETE')): outside.append(sql)  # SQLite swallows an assert here
    e.clock.advance(5); c.set_trace_callback(count)
    try: e.tick()
    finally: c.set_trace_callback(None)
    assert e.store.get_meta('last_error') == '' and outside == []
    return max(held)


def test_no_transaction_grows_with_chats_that_need_nothing(engine):
    busy_settings(engine); engine.tick(); small = longest_transaction(engine)
    crowd(engine); engine.tick(); big = longest_transaction(engine)
    assert len(engine.store.list_wakes(own_time=True)) == 31  # every chat has own time and a check-in, and none is due
    assert big <= small + 3


def test_rows_read_in_one_transaction_do_not_grow_either(engine, monkeypatch):
    from heartbeat2 import store
    c = engine.store.connection; read, record = [0], store._record
    c.set_trace_callback(lambda sql: sql.startswith('BEGIN') and read.append(0))
    busy_settings(engine); engine.tick()
    def counted(cls, row):
        read[-1] += c.in_transaction and row is not None
        return record(cls, row)
    monkeypatch.setattr(store, '_record', counted)
    read[:] = [0]; engine.clock.advance(5); engine.tick(); small = max(read)
    crowd(engine); engine.tick()
    read[:] = [0]; engine.clock.advance(5); engine.tick()
    assert max(read) <= small + 3


@pytest.mark.parametrize('other_process', [False, True])
def test_a_hook_gets_the_lock_between_two_batches(engine, monkeypatch, other_process):
    e, s = engine, engine.store
    monkeypatch.setattr('heartbeat2.poller.STEP_ROUND_S', .2)
    e.tick(); crowd(e, 30, 0); busy_settings(e)
    seen, hooks, create = [], [], s.create_wake
    def hook():
        if other_process:
            c = sqlite3.connect(str(s.path), timeout=5, isolation_level=None)
            c.execute('BEGIN IMMEDIATE')
            seen.append(c.execute("SELECT count(*) FROM wakes WHERE id LIKE 'owntime_%'").fetchone()[0])
            c.execute('COMMIT'); c.close()
        else:
            with s.atomic(): seen.append(len(s.list_wakes(own_time=True)))
    def slow(wake):
        if not hooks:
            hooks.append(threading.Thread(target=hook)); hooks[0].start()
        threading.Event().wait(.02)  # A busy gateway: the write takes a while.
        return create(wake)
    monkeypatch.setattr(s, 'create_wake', slow)
    e.tick(); hooks[0].join()
    assert seen and 0 < seen[0] < 31


def test_a_crash_between_two_batches_is_repaired_by_the_next_tick(engine, monkeypatch):
    class Killed(BaseException): pass
    e, s = engine, engine.store
    e.tick(); crowd(e, 9, 0); busy_settings(e); create, made = s.create_wake, []
    def dies(wake):
        if len(made) == 4: raise Killed
        made.append(create(wake)); return made[-1]
    monkeypatch.setattr(s, 'create_wake', dies)
    with pytest.raises(Killed): e.tick()
    assert len(s.list_wakes(own_time=True)) == 4  # each batch that committed stays
    monkeypatch.setattr(s, 'create_wake', create); e.clock.advance(5); e.tick()
    for kind in ('self', 'owner_silent'):
        wakes = [w for w in s.list_wakes(status='active') if w.kind == kind]
        assert len(wakes) == len({w.session_key for w in wakes}) == 10


def test_housekeeping_stops_when_the_home_is_no_longer_served(engine, monkeypatch):
    e, s = engine, engine.store
    e.tick(); crowd(e, 9, 0); busy_settings(e); create, made = s.create_wake, []
    def unserve(wake):
        made.append(create(wake))
        if len(made) == 3: e.ctx.runner.served = False
        return made[-1]
    monkeypatch.setattr(s, 'create_wake', unserve)
    e.tick()
    assert len(made) == 3


def test_the_owner_wins_between_the_list_and_the_step(engine, monkeypatch):
    """The list before the lock only says where to look: the step decides on what is stored by then."""
    e, s = engine, engine.store
    e.tick(); busy_settings(e); step = e.step
    def owner_turns_it_off(fn): s.set_meta('own_time_off:' + KEY, '1'); step(fn)
    monkeypatch.setattr(e, 'step', owner_turns_it_off)
    e.tick()
    assert s.list_wakes(own_time=True) == []


def test_a_busy_database_is_not_the_wakes_error(engine, monkeypatch):
    e, s = engine, engine.store
    e.tick(); w = arm(e, 'every', next_due_at=e.clock.now() + 1); e.clock.advance(5)
    s.connection.execute('PRAGMA busy_timeout=20')
    other, step = sqlite3.connect(str(s.path), isolation_level=None), e.step
    def busy(fn): other.execute('BEGIN IMMEDIATE'); step(fn)
    monkeypatch.setattr(e, 'step', busy)
    try: e.tick()
    finally: other.execute('ROLLBACK'); other.close()
    assert s.get_wake(w.id).error_streak == 0 and not s.get_meta('eval_not_before:' + w.id)
    monkeypatch.setattr(e, 'step', step); e.clock.advance(5); e.tick()
    assert len(s.list_occurrences(w.id)) == 1 and s.get_meta('last_error') == ''


def test_old_results_already_counted_are_not_read_again(engine):
    e, s = engine, engine.store
    w, now = arm(e, 'every', next_due_at=e.clock.now() + 9e5), e.clock.now()
    for n in range(5):
        s.add_occurrence(w.id, f't:{n}')
        s.connection.execute("UPDATE occurrences SET state='done',delivered=?,ended_at=? WHERE dedupe_key=?", (n != 4, now - 100 * n, f't:{n}'))
    s.set_meta(f'ignored:{w.id}/t:2', '1'); s.set_meta(f'engaged:{w.id}/t:3', '')
    assert [o.dedupe_key for o in s.list_occurrences(state='done', unanswered_for=99)] == ['t:1', 't:3']


def test_a_wake_that_changed_its_kind_after_it_was_listed_is_left_alone(engine):
    """A silence wake turned into a one-time one between the list and its step must not get the silence turn as well."""
    w = arm(engine, 'owner_silent', trigger_json={'after': 7200}); listed = engine.store.get_wake(w.id); ran = []
    engine.step_wakes([listed], ran.append); assert len(ran) == 1
    engine.store.cas_wake(w.id, 'active', kind='at', next_due_at=engine.clock.now() + 600)
    engine.step_wakes([listed], ran.append); assert len(ran) == 1
