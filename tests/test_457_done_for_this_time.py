"""`outcome="done"` in one turn never ends a repeating wake the owner set (#457)."""
from dataclasses import replace

import pytest

from test_444_every_n_days import DAY, arm, go
from test_engine import engine, start  # noqa: F401


def owned(engine, creator='user', **changes):
    wake = arm(engine, '1d')
    assert engine.store.cas_wake(wake.id, 'active', creator=creator, **changes)
    return engine.store.get_wake(wake.id)


def run(engine, wake, **answer):
    due = go(engine, engine.store.get_wake(wake.id).next_due_at)
    engine.tick()
    text = engine.ctx.calls[-1][0]
    start(engine)
    engine.intake.post_api_request(session_id='sid', turn_id='turn', usage={})
    told = engine.tool.handle({'action': 'respond', 'outcome': 'done', 'notify': False, 'summary': 'Already taken today.', **answer}, session_id='sid')
    engine.intake.on_session_end(session_id='sid', turn_id='turn', completed=True, failed=False, interrupted=False)
    return due, text, told


@pytest.mark.parametrize('edited', [False, True])
@pytest.mark.parametrize('answer', [{}, {'notify': True}, {'summary': ''}])
def test_the_owners_repeating_reminder_comes_again_after_done(engine, edited, answer):
    wake = owned(engine, agent_edited=edited)
    for _ in range(8):  # eight days in a row: that isn't idling either
        due, text, told = run(engine, wake, **answer)
        after = engine.store.get_wake(wake.id)
        assert (after.status, after.next_due_at, after.noop_streak) == ('active', due + DAY, 0)
        assert f'/pulse stop {wake.id}' in told['stays'] and '21:05' in told['stays']
    assert 'It comes again by itself' in text and 'finished for good' not in text


def test_the_agents_own_repeating_wake_still_ends_with_done(engine):
    wake = owned(engine, 'agent')
    _, text, told = run(engine, wake)
    assert engine.store.get_wake(wake.id).status == 'done' and 'stays' not in told
    assert 'if only this time is settled, answer no_change' in text


def test_the_agents_own_repeating_wake_goes_on_after_no_change(engine):
    wake = owned(engine, 'agent')
    due, _, told = run(engine, wake, outcome='no_change')
    assert engine.store.get_wake(wake.id).next_due_at == due + DAY and 'stays' not in told


@pytest.mark.parametrize('changes, ends', [({'kind': 'at'}, True), ({'role': True}, True), ({'kind': 'self'}, False), ({'kind': 'cron', 'trigger_json': {'cron': '5 21 * * *'}}, False)])
def test_which_wakes_done_ends(engine, changes, ends):
    from heartbeat2.policy import only_owner_ends
    assert only_owner_ends(replace(owned(engine), **changes)) is not ends


def test_a_spent_number_of_times_still_ends_it(engine):
    wake = owned(engine, max_fires=1)
    _, _, told = run(engine, wake)
    assert engine.store.get_wake(wake.id).status == 'done' and 'stays' not in told
