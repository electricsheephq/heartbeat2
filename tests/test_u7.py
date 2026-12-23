"""U7 regressions: synthetic gateway sessions, no model or network calls."""
from dataclasses import replace
import json
from pathlib import Path

import pytest

from heartbeat2 import commands
from heartbeat2.schedule import local_day
from test_engine import engine, arm, start, end, session, KEY
from test_commands import runtime
import test_bench_mutants as mutants


@pytest.mark.parametrize('urgent', [False, True])
def test_R7_L5_owner_wake_exempt_from_unanswered(engine, urgent):
    e = engine
    session(e, unanswered_count=e.policy.max_unanswered)
    w = arm(e, creator='user', urgent=urgent)
    e.tick()
    assert len(e.ctx.calls) == 1
    start(e)
    assert end(e, outcome='done', notify=True) is None
    assert e.store.list_occurrences(w.id)[0].delivered
    assert e.store.get_wake(w.id).status == 'done'


@pytest.mark.parametrize('reason', ['nothing_to_report'])  # limits postpone the others now (test_promises_wait)
def test_R7_L5_dispatch_skip_terminal_one_shot(runtime, reason):
    e = runtime.get_engine()
    w = arm(e, creator='agent', trigger_json={'builtin': True, 'report_back': True})
    e.tick()
    o, = e.store.list_occurrences(w.id)
    assert o.state == 'skipped' and o.error == reason
    current = e.store.get_wake(w.id)
    assert current.status == 'failed' and current.status_reason == 'skipped:' + reason
    assert current.next_due_at is None and not e.ctx.calls
    assert current.status_reason in commands.handle('list', runtime)
    assert current.status_reason in commands.handle('why ' + w.id, runtime)


@pytest.mark.parametrize('reason', ['dm_only', 'destination_changed'])
def test_R7_L5_a_chat_it_cannot_reach_still_ends_a_promise(runtime, reason):
    e = runtime.get_engine()
    session(e, chat_type='group', thread_id='')
    w = arm(e, creator='agent', thread_id='', chat_type='group', **({'chat_id': 'elsewhere'} if reason == 'destination_changed' else {}))
    e.tick()
    o, = e.store.list_occurrences(w.id)
    assert (o.state, o.error) == ('skipped', reason) and not e.ctx.calls
    current = e.store.get_wake(w.id)
    assert (current.status, current.status_reason, current.next_due_at) == ('failed', 'skipped:' + reason, None)


def test_R7_L5_builtin_checkin_stays_muted(engine):
    e = engine
    e.policy = replace(e.policy, owner_silent_checkin=True)
    session(e, unanswered_count=e.policy.max_unanswered,
            last_human_at=e.clock.now() - 2 * 86400)
    e.tick()
    w, = e.store.list_wakes()
    assert w.creator == 'user' and w.trigger_json['builtin']
    o, = e.store.list_occurrences(w.id)
    assert o.state == 'skipped' and o.error == 'unanswered'
    assert not e.ctx.calls


@pytest.mark.parametrize('gate', ['quiet_hours', 'daily_model_cap', 'daily_message_cap',
                                   'busy', 'wake_spacing'])
def test_R7_L5_owner_obeys_other_gates(engine, gate):
    e = engine
    e.acquire()  # Startup reconciliation clears stale busy flags first.
    session(e, unanswered_count=e.policy.max_unanswered)
    if gate == 'quiet_hours':
        e.store.set_meta('quiet:' + KEY, json.dumps({'until': e.clock.now() + 180}))
    elif gate.startswith('daily_'):
        name = 'max_model_wakes_per_day' if gate == 'daily_model_cap' else 'max_messages_per_day'
        e.policy = replace(e.policy, **{name: 0})
    elif gate == 'busy':
        session(e, busy_since=e.clock.now())
    elif gate == 'wake_spacing':
        session(e, last_wake_turn_at=e.clock.now())
    else:
        e.provider_failure('rate_limit')
    w = arm(e, 'every' if gate.startswith('daily_') else 'at', creator='user')
    e.tick()
    o, = e.store.list_occurrences(w.id)
    assert o.error == gate and not e.ctx.calls


@pytest.mark.parametrize('creator', ['agent', 'user'])
def test_R7_L6_command_quiet_defers_before_unanswered(runtime, creator):
    e = runtime.get_engine()
    assert 'quiet' in commands.handle('quiet for 3m', runtime).lower()
    quiet_end = e.clock.now() + 180
    if creator == 'user':
        assert 'w_' in commands.handle('add in 1m Owner reminder', runtime)
        w, = e.store.list_wakes()
    else:
        w = arm(e, creator='agent', next_due_at=e.clock.now() + 60)
    session(e, unanswered_count=e.policy.max_unanswered)
    e.clock.advance(60)
    e.tick()
    o, = e.store.list_occurrences(w.id)
    assert o.state == 'pending' and o.error == 'quiet_hours'
    assert float(e.store.get_meta('not_before:' + o.id)) == quiet_end
    assert e.store.get_wake(w.id).status == 'active' and not e.ctx.calls
    e.clock.advance(119)
    e.tick()
    assert e.store.get_occurrence(w.id, o.dedupe_key).state == 'pending'
    assert not e.ctx.calls
    e.clock.advance(1)
    e.tick()
    if creator == 'agent':
        current = e.store.get_occurrence(w.id, o.dedupe_key)
        assert current.state == 'claimed' and current.held_reason == 'message_held:unanswered'
        assert len(e.ctx.calls) == 1 and current.force_silent
    else:
        assert len(e.ctx.calls) == 1
        start(e)
        assert end(e, outcome='done', notify=True) is None
        assert e.store.list_occurrences(w.id)[0].delivered
        assert e.store.get_wake(w.id).status == 'done'


