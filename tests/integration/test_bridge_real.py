"""Real Hermes slash admission, hook collection and session DB channel per pin."""
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from test_real_loader import _load_hermes

TITLE = 'Synthetic bridge canary title'
STOP = 'Synthetic bridge canary keep'


class _SidecarRecorder:
    """Observes Hermes's own api_content backfill for the turn's user row.

    Newer Hermes keeps that setter off the plugin-facing SessionDB, so it is
    forwarded only where the pin still offers it there.
    """

    def __init__(self, db):
        self._db, self.stamps = db, []
        self.forwards = callable(getattr(db, 'set_message_api_content', None))

    def __getattr__(self, name):
        return getattr(self._db, name)

    def set_message_api_content(self, session_id, row_id, content, api_content):
        self.stamps.append((row_id, content, api_content))
        return self._db.set_message_api_content(session_id, row_id, content, api_content) if self.forwards else True


def test_private_dm_and_span_bridge_persist_only_in_string_sidecar(tmp_path, monkeypatch, clock):
    home = tmp_path / 'home'
    home.mkdir()
    monkeypatch.setenv('HERMES_HOME', str(home))
    monkeypatch.setenv('HOME', str(home))
    monkeypatch.setattr(Path, 'home', lambda: home)
    (home / 'config.yaml').write_text('''plugins:
  entries:
    heartbeat2:
      allow_gateway_injection: true
      settings:
        own_time_hours: 2
        quiet_hours: ''
        timezone: UTC
''')
    plugins = _load_hermes()
    from agent.session_persistence import _durable_content
    from agent.turn_context import (_append_multimodal_context, _collect_pre_llm_call_context,
                                    _stamp_api_content_sidecar)
    from gateway.config import GatewayConfig, Platform, PlatformConfig
    from gateway.platforms.event import MessageEvent, MessageType
    from gateway.run import GatewayRunner
    from gateway.session import SessionSource
    from gateway.session_context import clear_session_vars, set_session_vars
    from heartbeat2 import registration
    from hermes_constants import reset_hermes_home_override, set_hermes_home_override
    from hermes_state import SessionDB
    from tools.approval_context import reset_current_session_key, set_current_session_key
    from tools.registry import registry

    token = set_hermes_home_override(home)
    manager = runtime = runner = db = None
    try:
        extra = {'allow_admin_from': ['61'], 'group_allow_admin_from': ['62'],
                 'user_allowed_commands': ['pulse']}
        transport = PlatformConfig(extra=extra)
        runner = GatewayRunner(GatewayConfig(sessions_dir=home/'sessions',
                                              platforms={Platform.TELEGRAM: transport}))
        monkeypatch.setattr(runner, '_is_user_authorized_for_source', lambda source: True)
        monkeypatch.setattr(runner, '_admit_bot_message_for_source', lambda source: True)
        manager = plugins.get_plugin_manager()
        manager._discovered = True
        ctx = plugins.PluginContext(
            plugins.PluginManifest(name='heartbeat2', key='heartbeat2', source='user'), manager)
        calls = []

        def inject(**kwargs):
            calls.append(kwargs)
            return True

        manager.set_gateway_message_injector(runner, inject)
        monkeypatch.setattr(registration.Runtime, 'start', lambda self: None)
        runtime = registration.register(ctx, clock=clock)
        engine = runtime.get_engine()
        engine.paused = lambda: False
        engine.compression_tip = lambda sid: sid
        engine.jitter = lambda: 0

        def source(user, mid):
            return SessionSource(Platform.TELEGRAM, '61', chat_type='dm', user_id=user, message_id=str(mid))

        async def send(user, mid, args='private here'):
            text = '/pulse ' + args
            return await runner._handle_message(MessageEvent(text=text, message_type=MessageType.COMMAND,
                                                source=source(user, mid), raw_message=NS(text=text),
                                                message_id=str(mid)))

        async def command_checks():
            # User 62 may run /pulse and is a group admin. An enabled DM list
            # takes precedence, so their group membership grants no DM ownership.
            before = engine.store.connection.total_changes
            assert 'Only the owner' in await send('62', 101)
            assert engine.store.connection.total_changes == before
            assert 'who reads' in await send('61', 102)
            assert 'off here' in await send('61', 103, 'private off here')
            transport.extra['allow_admin_from'] = []
            assert 'who reads' in await send('62', 104)
            assert 'off here' in await send('62', 105, 'private off here')
            transport.extra['group_allow_admin_from'] = []
            before = engine.store.connection.total_changes
            assert 'Only the owner' in await send('62', 106)
            assert engine.store.connection.total_changes == before
            transport.extra['allow_admin_from'] = ['61']
            assert 'who reads' in await send('61', 107)

        asyncio.run(command_checks())
        key, sid = runner._session_key_for_source(source('61', 107)), 'bridge-fixture'
        assert engine.store.get_meta('private_chat:' + key) == '1'
        db = SessionDB(db_path=home/'state.db')
        db.create_session(sid, 'telegram')
        recorder = _SidecarRecorder(db)
        agent = NS(session_id=sid, model='fixture-model', platform='telegram', _session_db=recorder)
        bound = set_session_vars(platform='telegram', chat_id='61', chat_type='dm', session_key=key, session_id=sid)
        session_token = set_current_session_key(key)
        try:
            engine.tick()
            manager.invoke_hook('pre_gateway_dispatch', event=NS(
                internal=False, message_id='108', text='Take some time', source=source('61', 108)))
            manager.invoke_hook('pre_llm_call', session_id=sid, turn_id='owner', platform='telegram',
                                user_message='Take some time')
            engine.tick()
            receipt = json.loads(registry.dispatch('pulse', {'action': 'span', 'turns': 2}, session_id=sid))
            assert receipt.get('ok'), receipt
            manager.invoke_hook('on_session_end', session_id=sid, turn_id='owner', completed=True)
            thread_id = engine.store.bridge_set(TITLE, None, STOP)
            for index, multimodal in enumerate((False, True), 1):
                turn_id = f'span-turn-{index}'
                engine.tick()
                assert len(calls) == index and calls[-1]['session_key'] == key
                wake_text = calls[-1]['content']
                assert TITLE not in wake_text and STOP not in wake_text
                content = ([{'type': 'text', 'text': wake_text},
                            {'type': 'image_url', 'image_url': {'url': 'data:image/png;base64,fixture'}}]
                           if multimodal else wake_text)
                # Hermes may already have saved the user row before running
                # the hook. Exercise the real DB-backfill path for both shapes.
                rowid = db.append_message(sid, 'user', _durable_content(content))
                row = {'role': 'user', 'content': content, '_row_id': rowid,
                       'display_kind': 'internal_notification'}
                injected = _collect_pre_llm_call_context(
                    agent, effective_task_id='fixture', turn_id=turn_id, original_user_message=wake_text,
                    messages=[row], conversation_history=[])
                wake, = engine.store.list_wakes(key)
                occurrence = engine.store.get_occurrence(wake.id, f"span:{receipt['span_id']}:{index}")
                assert occurrence.state == 'started'
                assert engine.store.span_get(receipt['span_id']).thread_id == thread_id
                if multimodal:
                    _append_multimodal_context(agent, row, '', injected, preflight_compressed=False)
                    assert injected == '' and len(row['content']) == 2
                else:
                    _stamp_api_content_sidecar(agent, [row], 0, '', injected, preflight_compressed=False)
                    assert TITLE in injected and STOP in injected
                saved = db.get_messages(sid)[-1]
                stamps = [stamp for stamp in recorder.stamps if stamp[0] == rowid]
                for canary in (TITLE, STOP):
                    assert canary not in saved['content']
                    assert canary not in json.dumps(row['content'])
                    if not multimodal:
                        # Hermes's own sidecar write: the durable copy stays clean, the API copy carries it.
                        (_, durable, api_copy), = stamps
                        assert canary not in json.dumps(durable) and canary in api_copy
                        assert canary in row['api_content']
                        if recorder.forwards:
                            assert canary in saved['api_content']
                if multimodal:
                    assert not stamps and 'api_content' not in row
                    assert not saved.get('api_content')
                verdict = json.loads(registry.dispatch('pulse', {'action': 'respond', 'outcome': 'no_change',
                                                                  'notify': False}, session_id=sid))
                assert verdict['ok']
                manager.invoke_hook('on_session_end', session_id=sid, turn_id=turn_id, completed=True)
                assert engine.store.get_occurrence(wake.id, occurrence.dedupe_key).state == 'done'
                clock.advance(900)
        finally:
            reset_current_session_key(session_token)
            clear_session_vars(bound)
    finally:
        if db is not None:
            db.close()
        if manager is not None:
            manager.clear_gateway_message_injector(runner)
            manager.unload()
        if runtime is not None:
            runtime.close()
        if runner is not None:
            runner._shutdown_executor()
        reset_hermes_home_override(token)


