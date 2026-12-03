"""#262 repro attempts: a Telegram wake fire after a forced reload / second manager, with REAL Hermes.

Real Hermes plugin discovery, unload and tool registry; a fake gateway injector and a temp HERMES_HOME.
No model is called: the injected turn's hooks and tool are driven the way the agent loop calls them.
Each case asserts the healthy outcome (occurrence started, respond ok).
"""
import importlib
import json
import logging
import os
import re
import shutil
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

ROOT = Path(__file__).resolve().parents[2]
KEY = 'agent:telegram:dm:fixture'
SID = 'sid'
CONFIG = ('plugins:\n  enabled: [heartbeat2]\n  entries:\n    heartbeat2:\n      enabled: true\n'
          '      allow_gateway_injection: true\n      settings:\n        quiet_hours: ""\n        timezone: UTC\n')


def _load_hermes():
    try: return importlib.import_module('hermes_cli.plugins')
    except ImportError:
        if os.environ.get('HEARTBEAT2_REQUIRE_HERMES')=='1':
            pytest.fail('HEARTBEAT2_REQUIRE_HERMES=1 but Hermes is not importable')
        pytest.skip('Hermes is not importable in this venv')


def _wait(predicate, what, timeout=30):
    deadline = time.monotonic()+timeout
    while not predicate():
        assert time.monotonic() < deadline, 'timed out waiting for '+what
        time.sleep(.05)


def _runtime_in(fn, seen=None):
    """The heartbeat2 Runtime a registered callback closes over (through Hermes wrappers), else None."""
    seen = seen if seen is not None else set()
    if fn is None or id(fn) in seen: return None
    seen.add(id(fn))
    if type(fn).__name__ == 'Runtime' and hasattr(fn, 'get_engine'): return fn
    for inner in (getattr(fn, '__wrapped__', None), getattr(fn, 'func', None), getattr(fn, '__func__', None)):
        found = _runtime_in(inner, seen)
        if found is not None: return found
    for cell in getattr(fn, '__closure__', None) or ():
        try: value = cell.cell_contents
        except ValueError: continue
        found = _runtime_in(value, seen) if callable(value) or type(value).__name__ == 'Runtime' else None
        if found is not None: return found
    return None


def _registration(manager):
    loaded = manager._plugins['heartbeat2']
    assert loaded.enabled, loaded.error
    return sys.modules[loaded.module.__name__+'.heartbeat2.registration']


def _home(tmp_path, monkeypatch, name='home'):
    home = tmp_path/name
    home.mkdir()
    plugin = home/'plugins/heartbeat2'
    shutil.copytree(ROOT, plugin, ignore=shutil.ignore_patterns('.git', '.venv', '.pytest_cache', '__pycache__', '.e2e-venvs'))
    (home/'config.yaml').write_text(CONFIG)
    return home


@pytest.fixture
def hermes(tmp_path, monkeypatch):
    # A temporary home before Hermes is imported, so a run without HERMES_HOME never touches a real one.
    default_home = tmp_path/'hermes-home'
    default_home.mkdir()
    monkeypatch.setenv('HERMES_HOME', str(default_home))
    plugins = _load_hermes()
    monkeypatch.setenv('HERMES_DISABLE_LAZY_INSTALLS', '1')
    # Only heartbeat2 is discovered: an empty bundled dir keeps unrelated bundled plugins out of the sweep.
    bundled = tmp_path/'bundled'
    bundled.mkdir()
    monkeypatch.setattr(plugins, 'get_bundled_plugins_dir', lambda: bundled)
    plugins._reset_plugin_managers_for_tests()
    yield plugins
    plugins._reset_plugin_managers_for_tests()


class Gateway:
    """The gateway's injector seam: records each injected turn and serves exactly the given homes."""
    def __init__(self, *homes):
        self.homes = [Path(h).resolve() for h in homes]
        self.calls = []
        self._served_profile_for_home = lambda served: 'default' if Path(served).resolve() in self.homes else None

    def inject(self, **kwargs):
        self.calls.append(dict(kwargs, thread=threading.current_thread().name))
        return True


def _arm(manager, runtime):
    from gateway.session_context import set_session_vars, clear_session_vars
    manager.invoke_hook('pre_gateway_dispatch', event=NS(internal=False, message_id='owner-1', text='Follow up',
        source=NS(platform=NS(value='telegram'), chat_type='dm', chat_id='fixture', message_id='owner-1', is_bot=False)))
    tokens = set_session_vars(platform='telegram', chat_id='fixture', chat_type='dm', session_key=KEY, session_id=SID)
    try: out = manager._plugin_commands['pulse']['handler']('add in 1m Check the report')
    finally: clear_session_vars(tokens)
    wid = re.search(r'w_[A-Za-z0-9_]+', out)
    assert wid, out
    return wid.group(0)


