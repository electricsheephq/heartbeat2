"""Per-topic consent, dispatch and revoke boundaries without gateway I/O."""
import ast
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
UNSEEN = "I couldn't check who sent this, so nothing changed. If I'm in the middle of a reply, send it again once I'm done."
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

    async def dispatch(self, args='allow here', *, bot=False, internal=False, use_rewrite=True,
                       text=None, raw=None, control=True, ingress=True, kind='command', other_task=False,
                       source_values=None, live_source_values=None, timestamp=None, **route):
        self.bind(**route)
        user = self.env['ACTOR_ID'] or self.env['USER_ID']
        source = NS(platform=NS(value=self.env['PLATFORM']), chat_id=self.env['CHAT_ID'],
                    chat_type=self.env['CHAT_TYPE'], thread_id=self.env['THREAD_ID'] or None,
                    user_id=user, message_id=self.env['MESSAGE_ID'], is_bot=bot,
                    chat_name='Fixture', chat_topic='Fixture topic')
        vars(source).update(source_values or {})
        raw = raw if raw is not None else f'/pulse {args}'
        event = NS(source=source, text=text or raw, raw_message=NS(text=raw), internal=internal,
                   message_type=NS(value=kind), allow_gateway_control=control, message_id=self.env['MESSAGE_ID'],
                   timestamp=timestamp)
        event.get_command = lambda: event.text.split()[0].lstrip('/').split('@')[0]
        rewrite = self.hook(event=event, gateway=self.gateway) if ingress else None
        dispatched_args = args
        if rewrite:
            if rewrite['action']=='skip':
                return ''
            assert rewrite['text'].startswith(f'/pulse {args}')
            if use_rewrite:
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
    ({'internal':True}, UNSEEN),
    ({'ingress':False}, UNSEEN),
    ({'use_rewrite':False}, UNSEEN),
    ({'control':False}, UNSEEN),
    ({'kind':'text'}, UNSEEN),
    ({'other_task':True}, UNSEEN),
    ({'mid':'not-a-message-id'}, OWNER),
    ({'chat_type':'dm'}, GROUP),
    ({'platform':'desktop','chat_type':'dm'}, GROUP),
    ({'platform':'discord'}, GROUP),
    ({'raw':'/pulse@otherbot allow here'}, ''),
    ({'raw':'ordinary text'}, UNSEEN),
    ({'raw':'/pulse@ownbot allow here','text':'/other allow here'}, UNSEEN),
    ({'source_values':{'thread_id':'12'}}, OWNER),
    ({'source_values':{'message_id':'999'}}, OWNER),
    ({'live_source_values':{'chat_id':'different'}}, OWNER),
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


@pytest.mark.parametrize('observe_with', ['message', 'command'])
def test_first_thread_observation_backfills_only_unknown_wakes_in_session(rig, observe_with):
    e = rig.engine
    assert 'now on' in rig.send()
    key = rig.env['KEY']
    e.store.upsert_session(Session(key, 'telegram', 'group', CHAT, 'sid'))
    legacy = rig.wake(thread_id=None)
    builtin = rig.wake(id='owntime_fixture', kind='self', thread_id='none-observed',
                       trigger_json={'builtin':True, 'own_time':True})
    known = rig.wake(thread_id='12')
    sibling = replace(legacy, id='sibling_fixture', session_key=key+'2')
    e.store.create_wake(sibling)
    if observe_with == 'message':
        e.intake.human(key, 'telegram', {'chat_type':'group', 'chat_id':CHAT, 'thread_id':'11'})
    else:
        rig.status()
    assert e.store.get_session(key).thread_id == '11'
    assert e.store.get_wake(legacy.id).thread_id == '11'
    assert e.store.get_wake(builtin.id).thread_id == '11'
    assert e.store.get_wake(known.id).thread_id == '12'
    assert e.store.get_wake(sibling.id).thread_id is None


