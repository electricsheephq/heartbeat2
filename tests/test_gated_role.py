"""Gated roles through the fake gateway, real scheduler and durable store."""
from dataclasses import replace
import json
from types import SimpleNamespace

import pytest

from heartbeat2 import commands, governor
from heartbeat2.model import Session
from test_engine import KEY, arm, end, engine, pending, session, start
from test_v0411_role_handoff import create, finish_source, inbox, pair
from test_v03_u3 import priced


@pytest.fixture(autouse=True)
def temporary_hermes_home(tmp_path, monkeypatch):
    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    monkeypatch.setattr(commands, 'session_env', lambda name: KEY if name == 'HERMES_SESSION_KEY' else '')


def gate(e, role, kind='command', **trigger):
    if kind == 'command':
        trigger = {'fire_on': 'json', 'check_every': '5m', **trigger}
    w = arm(e, kind, title='Waiting work', trigger_json={'kind': kind, **trigger})
    e.store.set_meta('handoff_to:'+w.id, role.id)
    return w


def check(e, w, items=None, *, fire=True, fingerprint='same', message='Work waiting'):
    w = e.store.get_wake(w.id)
    e.clock.advance(max(0, w.next_due_at-e.clock.now()))
    state = {'fingerprint': fingerprint, 'value': {} if items is None else {'items': items}}
    e.probe_runner = lambda _: {'fire': fire, 'message': message, 'state': state}
    e.probes()


def pulse(e, text):
    return commands.handle(text, SimpleNamespace(get_engine=lambda: e))


def dispatch_target(e, role):
    e.times()
    o, = e.store.list_occurrences(role.id, state='pending')
    before = len(e.ctx.calls)
    e.dispatch(o)
    assert len(e.ctx.calls) == before+1
    start(e)
    assert e.intake.flights['sid'].wake_id == role.id
    return o, e.ctx.calls[-1][0]


def prior_noop(e, role, n):
    key = f'prior:{n}'
    pending(e, role, key)
    assert e.store.claim(role.id, key, epoch=e.epoch, pid=1)
    attempt = e.store.get_occurrence(role.id, key).attempt
    assert e.store.start(role.id, key, attempt=attempt)
    assert e.store.finish(role.id, key, attempt=attempt, outcome='no_change')


# 1. A JSON gate advances only its role.
def test_json_gate_hands_off_without_a_turn_or_spend(engine, monkeypatch):
    from heartbeat2 import probes
    e = engine
    e.policy = replace(e.policy, probe_commands='echo')
    role = create(e)
    w = gate(e, role, command=['echo'])
    before = e.daily(KEY)
    payload = {'fire':True,'message':'Work waiting'*100,'state':{'items':['a','b','a']}}
    monkeypatch.setattr(probes, '_run_command', lambda *_: (0,json.dumps(payload).encode(),b''))
    e.probes()
    item, = inbox(e, role)
    assert item == {'from': w.id, 'title': 'Waiting work', 'message': ('Work waiting'*100)[:500],
                    'items_new': 2, 'at': e.clock.now(), 'gate': True, 'occ': item['occ']}
    assert e.store.get_wake(role.id).next_due_at == e.clock.now()
    e.dispatch_pending()
    assert not e.ctx.calls and not e.store.list_occurrences(w.id)
    assert e.daily(KEY) == before
    assert e.store.agent_cost_today(KEY, 'UTC')['cost_microusd'] == 0
    payload.update(fire=False,state={'items':[]})
    e.clock.advance(300)
    e.probes()
    assert inbox(e, role) == [item]


