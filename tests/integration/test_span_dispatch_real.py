"""A span turn through Hermes' registered tool and hooks, with a fake injector."""
import json
from pathlib import Path
import shutil
import sys
from types import SimpleNamespace as NS

from test_real_loader import ROOT, _load_hermes


def test_own_time_span_through_real_hermes_hooks(tmp_path, monkeypatch, clock):
    home = tmp_path / 'home'
    plugin = home / 'plugins' / 'heartbeat2'
    shutil.copytree(ROOT, plugin, ignore=shutil.ignore_patterns('.git', '.venv', '__pycache__'))
    monkeypatch.setenv('HERMES_HOME', str(home))
    (home / 'config.yaml').write_text('''plugins:
  entries:
    heartbeat2:
      enabled: true
      allow_gateway_injection: true
      settings:
        own_time_hours: 2
        quiet_hours: ''
        timezone: UTC
''')
    _load_hermes()
    from gateway.session_context import set_session_vars, clear_session_vars
    from hermes_cli.plugins import PluginManager
    from hermes_cli.plugins_manifest import parse_manifest_file
    from hermes_constants import set_hermes_home_override, reset_hermes_home_override
    from tools.approval_context import set_current_session_key, reset_current_session_key
    from tools.registry import registry

    token = set_hermes_home_override(home)
    manager = PluginManager(scope_key=str(home))
    try:
        manifest = parse_manifest_file(plugin / 'plugin.yaml', plugin, 'user', '')
        manager._load_plugin(manifest)
        loaded = manager._plugins['heartbeat2']
        assert loaded.enabled, loaded.error
        registration = sys.modules[loaded.module.__name__ + '.heartbeat2.registration']
        runtime = registration._RUNTIMES[manager.scope_key]
        runtime._stop.set()
        runtime._wake.set()
        runtime._thread.join(timeout=2)
        assert not runtime._thread.is_alive()
        runtime.clock = clock
        calls = []

        def inject(**kwargs):
            calls.append(kwargs)
            return True

        runner = NS(_served_profile_for_home=lambda path: 'default' if Path(path) == home else None)
        manager.set_gateway_message_injector(runner, inject)
        engine = runtime.get_engine()
        engine.paused = lambda: False
        engine.compression_tip = lambda sid: sid
        engine.jitter = lambda: 0
        # Acquire the scheduler lock before the first LLM hook can restart the worker.
        engine.tick()
        assert engine._lock_file is not None
        key, sid = 'agent:telegram:dm:span-fixture', 'span-test-sid'
        bound = set_session_vars(platform='telegram', chat_id='span-fixture', chat_type='dm',
                                 session_key=key, session_id=sid)
        session_token = set_current_session_key(key)
        try:
            source = NS(platform=NS(value='telegram'), chat_type='dm', chat_id='span-fixture',
                        message_id='fixture-1', is_bot=False)
            manager.invoke_hook('pre_gateway_dispatch', event=NS(internal=False, message_id='fixture-1',
                                                                 text='Take some time', source=source))
            manager.invoke_hook('pre_llm_call', session_id=sid, turn_id='owner', platform='telegram',
                                user_message='Take some time')
            engine.tick()
            assert not calls
            receipt = json.loads(registry.dispatch('pulse', {'action': 'span', 'turns': 1}, session_id=sid))
            assert receipt.get('ok'), receipt
            manager.invoke_hook('on_session_end', session_id=sid, turn_id='owner', completed=True)
            engine.tick()
            wake, = engine.store.list_wakes(key)
            assert len(calls) == 1 and calls[0]['session_key'] == key, (
                engine.status()['state'], engine.store.get_meta('last_error'),
                [(o.state, o.error) for o in engine.store.list_occurrences(wake.id)])
            assert wake.trigger_json.get('own_time') and wake.next_due_at > clock.now()
            manager.invoke_hook('pre_llm_call', session_id=sid, turn_id='span-turn', platform='telegram',
                                user_message=calls[0]['content'])
            occurrence, = engine.store.list_occurrences(wake.id)
            assert occurrence.dedupe_key.startswith('span:') and occurrence.state == 'started'
            verdict = json.loads(registry.dispatch('pulse', {'action': 'respond', 'outcome': 'no_change',
                                                             'notify': False}, session_id=sid))
            assert verdict['ok'], verdict
            transformed = manager.invoke_hook('transform_llm_output', session_id=sid, turn_id='span-turn',
                                              response_text='No news')
            assert '[SILENT]' in transformed
            manager.invoke_hook('on_session_end', session_id=sid, turn_id='span-turn', completed=True)
            engine.tick()
            occurrence, = engine.store.list_occurrences(wake.id)
            assert occurrence.state == 'done' and engine.daily(key)['model_turns'] == 1
            assert 'turns_used' in manager._plugin_commands['pulse']['handler']('span')
        finally:
            reset_current_session_key(session_token)
            clear_session_vars(bound)
    finally:
        manager.unload()
        reset_hermes_home_override(token)