@pytest.mark.parametrize('drop', ['unanswered', 'daily_model_cap', 'daily_message_cap'])
@pytest.mark.parametrize('window', ['session_paused', 'provider_unavailable', 'quiet_hours'])
def test_R7_L6_windows_before_limits(engine, window, drop):
    e = engine
    if drop == 'unanswered':
        session(e, unanswered_count=e.policy.max_unanswered)
    else:
        setting = 'max_model_wakes_per_day' if drop == 'daily_model_cap' else 'max_messages_per_day'
        e.policy = replace(e.policy, **{setting: 0})
    until = e.clock.now() + 300
    if window == 'session_paused':
        session(e, paused_until=until)
    elif window == 'provider_unavailable':
        e.provider_failure('rate_limit')
    else:
        # Exercise the configured range separately from the command override.
        from datetime import datetime, timezone
        e.clock.wall = datetime(2026, 10, 12, 22, 0, tzinfo=timezone.utc).timestamp()
        session(e, last_human_at=e.clock.now(), last_activity_at=e.clock.now())
        e.policy = replace(e.policy, quiet_hours='22:00-22:05')
        until = e.clock.now() + 300
    w = arm(e, creator='agent')
    e.tick()
    o, = e.store.list_occurrences(w.id)
    assert o.state == 'pending' and o.error == window and not e.ctx.calls
    e.clock.advance(until - e.clock.now())
    e.tick()
    current = e.store.get_occurrence(w.id, o.dedupe_key)
    if drop == 'daily_model_cap': assert current.state == 'pending' and current.error == 'held_daily_cap'
    else: assert current.state == 'claimed' and current.held_reason == 'message_held:' + drop


@pytest.mark.parametrize('elapsed', [59, 60])
def test_R7_CI1_module_total_budget(monkeypatch, elapsed):
    stamps = iter([100, 100 + elapsed])
    monkeypatch.setattr(mutants.time, 'monotonic', lambda: next(stamps))
    fixture = mutants.mutant_budget
    marker = getattr(fixture, '_fixture_function_marker', None) or fixture._pytestfixturefunction
    assert marker.scope == 'module' and marker.autouse
    timer = fixture.__wrapped__()
    next(timer)
    if elapsed < 60:
        with pytest.raises(StopIteration):
            next(timer)
    else:
        with pytest.raises(AssertionError, match='60 s in total'):
            next(timer)


def test_R7_CI1_no_per_mutant_clock_limit(monkeypatch, tmp_path):
    clock = [100]
    monkeypatch.setattr(mutants.time, 'monotonic', lambda: clock[0])
    def result(*args):
        clock[0] += 3
        return {'scenario': ['caught']}
    monkeypatch.setattr(mutants, 'scratch_run', result)
    mutants.test_R6_E1_E2_E3_mutant_gate(tmp_path, 'replay_slots', {})


@pytest.mark.parametrize('path', ['SECURITY.md', 'skills/heartbeat2-usage/SKILL.md'])
def test_R7_COST_full_context_disclosure(path):
    text = (Path(__file__).resolve().parents[1] / path).read_text()
    for phrase in ('normal model turn', "conversation's context size", 'billed like one',
                   'warm/cold wake counts and estimated cost', '/pulse ledger', '/pulse status', 'running cost'):
        if path == 'skills/heartbeat2-usage/SKILL.md' and phrase == 'running cost':
            assert 'warm/cold wake counts and estimated cost' in text and 'in/cached/written/out' in text
            continue
        assert phrase in text, (path, phrase)


def test_R7_COST_ledger_tokens_per_wake(runtime):
    e = runtime.get_engine()
    wakes = [arm(e, title='first'), arm(e, title='second')]
    day = local_day(e.clock.now(), e.policy.resolved_timezone())
    for w, tokens in zip(wakes, [110000, 209000]):
        e.store.add_ledger(day, w.id, tokens_in=tokens, tokens_out=50)
    out = commands.handle('ledger', runtime)
    assert 'in / cached / written / out' in out
    for w, tokens in zip(wakes, [110000, 209000]):
        line, = [line for line in out.splitlines() if line.startswith(w.id)]
        assert f'{tokens} / 0 / 0 / 50' in line
    status = commands.handle('status', runtime)
    assert 'Today' in status and '319000 / 0 / 0 / 100' in status
