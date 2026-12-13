"""Postcard acceptance through the real Store, tool and turn hooks."""
from dataclasses import replace
import json
import os
import sys
from types import SimpleNamespace as NS

import pytest

from conftest import clear_gateway_turn_registry
from heartbeat2 import intake, own_time_file, serving
from heartbeat2.model import Session, Span, Wake
from heartbeat2.store import SPAN_FLOOR_PREFIX, Store
from test_bridge import bridge, mark, start_private
from test_engine import KEY, admit, arm, end, engine, pending
from test_reload_midturn_262 import reopen  # noqa: F401 (fixture)
from test_v03_u3 import own

CARD = 'A synthetic thought worth keeping'
TOPIC = 'agent:telegram:group:fixture:topic:11'
SIBLING = 'agent:telegram:group:fixture:topic:12'
HEADER = 'Postcards you tucked (yours; mention one only if the moment fits; never an obligation):'


@pytest.fixture
def own_turn(engine):
    mark(engine)
    wake = own(engine)
    start_private(engine, wake)
    return wake


@pytest.fixture
def tucked(engine, own_turn):
    result = bridge(engine, 'tuck', text=CARD)
    assert result.get('ok'), result
    end(engine)
    return result['id']


def cards(engine):
    return [dict(row) for row in engine.store.connection.execute('SELECT * FROM postcards ORDER BY rowid')]


def owner(engine, *, key=KEY, sid='sid', turn='owner', message='hello', content='hello',
          proof=True, stamp=True, agent=False, platform='telegram', mid=None):
    engine.tool.session_key_fn = lambda: key
    if proof:
        engine.intake.inbounds.add(key)
        if key != KEY and mid is None:  # A shared chat also needs a message the dispatch hook has seen.
            mid = '500'
            engine.store.set_meta(f'human:{key}:{mid}', '1')
    if stamp:
        engine.store.set_meta('human_context:' + key, '1')
    row = {'role': 'user', 'content': content}
    if mid is not None:
        row['platform_message_id'] = mid
    if agent:
        row['display_kind'] = 'internal_notification'
    return engine.intake.pre_llm_call(session_id=sid, turn_id=turn, user_message=message,
                                      platform=platform, conversation_history=[row])


def finish(engine, *, sid='sid', turn='owner', request=True, **kwargs):
    if request:
        engine.intake.pre_api_request(session_id=sid, turn_id=turn)
    engine.intake.on_session_end(session_id=sid, turn_id=turn, **{'completed': True, **kwargs})


def topic(engine, key=TOPIC, *, private=True, sid='topic'):
    thread = '11' if key == TOPIC else '12'
    engine.store.upsert_session(Session(key, 'telegram', 'group', '-10001234', sid, thread_id=thread))
    scope = 'telegram:-10001234:' + thread
    engine.store.set_meta('grant:' + scope, '{}')
    if private:
        engine.store.set_meta('private_chat:' + scope, 'alone')


def test_tuck_cap_duplicate_and_withdraw(engine, own_turn):
    engine.store.bridge_set('Synthetic thread', None, '')
    for n in range(5):
        result = bridge(engine, 'tuck', text=f'{CARD} {n}')
        assert set(result) == {'ok', 'id', 'state'} and result['state'] == 'tucked'
        assert CARD not in str(result) and result['id'].startswith('pc_')
    first = cards(engine)[0]
    assert first['thread_id'] == engine.store.bridge_active_id() and first['source'] == 'own_time'
    assert bridge(engine, 'tuck', text=first['text'])['id'] == first['id']
    assert bridge(engine, 'tuck', text=CARD)['error'] == 'tucked_cap'
    assert bridge(engine, 'tuck', text='x' * 1001)['error'] == 'invalid_postcard_text'
    assert bridge(engine, 'withdraw', id=first['id'])['state'] == 'withdrawn'
    assert bridge(engine, 'tuck', text=CARD)['state'] == 'tucked'
    assert len(cards(engine)) == 6 and cards(engine)[0]['state'] == 'withdrawn'


