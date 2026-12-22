"""Own-time span acceptance with the production gate and a fake clock."""
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from heartbeat2 import commands, governor
from heartbeat2.intake import GOAL_PREFIXES, HB_PREFIX, Intake, limits_fingerprint

# Hermes goal prompts as they arrive (hermes_cli/goals/manager.py, goals/kanban_loop.py at v1.0.3 and v1.0.7).
BLOCKER_PROMPT = '[Checking the blocker on your paused goal]\nGoal: ship the report'
KANBAN_PROMPT = '[Continuing toward this kanban task — judge says it is not done yet]\nReason: no summary yet'
FINALIZE_PROMPT = '[The work looks complete, but the task is still open]\nReason: no terminal board call'
from heartbeat2.model import RUN_KEY_PREFIX, span_next_due
from heartbeat2.policy import Policy
from heartbeat2.poller import Poller
from heartbeat2.schedule import local_day
from conftest import clear_gateway_turn_registry
from test_engine import KEY, admit, arm, end, engine, pending, session, start
from test_telegram_grants import rig
from test_v013b import replay
from test_v03_u3 import own


def owner(e, text='Take some time', *, sid='sid', turn='owner-turn', history=None):
    admit(e)
    e.intake.pre_llm_call(session_id=sid, turn_id=turn, user_message=text, platform='telegram',
                          conversation_history=history)


def open_span(e, **args):
    owner(e)
    result = e.tool.handle({'action': 'span', **args}, session_id='sid')
    e.intake.on_session_end(session_id='sid', turn_id='owner-turn')
    assert result.get('ok'), result
    return e.store.span_list(KEY, open_only=True)[0], result


def command(e, monkeypatch, args):
    monkeypatch.setattr(commands, 'session_env', lambda name: KEY if name == 'HERMES_SESSION_KEY' else '')
    return commands.handle(args, SimpleNamespace(get_engine=lambda: e))


def rows(e, span):
    return e.store.span_occurrences(span.id)


def test_settings_schema_bounds_and_fingerprint():
    schema = yaml.safe_load((Path(__file__).parents[1] / 'plugin.yaml').read_text())['config_schema']
    for key, default, low, high in [('own_time_span_minutes', 60, 0, 180),
                                    ('own_time_span_turns', 4, 1, 8),
                                    ('own_time_spans_per_day', 2, 0, 6)]:
        setting = schema[key]
        assert setting['label'] and (setting['default'], setting['min'], setting['max']) == (default, low, high)
        assert getattr(Policy(), key) == default
        for value in (low, high):
            configured = Policy.from_settings({key: value})
            assert getattr(configured, key) == value
            assert limits_fingerprint(configured) == limits_fingerprint(Policy())
        for value in (low - 1, high + 1):
            with pytest.raises(ValueError):
                Policy.from_settings({key: value})


@pytest.mark.parametrize('case', ['unproved', 'expired', 'other_wake', 'other_session', 'missing_sid',
                                  'goal', 'goal_quality', 'goal_blocker', 'kanban_goal', 'kanban_finalize', 'heartbeat', 'prefixed_history',
                                  'invalid_flight', 'other_chat_owner', 'backend', 'backend_unavailable'])
def test_open_requires_current_chat_owner_or_valid_own_time_flight(engine, monkeypatch, case):
    e = engine
    w = own(e)
    sid = 'sid'
    expected = 'not_owner_turn'
    if case in {'goal', 'goal_quality', 'goal_blocker', 'kanban_goal', 'kanban_finalize', 'heartbeat'}:
        owner(e, {'goal': GOAL_PREFIXES[0], 'goal_quality': GOAL_PREFIXES[1], 'goal_blocker': BLOCKER_PROMPT,
                  'kanban_goal': KANBAN_PROMPT, 'kanban_finalize': FINALIZE_PROMPT, 'heartbeat': HB_PREFIX}[case])
    elif case == 'prefixed_history':
        owner(e, history=[{'role': 'user', 'content': HB_PREFIX}])
    elif case == 'expired':
        owner(e)
        e.intake.on_session_end(session_id=sid, turn_id='owner-turn')
    elif case == 'other_chat_owner':
        owner(e)
        e.intake.bindings[sid] = 'other-chat'
    elif case in {'other_wake', 'other_session', 'missing_sid', 'invalid_flight'}:
        w = arm(e, 'every') if case == 'other_wake' else w
        e.dispatch(pending(e, w))
        start(e)
        if case == 'other_session': sid = 'different'
        if case == 'missing_sid': sid = ''
        if case == 'invalid_flight': e.intake.flights[sid].invalid = True
    elif case == 'backend':
        owner(e)
        monkeypatch.setattr(e.store, 'backend', True)
        expected = 'backend_schedule_only'
    elif case == 'backend_unavailable':
        monkeypatch.setattr(e.tool, 'app_backend_unavailable', lambda **_: True)
        expected = 'backend_schedule_only'
    result = e.tool.handle({'action': 'span'}, session_id=sid)
    assert result.get('error') == expected and result.get('detail')
    monkeypatch.setattr(e.store, 'backend', False)
    assert not e.store.span_list(KEY)


