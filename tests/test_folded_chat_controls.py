"""The owner can inspect and control a chat after its settings are folded."""
from dataclasses import replace
import json

import pytest

from heartbeat2 import commands, governor, policy
from test_app_sessions import bind as bind_app
from test_backend_wakes import bind, hosts
from test_engine import KEY, arm, engine, pending
from test_notifier import held
from test_rotating_compaction import K0, K1, lineage, pulse, strict_inject


def closed_window_in_all_day_quiet(engine, monkeypatch):
    _, _, [(wake, occurrence)] = held(engine, monkeypatch)
    assert engine.store.get_occurrence(wake.id, occurrence.dedupe_key).error == 'app_closed'
    bind_app(monkeypatch, 'desktop')
    engine.store.set_meta('quiet:' + KEY, json.dumps({'range': '12:00-00:00', 'ranges': ['00:00-12:00']}))
    assert commands.quiet_until(engine, KEY) == commands.QUIET_ALL_DAY
    return wake


@pytest.mark.parametrize('command', ['status', 'desk'])
def test_all_day_quiet_names_notice_hold(engine, monkeypatch, command):
    closed_window_in_all_day_quiet(engine, monkeypatch)

    text = pulse(engine, command)
    assert 'notify_via: birdie:assistant, connected · quiet hours all day' in text
    assert 'app window is closed' in text


def test_all_day_quiet_role_starts_silently(engine, monkeypatch):
    role = arm(engine, 'every', platform='desktop', role=True, next_due_at=engine.clock.now() + 3600)
    occurrence = pending(engine, role)
    # Queue the role first so the other wake is still marked app_closed when the role renders its desk.
    closed_window_in_all_day_quiet(engine, monkeypatch)
    strict_inject(engine, KEY, monkeypatch)
    before = len(engine.ctx.calls)

    engine.tick()

    current = engine.store.get_wake(role.id)
    assert current.error_streak == 0
    assert engine.store.get_meta('wake_error:' + role.id) is None
    (text, key), = engine.ctx.calls[before:]
    assert key == KEY
    assert 'Your desk:' in text and '[SILENT]' in text
    engine.intake.pre_llm_call(session_id='sid', turn_id='role', user_message=text, platform='desktop')
    started = engine.store.get_occurrence(role.id, occurrence.dedupe_key)
    assert (started.state, started.force_silent, started.held_reason) == ('started', True, 'message_held:quiet_hours')


def test_all_day_quiet_dry_run_names_hold(engine, monkeypatch):
    wake = closed_window_in_all_day_quiet(engine, monkeypatch)
    before = len(engine.ctx.calls)

    assert 'Would run now: no — quiet hours all day (held; it would wait)' in pulse(engine, 'test ' + wake.id)
    assert len(engine.ctx.calls) == before


def test_own_time_rearms_the_younger_fold_survivor(hosts, lineage, monkeypatch):
    engine, _ = hosts
    engine.ctx._manager.has_tui_message_injector = True
    monkeypatch.setattr(policy, 'local_injection_supported', lambda: True)
    store = engine.store
    for key in (K0, K1):
        bind(monkeypatch, engine, key, platform='desktop')
        assert engine.tool.identity().session_key == key
        assert store.cas_session(key, {'episode_id': ''}, episode_id=key, last_human_at=engine.clock.now())
        assert 'on in this chat' in pulse(engine, 'owntime on')
    engine.own_time()
    root, = store.list_wakes(K0)
    younger, = store.list_wakes(K1)
    governor.pause(engine, younger, 'fixture_rule')
    lineage.child(K0, K1)
    engine.reconcile()
    engine.own_time()
    assert store.get_wake(root.id).status_reason == 'folded_own_time'
    assert store.get_wake(younger.id).status == 'paused'

    pulse(engine, 'resume ' + younger.id)
    assert store.get_wake(younger.id).status == 'active'
    assert 'off in this chat' in pulse(engine, 'owntime off')
    engine.own_time()
    assert not store.list_wakes(K0, status='active')
    assert 'on in this chat' in pulse(engine, 'owntime on')
    engine.own_time()

    active, = store.list_wakes(K0, status='active')
    assert active.id == younger.id
    assert store.get_wake(root.id).status_reason == 'folded_own_time'