@pytest.mark.parametrize('case', ['unmarked_dm', 'sibling_topic', 'slack_group_dm', 'desktop', 'tui',
                                  'nonowner', 'agent', 'no_stamp', 'cannot_receive', 'steer', 'multimodal',
                                  'blocked_report', 'attention_report', 'stall'])
def test_each_delivery_gate(engine, tucked, monkeypatch, case):
    s = engine.store
    options = {}
    if case == 'unmarked_dm':
        s.set_meta('private_chat:' + KEY, '')
    elif case == 'sibling_topic':
        topic(engine)
        topic(engine, SIBLING, private=False, sid='sibling')
        engine.policy = replace(engine.policy, dm_only=False)
        options = dict(key=SIBLING, sid='sibling')
    elif case in ('slack_group_dm', 'desktop', 'tui'):
        surface = 'slack' if case == 'slack_group_dm' else case
        s.cas_session(KEY, {'platform': 'telegram'}, platform=surface)
        if surface == 'slack':
            s.set_meta('private_chat:' + KEY, '')
        else:
            monkeypatch.setattr(engine, 'deliverable', lambda platform: True)
            assert engine.session_can_receive(s.get_session(KEY))
        options = dict(platform=surface)
    elif case == 'nonowner':
        options = dict(proof=False)
    elif case == 'agent':
        options = dict(agent=True)
    elif case == 'no_stamp':
        options = dict(stamp=False)
    elif case == 'cannot_receive':
        s.cas_session(KEY, {'enabled': True}, enabled=False)
    elif case == 'steer':
        options = dict(message=intake.ORIGIN + '\nsteer')
    elif case == 'multimodal':
        options = dict(content=[{'type': 'text', 'text': 'hello'}])
    elif case in ('blocked_report', 'attention_report'):
        w = arm(engine, 'file', title='Held watcher')
        o = pending(engine, w, 'held-watch')
        s.claim(w.id, o.dedupe_key, epoch=engine.epoch, pid=1)
        s.start(w.id, o.dedupe_key, attempt=1)
        s.update_occurrence(w.id, o.dedupe_key, 'started', attempt=1,
                            held_reason='message_held:quiet_hours', notify=True, summary='A held result')
        s.finish(w.id, o.dedupe_key, attempt=1,
                 outcome='blocked' if case == 'blocked_report' else 'needs_attention',
                 delivered=False, force_silent=True)
    else:
        monkeypatch.setattr(engine, 'needs_restart', lambda: True)
    context = owner(engine, **options)
    assert CARD not in str(context)
    if case in ('blocked_report', 'attention_report'):
        assert 'A held result' in context['context']
    if case == 'stall':
        assert 'scheduler was stalled' in context['context']
    assert cards(engine)[0]['reserved_by'] is None


def test_private_topic_without_own_time_gets_dm_card_only_once(engine, tucked):
    topic(engine)
    engine.policy = replace(engine.policy, dm_only=False, own_time_hours=0)
    engine.store.set_meta('own_time_off:' + TOPIC, '1')
    options = dict(key=TOPIC, sid='topic')
    assert owner(engine, **options)['context'].splitlines()[-2:] == [HEADER, '- ' + CARD]
    assert CARD not in str(owner(engine, **options, stamp=False))
    assert cards(engine)[0]['state'] == 'tucked'
    finish(engine, sid='topic')
    shown, = cards(engine)
    assert shown['state'] == 'shown' and shown['shown_turn'] == 'owner'
    assert shown['shown_at'] == engine.clock.now()
    assert CARD not in str(owner(engine, turn='later'))