@pytest.mark.parametrize('compressed', [False, True], ids=['original', 'compressed'])
def test_internal_notification_cannot_open_span_with_chat_owner_evidence(engine, compressed):
    e = engine
    own(e)
    text = 'Internal notification'
    owner(e, text, history=[{'role': 'user', 'content': text, 'display_kind': 'internal_notification'}])
    assert e.intake.owner_turns['sid'] == 'owner-turn'
    assert e.tool.handle({'action': 'span'}, session_id='sid').get('error') == 'not_owner_turn'
    if compressed:
        e.compression_tip = lambda sid: 'compressed' if sid == 'sid' else sid
        assert e.tool.handle({'action': 'span'}, session_id='compressed').get('error') == 'not_owner_turn'
        assert e.intake.owner_turns['compressed'] == 'owner-turn'
    assert not e.store.span_list(KEY)


@pytest.mark.parametrize('display_kind', [None, 'internal_notification'])
def test_open_inside_own_time_does_not_count_parent_or_create_a_wake(engine, display_kind):
    e = engine
    w = own(e)
    e.dispatch(pending(e, w, 'regular'))
    text = e.ctx.calls[-1][0]
    e.intake.pre_llm_call(session_id='sid', turn_id='turn', user_message=text, platform='telegram',
                          conversation_history=[{'role': 'user', 'content': text, 'display_kind': display_kind}])
    result = e.tool.handle({'action': 'span'}, session_id='sid')
    assert result.get('ok'), result
    span, = e.store.span_list(KEY)
    assert e.store.span_turns_used(rows(e, span)) == 0
    assert len(e.store.list_wakes(KEY)) == 1 and span.thread_id is None
    end(e, 'progress')
    e.clock.advance(600)
    e.tick()
    start(e)
    end(e)
    assert e.store.span_turns_used(rows(e, span)) == 1


@pytest.mark.parametrize('prefix', [GOAL_PREFIXES[0], BLOCKER_PROMPT, KANBAN_PROMPT, FINALIZE_PROMPT, HB_PREFIX])
def test_span_prefix_refusal_follows_own_time_flight_across_compaction(engine, prefix):
    e = engine
    w = own(e)
    e.dispatch(pending(e, w, 'regular'))
    e.intake.pre_llm_call(session_id='sid', turn_id='turn', platform='telegram',
                          user_message=e.ctx.calls[-1][0],
                          conversation_history=[{'role': 'user', 'content': prefix}])
    assert not e.intake.flights['sid'].invalid
    assert e.tool.handle({'action': 'span'}, session_id='sid')['error'] == 'not_owner_turn'
    e.compression_tip = lambda sid: 'compressed' if sid == 'sid' else sid
    assert e.tool.handle({'action': 'span'}, session_id='compressed')['error'] == 'not_owner_turn'
    assert e.intake.flights['compressed'].turn_id == 'turn'
    assert not e.store.span_list(KEY)


def test_open_span_preserves_queued_owner_run(engine, monkeypatch):
    e = engine
    wake = own(e)
    # /pulse run refuses built-in wakes. Queue through the command on an own-time fixture
    # with that flag off to exercise preservation without changing command eligibility.
    e.store.cas_wake(wake.id, 'active', trigger_json={**wake.trigger_json, 'builtin': False})
    assert command(e, monkeypatch, f'run {wake.id}').startswith('Queued ')
    queued, = e.store.list_occurrences(wake.id, state='pending')
    assert queued.dedupe_key.startswith(RUN_KEY_PREFIX)
    regular = pending(e, wake, 't:regular')
    open_span(e)
    assert e.store.get_occurrence(wake.id, regular.dedupe_key).state == 'superseded'
    assert e.store.get_occurrence(wake.id, queued.dedupe_key) == queued


@pytest.mark.parametrize('case,expected', [
    ('setting', 'spans_off'), ('hours', 'own_time_off'), ('refusal', 'own_time_off'),
    ('not_armed', 'own_time_not_ready'), ('paused', 'own_time_paused'),
    ('duplicate', 'span_open'), ('daily_zero', 'daily_spans'), ('daily_used', 'daily_spans'),
    ('reserve', 'headroom'), ('session_off', 'session_off'), ('session_paused', 'session_paused'),
])
def test_open_refusals_do_not_change_schedule_or_create_span(engine, case, expected):
    e = engine
    if case == 'not_armed':
        e.policy = replace(e.policy, own_time_hours=4)
    else:
        w = own(e)
    if case == 'setting': e.policy = replace(e.policy, own_time_span_minutes=0)
    if case == 'hours': e.policy = replace(e.policy, own_time_hours=0)
    if case == 'refusal': e.store.set_meta('own_time_off:' + KEY, '1')
    if case == 'paused': e.store.cas_wake(w.id, 'active', status='paused', status_reason='governor:ignored')
    if case in {'duplicate', 'daily_used'}:
        span, _ = open_span(e)
        if case == 'daily_used':
            e.store.span_close(span, 'owner_ended')
            e.policy = replace(e.policy, own_time_spans_per_day=1)
    if case == 'daily_zero': e.policy = replace(e.policy, own_time_spans_per_day=0)
    if case == 'reserve': e.ledger(w, model_turns=20)  # 24 minus a reserve of 4.
    if case == 'session_off': session(e, enabled=False)
    if case == 'session_paused': session(e, paused_until=e.clock.now() + 60)
    spans_before = e.store.span_list(KEY)
    schedules_before = [(wake.id, wake.next_due_at) for wake in e.store.list_wakes(KEY)]
    owner(e)
    result = e.tool.handle({'action': 'span'}, session_id='sid')
    assert result.get('error') == expected and result.get('detail')
    if case == 'refusal': assert 'chat_off' in result['detail']
    assert e.store.span_list(KEY) == spans_before
    assert [(wake.id, wake.next_due_at) for wake in e.store.list_wakes(KEY)] == schedules_before