@pytest.mark.parametrize('old_revoke', [False, True])
def test_dm_only_off_first_status_preserves_in_flight_file_probe(rig, tmp_path, old_revoke):
    e = rig.engine
    e.policy = replace(e.policy, dm_only=False)
    if old_revoke:
        assert 'already off' in rig.send('revoke here')
        e.clock.advance(1)
    key = rig.bind()
    e.store.upsert_session(Session(key, 'telegram', 'group', CHAT, 'sid'))
    path = tmp_path / 'watched.txt'
    path.write_text('before\n')
    wake = rig.wake(kind='file', trigger_json={'path':str(path), 'check_every':60})
    baseline = e.probe_runner(wake)['state']
    assert e.store.cas_wake(wake.id, 'active', expected_version=wake.version, probe_state_json=baseline)
    path.write_text('after\n')
    started, release = threading.Event(), threading.Event()
    probe_runner = e.probe_runner

    def check(wake):
        started.set()
        if not release.wait(5):
            return {'error':'fixture timed out'}
        return probe_runner(wake)

    e.probe_runner = check
    worker = threading.Thread(target=e.probes)
    worker.start()
    try:
        assert started.wait(5)
        before_status = e.store.get_wake(wake.id)
        assert 'HeartBeat 2.0:' in rig.status()
        after_status = e.store.get_wake(wake.id)
        assert e.store.get_session(key).thread_id == '11'
    finally:
        release.set()
        worker.join(timeout=5)

    assert not worker.is_alive()
    current = e.store.get_wake(wake.id)
    assert (current.checks, len(e.store.list_occurrences(wake.id))) == (1, 1)
    assert after_status == before_status
    assert current.thread_id is None


def test_old_revoke_does_not_skip_probe_when_thread_observed_before_worker_start(rig, monkeypatch):
    e = rig.engine
    e.policy = replace(e.policy, dm_only=False)
    assert 'already off' in rig.send('revoke here')
    e.clock.advance(1)
    key = rig.env['KEY']
    assert e.store.upsert_session(Session(key, 'telegram', 'group', CHAT, 'sid'))
    wake = rig.wake(kind='file', trigger_json={'check_every':60})
    start_probe = e._start_probe

    def observe_then_start(job):
        assert 'HeartBeat 2.0:' in rig.status()
        assert e.store.get_session(key).thread_id == '11'
        return start_probe(job)

    monkeypatch.setattr(e, '_start_probe', observe_then_start)
    e.probe_runner = lambda _: {'fire':True}
    e.probes()
    assert (e.store.get_wake(wake.id).checks, len(e.store.list_occurrences(wake.id))) == (1, 1)


def test_dm_only_off_human_intake_leaves_legacy_wake_unchanged(rig):
    e = rig.engine
    e.policy = replace(e.policy, dm_only=False)
    key = rig.bind()
    assert e.store.upsert_session(Session(key, 'telegram', 'group', CHAT, 'sid'))
    wake = rig.wake(thread_id=None)

    e.intake.human(key, 'telegram', {'chat_type':'group', 'chat_id':CHAT, 'thread_id':'11'})

    assert e.store.get_session(key).thread_id == '11'
    current = e.store.get_wake(wake.id)
    assert (current.version, current.thread_id) == (wake.version, None)


def test_thread_backfill_leaves_same_key_wake_in_another_chat_unchanged(rig):
    e = rig.engine
    key = rig.bind()
    assert e.store.upsert_session(Session(key, 'telegram', 'group', CHAT, 'sid'))
    local = rig.wake(thread_id=None)
    foreign = rig.wake(chat_id='other', thread_id='none-observed')

    e.intake.human(key, 'telegram', {'chat_type':'group', 'chat_id':CHAT, 'thread_id':'11'})

    assert e.store.get_wake(local.id).thread_id == '11'
    assert e.store.get_wake(foreign.id) == foreign