def test_reaction_does_not_authorize_an_admitted_bot_turn(engine, tucked):
    s = engine.store
    engine.intake.gateway_platform_event(platform='telegram', event_type='reaction',
                                         payload={'chat_id': 'unit', 'message_id': 'reaction-target'})
    assert s.get_meta('human_context:' + KEY)
    source = NS(platform=NS(value='telegram'), chat_id='unit', chat_type='dm', is_bot=True)
    engine.intake.pre_gateway_dispatch(event=NS(source=source, message_id='bot', text='hello'))
    assert s.get_meta('nonhuman:' + KEY + ':bot')
    assert CARD not in str(owner(engine, turn='bot', mid='bot', proof=False, stamp=False))
    assert not s.postcard_batch('sid') and cards(engine)[0]['reserved_by'] is None

    admit(engine, mid='human')
    assert CARD in owner(engine, mid='human', proof=False, stamp=False)['context']
    assert s.postcard_batch('sid')['ids'] == [tucked]


@pytest.mark.parametrize(('enabled', 'notice_size', 'delivered'), [
    (True, 0, 2), (True, 150, 1), (True, 1050, 0), (False, 0, 3),
])
def test_only_whole_postcards_that_fit_are_reserved(engine, own_turn, monkeypatch,
                                                     enabled, notice_size, delivered):
    monkeypatch.setitem(sys.modules, 'tools.hook_output_spill', NS(
        get_spill_config=lambda: {'enabled': enabled, 'max_chars': 2000}))
    texts = [char * 900 for char in '甲乙丙']
    ids = [bridge(engine, 'tuck', text=text)['id'] for text in texts]
    end(engine)
    s = engine.store
    notice = 'N' * notice_size
    if notice:
        s.set_meta('notice:' + KEY, json.dumps([notice]))
    context = owner(engine)['context']
    expected = [notice] if notice else []
    expected.append('HeartBeat 2.0: 1 armed; /pulse shows status, /pulse off stops checks.')
    if delivered:
        expected += [HEADER, *['- ' + text for text in texts[:delivered]]]
    assert context == '\n'.join(expected)
    assert (len(context) <= 2000) == enabled
    assert s.postcard_batch('sid').get('ids', []) == ids[:delivered]
    assert [row['id'] for row in cards(engine) if row['reserved_by']] == ids[:delivered]
    assert all(row['state'] == 'tucked' for row in cards(engine))
    finish(engine)
    assert [row['state'] for row in cards(engine)] == ['shown'] * delivered + ['tucked'] * (3 - delivered)
    assert all(row['reserved_by'] is None for row in cards(engine))


@pytest.mark.parametrize(('short_by', 'delivered'), [(0, 2), (1, 1)])
def test_postcard_context_exact_spill_limit(engine, own_turn, monkeypatch, short_by, delivered):
    texts = ['甲' * 900, '乙' * 900]
    ids = [bridge(engine, 'tuck', text=text)['id'] for text in texts]
    end(engine)
    prefix = 'HeartBeat 2.0: 1 armed; /pulse shows status, /pulse off stops checks.\n' + HEADER
    bullets = ['\n- ' + text for text in texts]
    limit = len(prefix + ''.join(bullets)) - short_by
    monkeypatch.setitem(sys.modules, 'tools.hook_output_spill', NS(
        get_spill_config=lambda: {'enabled': True, 'max_chars': limit}))

    assert owner(engine)['context'] == prefix + ''.join(bullets[:delivered])
    assert engine.store.postcard_batch('sid')['ids'] == ids[:delivered]
    assert [row['id'] for row in cards(engine) if row['reserved_by']] == ids[:delivered]


def test_oldest_first_with_at_most_three_cards(engine, own_turn):
    for n in range(5):
        assert bridge(engine, 'tuck', text=f'{CARD} {n}')['ok']
    end(engine)
    result = owner(engine)['context']
    assert result.splitlines()[-4:] == [HEADER, *[f'- {CARD} {n}' for n in range(3)]]
    finish(engine)
    assert owner(engine, turn='later')['context'].splitlines()[-2:] == [f'- {CARD} {n}' for n in (3, 4)]


def test_overlapping_private_turns_hold_reservation_past_an_hour(engine, tucked):
    topic(engine)
    engine.policy = replace(engine.policy, dm_only=False)
    first = owner(engine)
    assert CARD in first['context']
    before = cards(engine)[0]['reserved_by']
    engine.clock.advance(3601)
    engine.tick()
    assert CARD not in str(owner(engine, key=TOPIC, sid='topic'))
    assert cards(engine)[0]['reserved_by'] == before


