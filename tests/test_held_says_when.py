"""A held reminder reaches the agent with its time: Monday's "take your tablet" is not Thursday's."""
from dataclasses import replace
from datetime import datetime, timezone

import pytest

from test_engine import KEY, admit, arm, engine  # noqa: F401
from test_v037 import held_turn, recorded


@pytest.fixture
def held(engine):  # noqa: F811
    engine.policy = replace(engine.policy, timezone='Asia/Tokyo')
    engine.clock.wall = datetime(2026, 12, 28, 12, 0, tzinfo=timezone.utc).timestamp()  # Monday 21:00 in Tokyo
    w = arm(engine, 'cron', title='Evening tablet', trigger_json={'kind': 'cron', 'cron': '0 21 * * *'})
    recorded(engine, w, 'mon', summary='Time for the evening tablet.')
    return engine, w


def test_the_owners_next_message_brings_it_with_its_time(held):
    e, w = held
    e.clock.advance(2 * 86400 + 10 * 3600)
    recorded(e, w, 'thu', summary='Time for the evening tablet.')
    e.clock.advance(300)
    admit(e, mid='back', text='Hi')
    said = e.intake.pre_llm_call(session_id='sid', turn_id='back', user_message='Hi', platform='telegram')['context']
    assert f'- Evening tablet ({w.id}, Mon 2026-12-28 21:00 JST, 2d 10h ago): Time for the evening tablet.' in said
    assert f'- Evening tablet ({w.id}, Thu 2026-12-31 07:00 JST, 5m ago): Time for the evening tablet.' in said
    assert 'may be out of date' in said


def test_a_run_that_started_late_shows_the_time_it_was_for(held):
    e, w = held
    due = e.clock.now() + 86400  # Tuesday 21:00; HeartBeat was down until Wednesday 07:00
    e.clock.advance(86400 + 10 * 3600)
    recorded(e, w, f't:{due:.17g}', summary='Time for the evening tablet.')
    from heartbeat2.desk import held_report_lines
    assert f'({w.id}, Tue 2026-12-29 21:00 JST, 10h ago)' in held_report_lines(e.store, KEY, engine=e)[0][-1]


def test_a_later_turn_that_may_speak_gets_the_time_too(engine):  # noqa: F811
    w, o = held_turn(engine)
    engine.intake.on_session_end(session_id='sid', turn_id='turn', completed=True)
    engine.policy = replace(engine.policy, quiet_hours='')
    engine.clock.advance(3 * 3600)
    role = arm(engine, 'self', role=True, title='Morning round')
    engine.store.add_occurrence(role.id, 't:next')
    engine.dispatch(engine.store.get_occurrence(role.id, 't:next'))
    text = engine.ctx.calls[-1][0]
    assert f'({w.id}, ' in text and ', 3h ago): ' in text and 'may be out of date' in text
