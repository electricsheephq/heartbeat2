"""Owner-turn proof expires when that turn's finalizer runs (#296)."""
import pytest

from test_engine import arm, engine, pending, start  # noqa: F401 (fixture)
from test_reload_midturn_262 import reopen  # noqa: F401 (fixture)
from test_v0113 import owner_turn


def test_owner_turn_evidence_expires_without_a_new_pre_llm_call(engine):
    owner_turn(engine, 'T1')
    assert engine.tool.owner_turn_evidence('sid', 'human_turn') is True
    assert 'sid' not in engine.intake.flights

    engine.intake.on_session_end(session_id='sid', turn_id='T1', completed=True)

    assert engine.tool.owner_turn_evidence('sid', 'human_turn') is False
    assert 'sid' not in engine.intake.owner_turns
    assert engine.intake.turns['sid'] == 'T1'


def test_next_owner_turn_survives_previous_flight_cleanup(engine):
    wake = arm(engine)
    occurrence = pending(engine, wake)
    engine.dispatch(occurrence)
    start(engine)
    assert engine.store.get_occurrence(wake.id, occurrence.dedupe_key).state == 'started'

    owner_turn(engine, 'T2')

    assert engine.store.get_occurrence(wake.id, occurrence.dedupe_key).state == 'interrupted'
    assert 'sid' not in engine.intake.flights
    assert engine.intake.owner_turns['sid'] == 'T2'
    assert engine.tool.owner_turn_evidence('sid', 'human_turn') is True


@pytest.mark.parametrize('end_turn', ['older', ''])
def test_unmatched_end_preserves_current_owner_evidence(engine, end_turn):
    owner_turn(engine, 'T1')

    engine.intake.on_session_end(session_id='sid', turn_id=end_turn, completed=True)

    assert engine.tool.owner_turn_evidence('sid', 'human_turn') is True


def test_reload_keeps_in_progress_owner_evidence_until_end(engine, reopen):
    owner_turn(engine, 'T1')
    reloaded = reopen()
    assert reloaded.tool.owner_turn_evidence('sid', 'human_turn') is True

    reloaded.intake.on_session_end(session_id='sid', turn_id='T1', completed=True)

    assert reloaded.tool.owner_turn_evidence('sid', 'human_turn') is False
    assert engine.tool.owner_turn_evidence('sid', 'human_turn') is False
