"""Local SQLite contention and the poller's tick logging boundary."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, nullcontext
import logging
import re
import sqlite3
from threading import Event
from types import SimpleNamespace

import pytest

from heartbeat2 import store as store_module
from test_engine import arm, engine, pending


def write_log(message, kind):
    # Each part is <qualname>:<line>; '>' inside a qualname (<locals>, <lambda>) never follows a digit.
    match = re.fullmatch(rf'heartbeat2 {kind} (\S+) (\d+\.\d{{3}})s', message)
    assert match, message
    parts = re.split(r'(?<=\d)>', match.group(1))
    assert 1 <= len(parts) <= 3, parts
    assert all(re.fullmatch(r'\S+:\d+', part) for part in parts), parts
    return [part.rsplit(':', 1)[0] for part in parts], [int(part.rsplit(':', 1)[1]) for part in parts], match.group(2)


def slow_writes(caplog):
    return [write_log(message, 'slow write') for name, level, message in caplog.record_tuples
            if name == 'heartbeat2' and level == logging.INFO and message.startswith('heartbeat2 slow write ')]


def busy_error(code, message='synthetic busy'):
    # The message deliberately lacks 'locked': the SQLite error code alone decides.
    exc = sqlite3.OperationalError(message)
    exc.sqlite_errorcode = code
    return exc


@pytest.fixture
def write_clock(engine, monkeypatch):
    # A clock local to Store makes the timing assertions independent of host load.
    monkeypatch.setattr(store_module, 'time', SimpleNamespace(monotonic=engine.clock.monotonic))
    monkeypatch.setattr(store_module.Store, 'slow_write_threshold_s', 0.125, raising=False)
    return engine.clock


@pytest.mark.parametrize('rollback', [False, True], ids=['commit', 'rollback'])
def test_slow_write_names_outer_caller(engine, write_clock, caplog, rollback):
    store = engine.store

    def write_metadata():
        with store.atomic():
            with store.atomic():
                store.set_meta('timed_write', 'value')
                write_clock.advance(0.5)
            if rollback:
                raise ValueError('rollback')

    with caplog.at_level(logging.INFO, logger='heartbeat2'):
        with pytest.raises(ValueError, match='rollback') if rollback else nullcontext():
            write_metadata()

    assert store.get_meta('timed_write') == (None if rollback else 'value')
    assert [(name, level) for name, level, _ in caplog.record_tuples] == [('heartbeat2', logging.INFO)]
    names, _, seconds = write_log(caplog.record_tuples[0][2], 'slow write')
    assert names[-2:] == ['test_slow_write_names_outer_caller',
                          'test_slow_write_names_outer_caller.<locals>.write_metadata']
    assert seconds == '0.500'


def test_write_hold_excludes_sqlite_wait_and_after_commit(engine, write_clock, caplog):
    store = engine.store
    begin = Event()
    store.connection.set_trace_callback(lambda sql: begin.set() if sql == 'BEGIN IMMEDIATE' else None)

    def write_metadata():
        with store.atomic():
            store.set_meta('timed_write', 'value')
            store.after_commit(lambda: write_clock.advance(2))

    try:
        with caplog.at_level(logging.INFO, logger='heartbeat2'):
            with ThreadPoolExecutor(max_workers=1) as pool, closing(sqlite3.connect(store.path)) as writer:
                writer.execute('BEGIN IMMEDIATE')
                future = pool.submit(write_metadata)
                assert begin.wait(timeout=2)
                with pytest.raises(TimeoutError):
                    future.result(timeout=0.1)
                write_clock.advance(0.5)
                writer.rollback()
                future.result(timeout=2)
    finally:
        store.connection.set_trace_callback(None)

    assert store.get_meta('timed_write') == 'value'
    assert [(name, level) for name, level, _ in caplog.record_tuples] == [('heartbeat2', logging.INFO)]
    names, _, seconds = write_log(caplog.record_tuples[0][2], 'write wait')
    assert names[-1] == 'test_write_hold_excludes_sqlite_wait_and_after_commit.<locals>.write_metadata'
    assert seconds == '0.500'


def test_busy_first_tick_transaction_logs_info_and_retries(engine, caplog):
    engine.tick()
    store = engine.store
    previous = store.get_meta('last_tick_at')
    engine.clock.advance(5)
    store.connection.execute('PRAGMA busy_timeout=0')

    with caplog.at_level(logging.INFO, logger='heartbeat2'):
        with closing(sqlite3.connect(store.path)) as writer:
            writer.execute('BEGIN IMMEDIATE')
            engine.tick()
            assert store.get_meta('last_tick_at') == previous
    assert caplog.record_tuples == [('heartbeat2', logging.INFO, 'heartbeat2 tick deferred: database busy')]
    assert caplog.records[0].exc_info is None

    engine.tick()
    assert store.get_meta('last_tick_at') == str(engine.clock.now())


@pytest.mark.parametrize(('method', 'error'), [
    ('acks', sqlite3.OperationalError('disk I/O error')),
    ('acks', RuntimeError('locked')),
    ('refresh', sqlite3.OperationalError('database is locked')),
    ('keep_warm', sqlite3.OperationalError('database is locked')),
])
def test_other_tick_errors_still_warn_with_traceback(engine, monkeypatch, caplog, method, error):
    def fail():
        raise error

    assert engine.acquire()
    monkeypatch.setattr(engine, method, fail)
    engine.tick()

    assert caplog.record_tuples == [('heartbeat2', logging.WARNING, 'heartbeat2 tick failed')]
    assert caplog.records[0].exc_info[1] is error
    assert caplog.records[0].exc_info[2] is not None
    assert engine.store.get_meta('last_error') == type(error).__name__


def test_write_caller_label_keeps_three_innermost_frames_outermost_first():
    def first():
        return second()

    def second():
        return third()

    def third():
        return store_module._write_caller()

    label = first()
    assert ' ' not in label
    parts = re.split(r'(?<=\d)>', label)
    assert [part.rsplit(':', 1)[0] for part in parts] == [
        f'test_write_caller_label_keeps_three_innermost_frames_outermost_first.<locals>.{name}'
        for name in ('first', 'second', 'third')]
    assert all(re.fullmatch(r'\S+:\d+', part) for part in parts)


def test_slow_dispatch_names_the_dispatch_chain(engine, write_clock, caplog, monkeypatch):
    w = arm(engine)
    pending(engine, w)
    dispatched = []

    def slow_dispatch(o, *, cache_line=None):
        dispatched.append(o.id)
        write_clock.advance(0.5)

    monkeypatch.setattr(engine, 'dispatch', slow_dispatch)
    with caplog.at_level(logging.INFO, logger='heartbeat2'):
        engine.tick()

    assert dispatched
    labels = slow_writes(caplog)
    assert len(labels) == len(dispatched)
    for names, _, seconds in labels:
        assert names == ['Poller.tick', 'Poller.dispatch_pending', 'Poller.evaluate']
        assert seconds == '0.500'


def test_slow_probe_preparation_names_probes(engine, write_clock, caplog, monkeypatch):
    arm(engine, 'file', trigger_json={'check_every': 60})
    family_enabled = engine.family_enabled

    def slow_family(w):
        if w.kind == 'file': write_clock.advance(0.5)
        return family_enabled(w) and w.kind != 'file'

    monkeypatch.setattr(engine, 'family_enabled', slow_family)
    with caplog.at_level(logging.INFO, logger='heartbeat2'):
        engine.tick()

    labels = slow_writes(caplog)
    assert len(labels) == 1
    names, _, _ = labels[0]
    assert names[-2:] == ['Poller.tick', 'Poller.probes']


def test_tick_transactions_have_distinct_labels(engine, write_clock, caplog, monkeypatch):
    events, silence = engine.events, engine.silence

    def slow(fn):
        def run():
            write_clock.advance(0.5)
            return fn()
        return run

    monkeypatch.setattr(engine, 'events', slow(events))
    monkeypatch.setattr(engine, 'silence', slow(silence))
    with caplog.at_level(logging.INFO, logger='heartbeat2'):
        engine.tick()

    labels = slow_writes(caplog)
    assert len(labels) == 2
    assert [names[-1] for names, _, _ in labels] == ['Poller.tick', 'Poller.tick']
    assert labels[0][1][-1] < labels[1][1][-1]


@pytest.mark.parametrize('code', [sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED, sqlite3.SQLITE_BUSY_SNAPSHOT],
                         ids=['busy', 'locked', 'busy_snapshot'])
def test_busy_inside_first_tick_transaction_logs_info(engine, monkeypatch, caplog, code):
    engine.tick()
    store = engine.store
    previous = store.get_meta('last_tick_at')
    engine.clock.advance(5)

    def fail():
        raise busy_error(code)

    monkeypatch.setattr(engine, 'events', fail)
    with caplog.at_level(logging.INFO, logger='heartbeat2'):
        engine.tick()

    assert caplog.record_tuples == [('heartbeat2', logging.INFO, 'heartbeat2 tick deferred: database busy')]
    assert caplog.records[0].exc_info is None
    assert store.get_meta('last_tick_at') == previous


def test_locked_message_without_sqlite_code_still_warns(engine, monkeypatch, caplog):
    error = sqlite3.OperationalError('database is locked')

    def fail():
        raise error

    monkeypatch.setattr(engine, 'events', fail)
    engine.tick()

    assert caplog.record_tuples == [('heartbeat2', logging.WARNING, 'heartbeat2 tick failed')]
    assert caplog.records[0].exc_info[1] is error


def test_backend_non_holder_busy_logs_info(engine, monkeypatch, caplog):
    store = engine.store
    acks = []
    monkeypatch.setattr(store, 'backend', True)
    monkeypatch.setattr(engine, 'eligible', lambda: True)
    monkeypatch.setattr(engine, 'acquire', lambda: False)
    monkeypatch.setattr(engine, 'acks', lambda own_only=False: acks.append(own_only))

    engine.tick()
    assert acks == [True]  # The non-holder's only transaction is reached.

    store.connection.execute('PRAGMA busy_timeout=0')
    with caplog.at_level(logging.INFO, logger='heartbeat2'):
        with closing(sqlite3.connect(store.path)) as writer:
            writer.execute('BEGIN IMMEDIATE')
            engine.tick()
    assert acks == [True]
    assert caplog.record_tuples == [('heartbeat2', logging.INFO, 'heartbeat2 tick deferred: database busy')]
    assert caplog.records[0].exc_info is None