@pytest.mark.parametrize('case', ['string', 'list', 'spill-limit', 'infinite-spill-limit'])
def test_postcard_is_model_only_through_real_hermes(tmp_path, monkeypatch, clock, case):
    home = tmp_path / 'home'
    home.mkdir()
    monkeypatch.setenv('HERMES_HOME', str(home))
    monkeypatch.setenv('HOME', str(home))
    monkeypatch.setattr(Path, 'home', lambda: home)
    max_chars = {'spill-limit': '2000', 'infinite-spill-limit': '.inf'}.get(case)
    spill_config = f'hooks:\n  output_spill:\n    max_chars: {max_chars}\n' if max_chars else ''
    (home / 'config.yaml').write_text(spill_config + '''plugins:
  entries:
    heartbeat2:
      allow_gateway_injection: true
      settings:
        quiet_hours: ''
        timezone: UTC
''')
    plugins = _load_hermes()
    from agent.session_persistence import _durable_content
    from agent.turn_context import (
        _append_multimodal_context, _collect_pre_llm_call_context, _stamp_api_content_sidecar,
    )
    from gateway.config import Platform
    from gateway.session import SessionSource
    from gateway.session_context import clear_session_vars, set_session_vars
    from heartbeat2 import registration
    from hermes_constants import reset_hermes_home_override, set_hermes_home_override
    from hermes_state import SessionDB
    from tools.approval_context import reset_current_session_key, set_current_session_key

    token = set_hermes_home_override(home)
    manager = runtime = db = None
    sid, key = 'postcard-fixture', 'agent:telegram:dm:61'
    card, text = 'Synthetic postcard canary', 'A plain owner message'
    texts = [char * 900 for char in 'ABC'] if case == 'spill-limit' else [card]
    content = ([{'type': 'text', 'text': text},
                {'type': 'image_url', 'image_url': {'url': 'data:image/png;base64,fixture'}}]
               if case == 'list' else text)
    runner = NS(_served_profile_for_home=lambda path: 'fixture' if Path(path) == home else None)
    try:
        manager = plugins.get_plugin_manager()
        manager._discovered = True
        ctx = plugins.PluginContext(
            plugins.PluginManifest(name='heartbeat2', key='heartbeat2', source='user'), manager)
        manager.set_gateway_message_injector(runner, lambda **kwargs: True)
        monkeypatch.setattr(registration.Runtime, 'start', lambda self: None)
        runtime = registration.register(ctx, clock=clock)
        engine = runtime.get_engine()
        engine.paused = lambda: False
        engine.compression_tip = lambda sid: sid
        source = SessionSource(Platform.TELEGRAM, '61', chat_type='dm', user_id='61', message_id='201')
        db = SessionDB(db_path=home / 'state.db')
        db.create_session(sid, 'telegram')
        recorder = _SidecarRecorder(db)
        agent = NS(session_id=sid, model='fixture-model', platform='telegram', _session_db=recorder)
        bound = set_session_vars(platform='telegram', chat_id='61', chat_type='dm', session_key=key, session_id=sid)
        session_token = set_current_session_key(key)
        try:
            manager.invoke_hook('pre_gateway_dispatch', event=NS(
                internal=False, message_id='201', text=text, source=source))
            s = engine.store
            s.set_meta('private_chat:' + key, '1')
            ids = [s.postcard_insert(key, [body], state='tucked', source='own_time')['id'] for body in texts]
            engine.tick()
            # The fixture replaces the background loop with explicit ticks.
            monkeypatch.setattr(engine, 'needs_restart', engine._needs_restart)
            durable_content = _durable_content(content)
            rowid = db.append_message(sid, 'user', durable_content)
            row = {'role': 'user', 'content': content, '_row_id': rowid}
            injected = _collect_pre_llm_call_context(
                agent, effective_task_id='fixture', turn_id='owner', original_user_message=text,
                messages=[row], conversation_history=[])
            if case == 'infinite-spill-limit':
                from heartbeat2.bridge import hook_context_limit

                assert card in injected
                assert hook_context_limit() == 10_000
            if case == 'list':
                _append_multimodal_context(agent, row, '', injected, preflight_compressed=False)
                saved = db.get_messages(sid)[-1]
                assert saved['content'] == durable_content
                assert row['content'] == content and len(row['content']) == 2
                assert card not in (json.dumps(row['content']) + injected)
                assert not recorder.stamps and 'api_content' not in row and not saved.get('api_content')
                assert not s.postcard_batch(sid)
                assert s.connection.execute('SELECT state,reserved_by FROM postcards').fetchone()[:] == ('tucked', None)
                return

            _stamp_api_content_sidecar(agent, [row], 0, '', injected, preflight_compressed=False)
            saved = db.get_messages(sid)[-1]
            assert saved['content'] == row['content'] == text
            (_, durable, api_copy), = [stamp for stamp in recorder.stamps if stamp[0] == rowid]
            assert durable == text and api_copy == row['api_content']
            delivered = 2 if case == 'spill-limit' else 1
            if case == 'spill-limit':
                from tools.hook_output_spill import get_spill_config
                assert get_spill_config()['max_chars'] == 2000
                assert not list((home / 'hook_outputs').rglob('*.txt'))
                assert texts[2] not in api_copy
            assert s.postcard_batch(sid)['ids'] == ids[:delivered]
            assert all(body in api_copy for body in texts[:delivered])
            if recorder.forwards:
                assert saved['api_content'] == api_copy
            manager.invoke_hook('pre_api_request', session_id=sid, turn_id='owner', platform='telegram')
            manager.invoke_hook('on_session_end', session_id=sid, turn_id='owner', completed=True)
            states = [row[0] for row in s.connection.execute('SELECT state FROM postcards ORDER BY rowid')]
            assert states == ['shown'] * delivered + ['tucked'] * (len(texts) - delivered)
        finally:
            reset_current_session_key(session_token)
            clear_session_vars(bound)
    finally:
        if db is not None:
            db.close()
        if manager is not None:
            manager.clear_gateway_message_injector(runner)
            manager.unload()
        if runtime is not None:
            runtime.close()
        reset_hermes_home_override(token)