# 2. Standing work uses the last successful handed set and the re-fire interval.
@pytest.mark.parametrize('interval', [None, '1h'])
def test_same_smaller_empty_refire_and_fingerprint(engine, interval):
    e = engine
    role = create(e)
    w = gate(e, role, **({'refire_after': interval} if interval else {}))
    check(e, w, ['a', 'b'])
    first = e.clock.now()
    check(e, w, ['b', 'a', 'a'])
    check(e, w, ['a'])
    assert [item['items_new'] for item in inbox(e, role)] == [2]
    e.clock.advance(first+(3600 if interval else 14400)-e.clock.now())
    check(e, w, ['a'])
    check(e, w, [])
    assert [item['items_new'] for item in inbox(e, role)] == [2, 0]
    check(e, w, fingerprint='fp1')
    check(e, w, fingerprint='fp1')
    check(e, w, fingerprint='fp2')
    assert [item['items_new'] for item in inbox(e, role)] == [2, 0, 1, 1]


# 3. Invalid destinations leave the waiting set eligible for the next check.
@pytest.mark.parametrize('invalid', ['nonrole', 'another_chat', 'proposed'])
def test_target_checks_log_and_do_not_spend_waiting_items(engine, caplog, invalid):
    caplog.set_level('INFO', logger='heartbeat2')
    e = engine
    role = create(e)
    w = gate(e, role)
    if invalid == 'another_chat':
        e.store.upsert_session(Session('foreign', 'telegram', 'dm', 'foreign', 'foreign'))
        target = e.store.create_wake(replace(role, id='w_foreign', session_key='foreign'))
        e.store.set_meta('handoff_to:'+w.id, target.id)
    else:
        status = 'proposed' if invalid == 'proposed' else 'active'
        assert e.store.cas_wake(role.id, 'active', status=status, role=invalid != 'nonrole')
        target = role
    check(e, w, ['a'])
    assert not inbox(e, target) and not e.store.get_meta('gate_handed:'+w.id)
    assert not e.store.list_occurrences(w.id)
    assert any('gate handoff' in row.message for row in caplog.records)
    if invalid == 'another_chat':
        e.store.set_meta('handoff_to:'+w.id, role.id)
    else:
        assert e.store.cas_wake(role.id, status, status='active', role=True)
    check(e, w, ['a'])
    assert inbox(e, role)[0]['items_new'] == 1


# 4. Only idle pauses lift. Both active cap scopes are exercised.
@pytest.mark.parametrize('reason', ['governor:noop', 'governor:ratio', 'command', 'governor:error', 'governor:ignored'])
def test_gate_lifts_only_idle_pauses(engine, reason):
    e = engine
    role = create(e)
    w = gate(e, role)
    assert e.store.cas_wake(role.id, 'active', status='paused', status_reason=reason,
                            noop_streak=e.policy.noop_pause_after)
    check(e, w, ['a'])
    current = e.store.get_wake(role.id)
    if reason in {'governor:noop', 'governor:ratio'}:
        assert current.status == 'active' and current.next_due_at == e.clock.now()
        assert inbox(e, role)[0]['items_new'] == 1
        assert not e.store.get_meta('card:'+role.id)
        # A lifted role starts its idle accounting afresh, as after /pulse keep.
        assert current.noop_streak == 0
        assert float(e.store.get_meta('ratio_since:'+role.id)) == e.clock.now()
        dispatch_target(e, role)
        end(e)
        current = e.store.get_wake(role.id)
        assert current.status == 'active' and current.noop_streak == 0
        assert governor.pause_rule(e, current) is None
    else:
        assert (current.status, current.status_reason) == ('paused', reason)
        assert not inbox(e, role) and not e.store.get_meta('gate_handed:'+w.id)
        assert not e.store.list_occurrences(w.id)


@pytest.mark.parametrize('cap,reason', [('max_active','max_active'), ('max_active_profile','global_max_active')])
def test_idle_pause_holds_at_active_cap_then_retries(engine, cap, reason):
    e = engine
    role = create(e)
    w = gate(e, role)
    e.store.cas_wake(role.id, 'active', status='paused', status_reason='governor:noop')
    policy = e.policy
    e.policy = replace(policy, **{cap: 1})
    check(e, w, ['a'])
    assert e.store.get_wake(role.id).status_reason == 'governor:noop'
    assert not inbox(e, role) and reason in pulse(e, 'why '+role.id)
    e.policy = policy
    check(e, w, ['a'])
    assert e.store.get_wake(role.id).status == 'active'
    assert inbox(e, role)[0]['items_new'] == 1