def _fire(gateway, runtime, wid):
    """Make the armed wake due now and let the runtime's own bootstrap poller claim and inject it."""
    before = len(gateway.calls)
    store = runtime.get_engine().store
    assert store.cas_wake(wid, 'active', next_due_at=time.time()-1)
    runtime._wake.set()
    _wait(lambda: len(gateway.calls) > before, 'the poller to inject the wake')
    occurrences = store.list_occurrences(wid)
    assert len(occurrences) == 1, occurrences
    return gateway.calls[-1], occurrences[0]


def _turn(manager, call):
    """The injected Telegram turn: pre_llm_call through the manager, then pulse respond through Hermes's registry."""
    from tools.approval_context import set_current_session_key, reset_current_session_key
    from tools.registry import registry
    token = set_current_session_key(call['session_key'])
    try:
        manager.invoke_hook('pre_llm_call', session_id=SID, turn_id='turn', platform='telegram',
                            user_message=call['content'])
        return json.loads(registry.dispatch('pulse', {'action': 'respond', 'outcome': 'no_change', 'notify': False,
                                                      'summary': 'nothing new'}, session_id=SID))
    finally:
        reset_current_session_key(token)


def _surfaces(manager, label):
    from tools.registry import registry
    hook = next((cb for cb in manager._hooks.get('pre_llm_call', []) if _runtime_in(cb) is not None), None)
    entry = registry.get_entry('pulse')
    rt_hook, rt_tool = _runtime_in(hook), _runtime_in(entry.handler if entry else None)
    def show(rt):
        if rt is None: return None
        runner = rt._runner
        return {'id': hex(id(rt)), 'closed': rt.closed, 'thread_alive': bool(rt._thread and rt._thread.is_alive()),
                'runner': hex(id(runner)) if runner else None,
                'lock_held': bool(runner and runner._lock_file is not None)}
    report = {'label': label, 'manager': hex(id(manager)), 'scope': manager.scope_key,
              'hook_runtime': show(rt_hook), 'tool_runtime': show(rt_tool)}
    print('SURFACES', json.dumps(report))
    return rt_hook, rt_tool


def _outcome(store, occurrence, result, caplog):
    current = store.get_occurrence(occurrence.wake_id, occurrence.dedupe_key)
    failures = [r.getMessage() for r in caplog.records if r.name == 'heartbeat2' and r.levelno >= logging.WARNING]
    print('OUTCOME', json.dumps({'state': current.state, 'attempt': current.attempt, 'respond': result,
                                 'heartbeat2_warnings': failures}))
    return current


def test_forced_reload_in_one_gateway(tmp_path, monkeypatch, hermes, caplog):
    """Case 1: discover_and_load(force=True) on the gateway-served manager, then a fresh wake fire."""
    from hermes_constants import set_hermes_home_override, reset_hermes_home_override
    caplog.set_level(logging.INFO)
    home = _home(tmp_path, monkeypatch)
    monkeypatch.setenv('HERMES_HOME', str(home))
    token = set_hermes_home_override(home)
    try:
        manager = hermes.get_plugin_manager()
        gateway = Gateway(home)
        manager.set_gateway_message_injector(gateway, gateway.inject)
        manager.discover_and_load()
        first = _registration(manager)._RUNTIMES[manager.scope_key]
        _wait(lambda: first._runner is not None and first._runner._lock_file is not None, 'first runtime to serve')
        wid = _arm(manager, first)
        _surfaces(manager, 'before reload')

        manager.discover_and_load(force=True)
        second = _registration(manager)._RUNTIMES[manager.scope_key]
        assert first.closed and second is not first
        _wait(lambda: second._runner is not None and second._runner._lock_file is not None, 'reloaded runtime to serve')
        rt_hook, rt_tool = _surfaces(manager, 'after reload')
        call, occurrence = _fire(gateway, second, wid)
        print('INJECTED by thread', call['thread'], 'occurrence', occurrence.state, occurrence.attempt)
        result = _turn(manager, call)
        current = _outcome(second.get_engine().store, occurrence, result, caplog)
        assert rt_hook is second and rt_tool is second
        assert current.state in ('started', 'done'), current
        assert result.get('ok'), result
    finally:
        reset_hermes_home_override(token)