@pytest.mark.parametrize('minutes,turns', [(0, 1), (-1, 1), (10.5, 2), (True, 1), (15, 0), (15, '2')])
def test_span_arguments_are_positive_integers(engine, minutes, turns):
    e = engine
    own(e)
    owner(e)
    result = e.tool.handle({'action': 'span', 'minutes': minutes, 'turns': turns}, session_id='sid')
    assert result.get('error') == 'invalid_request'
    assert not e.store.span_list(KEY)


@pytest.mark.parametrize('minutes,turns,spent,cap,expected_minutes,expected_turns', [
    (90, 8, 0, 24, 60, 4), (30, 4, 0, 24, 30, 2), (None, None, 18, 24, 60, 2),
    (None, None, 4, 7, 60, 1), (16, 1, 0, 24, 16, 1),
])
def test_open_window_slots_and_headroom_receipt(engine, minutes, turns, spent, cap, expected_minutes, expected_turns):
    e = engine
    w = own(e)
    e.policy = replace(e.policy, max_model_wakes_per_day=cap, daily_cost_limit_usd=2)
    e.ledger(w, model_turns=spent)
    e.store.add_agent_spend(w, 'synthetic', 'UTC', 120000, 0)
    kwargs = {key: value for key, value in {'minutes': minutes, 'turns': turns}.items() if value is not None}
    span, result = open_span(e, **kwargs)
    assert span.id.startswith('sp_') and len(span.id) == 11
    assert (span.ends_at - span.opened_at, span.turns_max, span.gap_s) == (expected_minutes * 60, expected_turns, 900)
    assert (span.wake_id, span.session_key) == (w.id, KEY)
    assert f'up to {expected_turns} turns' in result['receipt']
    assert '$0.12' in result['receipt'] and '$2.00' in result['receipt']
    assert bool(result['clamped']) == ((minutes or 60, turns or 4) != (expected_minutes, expected_turns))


def test_daily_count_resets_at_local_midnight(engine, monkeypatch):
    e = engine
    own(e)
    e.policy = replace(e.policy, timezone='Asia/Tokyo', own_time_spans_per_day=1)
    # 14:59:50 UTC on the fake clock's date is 23:59:50 in the chat's zone.
    e.clock.wall = e.clock.now() // 86400 * 86400 + 15 * 3600 - 10
    span, _ = open_span(e)
    assert 'Today: 1/1' in command(e, monkeypatch, 'span')
    e.store.span_close(span, 'owner_ended')
    e.clock.advance(11)
    assert 'Today: 0/1' in command(e, monkeypatch, 'span')
    opened, _ = open_span(e)
    assert opened.id != span.id


def test_hour_regular_schedule_owner_views_and_later_wakes(engine, monkeypatch):
    e = engine
    day_start = e.clock.now() // 86400 * 86400
    e.clock.wall = day_start + 15 * 3600
    w = own(e, hours=2)
    e.ledger(w, model_turns=16)
    reminder = arm(e, creator='user', next_due_at=day_start + 19 * 3600)
    agent_wake = arm(e, creator='agent', next_due_at=day_start + 19 * 3600 + 30 * 60)
    e.store.cas_wake(w.id, 'active', next_due_at=e.clock.now())
    queued = pending(e, w, 't:regular')
    span, _ = open_span(e)
    assert e.store.get_occurrence(w.id, queued.dedupe_key).error == 'span_opened'
    assert e.store.get_occurrence(w.id, queued.dedupe_key).state == 'superseded'
    assert e.store.get_wake(w.id).next_due_at == span.opened_at
    e.times()
    assert e.store.get_wake(w.id).next_due_at == span.opened_at
    assert [o.dedupe_key for o in e.store.list_occurrences(w.id)] == ['t:regular']
    for n in range(1, 5):
        e.tick()
        assert len(e.ctx.calls) == n
        start(e)
        end(e, 'no_change')
        o = rows(e, span)[-1]
        assert o.dedupe_key == f'span:{span.id}:{n}' and o.started_at == span.opened_at + (n - 1) * 900
        if n < 4:
            e.clock.advance(899)
            e.tick()
            assert len(e.ctx.calls) == n
            e.clock.advance(1)
    view = command(e, monkeypatch, 'span')
    why = command(e, monkeypatch, 'why ' + w.id)
    assert '4/4 turns' in view and 'Today: 1/2' in view and 'Next:' in view
    times = [datetime.fromtimestamp(o.started_at, timezone.utc).strftime('%H:%M') for o in rows(e, span)]
    assert 'Span:' in why and all(t in view and t in why for t in times)
    assert 'span open until' in command(e, monkeypatch, 'status')
    e.clock.advance(1)
    e.tick()
    closed, = e.store.span_list(KEY)
    assert closed.close_reason == 'turns_used'
    due = e.store.get_wake(w.id).next_due_at
    assert due >= closed.closed_at + e.store.get_wake(w.id).eff_interval_s
    assert 'turns_used' in command(e, monkeypatch, 'span')
    e.clock.advance(due - e.clock.now())
    e.tick()
    assert len(e.ctx.calls) == 5
    start(e)
    end(e, 'progress')
    # A user reminder still fires, and a later agent wake still has model headroom.
    for item in (reminder, agent_wake):
        e.clock.advance(item.next_due_at - e.clock.now())
        e.tick()
        start(e)
        end(e, 'done')
        assert e.store.list_occurrences(item.id)[0].state == 'done'
    assert e.daily(KEY)['model_turns'] == 23