# 5. Real role turn completion, with both a no-op and useful outcome.
@pytest.mark.parametrize('outcome', ['no_change', 'progress'])
def test_new_work_preserves_streak_and_is_excluded_from_ratio(engine, outcome):
    e = engine
    role = create(e, budget={'turns_per_day': 12})
    w = gate(e, role)
    for n in range(11):
        prior_noop(e, role, n)
    e.store.cas_wake(role.id, 'active', noop_streak=3)
    check(e, w, ['a'])
    o, prompt = dispatch_target(e, role)
    assert 'Work waiting' in prompt
    end(e, outcome, False)
    current = e.store.get_wake(role.id)
    # New gate work never adds to the streak; a useful turn still clears it.
    assert current.noop_streak == (3 if outcome == 'no_change' else 0)
    assert governor.pause_rule(e, current) is None
    prior_noop(e, role, 11)
    assert governor.pause_rule(e, current) == 'ratio'
    e.store.cas_wake(role.id, 'active', ignored_streak=e.policy.ignored_pause_after)
    assert governor.pause_rule(e, e.store.get_wake(role.id)) == 'ignored'
    e.store.cas_wake(role.id, 'active', ignored_streak=0, error_streak=e.policy.error_pause_after)
    assert governor.pause_rule(e, e.store.get_wake(role.id)) == 'error'
    assert e.store.get_occurrence(role.id, o.dedupe_key).state == 'done'


@pytest.mark.parametrize('refire', [False, True])
def test_six_ordinary_noops_still_pause_a_gated_role(engine, refire):
    e = engine
    role = create(e, budget={'turns_per_day': 12})
    w = gate(e, role, refire_after='1h')
    if refire:
        check(e, w, ['a'])
        dispatch_target(e, role)
        end(e, 'no_change', False)
        assert e.store.get_wake(role.id).noop_streak == 0
    else:
        check(e, w, [], fire=False)
        assert 'gated role' in pulse(e, 'status')
    for n in range(6):
        if refire:
            e.clock.advance(3600)
            check(e, w, ['a'])
            assert inbox(e, role)[0]['items_new'] == 0
        else:
            e.clock.advance(e.store.get_wake(role.id).next_due_at-e.clock.now())
        dispatch_target(e, role)
        end(e, 'no_change', False)
        assert e.store.get_wake(role.id).noop_streak == n+1
    assert e.store.get_wake(role.id).status_reason == 'governor:noop'


# 6. Existing message holds and turn-level dispatch fences still apply.
@pytest.mark.parametrize('limit', ['quiet_hours', 'unanswered', 'daily_message_cap',
                                  'daily_model_cap', 'daily_cost_cap', 'role_budget', 'emergency_stop'])
