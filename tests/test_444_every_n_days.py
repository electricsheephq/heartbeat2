"""A repeating wake keeps its rhythm: no reply, a late turn, a pause or an answer never moves it to another day (#444)."""
from dataclasses import replace
from datetime import datetime, timezone

import pytest

from heartbeat2 import governor
from heartbeat2.schedule import next_every
from test_engine import KEY, admit, engine, session, start
from test_v0113 import call

DAY = 86400


def ts(text):
    return datetime.fromisoformat(text).timestamp()


def shown(stamp):
    return datetime.fromtimestamp(stamp, timezone.utc).strftime('%d %H:%M')


def go(engine, stamp):
    engine.clock.advance(stamp - engine.clock.now())
    return stamp


def arm(engine, every='2d', at='21:05', **trigger):
    engine.policy = replace(engine.policy, quiet_hours='', timezone='UTC', max_unanswered=99, wake_spacing_minutes=0,
                            ignored_pause_after=99, max_lifetime_days=60)
    session(engine, busy_since=None, busy_epoch=None)
    admit(engine, mid='add', text='/pulse add')
    engine.intake.pre_llm_call(session_id='sid', turn_id='add', user_message='x', platform='telegram')
    trigger = trigger or {'kind': 'every', 'every': every, **({'at': at} if at else {})}
    made = call(engine, {'action': 'create', 'note': 'Take the medicine.', 'trigger': trigger, 'until': {'expires': 'in 50d'}})
    engine.intake.on_session_end(session_id='sid', turn_id='add', completed=True, failed=False, interrupted=False)
    engine.tick()
    return engine.store.get_wake(made['wake']['id'])


def finish(engine, **answer):
    """The running wake turn tells the owner something and ends."""
    engine.intake.post_api_request(session_id='sid', turn_id='turn', usage={})
    engine.tool.handle({'action': 'respond', 'outcome': 'progress', 'notify': True, 'summary': f'Now {engine.clock.now()}', **answer}, session_id='sid')
    engine.intake.transform_llm_output(response_text='x', session_id='sid', turn_id='turn')
    engine.intake.on_session_end(session_id='sid', turn_id='turn', completed=True, failed=False, interrupted=False)


def ticks(engine, until, *, take=True):
    """Tick every 5 minutes; returns when each wake turn came."""
    came, seen = [], len(engine.ctx.calls)
    while engine.clock.now() < until:
        engine.tick()
        if len(engine.ctx.calls) > seen:
            seen = len(engine.ctx.calls)
            came.append(engine.clock.now())
            if not take: return came
            start(engine); finish(engine)
        engine.clock.advance(300)
    return came


@pytest.mark.parametrize('every, at, days', [('1d', '21:05', 1), ('2d', '21:05', 2), ('7d', '21:05', 7), ('1d', None, 1), ('2d', None, 2)])
def test_with_no_reply_it_comes_at_its_own_times(engine, every, at, days):
    arm(engine, every, at)
    came = ticks(engine, engine.clock.now() + (3 * days + 1) * DAY)
    assert len(came) >= 3 and {b - a for a, b in zip(came, came[1:])} == {days * DAY}, [shown(t) for t in came]


def test_with_no_reply_a_weekly_cron_comes_once_a_week(engine):
    arm(engine, kind='cron', cron='5 21 * * 3')
    came = ticks(engine, engine.clock.now() + 22 * DAY)
    assert len(came) >= 3 and {b - a for a, b in zip(came, came[1:])} == {7 * DAY}


def test_the_agents_own_next_check_stands_when_nobody_replies(engine):
    wake = arm(engine, '2h', None)
    go(engine, wake.next_due_at)
    engine.tick(); start(engine); finish(engine, next_check='20h')
    due = engine.store.get_wake(wake.id).next_due_at
    assert due - engine.clock.now() >= 19 * 3600
    engine.clock.advance(7 * 3600); engine.tick()
    assert engine.store.get_wake(wake.id).ignored_streak == 1 and engine.store.get_wake(wake.id).next_due_at == due