@pytest.mark.parametrize('setting,gap', [('min_interval_minutes', 25), ('wake_spacing_minutes', 20)])
def test_span_gap_applies_owner_limits_but_not_governor_backoff(engine, setting, gap):
    e = engine
    w = own(e, hours=2)
    e.policy = replace(e.policy, **{setting: gap})
    e.store.cas_wake(w.id, 'active', noop_streak=e.policy.noop_slowdown_after + 3)
    span, _ = open_span(e)
    e.tick()
    start(e)
    end(e, 'no_change')
    assert e.store.get_wake(w.id).next_due_at > e.clock.now() + gap * 60
    e.clock.advance(gap * 60 - 1)
    e.tick()
    assert len(rows(e, span)) == 1
    e.clock.advance(1)
    e.tick()
    assert len(rows(e, span)) == 2 and rows(e, span)[-1].state == 'claimed'


@pytest.mark.parametrize('already_pending', [False, True])
def test_raised_minimum_interval_applies_to_next_span_turn(engine, already_pending):
    e = engine
    own(e, hours=2)
    span, _ = open_span(e)
    e.tick()
    start(e)
    end(e)
    e.clock.advance(15 * 60)
    if already_pending:
        session(e, busy_since=e.clock.now(), busy_epoch=e.epoch)
        e.tick()
        assert rows(e, span)[-1].state == 'pending'
        session(e, busy_since=None, busy_epoch=None)
    e.policy = replace(e.policy, min_interval_minutes=30)
    e.tick()
    assert len(e.ctx.calls) == 1
    assert len(rows(e, span)) == (2 if already_pending else 1)
    clamped = e.store.span_get(span.id)
    assert (clamped.gap_s, clamped.turns_max) == (30 * 60, 2)
    e.policy = replace(e.policy, min_interval_minutes=10)
    e.clock.advance(15 * 60 - 1)
    e.tick()
    assert len(e.ctx.calls) == 1 and e.store.span_get(span.id).gap_s == 30 * 60
    e.clock.advance(1)
    e.tick()
    assert len(e.ctx.calls) == 2 and rows(e, span)[-1].state == 'claimed'


@pytest.mark.parametrize('settings', [{'own_time_span_minutes': 180}, {'own_time_span_turns': 2}])
def test_open_span_keeps_its_length_based_gap(engine, settings):
    e = engine
    own(e)
    span, _ = open_span(e)
    e.tick()
    start(e)
    end(e)
    e.policy = replace(e.policy, **settings)
    e.clock.advance(900)
    e.tick()
    assert e.store.span_get(span.id).gap_s == 900
    assert rows(e, span)[-1].state == 'claimed'


def test_span_deadline_crossed_at_dispatch_supersedes_pending_row(engine, monkeypatch):
    e = engine
    own(e)
    span, _ = open_span(e, minutes=1)
    e.spans()
    o, = rows(e, span)
    assert o.state == 'pending'
    original_lookup = e.store.span_get

    def lookup_at_deadline(span_id):
        e.clock.advance(60)
        assert e.clock.now() == span.ends_at
        return original_lookup(span_id)

    monkeypatch.setattr(e.store, 'span_get', lookup_at_deadline)
    e.dispatch(o)
    o, = rows(e, span)
    assert (o.state, o.error) == ('superseded', 'span_ended')
    assert not e.ctx.calls


def test_span_deadline_crossed_after_gate_prevents_claim(engine, monkeypatch):
    e = engine
    own(e)
    span, _ = open_span(e, minutes=1)
    e.spans()
    o, = rows(e, span)
    assert o.state == 'pending'
    e.clock.advance(59.75)
    gate = e.gate

    def cross_deadline(wake, occurrence, session):
        assert e.clock.now() < span.ends_at
        result = gate(wake, occurrence, session)
        assert result == ('', False, None)
        e.clock.advance(0.5)
        return result

    monkeypatch.setattr(e, 'gate', cross_deadline)
    e.dispatch(o)
    o, = rows(e, span)
    assert (o.state, o.error, o.attempt) == ('superseded', 'span_ended', 0)
    assert not e.ctx.calls