def test_role_dispatch_still_obeys_existing_limits(engine, limit):
    e = engine
    role = create(e, budget={'turns_per_day': 1})
    w = gate(e, role)
    if limit == 'quiet_hours':
        e.policy = replace(e.policy, quiet_hours='00:00-23:59')
    if limit == 'unanswered':
        session(e, unanswered_count=e.policy.max_unanswered)
    if limit == 'daily_message_cap':
        e.ledger(role, delivered=e.policy.max_messages_per_day)
    if limit == 'daily_model_cap':
        e.ledger(role, model_turns=e.policy.max_model_wakes_per_day)
    if limit == 'daily_cost_cap':
        e.policy = replace(e.policy, daily_cost_limit_usd=1)
        priced(e, arm(e), 1000000)
    if limit == 'role_budget':
        e.dispatch(pending(e, role, 'prior'))
        start(e)
        end(e, 'progress', False)
        e.clock.advance(601)
        e.ctx.calls.clear()
    check(e, w, ['a'])
    assert len(inbox(e, role)) == 1
    e.times()
    o, = e.store.list_occurrences(role.id, state='pending')
    if limit == 'emergency_stop':
        e.paused = lambda: True
    e.dispatch(o)
    current = e.store.get_occurrence(role.id, o.dedupe_key)
    if limit in {'quiet_hours', 'unanswered', 'daily_message_cap'}:
        assert len(e.ctx.calls) == 1 and current.force_silent
        assert current.held_reason == 'message_held:'+limit
    else:
        assert not e.ctx.calls and inbox(e, role)
        assert current.state == ('pending' if limit == 'emergency_stop' else 'skipped')
        assert current.error == ('' if limit == 'emergency_stop' else limit)


# 7. Event filters still apply and each match hands over new work.
@pytest.mark.parametrize('kind,field', [('kanban_completed','task_id'), ('kanban_blocked','task_id'),
                                      ('kanban_worker_exited','task_id'), ('reaction','message_id'),
                                      ('message_edited','message_id')])
def test_event_gate_hands_off_each_matching_event(engine, kind, field):
    e = engine
    role = create(e)
    armed = e.tool.handle(dict(action='create', note='Match event', handoff_to=role.id,
                               trigger={'kind':kind,field:'wanted'}), session_id='sid')
    assert armed.get('ok'), armed
    w = e.store.get_wake(armed['wake']['id'])
    for n, value in enumerate(['other', 'wanted', 'wanted']):
        e.store.add_event(kind, str(n), {field:value, 'text':'outside event text'}, session_key=KEY)
    e.events()
    assert not e.store.list_occurrences(w.id)
    e.dispatch_pending()
    assert not e.ctx.calls
    items = inbox(e, role)
    assert len(items) == 2 and len({item['occ'] for item in items}) == 2
    assert all(item['gate'] and item['items_new'] == 1 and 'outside event text' not in item['message']
               for item in items)
    e.store.cas_wake(role.id, 'active', noop_streak=5)
    dispatch_target(e, role)
    end(e)
    assert e.store.get_wake(role.id).noop_streak == 5


# 8. Tool creation, update, and existing trust checks.
@pytest.mark.parametrize('kind,mode', [('url', None), ('file', None), ('command', 'change'),
                                       ('command', 'success'), ('command', 'failure')])
def test_unsupported_gate_kinds(engine, kind, mode):
    e = engine
    role = create(e)
    trigger = {'kind':kind, **({'fire_on':mode} if mode else {})}
    assert e.tool.handle(dict(action='create', note='Check', trigger=trigger, handoff_to=role.id),
                         session_id='sid') == {'error':'handoff_gate_kinds'}


def test_gate_creation_update_and_untrusted_refusal(engine):
    e = engine
    e.policy = replace(e.policy, probe_commands='echo')
    role = create(e)
    trigger = {'kind':'command', 'command':['echo'], 'fire_on':'json', 'refire_after':'24h'}
    args = dict(action='create', note='Check', trigger=trigger, handoff_to=role.id)
    assert e.tool.handle(args, session_id='sid')['ok']
    for value in ('59m', '25h'):
        assert not e.tool.handle({**args, 'trigger':{**trigger, 'refire_after':value}}, session_id='sid').get('ok')
    w = arm(e, 'command', trigger_json=trigger, deadline_at=e.clock.now())
    pending(e, w, 'queued-before-conversion')
    update = dict(action='update', id=w.id, handoff_to=role.id)
    assert e.tool.handle(update, session_id='sid')['ok']
    e.times()
    e.dispatch_pending()
    assert not e.ctx.calls and not e.store.list_occurrences(w.id, state='pending')
    assert e.tool.handle({**update, 'trigger':{**trigger, 'fire_on':'success'}},
                         session_id='sid') == {'error':'handoff_gate_kinds'}
    check(e, w, ['a'])
    dispatch_target(e, role)
    assert e.tool.handle(update, session_id='sid') == {'error':'untrusted_handoff'}
    assert e.tool.handle(args, session_id='sid') == {'error':'untrusted_handoff'}


