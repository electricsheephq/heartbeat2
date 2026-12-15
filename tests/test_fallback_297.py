"""Refused gateway replies, from the final-output hook through the fallback chat."""
from dataclasses import replace
from datetime import datetime, timezone
import hashlib
import json
import re
import sys
from types import SimpleNamespace as NS

import pytest

from heartbeat2.model import Session
from heartbeat2.poller import Poller
from heartbeat2.store import Store
from test_engine import KEY, arm, engine, start  # noqa: F401
from test_telegram_grants import rig  # noqa: F401
from test_undelivered_297 import advance, insert, ledger, receipt, seed, stored  # noqa: F401

DM = 'agent:main:telegram:dm:61'
GROUP = 'agent:main:telegram:group:-10001234:11'
REPLY = 'The synthetic build is now ready.\nHere is the second line.'
HINT = '/pulse fallback here'


@pytest.fixture(autouse=True)
def gateway_origins(rig, monkeypatch):
    """Only session origin metadata is needed, including for chats enrolled via a slash command."""
    e = rig.engine
    origins = {KEY: NS(platform=NS(value='telegram'), chat_type='dm', chat_id='unit',
                       user_id='61', thread_id=None, chat_name='unit')}
    e.ctx.runner.session_store = NS(lookup_by_session_key=origins.get)
    e.ctx.runner._restored_source = lambda entry: entry
    monkeypatch.setitem(sys.modules, 'gateway.config', NS(Platform=lambda value: NS(value=value)))
    return origins


def configure(e, key=DM, *, platform='telegram', direct=True):
    chat_id, thread = ('61', None) if direct else ('-10001234', '11')
    target = Session(key, platform, 'dm' if direct else 'group', chat_id, thread_id=thread)
    e.store.upsert_session(target)
    scope = key if direct else 'telegram:-10001234:11'
    if not direct:
        e.store.set_meta('grant:' + scope, '{}')
    e.store.set_meta('fallback:' + platform, json.dumps(
        dict(scope=scope, session_key=key, one_to_one=direct, at=e.clock.now(), set_by='61', transport=None)))
    return target


def queue(e, key=DM):
    return json.loads(e.store.get_meta('fallback_pending:' + key) or '[]')


def capture(e, rig, reply=REPLY, *, notify=True, **wake):
    rig.bind(None, key=KEY, chat='unit', chat_type='dm')
    w = arm(e, **wake)
    e.tick()
    start(e)
    assert e.tool.handle(dict(action='respond', outcome='progress', notify=notify, summary='build ready'),
                         session_id='sid')['ok']
    e.intake.transform_llm_output(response_text=reply, session_id='sid', turn_id='turn')
    e.intake.on_session_end(session_id='sid', turn_id='turn', completed=True)
    o, = e.store.list_occurrences(w.id)
    assert o.delivered is notify
    return o


def incoming(e, rig, target, mid='91', *, sender='61', ingress=True, profile=None):
    key, platform = target.session_key, target.platform
    rig.bind(target.thread_id, key=key, chat=target.chat_id, chat_type=target.chat_type,
             mid=mid, sender=sender, platform=platform)
    e.tool.session_key_fn = lambda: key
    text = 'Is there any news?'
    source = NS(platform=NS(value=platform), chat_type=target.chat_type, chat_id=target.chat_id,
                thread_id=target.thread_id, user_id=sender, message_id=mid, is_bot=False, profile=profile)
    if ingress:
        event = NS(source=source, message_id=mid, text=text, internal=False)
        gateway = e.ctx.runner
        gateway._session_key_for_source = lambda src: key
        gateway._is_user_authorized_for_source = lambda src: True
        e.intake.pre_gateway_dispatch(event=event, gateway=gateway)
    e.intake.pre_llm_call(session_id='target-sid', turn_id=mid, user_message=text, platform=platform,
                          conversation_history=[dict(role='user', content=text, platform_message_id=mid)])
    e.intake.on_session_end(session_id='target-sid', turn_id=mid, completed=True)


def post_recorder(e, *, refusal=()):
    calls = []

    def post(text):
        calls.append(text)
        return NS(ok=len(calls) not in refusal)

    e.ctx.post_message = post
    return calls


