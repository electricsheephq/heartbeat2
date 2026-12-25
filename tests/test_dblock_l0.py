"""Local SQLite contention and the poller's tick logging boundary."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, nullcontext
import logging
import os
import re
import sqlite3
from threading import Event
from types import SimpleNamespace

import pytest

from heartbeat2 import store as store_module
from test_engine import arm, engine, pending


def write_log(message, kind):
    # Each part is <qualname>:<line>; '>' inside a qualname (<locals>, <lambda>) never follows a digit.
    # A slow write then sums its Hermes time and names at most the three largest parts.
    hermes = r' hermes=\d+\.\d{3}s(?: [a-z_]+=\d+\.\d{3}s){0,3}' if kind == 'slow write' else ''
    match = re.fullmatch(rf'heartbeat2 {kind} (\S+) (\d+\.\d{{3}})s{hermes} \((?:gateway|app) pid=\d+\)', message)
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
    assert caplog.record_tuples == [('heartbeat2', logging.INFO, f'heartbeat2 tick deferred: database busy (gateway pid={os.getpid()})')]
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
    def slow(fn):
        def run(*args):
            write_clock.advance(0.5)
            return fn(*args)
        return run

    arm(engine, 'every', next_due_at=engine.clock.now() + 60)
    monkeypatch.setattr(engine, 'events', slow(engine.events))
    monkeypatch.setattr(engine.intake, 'reap_postcards', slow(engine.intake.reap_postcards))
    monkeypatch.setattr(engine, '_time', slow(engine._time))
    with caplog.at_level(logging.INFO, logger='heartbeat2'):
        engine.tick()

    labels = slow_writes(caplog)
    assert [names[-1] for names, _, _ in labels] == ['Poller.tick.<locals>.postcards', 'Poller.tick', 'Poller.step']
    assert labels[0][1][-1] < labels[1][1][-1]
    assert labels[2][0] == ['Poller.times', 'Poller.step_wakes', 'Poller.step']  # A slow housekeeping step names its round.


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

    assert caplog.record_tuples == [('heartbeat2', logging.INFO, f'heartbeat2 tick deferred: database busy (gateway pid={os.getpid()})')]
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
    monkeypatch.setattr(store, 'has_app_chats', lambda: True)

    engine.tick()
    assert acks == [True]  # The non-holder's only transaction is reached.

    store.connection.execute('PRAGMA busy_timeout=0')
    with caplog.at_level(logging.INFO, logger='heartbeat2'):
        with closing(sqlite3.connect(store.path)) as writer:
            writer.execute('BEGIN IMMEDIATE')
            engine.tick()
    assert acks == [True]
    assert caplog.record_tuples == [('heartbeat2', logging.INFO, f'heartbeat2 tick deferred: database busy (app pid={os.getpid()})')]
    assert caplog.records[0].exc_info is None


class RaisingFilter(logging.Filter):
    def __init__(self, error):
        super().__init__()
        self.error = error

    def filter(self, record):
        raise self.error('broken log filter')


@pytest.fixture(params=[LookupError, RecursionError], ids=['filter_error', 'recursion_error'])
def raising_log(request, caplog):
    log = logging.getLogger('heartbeat2')
    raising = RaisingFilter(request.param)
    with caplog.at_level(logging.INFO, logger='heartbeat2'):
        log.addFilter(raising)
        try:
            yield
        finally:
            log.removeFilter(raising)


def test_raising_log_never_reaches_a_committed_caller(engine, write_clock, raising_log):
    store = engine.store
    ran = []
    with store.atomic():
        store.set_meta('timed_write', 'value')
        store.after_commit(lambda: ran.append('after commit'))
        write_clock.advance(0.5)

    assert ran == ['after commit']
    assert store.get_meta('timed_write') == 'value'


def test_raising_log_keeps_the_body_exception(engine, write_clock, raising_log):
    store = engine.store
    with pytest.raises(ValueError, match='body'):
        with store.atomic():
            store.set_meta('timed_write', 'value')
            write_clock.advance(0.5)
            raise ValueError('body')

    assert store.get_meta('timed_write') is None


def hermes_lines(caplog):
    return [(index, message) for index, (name, level, message) in enumerate(caplog.record_tuples)
            if name == 'heartbeat2' and level == logging.INFO and message.startswith('heartbeat2 slow hermes ')]


def slow_write_index(caplog):
    indexes = [index for index, (name, level, message) in enumerate(caplog.record_tuples)
               if name == 'heartbeat2' and level == logging.INFO and message.startswith('heartbeat2 slow write ')]
    assert len(indexes) == 1, caplog.record_tuples
    return indexes[0]


def test_slow_inject_inside_dispatch_is_named(engine, write_clock, caplog, monkeypatch):
    w = arm(engine)
    pending(engine, w)
    inject = engine.ctx.inject_message

    def slow_inject(content, *, session_key):
        write_clock.advance(0.5)
        return inject(content, session_key=session_key)

    monkeypatch.setattr(engine.ctx, 'inject_message', slow_inject)
    with caplog.at_level(logging.INFO, logger='heartbeat2'):
        engine.tick()

    assert len(engine.ctx.calls) == 1
    lines = hermes_lines(caplog)
    assert [message for _, message in lines] == ['heartbeat2 slow hermes inject 0.500s']
    write = slow_write_index(caplog)
    assert lines[0][0] < write
    names, _, seconds = slow_writes(caplog)[0]
    assert names == ['Poller.tick', 'Poller.dispatch_pending', 'Poller.evaluate']
    assert seconds == '0.500'


def test_slow_config_read_inside_dispatch_is_named(engine, write_clock, caplog, monkeypatch):
    w = arm(engine)
    pending(engine, w)

    def slow_allowed():
        write_clock.advance(0.5)
        return True

    monkeypatch.setattr(engine.ctx, '_gateway_injection_allowed', slow_allowed)
    with caplog.at_level(logging.INFO, logger='heartbeat2'):
        engine.tick()

    assert len(engine.ctx.calls) == 1
    lines = hermes_lines(caplog)
    assert lines and {message for _, message in lines} == {'heartbeat2 slow hermes config 0.500s'}
    names = [names for names, _, _ in slow_writes(caplog)]
    assert ['Poller.tick', 'Poller.dispatch_pending', 'Poller.evaluate'] in names


def test_slow_estop_is_read_before_the_ticks_lock(engine, write_clock, caplog):
    from heartbeat2.poller import Poller

    def slow_paused():
        write_clock.advance(0.5)
        return False

    with closing(Poller(engine.ctx, engine.store, engine.policy, engine.clock, paused=slow_paused,
                        jitter=lambda: 0, compression_tip=lambda sid: sid)) as poller:
        with caplog.at_level(logging.INFO, logger='heartbeat2'):
            poller.tick()
            assert hermes_lines(caplog) == slow_writes(caplog) == []  # Nobody waits for it (#424).
            with engine.store.atomic(): poller.paused()

    lines = hermes_lines(caplog)
    assert [message for _, message in lines] == ['heartbeat2 slow hermes estop 0.500s']
    write = slow_write_index(caplog)
    assert lines[0][0] < write
    assert slow_writes(caplog)[0][2] == '0.500'


def test_hermes_timing_needs_a_write_and_a_slow_call(engine, write_clock, caplog, monkeypatch):
    store = engine.store
    delay = [0.5]

    def allowed():
        write_clock.advance(delay[0])
        return True

    monkeypatch.setattr(engine.ctx, '_gateway_injection_allowed', allowed)
    with caplog.at_level(logging.INFO, logger='heartbeat2'):
        with store.atomic():
            assert engine.injection_allowed() is True  # Positive control: slow, inside a write.
        assert [message for _, message in hermes_lines(caplog)] == ['heartbeat2 slow hermes config 0.500s']
        caplog.clear()

        assert engine.injection_allowed() is True  # The same slow call outside any transaction.
        delay[0] = 0.0
        with store.atomic():
            assert engine.injection_allowed() is True  # A fast call inside a write.
    assert caplog.record_tuples == []


def test_hermes_call_keeps_result_and_exception(engine, write_clock, caplog):
    store = engine.store
    result, error = object(), LookupError('hermes failed')

    def slow(value):
        write_clock.advance(0.5)
        if value is error: raise error
        return value

    timed = store_module.hermes_call('inject')(slow)
    with caplog.at_level(logging.INFO, logger='heartbeat2'):
        with pytest.raises(LookupError) as raised:
            with store.atomic():
                assert timed(result) is result
                timed(error)
    assert raised.value is error
    assert [message for _, message in hermes_lines(caplog)] == ['heartbeat2 slow hermes inject 0.500s'] * 2


def test_nested_atomic_counts_as_inside_a_write(engine, write_clock, caplog):
    from heartbeat2.poller import Poller
    store = engine.store

    def slow_paused():
        write_clock.advance(0.5)
        return False

    with closing(Poller(engine.ctx, store, engine.policy, engine.clock, paused=slow_paused,
                        jitter=lambda: 0, compression_tip=lambda sid: sid)) as poller:
        again = Poller(engine.ctx, store, engine.policy, engine.clock, paused=poller.paused)
        with closing(again):
            assert again.paused is poller.paused  # Already timed: one call logs once.
        assert not store_module.in_write()
        with caplog.at_level(logging.INFO, logger='heartbeat2'):
            with store.atomic():
                with store.atomic():
                    assert store_module.in_write()
                    assert poller.paused() is False
                assert store_module.in_write()
        assert not store_module.in_write()

    assert [message for _, message in hermes_lines(caplog)] == ['heartbeat2 slow hermes estop 0.500s']


@pytest.mark.parametrize('method', ['keep_warm', 'dispatch_pending', 'refresh'])
@pytest.mark.parametrize('code', [sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED], ids=['busy', 'locked'])
def test_busy_outside_first_tick_transaction_still_warns(engine, monkeypatch, caplog, method, code):
    error = busy_error(code)

    def fail():
        raise error

    assert engine.acquire()
    monkeypatch.setattr(engine, method, fail)
    with caplog.at_level(logging.INFO, logger='heartbeat2'):
        engine.tick()

    assert caplog.record_tuples == [('heartbeat2', logging.WARNING, 'heartbeat2 tick failed')]
    assert caplog.records[0].exc_info[1] is error
    assert caplog.records[0].exc_info[2] is not None
    assert engine.store.get_meta('last_error') == 'OperationalError'


def hermes_breakdown(caplog):
    lines = [message for name, level, message in caplog.record_tuples
             if name == 'heartbeat2' and level == logging.INFO and message.startswith('heartbeat2 slow write ')]
    return [message.split(' hermes=', 1)[1].rsplit(' (', 1)[0] for message in lines]


def test_slow_write_sums_hermes_time_below_the_threshold(engine, write_clock, caplog, monkeypatch):
    monkeypatch.setattr(store_module.Store, 'slow_write_threshold_s', 1.0, raising=False)
    store = engine.store

    def slow(seconds):
        def call():
            write_clock.advance(seconds)
        return call

    config, estop = store_module.hermes_call('config')(slow(0.4)), store_module.hermes_call('estop')(slow(0.4))
    with caplog.at_level(logging.INFO, logger='heartbeat2'):
        with store.atomic():
            config(); estop(); config()
    assert hermes_lines(caplog) == []  # Each call is under the threshold: no per-call line.
    assert hermes_breakdown(caplog) == ['1.200s config=0.800s estop=0.400s']
    names, _, seconds = slow_writes(caplog)[0]
    assert names[-1] == 'test_slow_write_sums_hermes_time_below_the_threshold'
    assert seconds == '1.200'

    caplog.clear()
    calls = [store_module.hermes_call(name)(slow(0.3 + index / 10)) for index, name in
             enumerate(['inject', 'lineage', 'note_file', 'queue_probe'])]
    with caplog.at_level(logging.INFO, logger='heartbeat2'):
        with store.atomic():
            for call in calls: call()
    # The sum keeps every name; the line shows only the three largest.
    assert hermes_breakdown(caplog) == ['1.800s queue_probe=0.600s note_file=0.500s lineage=0.400s']


def test_nested_hermes_time_is_counted_once(engine, write_clock, caplog):
    store = engine.store
    hooks = store_module.hermes_call('hooks')(lambda: write_clock.advance(0.3))

    def inject():
        write_clock.advance(0.2)
        hooks()

    inject = store_module.hermes_call('inject')(inject)
    with caplog.at_level(logging.INFO, logger='heartbeat2'):
        with store.atomic():
            inject()
    assert hermes_breakdown(caplog) == ['0.500s inject=0.500s']
    assert [message for _, message in hermes_lines(caplog)] == [
        'heartbeat2 slow hermes hooks 0.300s', 'heartbeat2 slow hermes inject 0.500s']


def test_hermes_time_outside_a_write_adds_nothing(engine, write_clock, caplog):
    store = engine.store
    config = store_module.hermes_call('config')(lambda: write_clock.advance(0.5))
    with caplog.at_level(logging.INFO, logger='heartbeat2'):
        with store.atomic():
            config()  # Positive control: counted inside a write.
        config()  # Outside any write.
        with store.atomic():
            write_clock.advance(0.5)  # A new write starts from zero.
    assert hermes_breakdown(caplog) == ['0.500s config=0.500s', '0.000s']
    assert [message for _, message in hermes_lines(caplog)] == ['heartbeat2 slow hermes config 0.500s']


def test_raising_log_never_changes_a_timed_hermes_call(engine, write_clock, raising_log, caplog):
    store = engine.store
    result, error = object(), ValueError('hermes failed')
    tried = []

    def slow(value):
        write_clock.advance(0.5)
        if value is error: raise error
        return value

    timed = store_module.hermes_call('inject')(slow)
    log = logging.getLogger('heartbeat2')
    original = log.handle
    log.handle = lambda record: (tried.append(record.getMessage()), original(record))[1]
    try:
        with store.atomic():
            assert timed(result) is result
            with pytest.raises(ValueError) as raised:
                timed(error)
            assert raised.value is error
            store.set_meta('timed_write', 'value')
    finally:
        del log.handle

    assert tried[:2] == ['heartbeat2 slow hermes inject 0.500s'] * 2  # The broken filter was reached.
    assert store.get_meta('timed_write') == 'value'