@pytest.mark.parametrize('gate', ['daily_model_cap', 'daily_cost_cap'])
def test_caps_drop_without_reusing_a_slot(engine, gate):
    e = engine
    w = own(e)
    span, _ = open_span(e)
    if gate == 'daily_model_cap':
        e.ledger(w, model_turns=e.policy.max_model_wakes_per_day)
    else:
        e.policy = replace(e.policy, daily_cost_limit_usd=1)
        e.store.add_agent_spend(w, 'synthetic', 'UTC', 1000000, 0)
    e.tick()
    dropped, = rows(e, span)
    assert dropped.state == 'skipped' and dropped.error == gate
    assert e.store.span_turns_used([dropped]) == 0 and not e.ctx.calls
    e.clock.advance(899)
    e.tick()
    assert rows(e, span) == [dropped]
    e.clock.advance(1)
    e.tick()
    assert rows(e, span)[-1].dedupe_key == f'span:{span.id}:2'
    assert rows(e, span)[-1].error == gate
    e.store.gc(ledger_days=e.policy.ledger_days, keep_occurrences=1)
    remaining, = rows(e, span)
    assert remaining.dedupe_key == f'span:{span.id}:2'
    e.policy = replace(e.policy, daily_cost_limit_usd=0, max_model_wakes_per_day=100)
    e.clock.advance(900)
    e.tick()
    assert rows(e, span)[-1].dedupe_key == f'span:{span.id}:3'
    assert rows(e, span)[-1].state == 'claimed'


@pytest.mark.parametrize('gate', ['busy', 'provider_unavailable', 'global_flood', 'in_flight', 'quiet_hours', 'unanswered'])
def test_span_uses_normal_holds(engine, gate):
    e = engine
    w = own(e)
    span, _ = open_span(e)
    if gate == 'busy': session(e, busy_since=e.clock.now(), busy_epoch=e.epoch)
    if gate == 'provider_unavailable': e.store.set_meta('provider_health', '{"until":9999999999}')
    if gate == 'global_flood': e.store.set_meta('injections', str([e.clock.now()] * 5))
    if gate == 'in_flight':
        o = pending(e, arm(e, next_due_at=e.clock.now() + 86400), 'other')
        e.store.claim(o.wake_id, o.dedupe_key, epoch=e.epoch, pid=1)
    if gate == 'quiet_hours': e.policy = replace(e.policy, quiet_hours='00:00-23:59')
    if gate == 'unanswered': session(e, unanswered_count=e.policy.max_unanswered)
    e.tick()
    o, = rows(e, span)
    if gate in {'quiet_hours', 'unanswered'}:
        assert o.state == 'claimed' and o.force_silent and o.held_reason == 'message_held:' + gate
    else:
        assert o.state == 'pending' and o.error == gate and not e.ctx.calls
        e.spans()
        assert rows(e, span) == [o]
    assert w.id == o.wake_id


@pytest.mark.parametrize('condition,reason', [
    ('window', 'span_ended'), ('paused_wake', 'wake_inactive'), ('cancelled_wake', 'wake_inactive'),
    ('done_wake', 'wake_inactive'), ('settings', 'spans_off'), ('hours', 'own_time_off'),
    ('chat_refusal', 'own_time_off'), ('off', 'session_off'), ('pause', 'session_paused'),
])
def test_tick_closes_pending_spans(engine, condition, reason):
    e = engine
    w = own(e)
    span, _ = open_span(e)
    session(e, busy_since=e.clock.now(), busy_epoch=e.epoch)
    e.tick()
    assert rows(e, span)[0].state == 'pending'
    if condition == 'window': e.clock.advance(3600)
    if condition.endswith('_wake'): e.store.cas_wake(w.id, 'active', status=condition.split('_')[0])
    if condition == 'settings': e.policy = replace(e.policy, own_time_span_minutes=0)
    if condition == 'hours': e.policy = replace(e.policy, own_time_hours=0)
    if condition == 'chat_refusal': e.store.set_meta('own_time_off:' + KEY, '1')
    if condition == 'off': session(e, enabled=False)
    if condition == 'pause': session(e, paused_until=e.clock.now() + 60)
    e.tick()
    closed, = e.store.span_list(KEY)
    assert closed.close_reason == reason and closed.closed_at == e.clock.now()
    o, = rows(e, span)
    assert (o.state, o.error) == ('superseded', 'span_ended' if condition == 'window' else 'span_closed')
    assert not e.ctx.calls
    wake = e.store.get_wake(w.id)
    assert wake.next_due_at >= closed.closed_at + wake.eff_interval_s


def test_done_outcome_closes_before_turn_limit_and_rearms_own_time(engine):
    e = engine
    w = own(e)
    span, _ = open_span(e)
    e.tick()
    start(e)
    end(e, 'done')
    e.tick()
    closed, = e.store.span_list(KEY)
    assert closed.close_reason == 'done' and len(rows(e, span)) == 1
    live = e.store.get_wake(w.id)
    assert live.status == 'active' and live.next_due_at >= closed.closed_at + live.eff_interval_s


def test_lower_settings_reclamp_current_window_and_turns(engine):
    e = engine
    own(e)
    span, _ = open_span(e)
    e.tick()
    start(e)
    end(e)
    e.policy = replace(e.policy, own_time_span_minutes=32, own_time_span_turns=2)
    e.tick()
    clamped, = e.store.span_list(KEY)
    assert clamped.closed_at is None and clamped.ends_at == span.opened_at + 32 * 60 and clamped.turns_max == 2
    e.policy = replace(e.policy, own_time_span_minutes=60, own_time_span_turns=1)
    e.tick()
    closed, = e.store.span_list(KEY)
    assert closed.ends_at == clamped.ends_at and closed.turns_max == 1 and closed.close_reason == 'turns_used'


