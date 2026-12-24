"""An app backend whose profile has no app chat leaves the database alone: a starved one held the gateway up for seconds."""
import logging
import os
import re

import pytest

from heartbeat2.poller import Poller
from heartbeat2.store import Store
from test_backend_wakes import ARM, CHAT, bind, hosts, process_table
from test_engine import GatewayCtx


@pytest.fixture
def app(hosts):
    """The app's poller after its first round, on a profile whose chats all belong to the gateway."""
    gateway, backend = hosts
    gateway.tick()
    backend.tick()
    return backend


def writes(engine, rounds=1, step=5):
    """How many write transactions these rounds of the poller open."""
    begun = []
    engine.store.connection.set_trace_callback(lambda sql: begun.append(sql) if sql.lstrip().upper().startswith('BEGIN') else None)
    try:
        for _ in range(rounds):
            engine.clock.advance(step)
            engine.tick()
    finally:
        engine.store.connection.set_trace_callback(None)
    return len(begun)


def test_an_app_poller_without_app_chats_writes_one_sign_of_life_a_minute(app):
    assert writes(app, rounds=120) == 10  # ten minutes; before, ten or more in every round


def test_the_gateway_poller_writes_as_before(hosts):
    gateway, _ = hosts
    gateway.tick()
    assert writes(gateway) > 1


def test_status_stays_alive_while_the_app_poller_idles_and_stalls_when_it_is_gone(app):
    for _ in range(40):
        app.clock.advance(5)
        app.tick()
        assert app.status()['state'] == 'alive'
    app.clock.advance(91)
    assert app.status()['state'] == 'stalled'


def test_a_first_app_chat_ends_the_idling_without_a_false_stall_or_outage(app, monkeypatch):
    writes(app, rounds=9)
    bind(monkeypatch, app, CHAT)
    assert app.tool.handle(ARM).get('armed')
    assert app.status()['state'] == 'alive'  # before the next round, with the last sign of life 45 s old
    assert writes(app) > 1
    assert app.status()['state'] == 'alive' and not app.store.get_meta('outages')
    app.clock.advance(20)
    assert app.status()['state'] == 'stalled'  # the minute of grace went with the idling


def test_a_wake_armed_after_the_idling_still_fires(app, monkeypatch):
    writes(app, rounds=30)
    bind(monkeypatch, app, CHAT)
    armed = app.tool.handle(ARM)
    assert armed.get('armed'), armed
    wake, = app.store.list_wakes()
    writes(app, rounds=int((wake.next_due_at - app.clock.now()) // 5) + 2)
    assert app.store.list_occurrences(wake.id)


def test_a_second_app_process_without_the_lock_does_not_write_either(app, process_table):
    with Store(app.store.path, app.clock, backend=True) as store:
        ctx = GatewayCtx(app.ctx._manager.home_path)
        ctx._manager = app.ctx._manager
        peer = Poller(ctx, store, app.policy, app.clock, paused=lambda: False)
        assert writes(peer, rounds=3) == 0
        assert peer._lock_file is None


def test_the_gateway_keeps_cleaning_up_the_profile(app, hosts):
    gateway, _ = hosts
    app.clock.advance(3700)
    app.tick()
    assert app.store.get_meta('last_gc_at') != str(app.clock.now())
    gateway.tick()
    assert gateway.store.get_meta('last_gc_at') == str(app.clock.now())


@pytest.mark.parametrize('side,name', [(0, 'gateway'), (1, 'app')])
def test_slow_lines_name_the_process(hosts, caplog, side, name):
    engine = hosts[side]
    engine.store.slow_write_threshold_s = -1
    caplog.set_level(logging.INFO, 'heartbeat2')
    engine.tick()
    lines = [m for _, _, m in caplog.record_tuples if m.startswith(('heartbeat2 slow write ', 'heartbeat2 write wait '))]
    assert {m.split()[1] for m in lines} == {'slow', 'write'}
    assert all(re.search(rf' \({name} pid={os.getpid()}\)$', m) for m in lines), lines


def test_the_wall_gap_line_names_the_process(hosts, caplog):
    gateway, _ = hosts
    gateway.tick()
    caplog.set_level(logging.INFO, 'heartbeat2')
    gateway.clock.advance(30)
    gateway.tick()
    assert f'heartbeat2 wall gap 30.0s (gateway pid={os.getpid()})' in caplog.text
