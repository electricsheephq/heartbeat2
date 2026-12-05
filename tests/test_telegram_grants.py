"""Per-topic consent, dispatch and revoke boundaries without gateway I/O."""
import asyncio
from dataclasses import replace
import json
from pathlib import Path
import sys
import threading
from types import SimpleNamespace as NS

import pytest

from heartbeat2 import commands, registration, tool
from heartbeat2.model import Session, Wake
from heartbeat2.store import Store
from test_engine import engine

OFF = 'HeartBeat is off in this chat. The owner can allow it here with /pulse allow here.'
OWNER = 'Only the owner can allow HeartBeat here.'
GROUP = 'Use this in the group or topic you want to allow.'
CHAT = '-10001234'


class GrantRig:
    def __init__(self, engine, monkeypatch):
        self.engine = engine
        self.sender = '61'
        self.gating = True
        self.env = {}
        self.runtime = registration.Runtime(engine.ctx)
        self.runtime.inactive = lambda: ''
        self.runtime.get_engine = self.runtime._hook_engine = lambda *a: engine
        registration._register_surfaces(engine.ctx, self.runtime)
        self.handler = engine.ctx.commands['pulse']['handler']
        self.hook = engine.ctx.hooks['pre_gateway_dispatch'][0]
        self.gateway = NS(_intake_adapter_for=lambda source: NS(_current_bot_username=lambda: 'ownbot'))
        monkeypatch.setitem(sys.modules, 'gateway.slash_access', NS(
            policy_for_runner_source=lambda gateway, source: NS(
                enabled=self.gating, is_admin=lambda user: not self.gating or user == self.sender)))
        monkeypatch.setattr(commands, 'session_env', self.env_read)
        monkeypatch.setattr(tool, 'session_env', self.env_read)
        self.engine.tool.session_key_fn = lambda: self.env['KEY']

    def env_read(self, name):
        return self.env.get(name.removeprefix('HERMES_SESSION_'), '')

    def bind(self, thread='11', *, key=None, chat=CHAT, chat_type='group', platform='telegram', mid=10,
             sender='61', actor='', bound=None):
        self.env = dict(PLATFORM=platform, CHAT_ID=chat, CHAT_TYPE=chat_type, THREAD_ID=thread or '',
                        USER_ID=sender, ACTOR_ID=actor, MESSAGE_ID=str(mid), ID='sid',
                        KEY=key or f'agent:main:{platform}:{chat_type}:{chat}'+(f':{thread}' if thread else ''))
        self.env.update(bound or {})
        return self.env['KEY']

    async def dispatch(self, args='allow here', *, bot=False, internal=False, source_internal=False,
                       text=None, raw=None, control=True, ingress=True, kind='command', other_task=False,
                       source_values=None, live_source_values=None, **route):
        self.bind(**route)
        user = self.env['ACTOR_ID'] or self.env['USER_ID']
        source = NS(platform=NS(value=self.env['PLATFORM']), chat_id=self.env['CHAT_ID'],
                    chat_type=self.env['CHAT_TYPE'], thread_id=self.env['THREAD_ID'] or None,
                    user_id=user, message_id=self.env['MESSAGE_ID'], is_bot=bot,
                    internal=source_internal, chat_name='Fixture', chat_topic='Fixture topic')
        vars(source).update(source_values or {})
        raw = raw if raw is not None else f'/pulse {args}'
        event = NS(source=source, text=text or raw, raw_message=NS(text=raw), internal=internal,
                   message_type=NS(value=kind), allow_gateway_control=control, message_id=self.env['MESSAGE_ID'])
        event.get_command = lambda: event.text.split()[0].lstrip('/').split('@')[0]
        rewrite = self.hook(event=event, gateway=self.gateway) if ingress else None
        dispatched_args = args
        if rewrite:
            if rewrite['action']=='skip':
                return ''
            assert rewrite['text'].startswith(f'/pulse {args}')
            dispatched_args = rewrite['text'].partition(' ')[2]
        if live_source_values is None:
            reply = self.handler(dispatched_args)
        else:
            reply = self.handler(dispatched_args, source=NS(**(vars(source) | live_source_values)))
        if asyncio.iscoroutine(reply):
            return await (asyncio.create_task(reply) if other_task else reply)
        return reply

    def send(self, *args, **kwargs):
        return asyncio.run(self.dispatch(*args, **kwargs))

    def status(self, thread='11', **route):
        self.bind(thread, **route)
        return self.handler('status')

    def wake(self, *, kind='at', **updates):
        e = self.engine
        session = e.store.get_session(self.env['KEY'])
        fields = dict(platform=session.platform, chat_type=session.chat_type, chat_id=session.chat_id,
                      armed_session_id='sid', next_due_at=e.clock.now())
        if hasattr(session,'thread_id'):
            fields['thread_id'] = session.thread_id
        fields.update(updates)
        return e.store.create_wake(Wake(session.session_key, 'Fixture wake', kind, **fields))

    def arm(self, trigger=None):
        return self.engine.tool.handle({'action':'create', 'note':'Fixture wake',
                                        'trigger':trigger or {'kind':'at', 'at':'in 5m'}}, session_id='sid')

    def metadata(self):
        return dict(self.engine.store.connection.execute(
            "SELECT key,value FROM meta WHERE key LIKE 'grant:%' OR key LIKE 'grant_revoked:%'"))