@pytest.mark.parametrize('before, after', [('active', 'governor:ignored'), ('paused', 'command')])
def test_too_many_without_a_reply_still_pause_it(engine, before, after):
    wake = arm(engine)
    engine.policy = replace(engine.policy, ignored_pause_after=1)
    due = go(engine, wake.next_due_at)
    engine.tick(); start(engine); finish(engine)
    wake = engine.store.get_wake(wake.id)
    if before == 'paused': assert engine.store.cas_wake(wake.id, 'active', status='paused', status_reason='command')
    engine.clock.advance(7 * 3600); engine.tick()
    wake = engine.store.get_wake(wake.id)
    assert (wake.status, wake.status_reason, wake.ignored_streak, wake.next_due_at) == ('paused', after, 1, due + 2 * DAY)


@pytest.mark.parametrize('when', ['in its turn', 'while it waits'])
@pytest.mark.parametrize('every', ['7d', '2d', '8h'])  # 8h: begins at 21:00, not at 13:00
def test_a_new_schedule_given_before_a_late_turn_ends_stands(engine, when, every):
    wake = arm(engine, '7d', '23:30')
    go(engine, wake.next_due_at + 9 * 3600)  # the next morning
    change = lambda: engine.tool.handle({'action': 'update', 'id': wake.id, 'trigger': {'kind': 'every', 'every': every, 'at': '21:00'}}, session_id='sid')
    engine.tick()
    if when == 'while it waits':
        stored = engine.store.get_wake(wake.id)
        new = engine.tool.prepare(stored, {'trigger': {'kind': 'every', 'every': every, 'at': '21:00'}}).wake
        assert engine.store.cas_wake(wake.id, 'active', **{k: getattr(new, k) for k in ('trigger_json', 'next_due_at', 'base_interval_s', 'eff_interval_s')})
    start(engine)
    if when == 'in its turn': assert 'error' not in change()
    told = engine.store.get_wake(wake.id).next_due_at
    assert shown(told) == shown(engine.clock.now())[:2] + ' 21:00'  # tonight
    finish(engine)
    assert engine.store.get_wake(wake.id).next_due_at == told


def test_a_proposal_that_never_ran_starts_when_the_owner_agrees(engine):
    wake = arm(engine, '7d')
    assert engine.store.cas_wake(wake.id, 'active', status='proposed')
    go(engine, wake.next_due_at + DAY / 2)
    assert engine.tool.reschedule(engine.store.get_wake(wake.id)).wake.next_due_at == wake.next_due_at + DAY


def test_a_new_schedule_starts_from_today(engine):
    wake = arm(engine, '7d')
    due = go(engine, wake.next_due_at)
    engine.tick(); start(engine); finish(engine)
    go(engine, due + 2 * DAY - 3600)
    new = engine.tool.prepare(engine.store.get_wake(wake.id), {'trigger': {'kind': 'every', 'every': '7d', 'at': '21:05'}}).wake
    assert new.next_due_at == due + 2 * DAY


@pytest.mark.parametrize('late_h, days', [(7, 2), (51, 4)])  # past midnight, and past the next time as well
def test_a_late_turn_does_not_move_its_days(engine, late_h, days):
    wake = arm(engine)
    due = wake.next_due_at
    go(engine, due + late_h * 3600)
    engine.tick(); start(engine)
    assert engine.store.get_wake(wake.id).next_due_at == due + days * DAY
    finish(engine)
    assert engine.store.get_wake(wake.id).next_due_at == due + days * DAY


@pytest.mark.parametrize('answer, days', [({}, 2), ({'next_check': '3d'}, 3)])
def test_a_turn_that_ends_after_midnight_does_not_bring_it_back_the_same_day(engine, answer, days):
    wake = arm(engine, at='23:55')
    due = go(engine, wake.next_due_at)
    engine.tick(); start(engine); engine.clock.advance(900); finish(engine, **answer)
    assert engine.store.get_wake(wake.id).next_due_at == due + days * DAY