class LockHolder:
    """Takes the profile's gateway poller lock the moment the old runtime releases it, so the reloaded runtime's
    runner cannot reconcile before the queued turn's first hook runs (an ordering seam, not a Hermes mock)."""
    def __init__(self, home):
        self.path = home/'plugin-data/heartbeat2/poller.lock'
        self.held = threading.Event()
        self._file = None
        threading.Thread(target=self._take, daemon=True).start()

    def _take(self):
        import fcntl
        f = open(self.path, 'a+')
        deadline = time.monotonic()+30
        while time.monotonic() < deadline:
            try: fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError: time.sleep(.001)
            else:
                self._file = f
                self.held.set()
                return
        f.close()

    def release(self):
        import fcntl
        if self._file is not None:
            fcntl.flock(self._file, fcntl.LOCK_UN)
            self._file.close()
            self._file = None


@pytest.mark.parametrize('point', [
    'after_inject',  # the reloaded runner reconciles first, then the queued turn's pre_llm_call runs
    'hook_first',    # the queued turn's pre_llm_call runs on the reloaded runtime before its runner reconciles
    'after_pre_llm_call',
])
def test_forced_reload_mid_fire(tmp_path, monkeypatch, hermes, caplog, point):
    """The real forced reload landing inside one wake fire (as a provider-miss retry in a turn's tool or STT step
    would): after the claim and inject, or between the turn's pre_llm_call and its tool."""
    from hermes_constants import set_hermes_home_override, reset_hermes_home_override
    from tools.approval_context import set_current_session_key, reset_current_session_key
    from tools.registry import registry
    caplog.set_level(logging.INFO)
    home = _home(tmp_path, monkeypatch)
    monkeypatch.setenv('HERMES_HOME', str(home))
    token = set_hermes_home_override(home)
    holder = None
    try:
        manager = hermes.get_plugin_manager()
        gateway = Gateway(home)
        manager.set_gateway_message_injector(gateway, gateway.inject)
        manager.discover_and_load()
        first = _registration(manager)._RUNTIMES[manager.scope_key]
        _wait(lambda: first._runner is not None and first._runner._lock_file is not None, 'first runtime to serve')
        wid = _arm(manager, first)
        call, occurrence = _fire(gateway, first, wid)
        print('INJECTED by thread', call['thread'], 'occurrence', occurrence.state, occurrence.attempt, 'epoch', occurrence.epoch)
        session_token = set_current_session_key(call['session_key'])
        try:
            if point == 'after_pre_llm_call':
                manager.invoke_hook('pre_llm_call', session_id=SID, turn_id='turn', platform='telegram',
                                    user_message=call['content'])
                started = first.get_engine().store.get_occurrence(occurrence.wake_id, occurrence.dedupe_key)
                print('BEFORE RELOAD state', started.state)
                assert (started.state, started.attempt) == ('started', 1)
            if point == 'hook_first':
                holder = LockHolder(home)
            manager.discover_and_load(force=True)
            second = _registration(manager)._RUNTIMES[manager.scope_key]
            assert first.closed and second is not first
            rt_hook, rt_tool = _surfaces(manager, 'after reload ('+point+')')
            if point in {'after_inject', 'after_pre_llm_call'}:
                # Registration adds False to _reconciled after the gateway acquire has run reconcile. In the
                # mid-turn case, go directly to respond so a second pre_llm_call cannot rebuild the flight.
                _wait(lambda: False in second._reconciled, 'reloaded runner to reconcile')
            if point == 'after_inject':
                manager.invoke_hook('pre_llm_call', session_id=SID, turn_id='turn', platform='telegram',
                                    user_message=call['content'])
            if point == 'hook_first':
                assert holder.held.wait(10), 'lock holder never took the released lock'
                assert second._runner is None or second._runner._lock_file is None
                assert False not in second._reconciled
                manager.invoke_hook('pre_llm_call', session_id=SID, turn_id='turn', platform='telegram',
                                    user_message=call['content'])
                hooked = second.get_engine().store.get_occurrence(occurrence.wake_id, occurrence.dedupe_key)
                print('HOOK FIRST state', hooked.state)
                holder.release()
                # The runner retries the lock on its own 30 s step, then reconciles with the turn still running.
                _wait(lambda: False in second._reconciled, 'reloaded runner to reconcile', timeout=45)
            result = json.loads(registry.dispatch('pulse', {'action': 'respond', 'outcome': 'no_change', 'notify': False,
                                                            'summary': 'nothing new'}, session_id=SID))
        finally:
            reset_current_session_key(session_token)
        store = second.get_engine().store
        current = _outcome(store, occurrence, result, caplog)
        print('COUNTERS', json.dumps({k: getattr(store.get_wake(wid), k, None) for k in ('fires', 'model_turns')}),
              'error', current.error, 'recovered', store.get_meta('recovered:'+current.id))
        assert rt_hook is second and rt_tool is second
        assert current.state in ('started', 'done'), current
        assert result.get('ok'), result
        if point == 'after_pre_llm_call':
            manager.invoke_hook('on_session_end', session_id=SID, turn_id='turn', platform='telegram', completed=True)
            final = _outcome(store, occurrence, result, caplog)
            assert (final.state, final.attempt, final.outcome) == ('done', 1, 'no_change'), final
            assert store.get_meta('recovered:'+final.id) is None
    finally:
        if holder is not None: holder.release()
        reset_hermes_home_override(token)