def test_archival_keeps_the_live_reservation_until_settlement(engine, tucked):
    assert CARD in owner(engine)['context']
    reservation = cards(engine)[0]['reserved_by']
    engine.clock.advance(7 * 86400)
    engine.tick()
    assert cards(engine)[0]['state'] == 'archived' and cards(engine)[0]['reserved_by'] == reservation
    finish(engine)
    assert cards(engine)[0]['state'] == 'shown' and cards(engine)[0]['reserved_by'] is None


@pytest.mark.parametrize('status', [{'failed': True}, {'interrupted': True}, {'completed': False},
                                    {'completed': None}, {}])
def test_end_without_settling_releases(engine, tucked, status):
    assert CARD in owner(engine)['context']
    finish(engine, request=bool(status), **status)
    assert cards(engine)[0]['state'] == 'tucked' and cards(engine)[0]['reserved_by'] is None
    assert CARD in owner(engine, turn='later')['context']


def test_wrong_turn_cannot_settle_or_release(engine, tucked):
    assert CARD in owner(engine)['context']
    finish(engine, turn='other')
    assert cards(engine)[0]['reserved_by'] and cards(engine)[0]['state'] == 'tucked'
    finish(engine)
    assert cards(engine)[0]['state'] == 'shown'


def test_api_request_before_injection_cannot_settle(engine, tucked):
    assert CARD not in str(owner(engine, stamp=False))
    engine.intake.pre_api_request(session_id='sid', turn_id='owner')
    assert CARD in owner(engine)['context']
    finish(engine, request=False)
    assert cards(engine)[0]['state'] == 'tucked' and cards(engine)[0]['reserved_by'] is None


@pytest.mark.parametrize('resumed', [False, True])
def test_restart_releases_only_abandoned_reservation(engine, tucked, monkeypatch, resumed):
    assert CARD in owner(engine)['context']
    clear_gateway_turn_registry()
    monkeypatch.setattr(engine, 'epoch', serving.backend_epoch('new-process.new-engine'))
    if resumed:
        assert CARD not in str(owner(engine, proof=False, stamp=False))
    engine.tick()
    assert bool(cards(engine)[0]['reserved_by']) == resumed
    if resumed:
        finish(engine)
        assert cards(engine)[0]['state'] == 'tucked' and cards(engine)[0]['reserved_by'] is None
    else:
        assert CARD in owner(engine, turn='later')['context']


def test_session_moved_on_releases_only_without_live_turn(engine, tucked):
    assert CARD in owner(engine)['context']
    topic(engine)
    engine.policy = replace(engine.policy, dm_only=False)
    engine.intake.turns['sid'] = 'later'
    assert CARD not in str(owner(engine, key=TOPIC, sid='topic'))
    del engine.intake.anchors['sid']
    assert CARD in owner(engine, key=TOPIC, sid='topic', turn='second')['context']


def test_reset_releases_the_old_turn_without_session_end(engine, tucked):
    s = engine.store
    topic(engine)
    engine.policy = replace(engine.policy, dm_only=False)
    assert CARD in owner(engine)['context']
    engine.intake.pre_api_request(session_id='sid', turn_id='owner')
    engine.intake.on_session_reset(old_session_id='sid', new_session_id='new-sid')
    engine.tick()
    assert CARD in owner(engine, key=TOPIC, sid='topic', turn='second')['context']
    assert s.postcard_batch('topic')['ids'] == [tucked]
    assert not s.postcard_batch('sid')
    assert 'sid' not in engine.intake.turns and 'sid' not in engine.intake.postcard_calls
    assert cards(engine)[0]['state'] == 'tucked'


