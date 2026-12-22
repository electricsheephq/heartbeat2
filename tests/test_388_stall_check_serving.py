"""Only the process that runs the profile's scheduler reports or restarts a stall (#388)."""
import fcntl
import threading
from types import SimpleNamespace

import pytest

from heartbeat2 import serving
from heartbeat2.intake import STALLED
from heartbeat2.poller import Poller
from heartbeat2.store import Store
from test_385_stall_recovery import goal_turn, owner_turn, stall
from test_engine import GatewayCtx, engine  # noqa: F401 (fixture)
from test_served_home import SETTINGS, boot, holds, until, unload


def idle(rt):
    """The bootstrap marks itself idle at the clock's current time."""
    return until(lambda: rt._idle_monotonic == rt.clock.monotonic())


def stuck_ticks(monkeypatch):
    entered, leave = threading.Event(), threading.Event()
    monkeypatch.setattr(Poller, 'tick', lambda self: (entered.set(), leave.wait(20)))
    return entered, leave


def test_a_gateway_that_stopped_serving_the_profile_never_looks_stalled(tmp_path, clock, monkeypatch):
    ctx = GatewayCtx(tmp_path, settings=SETTINGS)
    rt = boot(ctx, clock)
    try:
        assert until(lambda: holds(rt) and rt._last_tick_monotonic is not None)
        ctx.runner.served = False
        assert idle(rt)
        clock.advance(200)
        assert idle(rt) and not rt.needs_restart()
        entered, leave = stuck_ticks(monkeypatch)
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
            assert idle(rt) and not rt.needs_restart()
        finally:
            unload(ctx)


def test_a_bootstrap_stuck_after_an_idle_pass_is_a_stall(tmp_path, clock, monkeypatch):
    # Review: the idle mark must not outlive the idling, whatever call hangs next.
    ctx = GatewayCtx(tmp_path, settings=SETTINGS)
    ctx.runner.served = False
    rt = boot(ctx, clock)
    entered, leave, real = threading.Event(), threading.Event(), serving.state

    def state(manager):
        if threading.current_thread() is rt._thread:
            entered.set()
            leave.wait(20)
        return real(manager)
    try:
        assert idle(rt)
        monkeypatch.setattr(serving, 'state', state)
        assert entered.wait(10)
        ctx.runner.served = True
        clock.advance(200)
        assert rt._thread.is_alive() and rt.needs_restart()
    finally:
        leave.set()
        unload(ctx)


def test_a_replacement_waiting_for_its_own_stuck_predecessor_is_still_a_stall(tmp_path, clock, monkeypatch):
    ctx = GatewayCtx(tmp_path, settings=SETTINGS)
    entered, leave = stuck_ticks(monkeypatch)
    rt = boot(ctx, clock)
    try:
        assert entered.wait(10)
        waiting = rt._runner
        rt.restart()
        assert until(lambda: rt._runner is not waiting and rt._runner.lock_held_here())
        clock.advance(200)
        assert not until(lambda: not rt.needs_restart(), timeout=.5)  # longer than one lock wait
    finally:
        leave.set()
        unload(ctx)


@pytest.mark.parametrize('stuck_in, recorded', [('tick', True), ('reconcile', True), ('tick', False)],
                         ids=['tick', 'before-the-epoch', 'tick-of-an-older-version'])
def test_a_thread_stuck_across_a_plugin_reload_is_still_a_stall(tmp_path, clock, monkeypatch, stuck_in, recorded):
    # The new runtime doesn't know the old one's thread, which still holds the lock. In reconcile it hasn't written its
    # epoch yet. Versions before 0.6.9 didn't record the locks they hold.
    entered, leave = threading.Event(), threading.Event()
    monkeypatch.setattr(Poller, stuck_in, lambda self: (entered.set(), leave.wait(20)))
    old, new = (GatewayCtx(tmp_path, settings=SETTINGS) for _ in range(2))
    boot(old, clock)
    try:
        assert entered.wait(10)
        if not recorded: serving.held_locks().clear()
        unload(old)
        rt = boot(new, clock)
        assert until(lambda: rt._runner is not None and rt._runner.lock_held_here())
        clock.advance(200)
        assert not until(lambda: not rt.needs_restart(), timeout=.5)
    finally:
        leave.set()
        unload(new)


