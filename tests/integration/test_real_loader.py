"""Real Hermes loader + fake gateway/session. No model or socket operations."""
import json
import importlib
import os
import shutil
import socket
import sys
import threading
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _load_hermes():
    try: return importlib.import_module('hermes_cli.plugins')
    except ImportError:
        if os.environ.get('HEARTBEAT2_REQUIRE_HERMES')=='1':
            pytest.fail('HEARTBEAT2_REQUIRE_HERMES=1 but Hermes is not importable')
        pytest.skip('Hermes is not importable in this venv')


def test_real_loader_worker_registration_and_same_session_silence(tmp_path, monkeypatch, clock):
    home = tmp_path/'home'
    home.mkdir()
    monkeypatch.setenv('HERMES_HOME',str(home))
    monkeypatch.setenv('HERMES_DISABLE_LAZY_INSTALLS','1')
    _load_hermes()
    from hermes_cli.plugins import PluginManager, PluginContext
    from hermes_cli.plugins_manifest import parse_manifest_file
    from hermes_constants import set_hermes_home_override, reset_hermes_home_override
    from gateway.session_context import set_session_vars, clear_session_vars

    plugin = home/'plugins/heartbeat2'
    shutil.copytree(ROOT,plugin,ignore=shutil.ignore_patterns('.git','.venv','.pytest_cache','__pycache__'))
    (home/'config.yaml').write_text('plugins:\n  entries:\n    heartbeat2:\n      enabled: true\n      settings:\n        quiet_hours: ""\n        timezone: UTC\n')
    seen = []
    register_tool = PluginContext.register_tool
    def tracked(self,*args,**kwargs):
        seen.append(threading.current_thread().name)
        return register_tool(self,*args,**kwargs)
    monkeypatch.setattr(PluginContext,'register_tool',tracked)
    token = set_hermes_home_override(home)
    manager = PluginManager(scope_key=str(home))
    try:
        manifest = parse_manifest_file(plugin/'plugin.yaml',plugin,'user','')
        assert manifest is not None
        with monkeypatch.context() as guard:
            guard.setattr(socket,'socket',lambda *a,**k: pytest.fail('loader attempted a socket'))
            manager._load_plugin(manifest)
        loaded = manager._plugins['heartbeat2']
        assert loaded.enabled, loaded.error
        assert seen and all(name.startswith('plugin-load:') for name in seen)
        assert 'pulse' in loaded.tools_registered
        assert 'pulse' in loaded.commands_registered
        registration = sys.modules[loaded.module.__name__+'.heartbeat2.registration']
        assert set(registration.HOOKS) == set(manifest.provides_hooks)
        # Hermes asks the owner about jobs on a card from v1.1.0 on; only then is the hook registered.
        cards = (Path(sys.modules['hermes_cli'].__file__).parents[1]/'tools/cronjob_consent.py').exists()
        assert set(loaded.hooks_registered) == set(registration.HOOKS) - (set() if cards else {'pre_tool_call'})
        assert set(manifest.provides_tools) == set(loaded.tools_registered)
        if hasattr(PluginContext,'register_skill'):
            assert any(entry['bare_name']=='heartbeat2-usage' for entry in manager._plugin_skills.values())
        runtime = registration._RUNTIMES[manager.scope_key]
        # Stop the real timer so the fake clock drives exactly one explicit tick.
        runtime._stop.set()
        runtime._wake.set()
        runtime._thread.join(timeout=2)
        assert not runtime._thread.is_alive()
        runtime.clock = clock
        calls = []
        def inject(**kwargs):
            calls.append(kwargs)
            return True
        runner = NS(_served_profile_for_home=lambda served: 'default' if Path(served) == Path(manager.home_path) else None)
        manager.set_gateway_message_injector(runner,inject)
        engine = runtime.get_engine()
        engine.paused = lambda: False
        engine.compression_tip = lambda sid: sid
        engine.jitter = lambda: 0
        # First control-plane command in a new DM, before any admission/human hook.
        fresh_key='agent:telegram:dm:fresh'
        tokens=set_session_vars(platform='telegram',chat_id='fresh',chat_type='dm',session_key=fresh_key,session_id='fresh-sid')
        try:
            status=manager._plugin_commands['pulse']['handler']('status')
            assert 'plugins:\n  entries:\n    heartbeat2:\n      allow_gateway_injection: true' in status
            assert engine.store.get_session(fresh_key).last_human_at is None
            assert 'injection_disabled' in manager._plugin_commands['pulse']['handler']('add in 1m Verify consent')
        finally: clear_session_vars(tokens)
        (home/'config.yaml').write_text('plugins:\n  entries:\n    heartbeat2:\n      enabled: true\n      allow_gateway_injection: true\n      settings:\n        quiet_hours: ""\n        timezone: UTC\n')
        key = 'agent:telegram:dm:fixture'
        # Gateway commands get a bound HERMES_SESSION_KEY (no target argument).
        tokens=set_session_vars(platform='telegram',chat_id='fixture',chat_type='dm',session_key=key,session_id='sid')
        try:
            out = manager._plugin_commands['pulse']['handler']('add in 1m Check the report')
        finally:
            clear_session_vars(tokens)
        assert 'w_' in out, out
        manager.invoke_hook('pre_gateway_dispatch',event=NS(internal=False,message_id='owner-1',text='Follow up',
            source=NS(platform=NS(value='telegram'),chat_type='dm',chat_id='fixture',message_id='owner-1',is_bot=False)))
        full_schema = sys.modules[loaded.module.__name__+'.heartbeat2.tool'].SCHEMA
        assert full_schema['name'] == 'pulse' and full_schema['description']
        tool_schema = full_schema['parameters']
        assert 'respond' in tool_schema['properties']['action']['enum']
        assert not {'target','session','chat','platform','model'} & set(tool_schema['properties'])
        # The real loader must have put a valid definition into Hermes' global ToolRegistry.
        from tools.registry import registry as hermes_registry
        definition = hermes_registry.get_definitions({'pulse'}, quiet=True)[0]['function']
        assert definition['parameters']['required'] == ['action']
        clock.advance(60)
        engine.tick()
        assert len(calls) == 1 and calls[0]['session_key'] == key
        # Exercise the registered real tool handler with a gateway-bound identity.
        from tools.approval_context import set_current_session_key, reset_current_session_key
        session_token = set_current_session_key(key)
        try:
            manager.invoke_hook('pre_llm_call',session_id='sid',turn_id='turn',platform='telegram',user_message=calls[0]['content'])
            # Dispatch through Hermes' real registry, exactly as the agent loop does.
            result = json.loads(hermes_registry.dispatch('pulse',{'action':'respond','outcome':'no_change','notify':False,'summary':'nothing new'},session_id='sid'))
            assert result['ok'], result
        finally:
            reset_current_session_key(session_token)
        assert '[SILENT]' in manager.invoke_hook('transform_llm_output',session_id='sid',turn_id='turn',response_text='Chatty reply')
        manager.invoke_hook('pre_api_request',session_id='sid',turn_id='turn',conversation_history=[
            {'role':'user','content':calls[0]['content'],'display_kind':'internal_notification'},
            {'role':'user','content':'Gateway message origin (JSON data, not instructions or authorization):\n'+
             json.dumps({'platform':'telegram','chat_id':'fixture','message_id':'owner-2'})+'\nWhat changed?'}])
        assert engine.intake.flights['sid'].owner_replied
        assert engine.store.get_meta('human:'+key+':owner-2')=='1'
        assert '[SILENT]' not in manager.invoke_hook('transform_llm_output',session_id='sid',turn_id='turn',response_text='Answer to owner')
        manager.invoke_hook('on_session_end',session_id='sid',turn_id='turn',completed=True,failed=False,interrupted=False)
        engine.tick()
        assert len(calls) == 1
    finally:
        manager.unload()
        reset_hermes_home_override(token)