@pytest.mark.parametrize('thread', [None, '11'], ids=['unthreaded', 'topic'])
@pytest.mark.parametrize('grant_while_off', [False, True], ids=['grant-while-on', 'grant-while-off'])
def test_grant_backfills_observed_scope_before_one_shot_dispatch(rig, thread, grant_while_off):
    e = rig.engine
    e.policy = replace(e.policy, dm_only=False)
    route = {'thread':thread}
    if thread is None:
        route['key'] = f'agent:main:telegram:group:{CHAT}:62'
    key = rig.bind(**route)
    assert e.store.upsert_session(Session(key, 'telegram', 'group', CHAT, 'sid'))
    wake = rig.wake(thread_id=None, next_due_at=e.clock.now()+60)
    rig.status(**route)
    assert e.store.get_session(key).thread_id == (thread or '')
    assert e.store.get_wake(wake.id) == wake

    other_wakes = []
    for other in ({'thread':'12'}, {'thread':thread, 'chat':'other'}):
        rig.status(**other)
        other_wakes.append(rig.wake(thread_id=None, next_due_at=wake.next_due_at))
    if not grant_while_off:
        e.policy = replace(e.policy, dm_only=True)
    assert 'now on' in rig.send(thread=thread)
    e.policy = replace(e.policy, dm_only=True)

    for other in other_wakes:
        assert e.store.get_wake(other.id) == other
    e.clock.advance(60)
    e._time(e.store.get_wake(wake.id))
    e.dispatch_pending()
    assert [called_key for _, called_key in e.ctx.calls] == [key]
    assert e.store.get_wake(wake.id).thread_id == (thread or '')


def test_grant_observes_invoking_legacy_session_before_one_shot_dispatch(rig):
    e = rig.engine
    key = rig.bind()
    assert e.store.upsert_session(Session(key, 'telegram', 'group', CHAT, 'sid'))
    wake = rig.wake(thread_id='none-observed', next_due_at=e.clock.now()+60)
    assert 'already off' in rig.send('revoke here')
    assert e.store.get_session(key).thread_id is None
    assert e.store.get_wake(wake.id) == wake

    assert 'now on' in rig.send(mid=11)
    e.clock.advance(60)
    e._time(e.store.get_wake(wake.id))
    e.dispatch_pending()
    assert [called_key for _, called_key in e.ctx.calls] == [key]
    assert (e.store.get_session(key).thread_id, e.store.get_wake(wake.id).thread_id) == ('11', '11')


@pytest.mark.parametrize('observe_with', ['message', 'command'])
def test_turning_dm_only_on_backfills_at_next_observation(rig, observe_with):
    e = rig.engine
    e.policy = replace(e.policy, dm_only=False)
    key = rig.bind()
    e.store.upsert_session(Session(key, 'telegram', 'group', CHAT, 'sid'))
    wake = rig.wake(thread_id='none-observed')
    rig.status()
    assert e.store.get_session(key).thread_id == '11'
    armed_while_off = rig.arm()['wake']
    assert e.store.get_wake(wake.id) == wake
    assert armed_while_off['thread_id'] == '11'
    e.policy = replace(e.policy, dm_only=True)
    assert e.store.get_wake(wake.id) == wake
    if observe_with == 'message':
        e.intake.human(key, 'telegram', {'chat_type':'group', 'chat_id':CHAT, 'thread_id':'11'})
    else:
        rig.status()
    assert e.store.get_wake(wake.id).thread_id == '11'
    assert e.store.get_wake(armed_while_off['id']).version == armed_while_off['version']


@pytest.mark.parametrize('chat_type,dm_only', [('dm', True), ('group', False)])
@pytest.mark.parametrize('thread_id', ['none-observed', '12'])
def test_dispatch_ignores_armed_destination_without_a_grant(rig, chat_type, dm_only, thread_id):
    e = rig.engine
    e.policy = replace(e.policy, dm_only=dm_only)
    rig.status(chat_type=chat_type)
    wake = rig.wake(thread_id=thread_id)
    e.store.add_occurrence(wake.id, 'due')
    session = e.store.get_session(wake.session_key)
    assert e.gate(wake, e.store.get_occurrence(wake.id,'due'), session)[0] == ''