@pytest.mark.parametrize('wrote', [False, True])
@pytest.mark.parametrize('every, check, days', [('1d', '3d', 3), ('2d', '4d', 4), ('7d', '10d', 10)])
@pytest.mark.parametrize('hours', [1, 13])  # the same evening, or the next morning before the time of day
def test_a_next_check_chosen_in_a_run_by_hand_counts_from_that_day(engine, hours, every, check, days, wrote):
    wake = arm(engine, every)
    due = go(engine, wake.next_due_at)
    engine.tick(); start(engine); finish(engine)
    engine.clock.advance(hours * 3600)
    assert engine.store.add_occurrence(wake.id, 'r:1')
    engine.tick(); assert len(engine.ctx.calls) == 2
    start(engine)
    if wrote: engine.intake.human(KEY, 'telegram')
    finish(engine, next_check=check)
    if wrote: governor._late(engine, wake.id, True)
    today = due if hours == 1 else due + DAY
    assert engine.store.get_wake(wake.id).next_due_at == today + days * DAY


def test_an_owner_writing_the_next_day_does_not_bring_it_sooner(engine):
    wake = arm(engine)
    due = go(engine, wake.next_due_at)
    engine.tick(); start(engine); finish(engine)
    engine.clock.advance(5 * 3600)
    admit(engine, mid='r', text='done')
    engine.intake.pre_llm_call(session_id='sid', turn_id='r', user_message='done', platform='telegram')
    governor._late(engine, wake.id, True)
    assert engine.store.get_wake(wake.id).next_due_at == due + 2 * DAY


@pytest.mark.parametrize('how', ['resume', 'keep'])
def test_a_weekly_wake_keeps_its_weekday_after_a_pause(engine, how):
    wake = arm(engine, '7d')
    due = go(engine, wake.next_due_at)
    engine.tick(); start(engine); finish(engine)
    wake = engine.store.get_wake(wake.id)
    governor.pause(engine, wake, 'ignored')
    go(engine, due + 10 * DAY)  # three days after the time the pause skipped
    wake = engine.store.get_wake(wake.id)
    if how == 'keep':
        assert governor.owner_answer(engine, wake, 'keep') == {'ok': True}
        after = engine.store.get_wake(wake.id)
    else: after = engine.tool.reschedule(wake).wake
    assert after.next_due_at == due + 14 * DAY


def test_a_pause_counts_the_times_it_really_skips(engine):
    from heartbeat2.schedule import skipped_fires
    wake = replace(arm(engine), next_due_at=ts('2025-10-12T21:05:00+00:00'))
    # Overdue at the start: the next one is two days after the time it was due, not after the pause began.
    count, first = skipped_fires(wake, ts('2025-10-13T04:00:00+00:00'), ts('2025-10-17T00:00:00+00:00'), timezone='UTC')
    assert (count, shown(first)) == (2, '14 21:05')


@pytest.mark.parametrize('now, since, days, expected', [
    ('2025-10-11T04:05:00+00:00', '2025-10-10T21:05:00+00:00', 2, '2025-10-12T21:05:00+00:00'),
    ('2025-10-10T21:05:00+00:00', '2025-10-10T21:05:00+00:00', 2, '2025-10-12T21:05:00+00:00'),
    ('2025-10-20T09:00:00+00:00', '2025-10-10T21:05:00+00:00', 7, '2025-10-24T21:05:00+00:00'),
    ('2025-10-11T04:05:00+00:00', '2025-10-12T21:05:00+00:00', 2, '2025-10-12T21:05:00+00:00'),  # a time still ahead
    ('2025-10-11T04:05:00+00:00', '2025-10-24T21:05:00+00:00', 7, '2025-10-17T21:05:00+00:00'),
    ('2025-10-11T04:05:00+00:00', '2025-10-10T21:05:00+00:00', 1, '2025-10-11T21:05:00+00:00'),
])
def test_whole_days_count_from_a_time_it_was_due(now, since, days, expected):
    assert next_every(ts(now), days * DAY, anchor='21:05', timezone='UTC', since=ts(since)) == ts(expected)


@pytest.mark.parametrize('since, now, expected', [
    ('2025-10-25T00:30:00+02:00', '2025-10-25T00:30:00+02:00', '2025-10-27T00:30:00+01:00'),
    ('2025-03-29T00:30:00+01:00', '2025-03-30T23:00:00+02:00', '2025-03-31T00:30:00+02:00'),
])
def test_the_days_hold_over_a_change_of_the_clocks(since, now, expected):
    assert next_every(ts(now), 2 * DAY, anchor='00:30', timezone='Europe/Berlin', since=ts(since)) == ts(expected)