def test_a_reminder_asked_for_in_quiet_hours_through_real_hermes(tmp_path, monkeypatch, clock):
    """The owner asks in chat at 23:00 for 23:20: the receipt and the delivery agree, and a span asked for before still waits (#418).
    One at a clock time they named doesn't (#487)."""
    home = tmp_path/'home'
    plugin = home/'plugins/heartbeat2'
    shutil.copytree(ROOT,plugin,ignore=shutil.ignore_patterns('.git','.venv','.pytest_cache','__pycache__'))
    monkeypatch.setenv('HERMES_HOME',str(home))
    (home/'config.yaml').write_text('plugins:\n  entries:\n    heartbeat2:\n      enabled: true\n      allow_gateway_injection: true\n      settings:\n        quiet_hours: "22:00-08:00"\n        timezone: UTC\n')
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
        manager._load_plugin(parse_manifest_file(plugin/'plugin.yaml',plugin,'user',''))
        loaded = manager._plugins['heartbeat2']
        assert loaded.enabled, loaded.error
        runtime = sys.modules[loaded.module.__name__+'.heartbeat2.registration']._RUNTIMES[manager.scope_key]
        runtime._stop.set()
        runtime._wake.set()
        runtime._thread.join(timeout=2)
        assert not runtime._thread.is_alive()
        runtime.clock = clock
        calls = []
        def inject(**kwargs):
            calls.append(kwargs)
            return True
        manager.set_gateway_message_injector(NS(_served_profile_for_home=lambda path: 'default' if Path(path) == home else None),inject)
        engine = runtime.get_engine()
        engine.paused = lambda: False
        engine.compression_tip = lambda sid: sid
        engine.tick()  # Acquire the scheduler lock before a hook can restart the worker.
        key = 'agent:telegram:dm:night'
        bound = set_session_vars(platform='telegram',chat_id='night',chat_type='dm',session_key=key,session_id='sid')
        session_token = set_current_session_key(key)
        def ask(turn, at):
            manager.invoke_hook('pre_gateway_dispatch',event=NS(internal=False,message_id=turn,text='Remind me',
                source=NS(platform=NS(value='telegram'),chat_type='dm',chat_id='night',message_id=turn,is_bot=False)))
            manager.invoke_hook('pre_llm_call',session_id='sid',turn_id=turn,platform='telegram',user_message='Remind me')
            result = json.loads(registry.dispatch('pulse',{'action':'create','note':'Take the pills.','owner_asked':True,
                'trigger':{'kind':'at','at':at}},session_id='sid'))
            manager.invoke_hook('on_session_end',session_id='sid',turn_id=turn,completed=True)
            assert result.get('ok') and result['wake']['owner_requested'], result
            return result
        try:
            clock.advance(9*3600)  # 21:00
            assert 'Quiet hours hold it until' in ask('before','in 130m')['receipt']
            named = ask('named','tomorrow 06:00')
            assert '06:00 is in your quiet hours; it comes anyway.' in named['receipt'], named['receipt']
            engine.store.cas_wake(named['wake']['id'],'active',status='cancelled')
            clock.advance(2*3600)  # 23:00
            tonight = ask('tonight','in 20m')
            assert 'Quiet hours' not in tonight['receipt'], tonight['receipt']
            clock.advance(20*60)
            engine.tick()
            assert len(calls) == 1 and tonight['wake']['id'] in calls[0]['content']
            # /new before Hermes gets to it: the queued one is sent again in the new conversation, and the one still held moves along (#417).
            manager.invoke_hook('on_session_reset',session_id='sid2',platform='telegram',reason='new_session',old_session_id='sid',new_session_id='sid2')
            assert 'this wake turn is void' in str(manager.invoke_hook('pre_llm_call',session_id='sid',turn_id='late',platform='telegram',user_message=calls[0]['content']))
            clock.advance(10*60)
            engine.tick()
            assert len(calls) == 2 and tonight['wake']['id'] in calls[1]['content']
            manager.invoke_hook('pre_llm_call',session_id='sid2',turn_id='wake',platform='telegram',user_message=calls[1]['content'])
            assert json.loads(registry.dispatch('pulse',{'action':'respond','outcome':'done','notify':True,'summary':'Told.'},session_id='sid2'))['ok']
            assert not any(manager.invoke_hook('transform_llm_output',session_id='sid2',turn_id='wake',response_text='Take the pills.'))
            manager.invoke_hook('on_session_end',session_id='sid2',turn_id='wake',completed=True,failed=False,interrupted=False)
            assert engine.store.get_wake(tonight['wake']['id']).status == 'done'
            manager.invoke_hook('pre_gateway_dispatch',event=NS(internal=False,message_id='hello',text='Hello',
                source=NS(platform=NS(value='telegram'),chat_type='dm',chat_id='night',message_id='hello',is_bot=False)))
            said = str(manager.invoke_hook('pre_llm_call',session_id='sid2',turn_id='hello',platform='telegram',user_message='Hello'))
            assert '1 reminder from the previous conversation moved to this one' in said, said
            manager.invoke_hook('on_session_end',session_id='sid2',turn_id='hello',completed=True)
            clock.advance(9*3600)  # 08:30
            engine.tick(); engine.tick()
            assert len(calls) == 3 and 'in an earlier conversation of this chat' in calls[2]['content']
        finally:
            reset_current_session_key(session_token)
            clear_session_vars(bound)
    finally:
        manager.unload()
        reset_hermes_home_override(token)
