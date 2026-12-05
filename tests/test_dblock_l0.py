"""Local SQLite contention and the poller's tick logging boundary."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, nullcontext
import logging
import sqlite3
from threading import Event
from types import SimpleNamespace

import pytest

from heartbeat2 import store as store_module
from test_engine import engine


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
    assert caplog.record_tuples == [('heartbeat2', logging.INFO, 'heartbeat2 slow write write_metadata 0.500s')]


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
    assert caplog.record_tuples == [('heartbeat2', logging.INFO, 'heartbeat2 write wait write_metadata 0.500s')]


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