def test_span_end_fences_spacing_held_row(engine, monkeypatch):
    e = engine
    own(e)
    span, _ = open_span(e)
    session(e, last_wake_turn_at=e.clock.now())
    e.tick()
    assert rows(e, span)[0].error == 'wake_spacing'
    assert 'ended' in command(e, monkeypatch, 'span end').lower()
    o, = rows(e, span)
    assert (o.state, o.error) == ('superseded', 'span_closed')
    e.clock.advance(901)
    e.tick()
    assert not e.ctx.calls


def test_refund_after_span_close_is_terminal_and_releases_claim(engine, monkeypatch):
    e = engine
    own(e)
    span, _ = open_span(e)
    e.spans()
    o, = rows(e, span)
    assert e.store.claim(o.wake_id, o.dedupe_key, epoch=e.epoch, pid=1)
    assert 'ended' in command(e, monkeypatch, 'span end').lower()
    assert e.refund_claimed(rows(e, span)[0], 'test_refund')
    o, = rows(e, span)
    assert (o.state, o.error, o.claimed_at) == ('superseded', 'span_closed', None)
    assert e.daily(KEY)['model_turns'] == 0
    e.dispatch_pending()
    assert not e.ctx.calls


@pytest.mark.parametrize('close_path', ['refund', 'ends_at'])
def test_closed_span_occurrence_states_are_known_to_v0510(engine, monkeypatch, close_path):
    e = engine
    own(e)
    span, _ = open_span(e, minutes=5, turns=1)
    e.spans()
    if close_path == 'refund':
        o, = rows(e, span)
        assert e.store.claim(o.wake_id, o.dedupe_key, epoch=e.epoch, pid=1)
        assert 'ended' in command(e, monkeypatch, 'span end').lower()
        assert e.refund_claimed(rows(e, span)[0], 'test_refund')
    else:
        e.clock.advance(5 * 60)
        e.tick()
    assert {o.state for o in e.store.list_occurrences(session_key=KEY)} <= {
        'done', 'skipped', 'missed', 'dead', 'interrupted', 'orphaned', 'superseded',
        'pending', 'claimed', 'started',
    }


def test_regular_claim_refunded_after_span_open_cannot_return_to_queue(engine):
    e = engine
    wake = own(e)
    o = pending(e, wake, 'regular')
    assert e.store.claim(o.wake_id, o.dedupe_key, epoch=e.epoch, pid=1)
    span, _ = open_span(e)
    assert e.refund_claimed(e.store.get_occurrence(o.wake_id, o.dedupe_key), 'test_refund')
    o = e.store.get_occurrence(o.wake_id, o.dedupe_key)
    assert (o.state, o.error) == ('superseded', 'span_opened')
    e.tick()
    assert len(e.ctx.calls) == 1 and rows(e, span)[0].state == 'claimed'


def test_model_refund_still_counts_the_started_span_occurrence(engine):
    e = engine
    w = own(e)
    span, _ = open_span(e, turns=1)
    e.tick()
    start(e)
    start(e)  # Re-running the hook for this attempt must not start a second row.
    assert e.store.span_turns_used(rows(e, span)) == e.daily(KEY)['model_turns'] == 1
    o, = rows(e, span)
    e.store.set_meta('provider_error:' + o.id, 'overload')
    assert e.interrupt(o, 'restart')
    e.refund_model_count(o)
    assert e.store.get_wake(w.id).model_turns == e.daily(KEY)['model_turns'] == 0
    assert e.store.span_turns_used(rows(e, span)) == 1


def test_restart_replay_does_not_consume_a_second_span_turn(engine):
    e = engine
    wake = own(e)
    span, _ = open_span(e)
    e.tick()
    start(e)
    occurrence, = rows(e, span)
    assert e.interrupt(occurrence, 'restart')
    clear_gateway_turn_registry()
    e.intake = Intake(e)
    before = e.daily(KEY)['model_turns']
    replay(e, wake, occurrence)
    replay(e, wake, occurrence)
    assert e.intake.flights['sid'].replay
    assert e.tool.handle({'action': 'span'}, session_id='sid')['error'] == 'not_owner_turn'
    assert e.daily(KEY)['model_turns'] == before + 1
    assert e.store.span_turns_used(rows(e, span)) == 1


def test_refunded_span_turn_recharged_on_restart_replay(engine):
    e = engine
    wake = own(e)
    span, _ = open_span(e, turns=1)
    e.tick()
    start(e)
    o, = rows(e, span)
    assert o.api_calls == 0
    e.intake.api_request_error(session_id='sid', turn_id='turn', status_code=503)
    assert e.interrupt(o, 'restart')
    assert e.daily(KEY)['model_turns'] == 0
    assert e.store.span_turns_used(rows(e, span)) == 1
    clear_gateway_turn_registry()
    e.intake = Intake(e)
    replay(e, wake, o)
    replay(e, wake, o)
    assert e.intake.flights['sid'].replay and e.daily(KEY)['model_turns'] == 1
    e.intake.post_api_request(session_id='sid', turn_id='resumed', usage={})
    e.intake.on_session_end(session_id='sid', turn_id='resumed', completed=True)
    e.clock.advance(span.gap_s)
    e.tick()
    assert e.daily(KEY)['model_turns'] == 1
    assert [row.dedupe_key for row in rows(e, span)] == [o.dedupe_key]
    assert e.store.span_turns_used(rows(e, span)) == 1
    assert e.store.span_get(span.id).close_reason == 'turns_used'
    assert e.store.get_meta('model_refunded:' + o.id) is None


