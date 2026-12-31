"""`outcome="done"` in one turn never ends a repeating wake the owner set (#457)."""
from dataclasses import replace

import pytest

from heartbeat2 import governor
from heartbeat2.schedule import next_cron
from test_444_every_n_days import DAY, arm, go
from test_engine import KEY, engine, start  # noqa: F401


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
    for _ in range(14):  # two weeks in a row: that isn't idling either
        due, text, told = run(engine, wake, **answer)
        after = engine.store.get_wake(wake.id)
        assert (after.status, after.next_due_at, after.noop_streak) == ('active', due + DAY, 0)
        assert f'/pulse stop {wake.id}' in told['stays']
    assert 'It comes again by itself' in text and 'finished for good' not in text and f'/pulse stop {wake.id}' in text


def test_the_agents_own_repeating_wake_still_ends_with_done(engine):
    wake = owned(engine, 'agent')
    _, text, told = run(engine, wake)
    assert engine.store.get_wake(wake.id).status == 'done' and 'stays' not in told
    assert 'Settled only for this time, and wanted again next time: outcome="progress", notify=false and a one-line summary.' in text
    assert 'Settled for good: outcome="done", notify=false, which ends every later time too.' in text


@pytest.mark.parametrize('kind, trigger', [('every', None), ('cron', {'cron': '5 21 * * *'})])
def test_the_agents_own_daily_wake_keeps_its_days_with_the_answer_the_text_asks_for(engine, kind, trigger):
    wake = owned(engine, 'agent', kind=kind, **({'trigger_json': trigger} if trigger else {}))
    for _ in range(14):
        due, _, told = run(engine, wake, outcome='progress')
        after = engine.store.get_wake(wake.id)
        assert (after.status, after.next_due_at) == ('active', due + DAY) and 'stays' not in told


@pytest.mark.parametrize('summary', ['', 'Already called.'])
def test_a_nag_that_is_settled_asks_the_owner_instead_of_running_on(engine, summary):
    wake = owned(engine, base_interval_s=1800, eff_interval_s=1800, trigger_json={'every': '30m'})
    runs, times = 0, []
    while engine.store.get_wake(wake.id).status == 'active': times.append(run(engine, wake, summary=summary)[0]); runs += 1; assert runs < 10
    assert all(b - a < 1900 for a, b in zip(times, times[1:]))  # no gap grows before that: nobody was told
    assert runs == 6 and engine.store.get_wake(wake.id).status_reason == 'governor:noop' and engine.store.get_meta('card:' + wake.id)


@pytest.mark.parametrize('hours, kind, trigger', [(12, 'every', {'every': '12h'}), (4, 'every', {'every': '4h'}), (12, 'cron', {'cron': '0 8,20 * * *'}),
    (6, 'cron', {'cron': '0 0,6,12,18 * * *'})])
@pytest.mark.parametrize('summary', ['', 'Already taken.'])
def test_a_reminder_several_times_a_day_misses_none_after_done(engine, hours, kind, trigger, summary):
    every = hours * 3600 if kind == 'every' else None
    wake = owned(engine, kind=kind, trigger_json=trigger, base_interval_s=every, eff_interval_s=every)
    if kind == 'cron': assert engine.store.cas_wake(wake.id, 'active', next_due_at=next_cron(trigger['cron'], now=engine.clock.now(), timezone='UTC'))
    for _ in range(14):
        due, _, _ = run(engine, wake, summary=summary)
        after = engine.store.get_wake(wake.id)
        assert after.status == 'active' and due + hours * 3600 - 60 <= after.next_due_at <= due + hours * 3600 + 60


def test_a_nag_that_told_the_owner_something_is_not_idle(engine):
    wake = owned(engine, base_interval_s=1800, eff_interval_s=1800, trigger_json={'every': '30m'})
    for _ in range(8): run(engine, wake, notify=True, summary='Time to call.')
    assert engine.store.get_wake(wake.id).noop_streak == 0


@pytest.mark.parametrize('changes, ends', [({'kind': 'at'}, True), ({'role': True}, True), ({'kind': 'self'}, False), ({'kind': 'cron', 'trigger_json': {'cron': '5 21 * * *'}}, False),
    ({'kind': 'self', 'trigger_json': {'builtin': True, 'own_time': True}}, True), ({'kind': 'file'}, True)])
def test_which_wakes_done_ends(engine, changes, ends):
    from heartbeat2.policy import only_owner_ends
    assert only_owner_ends(replace(owned(engine), **changes)) is not ends


@pytest.mark.parametrize('kind, trigger', [('cron', {'cron': '5 21 * * *'}), ('self', {})])
def test_a_cron_and_a_self_paced_reminder_of_the_owner_go_on_too(engine, kind, trigger):
    wake = owned(engine, kind=kind, trigger_json=trigger, **({'base_interval_s': None, 'eff_interval_s': None} if kind == 'cron' else {}))
    for _ in range(14): due, _, told = run(engine, wake)
    after = engine.store.get_wake(wake.id)
    assert after.status == 'active' and due < after.next_due_at <= due + DAY + 900 and '/pulse stop' in told['stays']


@pytest.mark.parametrize('case', ['next check', 'expires first', 'stopped meanwhile'])
def test_it_says_that_it_comes_again_only_when_it_does(engine, case):
    wake = owned(engine)
    if case == 'expires first': assert engine.store.cas_wake(wake.id, 'active', expires_at=wake.next_due_at + 3600)
    due = go(engine, wake.next_due_at)
    engine.tick(); start(engine)
    engine.intake.post_api_request(session_id='sid', turn_id='turn', usage={})
    if case == 'stopped meanwhile': assert engine.store.cas_wake(wake.id, 'active', status='cancelled', status_reason='command')
    told = engine.tool.handle({'action': 'respond', 'outcome': 'done', 'notify': False, 'summary': 'x', **({'next_check': '2d'} if case == 'next check' else {})}, session_id='sid')
    assert ('stays' in told) == (case == 'next check')


def test_days_it_spoke_and_the_owner_answered_count_for_it(engine):
    # "Tell me if it rains": dry days have nothing to say, rainy ones a message that the owner answers.
    wake = owned(engine)
    for day in range(40):
        rain = day % 2
        run(engine, wake, outcome='done' if rain else 'no_change', notify=bool(rain), summary='Rain today.' if rain else '')
        if rain: engine.intake.human(KEY, 'telegram')
    assert engine.store.get_wake(wake.id).status == 'active'


@pytest.mark.parametrize('hours', [12, 24])
def test_days_with_nothing_to_do_between_settled_days_do_not_add_up(engine, hours):
    wake = owned(engine, trigger_json={'every': f'{hours}h'}, base_interval_s=hours * 3600, eff_interval_s=hours * 3600)
    for n in range(24):
        due, _, _ = run(engine, wake, outcome='done' if n % 3 else 'no_change', summary='')
        assert engine.store.get_wake(wake.id).next_due_at == due + hours * 3600


@pytest.mark.parametrize('creator', ['user', 'agent'])
def test_the_hint_to_cancel_goes_only_to_whom_may(engine, creator):
    wake = replace(owned(engine, creator), noop_streak=engine.policy.suggest_gate_after)
    assert ('cancel' in governor.hint(engine, wake)) == (creator == 'agent')


def test_a_spent_number_of_times_still_ends_it(engine):
    wake = owned(engine, max_fires=1)
    _, text, told = run(engine, wake)
    assert 'comes again' not in text
    assert engine.store.get_wake(wake.id).status == 'done' and 'stays' not in told