def _multiplex_gateway(monkeypatch, home):
    """A runner on Hermes's own served-profile rule (GatewayPluginInjectionMixin), multiplex on, serving `default`
    at `home`. Its injector is published process-wide, as the multiplex gateway does, so every manager gets it."""
    import hermes_constants
    from gateway.run_plugin_injection import GatewayPluginInjectionMixin
    monkeypatch.setattr(hermes_constants, '_PINNED_PROCESS_HERMES_HOME', None)

    class Runner(GatewayPluginInjectionMixin):
        def __init__(self):
            self.config = NS(multiplex_profiles=True)
            self._primary_profile_name = 'default'
            self._served_profile_homes = {'default': home}
            self.calls = []
        def inject(self, **kwargs):
            self.calls.append(dict(kwargs, thread=threading.current_thread().name))
            return True
    return Runner()


def test_second_manager_same_home(tmp_path, monkeypatch, hermes, caplog):
    """Case 2: a second PluginManager for the gateway's own profile home in one process, through the keyed cache
    (get_plugin_manager, the only loading constructor found at 0.23.2) under a home override spelled with different
    letter case (the same directory on a case-insensitive disk, a different resolved key). Hermes's served-profile
    rule makes it foreign. The local/cli session-start path itself is not traced here.
    """
    from hermes_constants import set_hermes_home_override, reset_hermes_home_override
    caplog.set_level(logging.INFO)
    home = _home(tmp_path, monkeypatch)
    monkeypatch.setenv('HERMES_HOME', str(home))
    variant = tmp_path/'HOME'
    if not variant.exists():
        pytest.skip('this disk is case-sensitive: a case-variant home is a different directory')
    gateway = _multiplex_gateway(monkeypatch, home)
    hermes.publish_gateway_message_host(gateway, gateway.inject)
    token = set_hermes_home_override(home)
    try:
        primary = hermes.get_plugin_manager()
        primary.discover_and_load()
        first = _registration(primary)._RUNTIMES[primary.scope_key]
        _wait(lambda: first._runner is not None and first._runner._lock_file is not None, 'gateway runtime to serve')
        wid = _arm(primary, first)
        _surfaces(primary, 'primary before second manager')

        inner = set_hermes_home_override(variant)
        try:
            second_manager = hermes.get_plugin_manager()
            second_manager.discover_and_load()
        finally:
            reset_hermes_home_override(inner)
        assert second_manager is not primary
        second = _registration(second_manager)._RUNTIMES[second_manager.scope_key]
        from heartbeat2 import serving
        served_state = serving.state
        print('SECOND', json.dumps({'scope': second_manager.scope_key, 'same_scope': second_manager.scope_key == primary.scope_key,
                                    'serving': served_state(second_manager), 'primary_serving': served_state(primary),
                                    'second_runtime': hex(id(second)), 'first_closed': first.closed}))
        time.sleep(3)  # let both bootstrap threads take a step at the lock
        rt_hook, rt_tool = _surfaces(primary, 'primary after second manager')
        _surfaces(second_manager, 'second manager')
        print('LOCKS', json.dumps({'first': bool(first._runner and first._runner._lock_file is not None),
                                   'second': bool(second._runner and second._runner._lock_file is not None)}))
        poller = first if first._runner and first._runner._lock_file is not None else second
        call, occurrence = _fire(gateway, poller, wid)
        print('INJECTED by', 'first' if poller is first else 'second', 'occurrence', occurrence.state, occurrence.attempt)
        result = _turn(primary, call)  # the Telegram turn resolves the gateway home's own manager
        current = _outcome(first.get_engine().store, occurrence, result, caplog)
        print('RUNTIMES', json.dumps({'hook': 'first' if rt_hook is first else 'second' if rt_hook is second else repr(rt_hook),
                                      'tool': 'first' if rt_tool is first else 'second' if rt_tool is second else repr(rt_tool),
                                      'poller': 'first' if poller is first else 'second'}))
        assert current.state in ('started', 'done'), current
        assert result.get('ok'), result
    finally:
        reset_hermes_home_override(token)