@pytest.fixture
def rig(engine, monkeypatch):
    return GrantRig(engine, monkeypatch)


@pytest.mark.parametrize('overrides,answer', [
    ({'sender':'62'}, OWNER),
    ({'sender':''}, OWNER),
    ({'sender':'62','actor':'63'}, OWNER),
    ({'bot':True}, OWNER),
    ({'internal':True}, OWNER),
    ({'source_internal':True}, OWNER),
    ({'ingress':False}, OWNER),
    ({'control':False}, OWNER),
    ({'kind':'text'}, OWNER),
    ({'other_task':True}, OWNER),
    ({'mid':'not-a-message-id'}, OWNER),
    ({'chat_type':'dm'}, GROUP),
    ({'platform':'desktop','chat_type':'dm'}, GROUP),
    ({'platform':'discord'}, GROUP),
    ({'raw':'/pulse@otherbot allow here'}, ''),
    ({'raw':'ordinary text'}, OWNER),
    ({'raw':'/pulse@ownbot allow here','text':'/other allow here'}, OWNER),
    ({'source_values':{'thread_id':'12'}}, OWNER),
    ({'source_values':{'message_id':'999'}}, OWNER),
    ({'live_source_values':{'chat_id':'different'}}, OWNER),
    ({'live_source_values':{'internal':True}}, OWNER),
])
def test_owner_proof_refuses_without_writing(rig, overrides, answer):
    assert rig.send(**overrides) == answer
    assert rig.metadata() == {}


def test_gating_off_even_when_hermes_is_admin_returns_true(rig):
    rig.gating = False
    assert rig.send() == OWNER + " In Hermes, add the owner's Telegram id to group_allow_admin_from."
    assert rig.metadata() == {}


def test_actor_id_wins_and_own_suffix_is_recovered(rig):
    assert 'now on' in rig.send(sender='', actor='61', raw='/pulse@OwnBot allow here', text='/pulseallow here')
    grant, = rig.metadata().values()
    assert json.loads(grant) == {'at':rig.engine.clock.now(), 'by':'group_admin',
                                 'title':'Fixture', 'topic':'Fixture topic'}


def test_exact_topic_scope_at_creation_dispatch_and_own_time(rig):
    e = rig.engine
    e.policy = replace(e.policy, own_time_hours=4)
    assert 'now on' in rig.send()
    assert 'HeartBeat 2.0:' in rig.status()
    assert rig.arm()['ok']
    wa = rig.wake()
    oa = e.store.add_occurrence(wa.id, 'due-a')
    assert oa
    assert e.gate(wa, e.store.get_occurrence(wa.id, 'due-a'), e.store.get_session(wa.session_key))[0] == ''
    assert rig.handler('owntime on').startswith('Own time: on')
    assert e.own_time_refusal(e.store.get_session(wa.session_key), wa.session_key) == ''
    assert rig.status('12') == OFF
    assert rig.arm()['error'] == 'dm_only'
    assert '/pulse allow here' in rig.arm()['detail']
    wb = rig.wake()
    e.store.add_occurrence(wb.id, 'due-b')
    sb = e.store.get_session(wb.session_key)
    assert e.gate(wb, e.store.get_occurrence(wb.id, 'due-b'), sb)[0] == 'dm_only'
    assert e.own_time_refusal(sb, sb.session_key) == 'dm_only'
    assert rig.handler('owntime on') == OFF
    assert rig.status(None, chat_type='dm', chat='direct').count('Telegram group grants: 1') == 1
    assert CHAT not in rig.handler('status')