def test_compaction_moves_report_and_settles_used_once(engine, tucked):
    assert CARD in owner(engine)['context']
    engine.compression_tip = lambda sid: 'compact' if sid == 'sid' else sid
    engine.intake.pre_api_request(session_id='compact', turn_id='owner')
    assert not engine.store.get_meta('postcard_report:sid')
    receipt = json.loads(engine.store.get_meta('postcard_report:compact'))
    assert receipt['ids'] == [tucked] and receipt['turn'] == 'owner'
    finish(engine, sid='compact', request=False)
    assert cards(engine)[0]['state'] == 'shown'
    assert CARD not in str(owner(engine, sid='compact', turn='later'))


def test_old_turn_state_survives_reload(engine, tucked, reopen):
    state = engine.store.turn_state
    state.__dict__.pop('postcard_calls', None)
    upgraded = reopen()
    assert upgraded.store.turn_state is state
    assert CARD in owner(upgraded)['context']
    upgraded.intake.pre_api_request(session_id='sid', turn_id='owner')
    reloaded = reopen()
    assert reloaded.epoch != upgraded.epoch
    assert reloaded.store.turn_state is state
    finish(reloaded, request=False)
    assert cards(engine)[0]['state'] == 'shown'


def test_pending_cards_in_plain_own_time_but_not_multimodal(engine, tucked, own_turn):
    engine.clock.advance(900)
    context = start_private(engine, own_turn, slot='pending-cards')
    assert 'Pending tucked cards (1)' in context['context'] and CARD in context['context']
    end(engine)
    engine.clock.advance(900)
    assert start_private(engine, own_turn, slot='multimodal-cards', row=[
        {'role': 'user', 'content': [{'type': 'text', 'text': 'hello'}]},
    ]) is None


def test_oversized_own_time_bridge_context_is_omitted(engine, own_turn, monkeypatch):
    s = engine.store
    end(engine)
    engine.clock.advance(900)
    s.bridge_set('Synthetic thread', None, 'X' * 2000)
    for _ in range(3):
        s.bridge_count_untouched(())
    seed(engine)
    monkeypatch.setitem(sys.modules, 'tools.hook_output_spill', NS(
        get_spill_config=lambda: {'enabled': True, 'max_chars': 2000}))
    assert start_private(engine, own_turn, slot='oversized-bridge') is None
    active, _ = s.bridge_threads_text(context=True)
    assert active['asked_shelve_at'] is None
    assert not s.postcard_batch('sid')


def seed(e, *, key=KEY, text=CARD, state='tucked', created=None):
    result = e.store.postcard_insert(key, [text], state=state, source='import')
    assert result['ok'], result
    row = next(row for row in cards(e) if row['session_key'] == key and row['text'] == text)
    if created is not None:
        e.store.connection.execute('UPDATE postcards SET created_at=? WHERE id=?', (created, row['id']))
    return row['id']


@pytest.mark.parametrize('root_state,child_state,winner', [
    ('withdrawn', 'archived', 'archived'), ('tucked', 'archived', 'tucked'),
    ('tucked', 'shown', 'shown'), ('shown', 'withdrawn', 'shown'),
])
def test_fold_merges_duplicate_precedence_and_earliest(engine, root_state, child_state, winner):
    s = engine.store
    now = engine.clock.now()
    root = seed(engine, state=root_state, created=now - 100)
    seed(engine, key='child', state=child_state, created=now - 200)
    unique = seed(engine, key='child', text='Unique card')
    s.cas_session(KEY, {'platform': 'telegram'}, platform='desktop')
    s.upsert_session(Session('child', 'tui', 'dm', 'child', 'child-sid'))
    assert s.fold_chat(KEY, ['child']) == {'child'}
    merged, moved = cards(engine)
    assert (merged['id'], merged['state'], merged['created_at']) == (root, winner, now - 200)
    assert moved['id'] == unique and moved['session_key'] == KEY


