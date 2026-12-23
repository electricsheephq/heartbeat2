"""Real Hermes ingress, slash policy, context scope and plugin handler on loopback-free fixtures."""
import asyncio
from functools import wraps
from inspect import signature
from pathlib import Path
from types import SimpleNamespace as NS

from test_real_loader import _load_hermes


def test_grant_on_real_telegram_slash_dispatch(tmp_path, monkeypatch, clock):
    home = tmp_path/'home'
    home.mkdir()
    monkeypatch.setenv('HERMES_HOME', str(home))
    monkeypatch.setenv('HOME', str(home))
    monkeypatch.setattr(Path, 'home', lambda: home)
    plugins = _load_hermes()
    from gateway.config import GatewayConfig, Platform, PlatformConfig
    from gateway.platforms.event import MessageEvent, MessageType
    from gateway.run import GatewayRunner
    from gateway.session import SessionSource
    from hermes_constants import set_hermes_home_override, reset_hermes_home_override
    from heartbeat2 import registration

    (home/'config.yaml').write_text('plugins:\n  entries:\n    heartbeat2:\n      allow_gateway_injection: true\n')
    token = set_hermes_home_override(home)
    manager = runtime = runner = None

    async def exercise():
        nonlocal manager, runtime, runner
        telegram = PlatformConfig(extra={'group_allow_admin_from':['61'], 'group_user_allowed_commands':['pulse']})
        runner = GatewayRunner(GatewayConfig(sessions_dir=home/'sessions', platforms={Platform.TELEGRAM:telegram}))
        manager = plugins.get_plugin_manager()
        manager._discovered = True
        ctx = plugins.PluginContext(
            plugins.PluginManifest(name='heartbeat2', key='heartbeat2', source='user'), manager)
        manager.set_gateway_message_injector(runner, lambda **kwargs: False)
        monkeypatch.setattr(registration.Runtime, 'start', lambda self: None)
        runtime = registration.register(ctx, clock=clock)
        engine = runtime.get_engine()
        # The platform has already admitted these synthetic senders. Slash access remains real.
        monkeypatch.setattr(runner, '_is_user_authorized_for_source', lambda source: True)
        monkeypatch.setattr(runner, '_admit_bot_message_for_source', lambda source: True)
        monkeypatch.setattr(runner, '_intake_adapter_for', lambda source: NS(_current_bot_username=lambda: 'ownbot'))
        shared = {'shared_session':True} if 'shared_session' in signature(SessionSource).parameters else {}

        def telegram_event(text='/pulse allow here', *, mid=101, user='61', thread='11', bot=False,
                           internal=False, adapted=None, chat_type='group'):
            source = SessionSource(Platform.TELEGRAM, '-10001234', chat_type=chat_type, thread_id=thread,
                                   user_id=user, message_id=str(mid), is_bot=bot, **shared)
            return MessageEvent(text=text if adapted is None else adapted, message_type=MessageType.COMMAND,
                                source=source, raw_message=None if internal else NS(text=text),
                                message_id=str(mid), internal=internal)

        async def send(*args, **kwargs):
            return await runner._handle_message(telegram_event(*args, **kwargs))

        assert 'Only the owner' in await send(user='62')
        assert engine.store.get_meta('grant:telegram:-10001234:11') is None
        telegram.extra['group_allow_admin_from'] = []
        assert 'group_allow_admin_from' in await send()
        telegram.extra['group_allow_admin_from'] = ['61']
        assert 'Only the owner' in await send(bot=True)
        assert not await send('/pulse@otherbot allow here')
        assert 'Use this in the group' in await send(chat_type='dm', thread=None)
        assert "couldn't check who sent this" in await send(internal=True)
        # A human event can be admitted without reaching the idle dispatcher.
        # A later internal event must not reuse that event's ingress evidence.
        assert await runner._hm_admit_event(telegram_event())
        assert "couldn't check who sent this" in await send(internal=True)
        assert engine.store.get_meta('grant:telegram:-10001234:11') is None
        if 'shared_session' in shared:
            from gateway.session_context import get_session_env
            read = ctx._manager._plugin_commands['pulse']['handler']
            contexts = []
            @wraps(read)
            def observe(args, **kwargs):
                contexts.append((bool(get_session_env('HERMES_SESSION_USER_ID')),
                                 bool(get_session_env('HERMES_SESSION_ACTOR_ID'))))
                return read(args, **kwargs)
            monkeypatch.setitem(ctx._manager._plugin_commands['pulse'], 'handler', observe)
        assert 'now on' in await send('/pulse@ownbot allow here',
                                      adapted='/pulse allow here' if shared else '/pulseallow here')
        if shared:
            assert contexts == [(False,True)]
        assert engine.store.get_meta('grant:telegram:-10001234:11')
        assert 'off in this chat' in await send('/pulse status',thread='12',mid=102)
        assert 'revoked here' in await send('/pulse revoke here',mid=103)
        assert 'predates' in await send(mid=101)
        assert engine.store.get_meta('grant:telegram:-10001234:11') is None

    try:
        asyncio.run(exercise())
    finally:
        if manager is not None:
            manager.clear_gateway_message_injector(runner)
            manager.unload()
        if runtime is not None:
            runtime.close()
        if runner is not None:
            runner._shutdown_executor()
        reset_hermes_home_override(token)