def test_unthreaded_members_general_and_legacy_routes(rig):
    e = rig.engine
    assert 'now on' in rig.send(thread=None)
    for participant in ('61', '62', '63'):
        key = f'agent:main:telegram:group:{CHAT}:{participant}'
        assert 'HeartBeat 2.0:' in rig.status(None, key=key)
        assert e.store.get_session(key).thread_id == ''
        assert rig.arm()['ok']
    assert rig.status('1') == OFF
    assert 'now on' in rig.send(thread='1')
    assert 'HeartBeat 2.0:' in rig.status('1')
    assert f'grant:telegram:{CHAT}:1' in rig.metadata()
    legacy = Session('old-key', 'telegram', 'group', CHAT, 'sid')
    e.store.upsert_session(legacy)
    assert e.store.get_session(legacy.session_key).thread_id is None
    assert not e.session_can_receive(legacy)


def test_armed_destination_survives_reopen_and_refuses_other_granted_topic(rig):
    e = rig.engine
    assert 'now on' in rig.send()
    rig.status()
    armed = rig.arm()['wake']
    assert 'now on' in rig.send(thread='12')
    key = armed['session_key']
    assert e.store.cas_session(key, {'thread_id':'11'}, thread_id='12')
    with Store(e.store.path, e.clock) as reopened:
        wake = reopened.get_wake(armed['id'])
        current = reopened.get_session(key)
        assert (wake.thread_id,current.thread_id) == ('11','12')
        reopened.add_occurrence(wake.id,'due')
        assert e.gate(wake,reopened.get_occurrence(wake.id,'due'),current)[0] == 'destination_changed'


def test_receipt_and_redelivery_after_revoke(rig):
    rig.engine.ctx.allowed = False
    receipt = rig.send(mid=100)
    for text in ('only here', 'arm wakes and watchers', 'paid keep-warm', 'owner here', '/pulse off',
                 'sender\'s own items', 'main chat', 'Wakes stay off until gateway injection is turned on'):
        assert text in receipt
    grant = rig.metadata()
    rig.engine.clock.advance(1)
    assert 'already allowed' in rig.send(mid=100)
    assert rig.metadata() == grant
    assert rig.send('revoke here', mid=110, sender='62') == OWNER
    assert rig.metadata() == grant
    assert 'revoked here' in rig.send('revoke here', mid=110)
    assert 'predates' in rig.send(mid=100)
    assert 'predates' in rig.send(mid=110)
    assert rig.status() == OFF
    assert tuple(rig.metadata()) == (f'grant_revoked:telegram:{CHAT}:11',)
    assert 'now on' in rig.send(mid=111)


@pytest.mark.parametrize('kind', ['message_edited','reaction'])
@pytest.mark.parametrize('thread,per_person', [('1',False), ('11',False), (None,True)])
def test_unroutable_event_watchers_are_refused_at_arm(rig, kind, thread, per_person):
    rig.engine.policy = replace(rig.engine.policy, dm_only=False)
    key = f'agent:main:telegram:group:{CHAT}:61' if per_person else None
    rig.status(thread,key=key)
    assert 'shared Telegram session' in rig.arm({'kind':kind})['detail']
    assert not rig.engine.store.list_wakes()


def test_shared_unthreaded_event_watcher_can_arm(rig):
    assert 'now on' in rig.send(thread=None)
    rig.status(None)
    assert rig.arm({'kind':'reaction'})['ok']


def test_revoke_clears_opt_ins_pending_work_and_event_watcher(rig):
    e = rig.engine
    e.policy = replace(e.policy, own_time_hours=4)
    assert 'now on' in rig.send()
    rig.status()
    key = rig.env['KEY']
    e.intake.human(key, 'telegram', {'chat_type':'group','chat_id':CHAT,'thread_id':'11'})
    assert rig.handler('owntime on').startswith('Own time: on')
    assert rig.handler('warm on').startswith('Keep-warm is on')
    e.own_time()
    watch = rig.wake(kind='kanban_completed')
    e.store.add_occurrence(watch.id,'before')
    assert 'Cancelled 1 pending' in rig.send('revoke here', mid=20)
    assert e.store.get_occurrence(watch.id,'before').state == 'superseded'
    e.store.add_event('kanban_completed','after',{},session_key=key)
    e.events()
    assert len(e.store.list_occurrences(watch.id)) == 1
    assert 'now on' in rig.send(mid=21)
    assert 'off' in rig.handler('owntime')
    assert 'off' in rig.handler('warm')
    assert all(w.status=='cancelled' for w in e.store.list_wakes(key) if w.trigger_json.get('builtin'))