def test_fold_carries_live_reservation_and_remaps_report(engine):
    s = engine.store
    root = seed(engine, state='archived')
    seed(engine, key='child')
    mark(engine)
    assert CARD in owner(engine)['context']
    s.cas_session(KEY, {'platform': 'telegram'}, platform='desktop')
    s.upsert_session(Session('child', 'tui', 'dm', 'child', 'child-sid'))
    assert s.fold_chat(KEY, ['child']) == {'child'}
    receipt = json.loads(s.get_meta('postcard_report:sid'))
    assert receipt['ids'] == [root]
    surviving, = cards(engine)
    assert surviving['id'] == root and surviving['state'] == 'tucked' and surviving['reserved_by']
    topic(engine)
    engine.policy = replace(engine.policy, dm_only=False)
    assert CARD not in str(owner(engine, key=TOPIC, sid='topic'))
    finish(engine)
    assert cards(engine)[0]['state'] == 'shown'


def test_fold_keeps_the_reservation_from_an_archived_losing_row(engine):
    s = engine.store
    child = seed(engine, key='child', created=engine.clock.now() - 7 * 86400)
    mark(engine)
    assert CARD in owner(engine)['context']
    assert s.postcard_batch('sid')['ids'] == [child]
    engine.tick()
    assert cards(engine)[0]['state'] == 'archived'
    root = seed(engine)
    s.cas_session(KEY, {'platform': 'telegram'}, platform='desktop')
    s.upsert_session(Session('child', 'tui', 'dm', 'child', 'child-sid'))
    assert s.fold_chat(KEY, ['child']) == {'child'}
    assert s.postcard_batch('sid')['ids'] == [root]
    topic(engine)
    engine.policy = replace(engine.policy, dm_only=False)
    assert CARD not in str(owner(engine, key=TOPIC, sid='topic'))
    assert not s.postcard_batch('topic')
    finish(engine)
    surviving, = cards(engine)
    assert surviving['state'] == 'shown' and surviving['reserved_by'] is None


def test_fold_of_two_live_duplicates_keeps_the_other_turns_hold(engine):
    s = engine.store
    topic(engine)
    engine.policy = replace(engine.policy, dm_only=False)
    mark(engine)
    seed(engine, text='first filler')
    seed(engine, text='second filler')
    root = seed(engine)
    child = seed(engine, key='child')
    assert CARD in owner(engine)['context']
    assert CARD in owner(engine, key=TOPIC, sid='topic')['context']
    assert s.postcard_batch('topic')['ids'] == [child]
    s.cas_session(KEY, {'platform': 'telegram'}, platform='desktop')
    s.upsert_session(Session('child', 'tui', 'dm', 'child', 'child-sid'))
    assert s.fold_chat(KEY, ['child']) == {'child'}
    finish(engine, failed=True)
    assert s.postcard_batch('topic')['ids'] == [root]
    assert json.loads(cards(engine)[-1]['reserved_by'])['session_id'] == 'topic'
    finish(engine, sid='topic')
    assert cards(engine)[-1]['state'] == 'shown'


def test_archive_at_seven_days(engine):
    now = engine.clock.now()
    seed(engine, created=now - 7 * 86400 + 1)
    engine.tick()
    assert cards(engine)[0]['state'] == 'tucked'
    engine.clock.advance(1)
    engine.tick()
    first, = cards(engine)
    assert first['state'] == 'archived' and first['archived_at'] == now + 1


def test_hourly_tick_prunes_old_closed_span_and_floor_only(engine):
    s, now = engine.store, engine.clock.now()
    wake = own(engine)
    old = Span(KEY, wake.id, now - 31 * 86400, now - 31 * 86400 + 60, 1, 60)
    young = Span(KEY, wake.id, now - 29 * 86400, now - 29 * 86400 + 60, 1, 60)
    for span in (young, old):
        s.span_create(span)
        if span is old:
            dedupe = f'span:{span.id}:1'
            s.span_add_occurrence(wake.id, span.id, [])
            assert s.claim(wake.id, dedupe, epoch=engine.epoch, pid=os.getpid())
            assert s.start(wake.id, dedupe, attempt=1)
        s.span_close(span, 'done')
    floor = SPAN_FLOOR_PREFIX + old.id
    assert s.get_meta(floor)
    thread_id = s.bridge_set('Retained thread', None, '')
    card_ids = [seed(engine, text=f'{CARD} {state}', state=state, created=old.opened_at)
                for state in ('tucked', 'shown', 'archived', 'withdrawn')]
    engine.tick()
    assert {span.id for span in s.span_list()} == {old.id, young.id}
    assert s.get_meta(floor)

    engine.clock.advance(3600)
    engine.tick()
    assert float(s.get_meta('last_gc_at')) == now + 3600
    assert s.span_get(old.id) is None
    assert s.get_meta(floor) is None
    assert s.span_get(young.id) is not None
    assert [card['id'] for card in cards(engine)] == card_ids
    assert s.bridge_active_id() == thread_id