def boot_backend(tmp_path, clock):
    """An app backend (Desktop, TUI): it takes its lock inside the tick, and ticks without it to settle its own claims."""
    ctx = GatewayCtx(tmp_path, settings=SETTINGS)
    ctx._manager.has_gateway_message_injector = False
    ctx._manager.has_tui_message_injector = True
    ctx.session_surface = lambda: 'desktop'
    return ctx, boot(ctx, clock)


def advancing(clock, condition):
    """Wait while the clock runs: a tick that ends as the clock jumps schedules its next one after the jump."""
    return until(lambda: (clock.advance(1), condition())[1])


def test_an_app_backend_replacement_does_not_hide_its_stuck_predecessor(tmp_path, clock, monkeypatch):
    entered, leave, real, passes = threading.Event(), threading.Event(), Poller.tick, []

    def tick(self):
        if not entered.is_set():
            assert self.acquire()
            entered.set()
            leave.wait(20)
            return
        real(self)
        passes.append(self._lock_file is not None)
    monkeypatch.setattr(Poller, 'tick', tick)
    ctx, rt = boot_backend(tmp_path, clock)
    try:
        assert entered.wait(10)
        rt.restart()
        assert until(lambda: passes)
        clock.advance(200)
        seen = len(passes)
        assert advancing(clock, lambda: len(passes) > seen + 1)  # it still ticks, without the lock
        assert not any(passes)
        assert not until(lambda: not rt.needs_restart(), timeout=.5)
        leave.set()                            # the predecessor lets go: the replacement takes over
        assert advancing(clock, lambda: passes[-1])
        assert until(lambda: not rt.needs_restart())
    finally:
        leave.set()
        unload(ctx)


def test_an_app_backend_beside_another_process_never_looks_stalled(tmp_path, clock):
    Store(tmp_path / 'plugin-data/heartbeat2/pulse.db', clock).close()
    with open(tmp_path / 'plugin-data/heartbeat2/poller-backend.lock', 'a+') as other:
        fcntl.flock(other, fcntl.LOCK_EX)
        ctx, rt = boot_backend(tmp_path, clock)
        try:
            assert until(lambda: rt._last_tick_monotonic is not None)
            clock.advance(200)
            jumped = clock.monotonic()
            assert advancing(clock, lambda: rt._last_tick_monotonic >= jumped) and not rt.needs_restart()
            assert rt._runner._lock_file is None
        finally:
            unload(ctx)


def test_a_released_lock_is_no_longer_recorded(engine):
    assert engine.acquire()
    other = Poller(engine.ctx, engine.store, engine.policy, engine.clock)
    try:
        assert not other.acquire() and other.lock_held_here()
        engine.release()
        assert engine._lock_path() not in serving.held_locks()
    finally:
        other.close()


def test_a_process_that_lost_the_lock_to_another_one_is_idle(tmp_path, clock):
    # It wrote the last epoch before it stopped serving; the new holder's epoch replaces it.
    ctx = GatewayCtx(tmp_path, settings=SETTINGS)
    rt = boot(ctx, clock)
    try:
        assert until(lambda: holds(rt))
        ctx.runner.served = False
        assert until(lambda: not holds(rt))
        with open(tmp_path / 'plugin-data/heartbeat2/poller.lock', 'a+') as other:
            fcntl.flock(other, fcntl.LOCK_EX)
            rt._engine.store.set_meta('epoch', '1:1.0:' + 'f' * 32 + '.other')
            ctx.runner.served = True
            assert idle(rt)
            clock.advance(200)
            assert idle(rt) and not rt.needs_restart()
    finally:
        unload(ctx)


def test_the_restart_limit_counts_from_the_end_of_the_restart(clock):
    from heartbeat2.poller import StallRestarts
    restarts = []

    def restart():
        clock.advance(300)  # another thread held the runtime's lock
        restarts.append(clock.monotonic())

    view = SimpleNamespace(clock=clock, needs_restart=lambda: True, restart=restart)
    stalls = StallRestarts()
    stalls.recover(view)
    clock.advance(599)
    stalls.recover(view)
    assert len(restarts) == 1
    clock.advance(1)
    stalls.recover(view)
    assert len(restarts) == 2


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
