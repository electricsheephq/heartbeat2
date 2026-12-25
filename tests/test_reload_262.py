"""#262: an in-process plugin reload is not a process restart for gateway-store recovery.

Hermes re-executes the plugin module on every load, so a reloaded runtime starts with empty epoch registries.
Each test builds the reloaded runner as a new Poller on the same store with those registries emptied.
"""
import os
import sys

import pytest

from heartbeat2 import poller, serving
from heartbeat2.poller import Poller
from test_engine import KEY, arm, engine, pending, session, start  # noqa: F401 (fixture)


def _reloaded(e, monkeypatch):
    monkeypatch.setattr(poller, 'LOCAL_EPOCHS', set())
    monkeypatch.setattr(poller, 'CREATED_EPOCHS', set())
    r = Poller(e.ctx, e.store, e.policy, e.clock, paused=lambda: False, jitter=lambda: 0,
               compression_tip=lambda sid: sid)
    r.hook_flights = lambda: e.intake.flights  # the reloaded runtime's hook engine
    return r


def _claimed(e):
    assert e.acquire()
    w = arm(e)
    o = pending(e, w)
    e.dispatch(o)
    o = e.store.get_occurrence(w.id, o.dedupe_key)
    assert o.state == 'claimed' and o.pid == os.getpid() and o.epoch == e.epoch
    return o


def _own_epoch():
    return serving.backend_epoch('feedface')


def _restamp(e, o, *, pid, epoch):
    e.store.connection.execute('UPDATE occurrences SET pid=?, epoch=? WHERE wake_id=? AND dedupe_key=?',
                               (pid, epoch, o.wake_id, o.dedupe_key))
    return e.store.get_occurrence(o.wake_id, o.dedupe_key)


def _reconcile(e, monkeypatch):
    e.release()
    r = _reloaded(e, monkeypatch)
    r.process_start = True
    r.reconcile()
    return r


def _created(pid):
    psutil = pytest.importorskip('psutil')
    return psutil.Process(pid).create_time()


def test_a_own_claim_survives_reload_and_the_hook_starts_it(engine, monkeypatch):
    e = engine
    o = _claimed(e)
    _reconcile(e, monkeypatch)
    kept = e.store.get_occurrence(o.wake_id, o.dedupe_key)
    assert (kept.state, kept.error) == ('claimed', '') and not e.store.get_meta('recovered:'+o.id)
    assert kept.epoch == o.epoch and e.epoch.startswith(f'{os.getpid()}:')
    assert kept.epoch.split(':', 2)[2].startswith(serving.process_nonce()+'.')
    start(e)
    assert e.store.get_occurrence(o.wake_id, o.dedupe_key).state == 'started'
    assert e.tool.handle(dict(action='respond', outcome='no_change', notify=False, summary='same'),
                         session_id='sid')['ok']


def _other_nonce(o):
    # A same-pid restart: this pid and create time, another interpreter's process nonce.
    pid, created, rest = o.epoch.split(':', 2)
    assert rest.startswith(serving.process_nonce()+'.')
    return f'{pid}:{created}:{"0"*32}.{rest.split(".", 1)[1]}'


@pytest.mark.parametrize('stamp', ['other_pid', 'reused_pid', 'bare_hex_055', 'same_pid_other_nonce'])
def test_bcd_foreign_or_legacy_claim_is_refunded(engine, monkeypatch, stamp):
    e = engine
    o = _claimed(e)
    pid = os.getpid()
    if stamp == 'other_pid':
        o = _restamp(e, o, pid=pid+1, epoch=f'{pid+1}:{_created(pid)}:feedface')
    elif stamp == 'reused_pid':  # same pid number, another process's create time (container pid reuse)
        o = _restamp(e, o, pid=pid, epoch=f'{pid}:{_created(pid)-3600}:feedface')
    elif stamp == 'bare_hex_055':  # a 0.5.5 row
        o = _restamp(e, o, pid=pid, epoch='0123456789abcdef0123456789abcdef')
    else:  # matching pid and create time: only the nonce tells the restart apart, no create-time tolerance
        o = _restamp(e, o, pid=pid, epoch=_other_nonce(o))
    _reconcile(e, monkeypatch)
    actual = e.store.get_occurrence(o.wake_id, o.dedupe_key)
    assert (actual.state, actual.error) == ('pending', 'restart_refund')
    assert e.store.get_meta('recovered:'+o.id) == '1'