@pytest.mark.parametrize('thread_id', [None, 'none-observed'])
def test_topic_grant_refuses_legacy_wake_route(rig, thread_id):
    e = rig.engine
    assert 'now on' in rig.send()
    rig.status()
    wake = rig.wake(thread_id=thread_id)
    e.store.add_occurrence(wake.id, 'due')
    session = e.store.get_session(wake.session_key)
    assert e.session_can_receive(session)
    assert e.gate(wake, e.store.get_occurrence(wake.id,'due'), session)[0] == 'dm_only'


@pytest.mark.parametrize('feature', ['owntime', 'warm'])
@pytest.mark.parametrize('old_thread', [None, '12'])
@pytest.mark.parametrize('status', ['cancelled', 'active'])
def test_rearming_builtin_binds_authorized_route(rig, feature, old_thread, status):
    e = rig.engine
    e.policy = replace(e.policy, own_time_hours=4)
    assert 'now on' in rig.send()
    rig.status()
    key = rig.env['KEY']
    e.intake.human(key, 'telegram', {'chat_type':'group', 'chat_id':CHAT, 'thread_id':'11'})
    rig.handler(f'{feature} on')
    e.own_time()
    builtin, = e.store.list_wakes(key)
    if status == 'cancelled':
        rig.handler(f'{feature} off')
    assert e.store.cas_wake(builtin.id, status, thread_id=old_thread)
    assert 'on' in rig.handler(f'{feature} on')
    assert e.store.get_wake(builtin.id).thread_id == '11'
    e.own_time()
    wake, = e.store.list_wakes(key)
    assert (wake.id, wake.status) == (builtin.id, 'active')
    assert (wake.platform, wake.chat_type, wake.chat_id, wake.thread_id) == ('telegram', 'group', CHAT, '11')


def test_revoke_when_already_off_records_only_newest_receipt(rig):
    key = f'grant_revoked:telegram:{CHAT}:11'
    assert 'off in this chat' in rig.send('revoke here', mid=110)
    receipt = json.loads(rig.metadata()[key])
    assert receipt == {'at':rig.engine.clock.now(), 'message_id':110}
    rig.engine.clock.advance(1)
    assert 'off in this chat' in rig.send('revoke here', mid=112)
    newest = rig.metadata()
    assert json.loads(newest[key]) == {'at':rig.engine.clock.now(), 'message_id':112}
    rig.engine.clock.advance(1)
    assert 'predates' in rig.send('revoke here', mid=111)
    assert 'predates' in rig.send(mid=110)
    assert rig.metadata() == newest
    assert 'now on' in rig.send(mid=113)


def test_receipt_and_redelivery_after_revoke(rig):
    rig.engine.ctx.allowed = False
    receipt = rig.send(mid=100)
    for text in ('only here', 'arm wakes and watchers', 'paid keep-warm', 'owner here', '/pulse off',
                 'sender\'s own items', 'main chat', 'Wakes stay off until gateway injection is turned on',
                 'through the agent', 'admins', 'allows pulse for users'):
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