@pytest.mark.parametrize('before, after', [('both', 'on'), ('both', 'off'), ('younger', 'on'), ('younger', 'off'), ('younger paused', 'on')])
def test_a_chat_that_is_its_own_again_gets_its_own_schedule(hosts, lineage, monkeypatch, before, after):
    """Its old wake stayed with the chat it was folded into. A second one under the same id failed on every tick (#429)."""
    engine, _ = hosts
    engine.ctx._manager.has_tui_message_injector = True
    monkeypatch.setattr(policy, 'local_injection_supported', lambda: True)
    store = engine.store
    def enter(key, own_time='on'):
        bind(monkeypatch, engine, key, platform='desktop')
        assert engine.tool.identity().session_key == key
        assert store.cas_session(key, {'episode_id': store.get_session(key).episode_id}, episode_id=key, last_human_at=engine.clock.now())
        if own_time: assert f'{own_time} in this chat' in pulse(engine, 'owntime ' + own_time)
    enter(K0, 'on' if before == 'both' else None); enter(K1); engine.own_time()
    child, = store.list_wakes(K1)
    if 'paused' in before: governor.pause(engine, child, 'fixture_rule')
    lineage.child(K0, K1); engine.reconcile(); engine.own_time()
    assert store.get_wake(child.id).session_key == K0
    enter(K0, after); engine.own_time()
    kept = [(w.id, w.status, w.version) for w in store.list_wakes(K0)]

    lineage.next_key.pop(K0); lineage.rows[K1] = {'parent_session_id': None}  # Hermes lost the link between the two.
    engine._chat_keys.clear(); engine._missing_chat_keys.clear()
    enter(K1)
    for _ in range(3): engine.own_time()
    assert [(w.id, w.status, w.version) for w in store.list_wakes(K0)] == kept  # nothing is written there, tick after tick
    own, = store.list_wakes(K1)
    assert (own.status, own.version) == ('active', 0) and own.id != child.id and own.next_due_at > engine.clock.now()
    assert 'off in this chat' in pulse(engine, 'owntime off'); engine.own_time()
    assert not store.list_wakes(K1, status='active')
    assert 'on in this chat' in pulse(engine, 'owntime on'); engine.own_time()
    assert [w.id for w in store.list_wakes(K1, status='active')] == [own.id]

    hours = engine.policy.own_time_hours  # The setting off and on again brings back each chat's own schedule, not the one left behind.
    active = [w.id for w in store.list_wakes(K0, status='active')] or ([child.id] if 'paused' in before else [])
    for value in (0, hours): engine.policy = replace(engine.policy, own_time_hours=value); engine.own_time(); engine.own_time()
    assert [w.id for w in store.list_wakes(K0, status='active')] == active and [w.id for w in store.list_wakes(K1, status='active')] == [own.id]

    lineage.child(K0, K1); engine._chat_keys.clear(); engine._missing_chat_keys.clear()
    engine.process_start = True; engine.reconcile()  # The link is back, and a restart folds them: one schedule again.
    for _ in range(3): engine.own_time()
    assert not store.list_wakes(K1) and sum(w.status in {'active', 'paused'} for w in store.list_wakes(K0)) == (after == 'on')


def test_a_messaging_chat_whose_id_is_taken_gets_one_schedule_not_one_a_tick(engine):
    engine.policy = replace(engine.policy, own_time_hours=4)
    session = engine.store.get_session(KEY)
    assert engine.store.cas_session(KEY, {'episode_id': session.episode_id}, episode_id='e', last_human_at=engine.clock.now())
    engine.own_time(); first, = engine.store.list_wakes(KEY)
    engine.store.connection.execute("UPDATE wakes SET session_key='agent:telegram:dm:other' WHERE id=?", (first.id,))
    for _ in range(4): engine.own_time()
    own, = engine.store.list_wakes(KEY); assert own.id != first.id and own.version == 0
    assert engine.store.cas_wake(own.id, 'active', status='cancelled', status_reason='command')  # Stopped by the owner, it stays stopped.
    for _ in range(4): engine.own_time()
    assert [(w.id, w.status) for w in engine.store.list_wakes(KEY)] == [(own.id, 'cancelled')]