def refused(e, path, o):
    insert(path, o)
    advance(e)
    assert not stored(e, o).delivered


def reloaded(e, rig):
    s = Store(e.store.path, e.clock)
    runner = Poller(e.ctx, s, e.policy, e.clock, paused=lambda: False,
                    session_key_fn=lambda: rig.env['KEY'])
    return s, runner


def test_01_fallback_commands(rig):
    e = rig.engine
    dm = dict(thread=None, chat='61', chat_type='dm')
    assert 'Only the owner' in rig.send('fallback here', mid=10, sender='62', **dm)
    assert 'Only the owner' in rig.send('fallback here', mid=10, ingress=False, **dm)
    assert 'local' in rig.send('fallback here', platform='desktop', **dm).lower()
    assert 'Fallback: on' in rig.send('fallback here', mid=10, **dm)
    assert json.loads(e.store.get_meta('fallback:telegram'))['session_key'] == DM
    assert 'new /pulse' in rig.send('fallback here', mid=10, **dm)
    assert 'new /pulse' in rig.send('fallback off here', mid=9, **dm)
    assert 'Only the owner' in rig.send('fallback here', mid=11, sender='62')
    assert 'Fallback: on' in rig.send('fallback here', mid=11)
    assert json.loads(e.store.get_meta('fallback:telegram')) == dict(
        scope='telegram:-10001234:11', session_key=GROUP, one_to_one=False, at=e.clock.now(),
        set_by='61', transport=None)
    assert 'Fallback: on' in rig.send('fallback here', mid=12, platform='discord', **dm)
    assert e.store.get_meta('fallback:discord')
    assert 'Fallback: off' in rig.send('fallback off here', mid=13)
    assert not e.store.get_meta('fallback:telegram') and e.store.get_meta('fallback:discord')


def test_02_normal_dm_posts_only_on_next_owner_message(rig, ledger):
    e = rig.engine
    target = configure(e)
    posted = post_recorder(e)
    o = capture(e, rig)
    refused(e, ledger, o)
    assert len(e.ctx.calls) == 1 and not posted
    incoming(e, rig, target, mid='89', sender='62')
    incoming(e, rig, target, mid='90', ingress=False)
    assert not posted
    incoming(e, rig, target)
    assert posted == [REPLY] and not queue(e)
    assert not e.store.get_meta('reply_copy:' + o.id)
    incoming(e, rig, target, mid='92')
    assert posted == [REPLY]


def test_02b_resume_multipart_without_repeating_after_reload(rig, ledger):
    e = rig.engine
    target = configure(e)
    reply = 'A' * 1850 + '\n' + 'B' * 1750 + ' ' + 'C' * 2100
    posted = post_recorder(e, refusal={2})
    o = capture(e, rig, reply)
    refused(e, ledger, o)
    incoming(e, rig, target)
    assert len(posted) == 2 and queue(e)[0]['next'] == 1
    assert posted[0].endswith('\n') and posted[1].endswith(' ')
    e.close()
    s, runner = reloaded(e, rig)
    try:
        # The same message cannot advance the pending notice again.
        incoming(runner, rig, target)
        assert len(posted) == 2
        incoming(runner, rig, target, mid='92')
        assert posted[1] == posted[2]
        delivered = posted[:1] + posted[2:]
        assert all(p.startswith(f'({i}/{len(delivered)}) ') and len(p) <= 2000
                   for i, p in enumerate(delivered, 1))
        assert ''.join(p.partition(') ')[2] for p in delivered) == reply
        assert not queue(runner)
    finally:
        runner.close()
        s.close()


@pytest.mark.parametrize('checkpoint', ['tick', 'shutdown'])
def test_02b_late_post_ack_is_saved_before_restart(rig, ledger, checkpoint):
    e = rig.engine
    target = configure(e)
    reply = 'x' * 3100
    handle = NS(ok=False, pending=True)
    posted = []

    def post(text):
        posted.append(text)
        return handle if len(posted) == 1 else NS(ok=True)

    e.ctx.post_message = post
    refused(e, ledger, capture(e, rig, reply))
    incoming(e, rig, target)
    assert len(posted) == 1 and queue(e)[0]['next'] == 0
    handle.ok, handle.pending = True, False
    if checkpoint == 'tick':
        advance(e, 1)
        assert queue(e)[0]['next'] == 1
    e.close()
    e.store.fallback_posts.clear()  # A fresh process has no Hermes handles.
    s, runner = reloaded(e, rig)
    try:
        incoming(runner, rig, target, mid='92')
        assert len(posted) == 2 and not queue(runner)
        assert ''.join(p.partition(') ')[2] for p in posted) == reply
    finally:
        runner.close()
        s.close()