def test_restart_poller_before_replay_does_not_schedule_a_second_span_turn(engine):
    e = engine
    wake = own(e)
    span, _ = open_span(e, turns=1)
    e.tick()
    start(e)
    occurrence, = rows(e, span)
    assert occurrence.api_calls == 0
    e.intake.api_request_error(session_id='sid', turn_id='turn', status_code=503)
    e.close()
    clear_gateway_turn_registry()
    e.clock.advance(span.gap_s + 1)
    restarted = Poller(e.ctx, e.store, e.policy, e.clock, paused=lambda: False,
                       session_key_fn=lambda: KEY, compression_tip=lambda sid: sid)
    try:
        restarted.tick()
        refunded = e.store.get_occurrence(wake.id, occurrence.dedupe_key)
        assert refunded.state == 'interrupted'
        assert e.store.get_wake(wake.id).model_turns == 0
        replay(restarted, wake, refunded)
        assert restarted.intake.flights['sid'].replay
        assert [row.dedupe_key for row in rows(restarted, span)] == [occurrence.dedupe_key]
        assert restarted.daily(KEY)['model_turns'] == 1
        assert restarted.store.span_get(span.id).close_reason == 'turns_used'
    finally:
        restarted.close()


def test_turn_finishing_after_close_cannot_advance_regular_schedule(engine, monkeypatch):
    e = engine
    w = own(e, hours=6)
    span, _ = open_span(e)
    e.tick()
    start(e)
    command(e, monkeypatch, 'span end')
    closed, = e.store.span_list(KEY)
    floor = closed.closed_at + w.eff_interval_s
    assert e.store.get_wake(w.id).next_due_at == floor
    e.tick()  # Finishes on a later tick; the initial close floor is still pending.
    end(e, 'progress', next_check='1h')
    assert e.store.get_wake(w.id).next_due_at >= floor
    e.tick()
    assert e.store.get_wake(w.id).next_due_at >= floor
    assert rows(e, span)[0].state == 'done'


def test_held_reports_are_for_first_started_span_turn_only(engine):
    e = engine
    w = own(e)
    span, _ = open_span(e)
    watch = arm(e, 'file', status='done', next_due_at=None)
    o = pending(e, watch, 'report')
    assert e.store.claim(watch.id, o.dedupe_key, epoch=e.epoch, pid=1)
    assert e.store.start(watch.id, o.dedupe_key, attempt=1)
    assert e.store.finish(watch.id, o.dedupe_key, attempt=1, outcome='progress', notify=True,
                          summary='Fixture held result', held_reason='message_held:quiet_hours')
    # A dropped slot did not get a turn, so it cannot consume the held-report placement.
    e.policy = replace(e.policy, max_model_wakes_per_day=0)
    e.tick()
    e.policy = replace(e.policy, max_model_wakes_per_day=24)
    e.clock.advance(900)
    e.tick()
    assert 'Fixture held result' in e.ctx.calls[-1][0]
    start(e)
    end(e, 'progress')
    assert e.store.held_reports(KEY)
    e.clock.advance(900)
    e.tick()
    assert 'Fixture held result' not in e.ctx.calls[-1][0]
    assert rows(e, span)[-1].wake_id == w.id


def test_revoke_closes_spans_in_grant_scope_and_preserves_sibling(rig):
    e = rig.engine
    e.policy = replace(e.policy, own_time_hours=4)
    spans = []
    for thread in ('11', '12'):
        assert 'now on' in rig.send(thread=thread)
        rig.status(thread)
        key = rig.env['KEY']
        assert rig.handler('owntime on').startswith('Own time: on')
        e.intake.human(key, 'telegram', {'chat_type': 'group', 'chat_id': rig.env['CHAT_ID'], 'thread_id': thread})
        e.own_time()
        e.intake.bindings['sid'] = key
        e.intake.turns['sid'] = e.intake.owner_turns['sid'] = 'owner-turn'
        assert e.tool.handle({'action': 'span'}, session_id='sid').get('ok')
        spans.append(e.store.span_list(key)[0])
    e.spans()
    assert 'revoked here' in rig.send('revoke here', thread='11', mid=20)
    assert e.store.span_list(spans[0].session_key)[0].close_reason == 'revoked'
    assert rows(e, spans[0])[0].error == 'span_closed'
    assert e.store.span_list(spans[1].session_key)[0].closed_at is None


@pytest.mark.parametrize('case', ['root_survives', 'child_span_only', 'child_short_span',
                                  'younger_wake_survives', 'no_active_wake'])