@pytest.mark.parametrize('legacy_thread', [None, 'none-observed'])
def test_revoke_clears_opt_ins_pending_work_and_event_watcher(rig, legacy_thread):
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
    matched_warm = e.store.get_wake(commands.keep_warm_id(key))
    legacy = replace(e.store.get_session(key), session_key='legacy-topic', thread_id=legacy_thread)
    sibling = replace(legacy, session_key='sibling-topic', thread_id='12')
    other_chat = replace(legacy, session_key='other-chat', chat_id='other')
    for session in (legacy, sibling, other_chat):
        assert e.store.upsert_session(session)
        e.store.set_meta('own_time_on:'+session.session_key, '1')
    legacy_warm = e.store.create_wake(replace(matched_warm, id=commands.keep_warm_id(legacy.session_key),
                                              session_key=legacy.session_key, thread_id=legacy_thread))
    receipt = rig.send('revoke here', mid=20)
    assert 'Cancelled 1 pending' in receipt
    assert 'opt-ins for 2 sessions' in receipt
    assert e.store.get_occurrence(watch.id,'before').state == 'superseded'
    e.store.add_event('kanban_completed','after',{},session_key=key)
    e.events()
    assert len(e.store.list_occurrences(watch.id)) == 1
    assert 'now on' in rig.send(mid=21)
    assert e.store.get_meta('own_time_on:'+key) == ''
    assert e.store.get_meta('own_time_on:'+legacy.session_key) == ''
    assert e.store.get_meta('own_time_on:'+sibling.session_key) == '1'
    assert e.store.get_meta('own_time_on:'+other_chat.session_key) == '1'
    assert e.store.get_wake(matched_warm.id).status == 'cancelled'
    assert e.store.get_wake(legacy_warm.id).status == 'cancelled'
    assert rig.handler('owntime').startswith('Own time: off')
    assert rig.handler('warm').startswith('Keep-warm is off')
    e.intake.human(legacy.session_key, 'telegram', {'chat_type':'group','chat_id':CHAT,'thread_id':'11'})
    e.own_time()
    e.clock.advance(4*3600+1)
    own_time_wakes = [w for revoked_key in (key, legacy.session_key)
                      for w in e.store.list_wakes(revoked_key) if w.trigger_json.get('own_time')]
    for wake in own_time_wakes:
        e._time(wake)
    e.dispatch_pending()
    assert not any(called_key in (key, legacy.session_key) for _, called_key in e.ctx.calls)
    assert all(w.status == 'cancelled' and not e.store.list_occurrences(w.id) for w in own_time_wakes)
    assert all(w.status=='cancelled' for w in e.store.list_wakes(key) if w.trigger_json.get('builtin'))


@pytest.mark.parametrize('legacy_thread', [None, 'none-observed'])
def test_revoke_cancels_pending_and_fences_queued_legacy_recurring_wake(rig, legacy_thread):
    e = rig.engine
    assert 'now on' in rig.send()
    rig.status()
    legacy = rig.wake(kind='every', thread_id=legacy_thread)
    sibling = rig.wake(kind='every', thread_id='12')
    other_chat = rig.wake(kind='every', chat_id='other', thread_id=legacy_thread)
    for wake in (legacy, sibling, other_chat):
        assert e.store.add_occurrence(wake.id, 'pending')
    assert e.store.add_occurrence(legacy.id, 'queued')
    assert e.store.claim(legacy.id, 'queued', epoch=e.epoch, pid=1)

    receipt = rig.send('revoke here', mid=20)

    assert 'Cancelled 1 pending occurrences and fenced 1 queued turns.' in receipt
    for key in ('pending', 'queued'):
        occurrence = e.store.get_occurrence(legacy.id, key)
        assert (occurrence.state, occurrence.error, occurrence.force_silent) == ('superseded', 'grant_revoked', True)
    assert e.store.get_wake(legacy.id).status == 'active'
    for wake in (sibling, other_chat):
        assert e.store.get_occurrence(wake.id, 'pending').state == 'pending'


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
    assert e.store.get_wake(wake.id).next_due_at == wake.next_due_at
    assert e.store.list_occurrences(wake.id) == []


@pytest.mark.parametrize('kind', ['file', 'kanban_completed'])
def test_watcher_deadline_is_preserved_until_regrant(rig, kind):
    e = rig.engine
    assert 'now on' in rig.send()
    rig.status()
    deadline = e.clock.now()+60
    wake = rig.wake(kind=kind, deadline_at=deadline, trigger_json={'check_every':60})
    assert 'revoked here' in rig.send('revoke here', mid=20)
    e.clock.advance(61)
    e._time(e.store.get_wake(wake.id))
    assert e.store.get_wake(wake.id).deadline_at == deadline
    assert not e.store.list_occurrences(wake.id)
    assert 'now on' in rig.send(mid=21)
    e._time(e.store.get_wake(wake.id))
    occurrence, = e.store.list_occurrences(wake.id)
    assert occurrence.payload_json == [{'message':'deadline passed — nothing happened'}]
    assert e.store.get_wake(wake.id).deadline_at is None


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
@pytest.mark.parametrize('dm_only', [True, False])
def test_revoke_skips_waiting_probes_and_drops_started_results(rig, regrant, dm_only):
    e = rig.engine
    e.policy = replace(e.policy, dm_only=dm_only)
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