def test_02b_caps_parts_and_marks_the_cut(rig, ledger):
    e = rig.engine
    target = configure(e)
    posted = post_recorder(e)
    refused(e, ledger, capture(e, rig, 'x' * 25000))
    incoming(e, rig, target)
    assert len(posted) == 8
    assert all(p.startswith(f'({i}/8) ') and len(p) <= 3000 for i, p in enumerate(posted, 1))
    assert posted[-1].splitlines()[-1] == '[The rest of this reply was cut.]'


def test_02b_telegram_parts_respect_utf16_limit(rig, ledger):
    e = rig.engine
    target = configure(e)
    posted = post_recorder(e)
    reply = '🙂' * 4300
    refused(e, ledger, capture(e, rig, reply))
    incoming(e, rig, target)
    assert len(posted) == 3
    assert all(len(p.encode('utf-16-le')) // 2 <= 4096 for p in posted)
    assert ''.join(p.partition(') ')[2] for p in posted) == reply


def test_02_keeps_five_notices_and_a_pointer_for_evictions(rig, ledger):
    e = rig.engine
    target = configure(e)
    posted = post_recorder(e)
    dropped = []
    for i in range(7):
        o = seed(e)
        refused(e, ledger, o)
        if i < 2:
            dropped.append(o.wake_id)
    assert len(queue(e)) == 5 and not posted
    incoming(e, rig, target)
    assert len(posted) == 6 and f'/pulse why {dropped[-1]}' in posted[0]
    assert 'original chat could not receive' in rig.handler(f'why {dropped[-1]}')
    assert not queue(e)


def test_03_group_gets_only_the_notice(rig, ledger):
    e = rig.engine
    target = configure(e, GROUP, direct=False)
    posted = post_recorder(e)
    o = capture(e, rig, title='Build check')
    refused(e, ledger, o)
    incoming(e, rig, target, mid='90', sender='62')
    assert not posted
    incoming(e, rig, target)
    assert posted == [f"A wake from unit couldn't be delivered there: Build check. /pulse why {o.wake_id}"]
    assert REPLY not in json.dumps(queue(e))
    assert not e.store.get_meta('reply_copy:' + o.id)
    refused(e, ledger, seed(e))
    assert queue(e, GROUP)
    assert 'revoked here' in rig.send('revoke here', mid=95)
    assert not e.store.get_meta('fallback:telegram') and not queue(e, GROUP)


@pytest.mark.parametrize('express', ['owner_requested', 'urgent'])
@pytest.mark.parametrize('outcome', ['accepted', 'refused', 'capped'])
def test_04_immediate_relay_obeys_target_limits(rig, ledger, express, outcome):
    e = rig.engine
    configure(e)
    posted = post_recorder(e)
    o = capture(e, rig, **{express: True})
    if outcome == 'capped':
        e.policy = replace(e.policy, max_model_wakes_per_day=0)
    e.ctx.accept = outcome != 'refused'
    refused(e, ledger, o)
    assert len(e.ctx.calls) == (1 if outcome == 'capped' else 2)
    if outcome != 'capped':
        text, key = e.ctx.calls[-1]
        assert key == DM and json.loads(text.rsplit('\n\n', 1)[1]) == REPLY
    assert queue(e) and not posted
    assert e.daily(DM)['model_turns'] == int(outcome == 'accepted')


def test_04_relay_accounts_for_spend_in_its_target_and_can_be_fenced(rig, ledger):
    e = rig.engine
    target = configure(e)
    refused(e, ledger, capture(e, rig, urgent=True))
    prompt, key = e.ctx.calls[-1]
    assert key == DM
    rig.bind(None, key=key, chat=target.chat_id, chat_type='dm')
    message = '[Owner] ' + prompt
    row = dict(role='user', display_kind='internal_notification', content=message)
    e.intake.pre_llm_call(session_id='relay', turn_id='relay', user_message=message,
                          platform='telegram', conversation_history=[row])
    e.intake.post_api_request(session_id='relay', turn_id='relay', usage={})
    assert e.store.agent_cost_today(DM, 'UTC')['unpriced_calls'] == 1
    assert e.store.agent_cost_today(KEY, 'UTC')['unpriced_calls'] == 0
    e.intake.on_session_end(session_id='relay', turn_id='relay', completed=True)
    rig.send('fallback off here', thread=None, chat='61', chat_type='dm')
    assert e.intake.pre_llm_call(session_id='relay', turn_id='late', user_message=message, platform='telegram',
                                 conversation_history=[row]) == {'action': 'block', 'message': '[SILENT]'}


def test_04_urgent_agent_relay_respects_sleep_in_the_destination(rig, ledger):
    e = rig.engine
    configure(e)
    e.policy = replace(e.policy, sleep_after_days=1)
    e.store.cas_session(DM, {'last_human_at': None}, last_human_at=e.clock.now() - 86400)
    refused(e, ledger, capture(e, rig, urgent=True))
    assert len(e.ctx.calls) == 1 and queue(e)


def test_04_unanswered_relay_can_mute_the_next_urgent_agent_relay(rig, ledger):
    e = rig.engine
    target = configure(e)
    e.policy = replace(e.policy, max_unanswered=1, wake_spacing_minutes=0)
    refused(e, ledger, capture(e, rig, urgent=True))
    prompt, key = e.ctx.calls[-1]
    assert key == DM
    rig.bind(None, key=key, chat=target.chat_id, chat_type='dm')
    e.intake.pre_llm_call(session_id='relay', turn_id='relay', user_message=prompt, platform='telegram',
                          conversation_history=[dict(role='user', display_kind='internal_notification', content=prompt)])
    e.intake.transform_llm_output(response_text='Alert ready.', session_id='relay', turn_id='relay')
    e.intake.on_session_end(session_id='relay', turn_id='relay', completed=True)
    assert e.store.get_session(DM).unanswered_count == 1
    advance(e, 61)
    refused(e, ledger, capture(e, rig, urgent=True))
    assert len(e.ctx.calls) == 3 and queue(e)


def test_05_hint_points_to_first_refusal_only(rig, ledger):
    e = rig.engine
    first = seed(e)
    refused(e, ledger, first)
    second = seed(e)
    refused(e, ledger, second)
    rig.bind(None, key=KEY, chat='unit', chat_type='dm')
    assert rig.handler('status').count(HINT) == 1
    assert rig.handler(f'why {first.wake_id}').count(HINT) == 1
    assert HINT not in rig.handler(f'why {second.wake_id}')


@pytest.mark.parametrize('route', ['other platform', 'same session', 'same chat another session'])
def test_06_refuses_ineligible_route_and_clears_the_capture(rig, ledger, route):
    e = rig.engine
    if route == 'other platform':
        configure(e, 'agent:discord:dm:61', platform='discord')
    else:
        key = KEY if route == 'same session' else 'agent:telegram:dm:unit-alt'
        e.store.upsert_session(Session(key, 'telegram', 'dm', 'unit'))
        e.store.set_meta('fallback:telegram', json.dumps(
            dict(scope=key, session_key=key, one_to_one=True, at=e.clock.now(), set_by='61', transport=None)))
    o = capture(e, rig, urgent=True)
    assert bool(e.store.get_meta('reply_copy:' + o.id)) is (route != 'other platform')
    refused(e, ledger, o)
    assert len(e.ctx.calls) == 1
    assert not e.store.get_meta('reply_copy:' + o.id)
    assert not e.store.session_meta_keys('fallback_pending:')


@pytest.mark.parametrize('terminal', ['delivered', 'expired', 'silent'])
def test_07_capture_retention(rig, ledger, terminal):
    e = rig.engine
    configure(e)
    o = capture(e, rig, notify=terminal != 'silent')
    name = 'reply_copy:' + o.id
    if terminal == 'silent':
        assert not e.store.get_meta(name)
        return
    assert json.loads(e.store.get_meta(name) or '{}').get('text') == REPLY
    e.close()
    s, runner = reloaded(e, rig)
    try:
        assert json.loads(s.get_meta(name))['text'] == REPLY
        if terminal == 'delivered':
            insert(ledger, o, state='delivered')
        advance(runner, 300 if terminal == 'delivered' else 86400)
        assert not s.get_meta(name)
    finally:
        runner.close()
        s.close()


def test_08_refused_wake_carrying_a_held_report(rig, ledger):
    e = rig.engine
    target = configure(e)
    posted = post_recorder(e)
    report = seed(e, held_reason='message_held:quiet_hours', delivered=False, force_silent=True)
    e.clock.advance(90)
    carrier = capture(e, rig, 'Held report: build ready', trigger_json={'report_back': True})
    assert 'build ready' in e.ctx.calls[-1][0]
    assert stored(e, report).held_reason == 'reported:quiet_hours'
    refused(e, ledger, carrier)
    incoming(e, rig, target)
    assert posted == ['Held report: build ready']
    assert not e.store.held_reports(KEY)


def test_09_without_opt_in_keeps_step_1_accounting(rig, ledger):
    e = rig.engine
    posted = post_recorder(e)
    o = capture(e, rig, urgent=True)
    assert not e.store.get_meta('reply_copy:' + o.id)
    refused(e, ledger, o)
    assert receipt(e, o) == dict(at=e.clock.now(), reason='the platform refused it', uncounted=True)
    assert e.store.get_session(KEY).unanswered_count == 0
    assert e.daily(KEY)['delivered'] == 1 and len(e.ctx.calls) == 1 and not posted
    rig.bind(None, key=KEY, chat='unit', chat_type='dm')
    assert HINT in rig.handler(f'why {o.wake_id}')  # The only user-visible addition without opt-in.


@pytest.mark.parametrize('target_group', [False, True])
def test_fix1_other_persons_dm_never_routes(rig, ledger, gateway_origins, target_group):
    e = rig.engine
    route = dict() if target_group else dict(thread=None, chat='61', chat_type='dm')
    assert 'Fallback: on' in rig.send('fallback here', **route)
    key = rig.env['KEY']
    gateway_origins[KEY].user_id = '62'
    o = capture(e, rig, urgent=True)
    refused(e, ledger, o)
    assert not queue(e, key) and len(e.ctx.calls) == 1
    why = rig.handler(f'why {o.wake_id}')
    assert 'delivered no' in why and HINT in why
    assert not e.store.get_meta('reply_copy:' + o.id)


def test_fix1_group_notice_uses_chat_name_without_dm_text(rig, ledger, gateway_origins):
    e = rig.engine
    target = configure(e)
    posted = post_recorder(e)
    source_key = 'agent:main:telegram:group:-15:19'
    e.store.upsert_session(Session(source_key, 'telegram', 'group', '-15', thread_id='19'))
    e.store.set_meta('grant:telegram:-15:19', '{}')
    gateway_origins[source_key] = NS(platform=NS(value='telegram'), chat_type='group', chat_id='-15',
                                    thread_id='19', chat_name='Build room', user_id='61')
    wake = e.store.create_wake(replace(arm(e, next_due_at=None), id='group-wake', session_key=source_key,
                                       chat_id='-15', chat_type='group', thread_id='19', title='Build check'))
    o = seed(e, wake=wake)
    e.store.set_meta('reply_copy:' + o.id, json.dumps(dict(text=REPLY, at=e.clock.now(), platform='telegram')))
    insert(ledger, o, key=source_key)
    advance(e)
    assert not stored(e, o).delivered
    incoming(e, rig, target)
    assert posted == [f"A wake from Build room couldn't be delivered there: Build check. /pulse why {wake.id}"]


@pytest.mark.parametrize('when', ['before_post', 'before_relay', 'after_enqueue'])
def test_fix1_removed_setter_revokes_route_and_queue(rig, ledger, when):
    e = rig.engine
    assert 'Fallback: on' in rig.send('fallback here', thread=None, chat='61', chat_type='dm')
    target = e.store.get_session(DM)
    posted = post_recorder(e)
    o = capture(e, rig, urgent=when != 'before_post')
    if when == 'before_relay':
        rig.sender = '62'
    refused(e, ledger, o)
    if when == 'before_post':
        rig.sender = '62'
        incoming(e, rig, target, sender='62')
    if when == 'after_enqueue':
        prompt, key = e.ctx.calls[-1]
        assert key == DM
        rig.sender = '62'
        assert start_relay(e, rig, target, prompt) == {'action': 'block', 'message': '[SILENT]'}
    assert not posted and not queue(e)
    assert not e.store.get_meta('fallback:telegram')
    assert not e.store.get_meta('reply_copy:' + o.id)
    if when == 'before_relay':
        assert len(e.ctx.calls) == 1


def test_fix1_slack_off_watermark_rejects_an_older_set(rig):
    route = dict(thread=None, chat='D123', chat_type='dm', platform='slack')
    assert 'Fallback: on' in rig.send('fallback here', mid='1700000000.099999', **route)
    assert 'Fallback: off' in rig.send('fallback off here', mid='1700000000.100001', **route)
    assert 'new /pulse' in rig.send('fallback here', mid='1700000000.100000', **route)
    assert not rig.engine.store.get_meta('fallback:slack')
    assert 'Fallback: on' in rig.send('fallback here', mid='1700000000.100002', **route)


def test_fix2_slack_off_floor_applies_across_threads(rig):
    route = dict(chat='D123', chat_type='dm', platform='slack')
    earlier = datetime(2026, 12, 14, tzinfo=timezone.utc)
    later = earlier.replace(day=15)
    assert 'Fallback: on' in rig.send('fallback here', thread='a', mid='1700000000.099999', **route)
    assert 'Fallback: off' in rig.send('fallback off here', thread='a', mid='1700000000.100001',
                                      timestamp=earlier, **route)
    assert 'new /pulse' in rig.send('fallback here', thread='b', mid='1700000000.100000',
                                    timestamp=later, **route)
    assert not rig.engine.store.get_meta('fallback:slack')
    assert 'new /pulse' in rig.send('fallback here', thread='b', mid='1700000000.100001',
                                    timestamp=later, **route)
    assert 'Fallback: on' in rig.send('fallback here', thread='b', mid='1700000000.100002',
                                      timestamp=earlier, **route)


def test_fix1_opaque_ids_use_the_gateway_event_time_after_off(rig):
    route = dict(thread=None, chat='61', chat_type='dm', platform='signal')
    earlier = datetime(2026, 12, 14, tzinfo=timezone.utc)
    later = earlier.replace(day=15)
    assert 'Fallback: off' in rig.send('fallback off here', mid='opaque-off', timestamp=later, **route)
    assert 'new /pulse' in rig.send('fallback here', mid='opaque-old-set', timestamp=earlier, **route)
    assert not rig.engine.store.get_meta('fallback:signal')
    assert 'Fallback: on' in rig.send('fallback here', mid='opaque-new-set', timestamp=later.replace(day=16), **route)


def test_fix1_telegram_private_topic_keeps_the_same_persons_reply_in_the_topic(rig, ledger):
    e = rig.engine
    key = KEY + ':17'
    assert 'can receive wake replies' in rig.send('fallback here', key=key, thread='17', chat='unit', chat_type='dm')
    target = e.store.get_session(key)
    posted = post_recorder(e)
    refused(e, ledger, capture(e, rig))
    incoming(e, rig, target)
    assert target.thread_id == '17' and posted == [REPLY] and not queue(e, key)


def start_relay(e, rig, target, prompt, turn='relay', *, mid=''):
    rig.bind(target.thread_id, key=target.session_key, chat=target.chat_id, chat_type=target.chat_type)
    row = dict(role='user', display_kind='internal_notification', content=prompt)
    if mid:
        row['platform_message_id'] = mid
    return e.intake.pre_llm_call(session_id='relay', turn_id=turn, user_message=prompt,
                                 platform=target.platform, conversation_history=[row])


def relay_output(e, *, turn='relay', **result):
    text = 'Alert ready.'
    e.intake.transform_llm_output(response_text=text, session_id='relay', turn_id=turn)
    e.intake.on_session_end(session_id='relay', turn_id=turn, **result)
    return text


@pytest.mark.parametrize('result', ['no_session', 'interrupted', 'failed', 'send_refused',
                                    'delivered', 'delivered_standalone', 'delivered_with_footer',
                                    'delivered_with_footer_before_poll', 'other_turn_delivered'])
def test_fix1_relay_clears_only_after_delivery(rig, ledger, result):
    e = rig.engine
    assert 'Fallback: on' in rig.send('fallback here', thread=None, chat='61', chat_type='dm')
    target = e.store.get_session(DM)
    assert e.ctx.runner.session_store.lookup_by_session_key(DM) is None
    posted = post_recorder(e)
    o = capture(e, rig, urgent=True)
    refused(e, ledger, o)
    assert queue(e) and e.store.get_meta('reply_copy:' + o.id)
    assert e.ctx.calls[-1][1] == DM  # Hermes can accept and then drop the scheduled injection.
    mid = '' if result == 'delivered_standalone' else json.dumps(
        ['plugin', 'heartbeat2', DM, 'a' * 32], separators=(',', ':'))
    if result != 'no_session':
        assert start_relay(e, rig, target, e.ctx.calls[-1][0], mid=mid) is None
        text = relay_output(e, completed=result not in {'failed', 'interrupted'},
                            failed=result == 'failed', interrupted=result == 'interrupted')
        assert queue(e) and e.store.get_meta('reply_copy:' + o.id)
        if result == 'other_turn_delivered':
            e.clock.advance(15)
            e.intake.pre_llm_call(session_id='relay', turn_id='other', platform='telegram',
                                  conversation_history=[dict(role='user', display_kind='internal_notification')])
            e.intake.on_session_end(session_id='relay', turn_id='other', completed=True)
            insert(ledger, replace(o, ended_at=e.clock.now()), key=DM, oid='other', state='delivered')
            advance(e, 61)
            assert queue(e) and e.store.get_meta('reply_copy:' + o.id)
        elif result == 'send_refused' or result.startswith('delivered'):
            if result.startswith('delivered_with_footer'):
                # Hermes v1.0.2 FooteredReply appends this after the model output hook.
                text += '\n\ntest-model'
            oid = hashlib.sha256(f'{DM}|{mid}|{text}'.encode()).hexdigest()[:24]
            row = replace(o, ended_at=e.clock.now())
            insert(ledger, row, key=DM, oid=oid, content=text,
                   state='failed' if result == 'send_refused' else 'delivered')
            if result == 'delivered_with_footer_before_poll':
                e.clock.advance(15)
            else:
                advance(e, 61)
                if result in {'delivered', 'delivered_standalone'}:
                    assert not queue(e) and not e.store.get_meta('reply_copy:' + o.id)
    incoming(e, rig, target)
    assert posted == ([REPLY] if not result.startswith('delivered') else [])
    assert not queue(e) and not e.store.get_meta('reply_copy:' + o.id)


@pytest.mark.parametrize('missing', ['runner', 'config', 'profile', 'profile_removed_during_check'])
def test_fix2_unreadable_admin_policy_preserves_pending_reply(rig, ledger, monkeypatch, missing):
    e = rig.engine
    gateway = e.ctx.runner
    profile = 'receiving' if missing.startswith('profile') else None
    assert 'Fallback: on' in rig.send('fallback here', thread=None, chat='61', chat_type='dm',
                                      source_values=dict(profile=profile))
    target = e.store.get_session(DM)
    posted = post_recorder(e)
    o = capture(e, rig, urgent=missing == 'runner')
    refused(e, ledger, o)
    pending = queue(e)
    copy = e.store.get_meta('reply_copy:' + o.id)
    route = e.store.get_meta('fallback:telegram')
    assert pending and copy and route

    slash_access = sys.modules['gateway.slash_access']
    resolve = slash_access.policy_for_runner_source

    def policy(runner, source):
        config = getattr(runner, 'config', None)
        if config is None:
            return NS(enabled=False, is_admin=lambda _: True)
        if config.multiplex_profiles:
            if missing == 'profile_removed_during_check':
                runner._profile_configs.pop(source.profile)
            if source.profile not in runner._profile_configs:
                return NS(enabled=True, is_admin=lambda _: False)
        return resolve(runner, source)

    monkeypatch.setattr(slash_access, 'policy_for_runner_source', policy)
    with monkeypatch.context() as unavailable:
        if missing == 'runner':
            unavailable.setattr(e.ctx._manager, '_gateway_message_injector', None)
            assert start_relay(e, rig, target, e.ctx.calls[-1][0]) == {'action': 'block', 'message': '[SILENT]'}
        elif missing == 'config':
            unavailable.setattr(gateway, 'config', None)
        else:
            unavailable.setattr(gateway, 'config', NS(multiplex_profiles=True))
            cached = {profile: NS()} if missing == 'profile_removed_during_check' else {}
            unavailable.setattr(gateway, '_profile_configs', cached, raising=False)
        if missing != 'runner':
            incoming(e, rig, target, profile=profile)
        assert not posted and queue(e) == pending
        assert e.store.get_meta('reply_copy:' + o.id) == copy
        assert e.store.get_meta('fallback:telegram') == route

    incoming(e, rig, target, mid='92', profile=profile)
    assert posted == [REPLY] and not queue(e)
    assert e.store.get_meta('fallback:telegram') == route


def test_fix1_telegram_escaped_part_is_atomic_and_resumes(rig, ledger):
    e = rig.engine
    target = configure(e)
    reply = '!' * 5000
    attempts, sent = [], []

    def post(text):
        attempts.append(text)
        escaped = re.sub(r'([_\*\[\]()~`>#\+\-=|{}.!\\])', r'\\\1', text)
        assert len(text) <= 2000 and len(escaped.encode('utf-16-le')) // 2 <= 4096
        if len(attempts) == 2:
            return NS(ok=False)
        sent.append(text.partition(') ')[2])
        return NS(ok=True)

    e.ctx.post_message = post
    refused(e, ledger, capture(e, rig, reply))
    incoming(e, rig, target)
    assert len(attempts) == 2 and queue(e)[0]['next'] == 1
    incoming(e, rig, target, mid='92')
    assert attempts[1] == attempts[2] and ''.join(sent) == reply and not queue(e)


@pytest.mark.parametrize('limit', ['unanswered', 'spacing'])
def test_fix1_queued_relays_recheck_target_limits_at_admission(rig, ledger, gateway_origins, limit):
    e = rig.engine
    target = configure(e)
    e.policy = replace(e.policy, max_unanswered=1 if limit == 'unanswered' else 5, wake_spacing_minutes=0)
    other = 'agent:main:telegram:dm:other'
    e.store.upsert_session(Session(other, 'telegram', 'dm', 'other'))
    gateway_origins[other] = NS(platform=NS(value='telegram'), chat_type='dm', chat_id='other',
                               thread_id=None, user_id='61')
    first = seed(e, wake=arm(e, urgent=True, next_due_at=None))
    wake = e.store.create_wake(replace(arm(e, urgent=True, next_due_at=None), id='other-wake',
                                       session_key=other, chat_id='other'))
    second = seed(e, wake=wake)
    insert(ledger, first)
    insert(ledger, second, key=other)
    advance(e)
    assert len(e.ctx.calls) == 2
    prompt1, prompt2 = (call[0] for call in e.ctx.calls)
    if limit == 'spacing':
        e.clock.advance(1)
        e.policy = replace(e.policy, wake_spacing_minutes=10)
    assert start_relay(e, rig, target, prompt1) is None
    relay_output(e, completed=True)
    assert e.store.get_session(DM).unanswered_count == 1
    assert start_relay(e, rig, target, prompt2, 'second') == {'action': 'block', 'message': '[SILENT]'}
    assert any(item['occ'] == second.id for item in queue(e))


@pytest.mark.parametrize('surface', ['status', 'why'])
def test_fix1_hint_is_shown_once_in_each_command(rig, ledger, surface):
    e = rig.engine
    o = seed(e)
    refused(e, ledger, o)
    rig.bind(None, key=KEY, chat='unit', chat_type='dm')
    command = surface if surface == 'status' else f'why {o.wake_id}'
    assert HINT in rig.handler(command)
    assert HINT not in rig.handler(command)