def test_fold_closes_younger_span_and_rebinds_survivor(engine, monkeypatch, case):
    e = engine
    root_wake = own(e)
    if case == 'root_survives':
        root_span, _ = open_span(e)
        e.clock.advance(60)
    monkeypatch.setattr('heartbeat2.policy.local_injection_supported', lambda: True)
    session(e, platform='desktop', chat_type='dm', chat_id=KEY)
    e.store.cas_wake(root_wake.id, 'active', platform='desktop', chat_id=KEY)
    child = 'younger'
    e.store.upsert_session(replace(e.store.get_session(KEY), session_key=child, chat_id=child, current_session_id='child-sid'))
    for key in (KEY, child): e.store.set_meta('own_time_on:' + key, '1')
    e.own_time()
    child_wake, = e.store.list_wakes(child)
    if case == 'younger_wake_survives':
        e.store.cas_wake(root_wake.id, 'active', status='cancelled', status_reason='command')
    monkeypatch.setattr(e.tool, 'session_key_fn', lambda: child)
    e.intake.bindings['child-sid'] = child
    e.intake.turns['child-sid'] = e.intake.owner_turns['child-sid'] = 'child-turn'
    args = {'minutes': 10, 'turns': 1} if case == 'child_short_span' else {}
    assert e.tool.handle({'action': 'span', **args}, session_id='child-sid').get('ok')
    child_span, = e.store.span_list(child)
    e.spans()
    if case == 'no_active_wake': e.store.cas_wake(child_wake.id, 'active', status='paused')
    assert e.store.fold_chat(KEY, [child]) == {child}
    remaining = e.store.span_list(KEY, open_only=True)
    assert not e.store.span_list(child)
    if case == 'no_active_wake':
        assert not remaining and e.store.span_list(KEY)[0].close_reason == 'folded'
        assert rows(e, e.store.span_list(KEY)[0])[0].error == 'span_closed'
    else:
        survivor, = remaining
        assert survivor.id == (root_span.id if case == 'root_survives' else child_span.id)
        assert survivor.wake_id == (child_wake.id if case == 'younger_wake_survives' else root_wake.id)
        if case == 'root_survives':
            closed = next(span for span in e.store.span_list(KEY) if span.id == child_span.id)
            assert closed.close_reason == 'folded' and rows(e, closed)[0].error == 'span_closed'
        elif case == 'child_span_only':
            e.clock.advance(survivor.gap_s)
            e.spans()
            assert [o.wake_id for o in rows(e, survivor)] == [child_wake.id, root_wake.id]
            assert rows(e, survivor)[-1].dedupe_key == f'span:{survivor.id}:2'
        elif case == 'child_short_span':
            assert len(rows(e, survivor)) == 2, 'The surviving span needs a replacement row immediately'
            old, replacement = rows(e, survivor)
            assert (old.state, old.error) == ('superseded', 'folded_own_time')
            assert span_next_due(survivor, [old]) == survivor.opened_at
            assert (replacement.wake_id, replacement.dedupe_key, replacement.state) == (
                root_wake.id, f'span:{survivor.id}:2', 'pending',
            )
            monkeypatch.setattr(e.tool, 'session_key_fn', lambda: KEY)
            e.tick()
            text, key = e.ctx.calls[-1]
            assert key == KEY
            e.intake.pre_llm_call(session_id='sid', turn_id='turn', user_message=text, platform='desktop')
            assert rows(e, survivor)[-1].state == 'started'
            assert e.store.span_turns_used(rows(e, survivor)) == 1
        else:
            e.store.span_close(survivor, 'owner_ended')
            monkeypatch.setattr(e.tool, 'session_key_fn', lambda: KEY)
            e.intake.bindings['child-sid'] = KEY
            result = e.tool.handle({'action': 'span'}, session_id='child-sid')
            assert result.get('ok'), result
            assert e.store.span_list(KEY, open_only=True)[0].wake_id == child_wake.id


def test_rest_keeps_noop_telemetry_and_ignored_error_rules(engine):
    e = engine
    w = own(e)
    role = arm(e, 'self', role=True)
    for _ in range(12):
        e.dispatch(pending(e, e.store.get_wake(w.id), f'rest:{e.clock.now()}'))
        start(e)
        end(e, 'no_change')
        e.clock.advance(601)
    w = e.store.get_wake(w.id)
    assert w.status == 'active' and w.noop_streak == 0
    assert e.store.get_ledger(local_day(e.clock.now(), 'UTC'), w.id)['noops'] == 12
    assert governor.pause_rule(e, replace(w, noop_streak=e.policy.noop_pause_after)) is None
    assert governor.pause_rule(e, replace(w, ignored_streak=e.policy.ignored_pause_after)) == 'ignored'
    assert governor.pause_rule(e, replace(w, error_streak=e.policy.error_pause_after)) == 'error'
    assert governor.pause_rule(e, replace(role, noop_streak=e.policy.noop_pause_after)) == 'noop'
    e.dispatch(pending(e, role, 'role-rest'))
    start(e)
    end(e, 'no_change')
    assert e.store.get_wake(role.id).noop_streak == 1


def test_spans_off_leaves_regular_own_time_and_owner_flow_unchanged(engine, monkeypatch):
    e = engine
    e.policy = replace(e.policy, own_time_span_minutes=0)
    w = own(e)
    assert 'span open' not in command(e, monkeypatch, 'status')
    assert 'Span:' not in command(e, monkeypatch, 'why ' + w.id)
    e.clock.advance(w.eff_interval_s)
    e.tick()
    o, = e.store.list_occurrences(w.id)
    assert o.state == 'claimed' and o.dedupe_key.startswith('t:')
    start(e)
    end(e, 'progress')
    assert e.store.get_wake(w.id).next_due_at == e.clock.now() + w.eff_interval_s
    assert not e.store.span_list(KEY)