@pytest.mark.parametrize('revoke', [False, True])
def test_idle_probes_stop_under_dm_only(rig, revoke):
    e = rig.engine
    if revoke:
        assert 'now on' in rig.send()
    else:
        e.policy = replace(e.policy, dm_only=False)
    rig.status()
    wake = rig.wake(kind='file', trigger_json={'check_every':60})
    if revoke:
        rig.send('revoke here',mid=20)
    else:
        e.policy = replace(e.policy, dm_only=True)
    calls = []
    e.probe_runner = lambda wake: calls.append(wake.id) or {'fire':True}
    e.probes()
    assert calls == []
    assert e.store.list_occurrences(wake.id) == []


def test_probe_result_rechecks_dm_only_without_a_revoke_receipt(rig):
    e = rig.engine
    e.policy = replace(e.policy, dm_only=False)
    rig.status()
    wake = rig.wake(kind='file', trigger_json={'check_every':60})

    def check(_):
        e.policy = replace(e.policy, dm_only=True)
        return {'fire':True}

    e.probe_runner = check
    e.probes()
    assert e.store.list_occurrences(wake.id) == []


@pytest.mark.parametrize('regrant', [False, True])
def test_revoke_skips_waiting_probes_and_drops_started_results(rig, regrant):
    e = rig.engine
    assert 'now on' in rig.send()
    rig.status()
    wakes = [rig.wake(kind='file', trigger_json={'check_every':60},
                      next_due_at=e.clock.now()-5+n) for n in range(5)]
    assert 'now on' in rig.send(thread='12')
    rig.status('12')
    sibling = rig.wake(kind='file', trigger_json={'check_every':60})
    calls = []
    lock = threading.Lock()
    started, release = threading.Event(), threading.Event()

    def check(wake):
        with lock:
            calls.append(wake.id)
            if len(calls)==4:
                started.set()
        if wake.id!=sibling.id:
            assert release.wait(5)
        return {'fire':True,'identity':wake.id}

    e.probe_runner = check
    worker = threading.Thread(target=e.probes)
    worker.start()
    try:
        assert started.wait(5)
        assert 'revoked here' in rig.send('revoke here',mid=20)
        if regrant:
            assert 'now on' in rig.send(mid=21)
    finally:
        release.set()
        worker.join(timeout=5)
    assert not worker.is_alive()
    assert set(calls)=={w.id for w in wakes[:4]}|{sibling.id}
    assert all(not e.store.list_occurrences(w.id) for w in wakes)
    assert len(e.store.list_occurrences(sibling.id))==1


@pytest.mark.parametrize('already_started',[False,True])
def test_revoke_turn_cutoffs_and_child_arm(rig, already_started):
    e = rig.engine
    assert 'now on' in rig.send()
    rig.status()
    wake=rig.wake()
    e.store.add_occurrence(wake.id,'due')
    e.dispatch_pending()
    assert e.store.get_occurrence(wake.id,'due').state=='claimed'
    message,key=e.ctx.calls[-1]

    def model_entry():
        e.intake.pre_llm_call(session_id='sid',turn_id='turn',user_message=message,platform='telegram')

    if already_started:
        model_entry()
        assert e.store.get_occurrence(wake.id,'due').state=='started'
        reply=e.tool.handle({'action':'respond','outcome':'progress','notify':True,'summary':'Fixture output'},
                            session_id='sid')
        assert reply['ok']
    receipt=rig.send('revoke here',mid=20)
    assert 'already-started reply may finish' in receipt
    assert f'fenced {int(not already_started)} queued' in receipt
    if not already_started:
        model_entry()
    text=e.intake.transform_llm_output(response_text='Fixture output',session_id='sid',turn_id='turn')
    assert text== (None if already_started else '[SILENT]')
    assert rig.arm()['error']=='dm_only'
    assert len(e.store.list_wakes(key))==1


def test_tool_has_no_grant_action(rig):
    assert not {'allow', 'grant', 'revoke'} & set(tool.PARAMETERS['properties']['action']['enum'])
    source = Path(tool.__file__).read_text()
    assert 'grant:' not in source and 'grant_revoked:' not in source
    for action in ('allow','grant','revoke'):
        rig.bind()
        assert rig.engine.tool.handle({'action':action})['error']=='unknown_action'
    assert rig.metadata()=={}
