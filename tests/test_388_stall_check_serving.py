"""Only the process that runs the profile's scheduler reports or restarts a stall (#388)."""
import fcntl
import threading

from heartbeat2.intake import STALLED
from heartbeat2.poller import Poller
from heartbeat2.store import Store
from test_385_stall_recovery import goal_turn, owner_turn, stall
from test_engine import GatewayCtx, engine  # noqa: F401 (fixture)
from test_served_home import SETTINGS, boot, holds, until, unload


def idle(rt):
    return until(lambda: rt._idle)


def test_a_gateway_that_stopped_serving_the_profile_never_looks_stalled(tmp_path, clock, monkeypatch):
    ctx = GatewayCtx(tmp_path, settings=SETTINGS)
    rt = boot(ctx, clock)
    try:
        assert until(lambda: holds(rt) and rt._last_tick_monotonic is not None)
        ctx.runner.served = False
        assert idle(rt)
        clock.advance(200)
        assert not rt.needs_restart()
        entered, leave = threading.Event(), threading.Event()
        monkeypatch.setattr(Poller, 'tick', lambda self: (entered.set(), leave.wait(20)))
        ctx.runner.served = True     # serving again: the idle time is not a stall, even before the first tick ends
        assert entered.wait(10)
        assert not rt.needs_restart()
        clock.advance(200)           # but that tick never ending is one
        assert rt.needs_restart()
        leave.set()
    finally:
        unload(ctx)


def test_a_gateway_waiting_for_another_process_lock_never_looks_stalled(tmp_path, clock):
    Store(tmp_path / 'plugin-data/heartbeat2/pulse.db', clock).close()
    with open(tmp_path / 'plugin-data/heartbeat2/poller.lock', 'a+') as other:
        fcntl.flock(other, fcntl.LOCK_EX)
        ctx = GatewayCtx(tmp_path, settings=SETTINGS)
        rt = boot(ctx, clock)
        try:
            assert idle(rt)
            clock.advance(200)
            assert not rt.needs_restart()
        finally:
            unload(ctx)


def test_a_replacement_waiting_for_its_own_stuck_predecessor_is_still_a_stall(tmp_path, clock, monkeypatch):
    ctx = GatewayCtx(tmp_path, settings=SETTINGS)
    entered, leave = threading.Event(), threading.Event()
    monkeypatch.setattr(Poller, 'tick', lambda self: (entered.set(), leave.wait(20)))
    rt = boot(ctx, clock)
    try:
        assert entered.wait(10)
        clock.advance(200)
        assert rt.needs_restart()
        waiting = rt._runner
        rt.restart()
        assert until(lambda: rt._runner is not waiting)
        assert until(lambda: rt._runner is not None and rt._runner._lock_file is None)
        clock.advance(200)
        assert not until(lambda: rt._idle, timeout=.3) and rt.needs_restart()
    finally:
        leave.set()
        unload(ctx)


def test_a_tick_stuck_across_a_plugin_reload_is_still_a_stall(tmp_path, clock, monkeypatch):
    # The new runtime doesn't know the old one's thread, which still holds the lock.
    entered, leave = threading.Event(), threading.Event()
    monkeypatch.setattr(Poller, 'tick', lambda self: (entered.set(), leave.wait(20)))
    old, new = (GatewayCtx(tmp_path, settings=SETTINGS) for _ in range(2))
    boot(old, clock)
    try:
        assert entered.wait(10)
        unload(old)
        rt = boot(new, clock)
        assert until(lambda: rt._runner is not None and rt._runner._lock_file is None)
        clock.advance(200)
        assert not until(lambda: rt._idle, timeout=.3) and rt.needs_restart()
    finally:
        leave.set()
        unload(new)


def test_a_failed_restart_does_not_use_up_the_ten_minutes(engine):
    e = engine
    restarts = stall(e)
    works = e.restart
    def fail(): raise RuntimeError('no thread')
    e.restart = fail
    goal_turn(e, turn_id='g1')
    e.restart = works
    goal_turn(e, turn_id='g2')
    assert restarts == [True]


def test_the_restart_runs_after_the_hooks_transaction(engine):
    # A restart takes the runtime's lock, which another thread can hold while it opens the store.
    e = engine
    stall(e)
    inside = []
    e.restart = lambda: inside.append(e.store.connection.in_transaction)
    assert STALLED in owner_turn(e, mid='h1', text='hello')
    assert inside == [False]


def test_a_restart_that_fails_does_not_lose_the_turns_context(engine):
    e = engine
    stall(e)
    def fail(): raise RuntimeError('no thread')
    e.restart = fail
    assert STALLED in owner_turn(e, mid='h1', text='hello')


def test_two_hooks_that_see_one_stall_together_restart_once(engine):
    e = engine
    stall(e)
    restarts, first_in, go = [], threading.Event(), threading.Event()

    def restart():
        restarts.append(True)
        first_in.set()
        go.wait(5)
    e.restart = restart
    threads = [threading.Thread(target=e.stall_restarts.recover, args=(e,)) for _ in range(2)]
    threads[0].start()
    assert first_in.wait(5)
    threads[1].start()
    threads[1].join(.2)
    go.set()
    for t in threads: t.join(5)
    assert restarts == [True]


def test_a_stall_that_ended_before_the_restart_restarts_nothing(engine):
    e = engine
    restarts = stall(e)
    e.store.set_meta('last_tick_monotonic', str(e.clock.monotonic()))
    e.stall_restarts.recover(e)
    assert restarts == []