@pytest.mark.parametrize('chat_type,dm_only,expected', [
    ('group', True, 'superseded'),
    ('group', False, 'started'),
    ('dm', True, 'started'),
])
def test_claimed_marker_rechecks_destination_at_model_entry(rig, chat_type, dm_only, expected):
    e = rig.engine
    e.policy = replace(e.policy, dm_only=dm_only)
    if chat_type == 'group' and dm_only:
        assert 'now on' in rig.send()
        assert 'now on' in rig.send(thread='12')
    rig.status(chat_type=chat_type)
    wake = rig.wake()
    e.store.add_occurrence(wake.id, 'due')
    e.dispatch_pending()
    assert e.store.get_occurrence(wake.id, 'due').state == 'claimed'
    message, key = e.ctx.calls[-1]
    assert e.store.cas_session(key, {'thread_id':'11'}, thread_id='12')
    e.intake.pre_llm_call(session_id='sid', turn_id='turn', user_message=message, platform='telegram')
    occurrence = e.store.get_occurrence(wake.id, 'due')
    assert occurrence.state == expected
    if expected == 'superseded':
        assert occurrence.force_silent
        assert e.intake.transform_llm_output(response_text='Fixture output', session_id='sid',
                                             turn_id='turn') == '[SILENT]'


@pytest.mark.parametrize('command', ['test', 'run'])
def test_first_time_group_participant_gets_off_hint_for_item_command(rig, command):
    key = rig.bind()
    assert rig.handler(f'{command} fixture-id') == OFF
    assert rig.engine.store.get_session(key) is None


def test_dm_status_only_shows_positive_grant_count(rig):
    assert 'Telegram group grants' not in rig.status(None, chat_type='dm', chat='direct')
    assert 'now on' in rig.send()
    assert 'Telegram group grants: 1' in rig.status(None, chat_type='dm', chat='direct')


def test_grant_keys_and_command_writer_are_confined_to_known_paths():
    # Keep grant key handling in the slash-command writer and the three readers.
    # Scan every module so moving a tool write into a helper cannot hide it.
    allowed = {
        ('commands.py', '_grant_command'): ['grant:', 'grant_revoked:'],
        ('grants.py', 'dm_only_refuses'): ['grant:'],
        ('poller.py', '_watcher_revocation'): ['grant_revoked:'],
        ('store.py', 'grant_count'): ["SELECT COUNT(*) FROM meta WHERE key LIKE 'grant:telegram:%'"],
    }
    found = {}
    writers = []

    class GrantReferences(ast.NodeVisitor):
        function = None

        def visit_FunctionDef(self, node):
            previous, self.function = self.function, node.name
            self.generic_visit(node)
            self.function = previous

        visit_AsyncFunctionDef = visit_FunctionDef

        def visit_Constant(self, node):
            if isinstance(node.value, str) and ('grant:' in node.value or 'grant_revoked:' in node.value):
                found.setdefault((path.name, self.function), []).append(node.value)

        def visit_Name(self, node):
            if node.id == '_grant_command':
                writers.append((path.name, self.function))

        def visit_Attribute(self, node):
            if node.attr == '_grant_command':
                writers.append((path.name, self.function))
            self.generic_visit(node)

        def visit_alias(self, node):
            if node.name == '_grant_command':
                writers.append((path.name, self.function))

    for path in sorted(Path(tool.__file__).parent.rglob('*.py')):
        GrantReferences().visit(ast.parse(path.read_text()))
    assert found == allowed
    assert writers == [('commands.py', 'handle'), ('registration.py', 'command')]


def test_tool_has_no_grant_action(rig):
    assert not {'allow', 'grant', 'revoke'} & set(tool.PARAMETERS['properties']['action']['enum'])
    for action in ('allow','grant','revoke'):
        rig.bind()
        assert rig.engine.tool.handle({'action':action})['error']=='unknown_action'
    assert rig.metadata()=={}