def test_hourly_tick_keeps_a_span_still_open_at_gc(engine, monkeypatch):
    s, now = engine.store, engine.clock.now()
    wake = own(engine)
    opened = now - 31 * 86400
    span = Span(KEY, wake.id, opened, opened + 60, 1, 60)
    s.span_create(span)
    # Isolate retention from the preceding B1 span scheduler, which would close this fixture.
    monkeypatch.setattr(engine, 'spans', lambda: None)
    engine.clock.advance(3600)
    engine.tick()
    assert float(s.get_meta('last_gc_at')) == now + 3600
    assert s.span_get(span.id).closed_at is None


def test_hourly_tick_leaves_foreign_spans_and_floors(engine):
    s, now = engine.store, engine.clock.now()
    key = 'backend-chat'
    s.upsert_session(Session(key, 'desktop', 'dm', 'local', 'local-sid'))
    assert s.stamp_backend(key)
    wake = s.create_wake(Wake(key, 'Synthetic backend wake', 'at', status='done'))
    opened = now - 31 * 86400
    span = Span(key, wake.id, opened, opened + 60, 1, 60, closed_at=opened + 60)
    s.span_create(span)
    floor = SPAN_FLOOR_PREFIX + span.id
    s.set_meta(floor, str(opened + 3600))

    engine.tick()
    assert float(s.get_meta('last_gc_at')) == now
    with Store(s.path, engine.clock, backend=True) as backend:
        assert backend.span_get(span.id) == span
        assert backend.get_meta(floor) == str(opened + 3600)


def test_archival_respects_session_host(engine):
    s = engine.store
    old = engine.clock.now() - 7 * 86400
    s.upsert_session(Session('backend-chat', 'desktop', 'dm', 'local', 'local-sid'))
    seed(engine, created=old)
    seed(engine, key='backend-chat', created=old)
    assert s.stamp_backend('backend-chat')
    backend = Store(s.path, engine.clock, backend=True)
    try:
        with backend.atomic():
            backend.postcard_archive(engine.clock.now())
        assert [card['state'] for card in cards(engine)] == ['tucked', 'archived']
        engine.tick()
        assert [card['state'] for card in cards(engine)] == ['archived', 'archived']
    finally:
        backend.close()


def test_list_pages_shown_and_archived_newest_first(engine, own_turn):
    for n in range(25):
        seed(engine, text=f'archive {n}', state='archived' if n % 2 else 'shown')
    seed(engine)
    seed(engine, key='child', text='Another chat tucked')
    seed(engine, text='Withdrawn', state='withdrawn')
    first = bridge(engine, 'list')
    assert [r['text'] for r in first['tucked']] == [CARD]
    assert [r['text'] for r in first['postcards']] == [f'archive {n}' for n in range(24, 4, -1)]
    second = bridge(engine, 'list', before=first['postcards'][-1]['id'])
    assert [r['text'] for r in second['postcards']] == [f'archive {n}' for n in range(4, -1, -1)]


@pytest.fixture
def workspace(engine, tmp_path, monkeypatch):
    work = tmp_path / 'work'
    work.mkdir()
    monkeypatch.setattr(own_time_file, '_workspace', lambda _: work)
    return work