def test_gate_target_must_be_active_at_arming(engine):
    e = engine
    e.policy = replace(e.policy, probe_commands='echo')
    role = create(e)
    e.store.cas_wake(role.id, 'active', status='paused', status_reason='command')
    result = e.tool.handle(dict(action='create', note='Check', handoff_to=role.id,
                            trigger={'kind':'command','command':['echo'],'fire_on':'json'}), session_id='sid')
    assert result.get('error') == 'handoff_target'


# 9. The original stored handoff bytes and ordinary watcher path survive adding a gate.
def test_v064_store_without_gate_metadata_preserves_existing_paths(engine):
    e = engine
    source, target = pair(e)
    old = arm(e, 'command', trigger_json={'fire_on':'json'})
    assert not e.store.session_meta_keys('gate_handed:')
    result = finish_source(e, source, summary='Original result')
    key = 'handoff_in:'+target.id
    original = json.dumps([{'from':source.id,'title':'Research','summary':'Original result',
                            'occ':result.id,'at':e.clock.now()}])
    assert e.store.get_meta(key).encode() == original.encode()
    check(e, old, ['a'])
    o, = e.store.list_occurrences(old.id, state='pending')
    assert o.payload_json == [{'message':'Work waiting'}]
    assert e.store.get_meta(key).encode() == original.encode()
    check(e, gate(e, target), ['a'])
    combined = e.store.get_meta(key).encode()
    assert combined.startswith(original.encode()[:-1]+b', ')
    assert inbox(e, target)[1]['gate']
    e.clock.advance(601)
    _, prompt = dispatch_target(e, target)
    assert 'Original result' in prompt and 'Work waiting' in prompt
    end(e)
    assert e.store.get_meta(key).encode() == b'[]'


# 10. Visibility includes the last observation, pending new work and a hold reason.
def test_why_and_status_show_gates_and_held_work(engine):
    e = engine
    role = create(e)
    w = gate(e, role)
    assert 'gated role' in pulse(e, 'status')
    assert role.id in pulse(e, 'why '+w.id)
    check(e, w, ['a', 'b'])
    output = pulse(e, 'why '+role.id)
    assert w.id in output and 'last check' in output and 'fire' in output and '2 items' in output
    assert '2 new items since last turn' in output and 'next re-fire' in output
    dispatch_target(e, role)
    end(e)
    assert '0 new items since last turn' in pulse(e, 'why '+role.id)
    assert 'paused' in pulse(e, 'pause '+role.id)
    check(e, w, ['a', 'c'])
    assert 'held: command' in pulse(e, 'why '+role.id)
    assert '1 new waiting' in pulse(e, 'why '+role.id)
    check(e, w, [], fire=False)
    assert 'no work' in pulse(e, 'why '+role.id)
    e.clock.advance(300)
    e.probe_runner = lambda _: {'error':'probe_failed'}
    e.probes()
    assert ', error, 0 items' in pulse(e, 'why '+role.id)


# Guard: a gate's read-check-append runs inside evaluate()'s store transaction, as role-to-role handoffs do.
def test_gate_handoff_appends_inside_one_transaction(engine, monkeypatch):
    e = engine
    role = create(e)
    w = gate(e, role)
    seen = []
    original = e.append_handoff

    def append(*args, **kwargs):
        seen.append(e.store.connection.in_transaction)
        return original(*args, **kwargs)

    monkeypatch.setattr(e, 'append_handoff', append)
    check(e, w, ['a'])
    assert seen == [True]
    assert inbox(e, role)[0]['items_new'] == 1