@pytest.mark.parametrize('flight', [True, False, 'other_nonce'])
def test_e_started_kept_only_with_this_runtimes_flight(engine, monkeypatch, flight):
    e = engine
    o = _claimed(e)
    start(e)
    assert e.store.get_occurrence(o.wake_id, o.dedupe_key).state == 'started'
    if flight is False:
        e.intake.flights.clear()  # the flight was held by the previous runtime's hook engine
    if flight == 'other_nonce':  # claimed before a restart, begun after it: a new process starts without flights, so the turn runs here (#438)
        o = _restamp(e, o, pid=o.pid, epoch=_other_nonce(o))
    _reconcile(e, monkeypatch)
    actual = e.store.get_occurrence(o.wake_id, o.dedupe_key)
    if flight:
        assert actual.state == 'started'
        assert e.tool.handle(dict(action='respond', outcome='no_change', notify=False, summary='same'),
                             session_id='sid')['ok']
    else:
        assert (actual.state, actual.error) == ('interrupted', 'restart')


@pytest.mark.parametrize('owner', ['reloaded_runtime', 'earlier_runtime', 'other_pid'])
def test_f_busy_marks_on_reload(engine, monkeypatch, owner):
    """The reloaded runtime's own turn keeps its busy mark. One left by an earlier runtime of this process is
    cleared as before (#v018): that turn's on_session_end reaches the reloaded engine, which has no binding for it,
    so nothing else would clear the mark until the TTL, and every wake in the chat would wait as 'busy'."""
    e = engine
    pid = os.getpid()
    e.release()
    r = _reloaded(e, monkeypatch)
    epoch = {'reloaded_runtime': r.epoch, 'earlier_runtime': _own_epoch(),
             'other_pid': f'{pid+1}:{_created(pid)}:feedface'}[owner]
    session(e, busy_since=e.clock.now(), busy_epoch=epoch)
    r.process_start = True
    r.reconcile()
    s = e.store.get_session(KEY)
    if owner == 'reloaded_runtime':
        assert (s.busy_since, s.busy_epoch) == (e.clock.now(), epoch)
    else:
        assert (s.busy_since, s.busy_epoch) == (None, None)


def test_without_psutil_own_claim_kept_and_same_pid_other_nonce_refunded(engine, monkeypatch):
    """No create time at all (psutil missing, as on some hosts): identity is pid plus process nonce, nothing else."""
    monkeypatch.setitem(sys.modules, 'psutil', None)  # import psutil raises ImportError
    e = engine
    e.epoch = serving.backend_epoch(f'{serving.process_nonce()}.cafebabe')  # what this process mints without psutil
    assert e.epoch.startswith(f'{os.getpid()}::')
    own = _claimed(e)
    w = arm(e)
    other = pending(e, w, 't:other')
    assert e.store.claim(w.id, other.dedupe_key, epoch=f'{os.getpid()}::{"0"*32}.cafebabe', pid=os.getpid())
    _reconcile(e, monkeypatch)
    kept = e.store.get_occurrence(own.wake_id, own.dedupe_key)
    refunded = e.store.get_occurrence(w.id, other.dedupe_key)
    assert (kept.state, kept.error) == ('claimed', '')
    assert (refunded.state, refunded.error) == ('pending', 'restart_refund')


def test_process_nonce_survives_module_reexecution():
    import importlib.util
    nonce = serving.process_nonce()
    spec = importlib.util.spec_from_file_location('hb262_serving_copy', serving.__file__)
    copy = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(copy)
    assert copy.process_nonce() == nonce and len(nonce) == 32