@pytest.mark.parametrize(('split', 'data', 'expected'), [
    ('rule', 'first\n --- \nkept\n---\nsecond\n---\nfirst\n --- \nkept', ['first\n --- \nkept', 'second']),
    ('heading', '## First\nhello\n### subheading\n## Second\nworld\n## First\nhello\n### subheading',
     ['## First\nhello\n### subheading', '## Second\nworld']),
    ('paragraph', 'first\ncontinued\n\nsecond\n \nfirst\ncontinued', ['first\ncontinued', 'second']),
])
def test_import_split_duplicate_and_counts_only(engine, own_turn, workspace, split, data, expected):
    path = workspace / 'postcards.md'
    path.write_text(data)
    before = path.stat()
    receipt = bridge(engine, 'import', path=path.name, split=split)
    assert receipt == {'ok': True, 'imported': 2, 'duplicates_skipped': 1}
    again = bridge(engine, 'import', path=path.name, split=split)
    assert again == {'ok': True, 'imported': 0, 'duplicates_skipped': 3}
    assert [row['text'] for row in cards(engine)] == expected
    assert all(row['source'] == 'import' and row['state'] == 'archived' for row in cards(engine))
    assert path.read_text() == data and path.stat().st_mtime_ns == before.st_mtime_ns


@pytest.mark.parametrize(('case', 'error'), [
    ('oversize_file', 'import_file'), ('oversize_cards', 'import_card_length'),
    ('too_many', 'import_card_count'), ('cap', 'tucked_cap'), ('outside', 'import_file'),
    ('missing', 'import_file'), ('empty', 'import_file'), ('invalid_split', 'invalid_import'),
    ('invalid_state', 'invalid_import'),
])
def test_import_refusal_writes_nothing(engine, own_turn, workspace, case, error):
    path = workspace / 'postcards.md'
    data, split, state = 'first\n---\nsecond', 'rule', 'archived'
    requested = path.name
    if case == 'oversize_file':
        data = 'á' * (32 * 1024 + 1)
    elif case == 'oversize_cards':
        data = 'good\n---\n' + 'x' * 1001 + '\n---\n' + 'y' * 1001
    elif case == 'too_many':
        data = '\n---\n'.join(str(n) for n in range(201))
    elif case == 'cap':
        for n in range(4):
            seed(engine, text=f'existing {n}')
        state = 'tucked'
    elif case == 'outside':
        path = workspace.parent / path.name
        requested = '../' + path.name
    elif case == 'missing':
        requested = 'absent'
    elif case == 'empty':
        data = ' \n'
    elif case == 'invalid_split':
        split = 'page'
    elif case == 'invalid_state':
        state = 'shown'
    path.write_text(data)
    before = engine.store.connection.total_changes
    receipt = bridge(engine, 'import', path=requested, split=split, state=state)
    assert receipt['error'] == error and engine.store.connection.total_changes == before
    if case == 'oversize_cards':
        assert receipt['cards'] == [2, 3]
    assert path.read_text() == data


def test_import_uses_64_kib_without_changing_note_limit(engine, own_turn, workspace):
    path = workspace / 'postcards.md'
    data = '\n---\n'.join(f'{n:02d}' + 'x' * 990 for n in range(10))
    path.write_text(data)
    assert len(path.read_bytes()) > 8192
    assert own_time_file.read_note_file(path.name, engine.ctx._manager) == (None, 'file is larger than 8 KiB')
    assert bridge(engine, 'import', path=path.name, split='rule')['imported'] == 10


def test_tucked_import_counts_only_new_texts_towards_cap(engine, own_turn, workspace):
    for n in range(4):
        seed(engine, text=f'existing {n}')
    (workspace / 'postcards.md').write_text('existing 0\n---\nnew\n---\nnew')
    assert bridge(engine, 'import', path='postcards.md', split='rule', state='tucked') == {
        'ok': True, 'imported': 1, 'duplicates_skipped': 2,
    }
    assert len(cards(engine)) == 5 and all(card['state'] == 'tucked' for card in cards(engine))


def test_unused_postcards_do_not_add_context_or_receipts(engine):
    assert owner(engine) is None
    assert engine.store.get_meta('postcard_report:sid') is None
