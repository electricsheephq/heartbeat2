"""The owner can inspect and control a chat after its settings are folded."""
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


def test_a_folded_schedule_is_taken_up_again_when_no_other_is_left(hosts, lineage, monkeypatch):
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

    store.connection.execute('DELETE FROM occurrences WHERE wake_id=?', (younger.id,))
    store.connection.execute('DELETE FROM wakes WHERE id=?', (younger.id,))
    for _ in range(2): engine.own_time()  # It inserted a second wake under the same id, on every tick (#429).
    got, = store.list_wakes(K0)
    assert got.id == root.id and (got.status, got.status_reason) == ('active', '') and got.next_due_at > engine.clock.now()
