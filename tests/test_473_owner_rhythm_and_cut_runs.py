"""An owner's repeating reminder keeps its rhythm in its own turn (#473), and a run that was cut off is named, whatever cut it."""
import json

import pytest

from heartbeat2 import governor
from test_458_interrupted_by_a_message import running
from test_engine import KEY, arm, engine  # noqa: F401

DAILY = dict(kind='every', trigger_json={'kind': 'every', 'every': '1d'}, base_interval_s=86400, eff_interval_s=86400)


def respond(e, **args):
    out = e.tool.handle({'action': 'respond', 'outcome': 'progress', 'notify': True, 'summary': 'Reminded.', **args}, session_id='sid')
    assert out.get('ok'), out
    e.intake.on_session_end(session_id='sid', turn_id='turn', completed=True)
    return out


def told(e):
    return [n for n in json.loads(e.store.get_meta('notice:' + KEY) or '[]')]


@pytest.mark.parametrize('asked', [False, True])
def test_a_next_check_does_not_move_it(engine, asked):  # noqa: F811
    w = running(engine, **DAILY)
    if asked: engine.store.connection.execute("UPDATE wakes SET creator='agent', owner_requested=1 WHERE id=?", (w.id,))
    out = respond(engine, next_check='5d')
    assert 'the owner set how often this comes' in out['clamped']['next_check']
    due = engine.store.get_wake(w.id).next_due_at - engine.clock.now()
    assert .85 * 86400 < due < 1.15 * 86400


def test_the_agents_own_one_can_still_be_slowed(engine):  # noqa: F811
    w = running(engine, **DAILY)
    engine.store.connection.execute("UPDATE wakes SET creator='agent' WHERE id=?", (w.id,))
    assert 'the owner' not in respond(engine, next_check='5d')['clamped'].get('next_check', '')
    assert engine.store.get_wake(w.id).next_due_at - engine.clock.now() > 4 * 86400


def test_the_idle_hint_offers_no_next_check_for_it(engine):  # noqa: F811
    n = engine.policy.suggest_gate_after
    mine, own = (arm(engine, creator=c, noop_streak=n, **DAILY) for c in ('user', 'agent'))
    assert 'next_check' not in governor.hint(engine, mine) and 'next_check' in governor.hint(engine, own)


@pytest.mark.parametrize('cause', ['restart', 'failed', 'session_reset', 'session_switched', 'owner_message', 'interrupted', 'no_session_end'])
def test_a_run_that_was_cut_off_is_named_once(engine, cause):  # noqa: F811
    w = running(engine, worked=True, **DAILY); due = engine.store.get_wake(w.id).next_due_at
    assert engine.interrupt(engine.store.list_occurrences(w.id)[-1], cause)
    notice, = [n for n in told(engine) if w.id in n]
    assert ('ended without an answer' if cause == 'owner_message' else ' cut off a repeating reminder of the owner (') in notice
    assert engine.store.get_wake(w.id).status == 'active'
    assert engine.store.get_wake(w.id).next_due_at == due


@pytest.mark.parametrize('cause, urgent, named', [('restart', False, True), ('failed', False, False), ('restart', True, False)])
def test_a_provider_error_is_named_only_when_a_restart_hid_it(engine, cause, urgent, named):  # noqa: F811
    w = running(engine, worked=True, **DAILY); engine.store.connection.execute('UPDATE wakes SET urgent=? WHERE id=?', (urgent, w.id))
    o = engine.store.list_occurrences(w.id)[-1]; engine.store.set_meta('provider_error:' + o.id, 'server')
    assert engine.interrupt(o, cause) and engine.store.get_occurrence(w.id, o.dedupe_key).error == 'provider_error:server'
    assert any(f'A restart cut off a repeating reminder of the owner ({w.id})' in n for n in told(engine)) == named


def test_a_second_cut_waits_until_the_first_was_read(engine):  # noqa: F811
    w = running(engine, worked=True, **DAILY); engine.interrupt(engine.store.list_occurrences(w.id)[-1], 'restart')
    engine.store.add_occurrence(w.id, 'again'); o = engine.store.get_occurrence(w.id, 'again')
    engine.store.claim(w.id, 'again', epoch=engine.epoch, pid=1); engine.store.start(w.id, 'again', attempt=1)
    engine.interrupt(engine.store.get_occurrence(w.id, 'again'), 'failed')
    assert len([n for n in told(engine) if w.id in n]) == 1


@pytest.mark.parametrize('case', ['owner_interrupted', 'silent', 'role'])
def test_a_stop_a_chosen_silence_and_a_role_are_not_named(engine, case):  # noqa: F811
    w = running(engine, worked=True, **DAILY, **({'role': True} if case == 'role' else {}))
    if case == 'silent':
        assert engine.tool.handle({'action': 'respond', 'outcome': 'no_change', 'notify': False}, session_id='sid').get('ok')
    engine.interrupt(engine.store.list_occurrences(w.id)[-1], 'owner_interrupted' if case == 'owner_interrupted' else 'restart')
    assert not [n for n in told(engine) if w.id in n]
