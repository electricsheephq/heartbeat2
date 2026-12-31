"""The agent's own work leaves the owner's repeating reminders the turns and messages they still need that day (#427). The limits stay as they are."""
from datetime import datetime, timezone

import pytest

from heartbeat2.policy import is_promise
from test_475_named_time import at, e, pulse  # noqa: F401
from test_engine import KEY, engine, session, start  # noqa: F401
from test_v0113 import create, finish, owner_turn


def ask(e, cron='0 18 * * *'):
    owner_turn(e); w, _ = create(e, kind='cron', trigger={'kind': 'cron', 'cron': cron}, requested=True); finish(e); return w


def own_work(e, kind):
    """The agent's own work, more than a day has room for."""
    if kind == 'roles':
        for n in range(6): pulse(e, f'role every 1h at 0{n}:{n}5 Look after thing {n}')
    else:
        owner_turn(e)
        for n in range(45): create(e, kind='at', trigger={'kind': 'at', 'at': f'in {20 * n + 5}m'}, requested=False)
        finish(e)


def day(e, until, mute='', step=300):
    """Every turn answers with a message, but not those of `mute`; returns (when, wake id, whether it was sent)."""
    out = []
    while e.clock.now() + step <= at(until):
        n = len(e.ctx.calls); e.clock.advance(step); e.tick()
        if len(e.ctx.calls) == n: continue
        start(e); f = e.intake.flights['sid']; e.intake.post_api_request(session_id='sid', turn_id='turn', usage={})
        e.tool.handle({'action': 'respond', 'outcome': 'progress', 'notify': f.wake_id != mute, 'summary': f'Done {len(out)}.'}, session_id='sid')
        sent = e.intake.transform_llm_output(response_text='Here it is.', session_id='sid', turn_id='turn') != '[SILENT]'
        e.intake.on_session_end(session_id='sid', turn_id='turn', completed=True, failed=False, interrupted=False)
        out.append((datetime.fromtimestamp(e.clock.now(), timezone.utc).strftime('%dT%H:%M'), f.wake_id, sent)); session(e, busy_since=None, busy_epoch=None, unanswered_count=0)
    return out


@pytest.fixture
def full(e):
    e.policy = e.policy.__class__.from_settings(dict(quiet_hours='', timezone='UTC', max_active=100, max_active_profile=200), clock=e.clock); e.clock.wall = at('15T00:01'); return e


@pytest.mark.parametrize('kind', ['roles', 'promises'])
def test_the_daily_reminder_comes_on_a_full_day(full, kind):
    e = full; w = ask(e); own_work(e, kind); got = day(e, '15T23:59')
    mine = [(t, sent) for t, i, sent in got if i == w.id]; assert len(mine) == 1 and mine[0][0] < '15T18:15' and mine[0][1], got
    assert len(got) <= 24 and sum(sent for *_, sent in got) <= 6 and len(got) >= (20 if kind == 'roles' else 12)  # the limits hold, and the agent uses what is left (silent follow-ups: half the turns)


@pytest.mark.parametrize('kind', ['roles', 'promises'])
def test_one_every_ten_minutes_neither_breaks_the_limit_nor_takes_everything(full, kind):
    e = full; w = ask(e, '*/10 * * * *'); own_work(e, kind); got = day(e, '15T23:59')
    assert len(got) <= 24 and sum(sent for *_, sent in got) <= 6
    # Its follow-ups can't speak once its one message is used, and then have no share; they wait for the next day.
    assert sum(i != w.id for _, i, _ in got) >= (4 if kind == 'roles' else 1) and sum(i == w.id for _, i, _ in got) >= 12


def test_without_a_reminder_the_agent_has_the_whole_day(full):
    e = full; own_work(e, 'roles'); got = day(e, '15T23:59'); assert len(got) == 24 and sum(sent for *_, sent in got) == 6


def test_after_the_reminder_the_rest_is_free_again(full):
    e = full; w = ask(e, '0 6 * * *'); own_work(e, 'roles'); got = day(e, '15T23:59'); assert w.id in [i for _, i, _ in got] and len(got) == 24 and sum(sent for *_, sent in got) == 6


def test_a_waiting_wake_is_written_once(full):
    e = full; own_work(e, 'promises'); day(e, '15T23:00'); waiting = [o for o in e.store.list_occurrences(state='pending')]; assert waiting
    e.tick(); before = e.store.connection.total_changes; e.tick(); assert e.store.connection.total_changes - before < len(waiting)


def limits(e, **changes):
    e.policy = e.policy.__class__.from_settings({**dict(quiet_hours='', timezone='UTC', max_active=100, max_active_profile=200), **changes}, clock=e.clock)


def test_a_follow_up_has_a_share_of_its_own(full):
    """A role uses the agent's quarter at night, while quiet hours hold the follow-up."""
    e = full; limits(e, quiet_hours='22:00-08:00'); ask(e, '0 * * * *'); pulse(e, 'role every 1h at 00:10 Look after things')
    owner_turn(e); w, _ = create(e, kind='at', trigger={'kind': 'at', 'at': 'in 10h'}, requested=False); finish(e)
    assert [t for t, i, _ in day(e, '15T13:00') if i == w.id]


def test_a_reminder_that_mostly_says_nothing_keeps_one_message(full):
    e = full; w = ask(e, '0 8-21 * * *'); day(e, '15T12:30', mute=w.id); assert e.owner_need(e.store.get_session(KEY))[2] == 1 and e.owner_need(e.store.get_session(KEY))[0] >= 9
    owner_turn(e); own = [create(e, kind='at', trigger={'kind': 'at', 'at': f'in {60 * n + 45}m'}, requested=False)[0].id for n in range(5)]; finish(e)
    got = {i: sent for _, i, sent in day(e, '15T18:59', mute=w.id) if i in own}; assert len(got) == 5 and all(got.values())


def test_what_can_no_longer_come_is_not_counted(full):
    e = full; w = ask(e, '*/30 * * * *'); s = e.store.get_session(KEY)
    e.store.cas_wake(w.id, 'active', max_fires=3); assert e.owner_need(s)[0] == 3
    e.store.cas_wake(w.id, 'active', max_fires=None, expires_at=at('15T02:00')); assert e.owner_need(s)[0] <= 4
    e.store.cas_wake(w.id, 'active', status='paused'); assert e.owner_need(s)[0] == 0


def test_a_silence_wake_of_the_agent_waits_instead_of_falling_away(full):
    e = full; ask(e, '0 18-23 * * *'); s = e.store.get_session(KEY); w = [create(e, kind='owner_silent', trigger={'kind': 'owner_silent', 'after': '1h'}, requested=False)[0] for _ in [owner_turn(e)]][0]; finish(e)
    pulse(e, 'role every 1h at 00:05 Talk'); day(e, '15T06:00'); assert not [o for o in e.store.list_occurrences(w.id) if o.state == 'skipped']


def test_and_it_goes_on_when_the_agent_has_a_lot_to_say(full):
    """At the message limit such a check wouldn't run at all, and what it looks for would go unnoticed."""
    e = full; w = ask(e, '0 9-21 * * *'); owner_turn(e)
    for n in range(8): create(e, kind='at', trigger={'kind': 'at', 'at': f'in {60 * n + 750}m'}, requested=False)
    finish(e); got = day(e, '15T23:00', mute=w.id); assert sum(i == w.id for _, i, _ in got) == 13 and sum(sent for *_, sent in got) <= 6


def test_with_low_limits_one_of_two_still_comes(full):
    e = full; limits(e, max_model_wakes_per_day=5, max_messages_per_day=2); a, b = ask(e, '0 12 * * *'), ask(e, '0 18 * * *'); pulse(e, 'role every 3h at 00:10 Talk'); own_work(e, 'promises')
    got = day(e, '15T23:59'); assert [i for _, i, sent in got if sent and i in {a.id, b.id}] and len(got) <= 5 and sum(sent for *_, sent in got) <= 2


def test_it_says_why(full):
    e = full; ask(e); own_work(e, 'roles'); day(e, '15T17:59'); s = e.store.get_session(KEY)
    from heartbeat2.desk import render_desk
    desk = render_desk(e, s, clock=e.clock, timezone='UTC', policy=e.policy); assert "last messages are kept for the owner's repeating reminders" in desk
    left = [o for o in e.store.list_occurrences(state='skipped') if o.error == 'kept_for_reminders']; assert left and "kept for your repeating reminders" in pulse(e, f'why {left[0].wake_id}')


def test_a_claimed_turn_is_not_counted_twice(full):
    """Eight turns a day, four used, three still needed after this one: the role that is due with the reminder has its turn."""
    e = full; limits(e, max_model_wakes_per_day=8, wake_spacing_minutes=0); w = ask(e, '0 3,10,15,20 * * *'); e.clock.wall = at('15T02:59'); role = pulse(e, 'role every 1d at 03:00 Look') and [x for x in e.store.list_wakes() if x.role][0]
    e.ledger(role, model_turns=3); got = day(e, '15T03:30'); assert {i for _, i, _ in got} == {w.id, role.id}


def test_two_turns_a_day_are_not_all_the_agents(full):
    e = full; limits(e, max_model_wakes_per_day=2); a, b = ask(e, '0 12 * * *'), ask(e, '0 18 * * *'); pulse(e, 'role every 3h at 00:10 Talk'); own_work(e, 'promises')
    got = day(e, '15T23:59'); assert len(got) <= 2 and {i for _, i, _ in got} & {a.id, b.id}


@pytest.mark.parametrize('hours, safe', [('9,12,15,18', 4), ('8,10,12,14,16,18,20,22', 4)])
def test_four_messages_a_day_are_safe_and_the_agent_has_two(full, hours, safe):
    e = full; w = ask(e, f'0 {hours} * * *'); own_work(e, 'roles'); got = day(e, '15T23:59')
    assert sum(sent for _, i, sent in got if i == w.id) == safe and sum(sent for _, i, sent in got if i != w.id) == 2


def test_what_waits_says_why_too(full):
    e = full; ask(e, '0 18 * * *'); own_work(e, 'promises'); pulse(e, 'role every 1h at 00:07 Look'); day(e, '15T17:00')
    held = [o for o in e.store.list_occurrences(state='pending') if o.error == 'held_for_reminders']; assert held and 'kept for your repeating reminders' in pulse(e, f'why {held[0].wake_id}')


@pytest.mark.parametrize('kind', ['roles', 'promises'])
def test_one_time_reminders_of_the_owner_dont_take_the_place_kept_for_the_daily_one(full, kind):
    """They may pass the limit, so the agent has to leave room for them as well."""
    e = full; w = ask(e); owner_turn(e)
    once = [create(e, kind='at', trigger={'kind': 'at', 'at': f'in {h}h'}, requested=True)[0].id for h in (10, 13, 16)]; finish(e)
    own_work(e, kind); got = day(e, '15T23:59'); sent = [i for _, i, said in got if said]
    assert sent.count(w.id) == 1 and all(sent.count(i) == 1 for i in once) and len(sent) == 6, got


def test_a_one_time_reminder_after_the_last_repeating_one_keeps_nothing(full):
    e = full; ask(e); owner_turn(e); create(e, kind='at', trigger={'kind': 'at', 'at': 'in 22h'}, requested=True); finish(e)
    assert e.owner_need(e.store.get_session(KEY)) == (1, 1, 1, 1)


@pytest.mark.parametrize('first', ['roles', 'promises'])
def test_follow_ups_and_roles_have_a_share_each_whichever_runs_first(full, first):
    e = full; ask(e, '0 * * * *'); own_work(e, 'promises'); pulse(e, 'role every 1h at 00:05 Look')
    wakes = e.store.list_wakes(); role, promise = next(x for x in wakes if x.role), next(x for x in wakes if is_promise(x))
    a, b = (role, promise) if first == 'roles' else (promise, role); s = e.store.get_session(KEY)
    kept = lambda x: e.kept_for_owner(x, s, e.daily(KEY))
    e.ledger(a, model_turns=6); assert kept(a) and not kept(b)
    e.ledger(b, model_turns=6); assert kept(a) and kept(b)


def test_one_time_reminders_never_give_the_agent_more_turns(full):
    """Seventeen runs a day leave the agent only what is left over; two one-time reminders more must not open its share."""
    e = full; limits(e, max_messages_per_day=100); w = ask(e, '0 6-22 * * *'); owner_turn(e)
    for m in (1280, 1300): create(e, kind='at', trigger={'kind': 'at', 'at': f'in {m}m'}, requested=True)
    finish(e); own_work(e, 'promises'); [pulse(e, f'role every 1h at 00:{n}5 Look after {n}') for n in range(3)]
    got = day(e, '15T23:59'); mine = {w.id} | {x.id for x in e.store.list_wakes() if x.owner_requested}
    assert sum(i == w.id for _, i, _ in got) >= 16 and sum(i not in mine for _, i, _ in got) <= 7, got


def test_one_time_reminders_never_give_the_agent_more_messages(full):
    """Four repeating messages leave the agent only what is left over, also when one-time reminders come first and between."""
    e = full; w = ask(e, '0 14,16,18,20 * * *'); owner_turn(e)
    once = [create(e, kind='at', trigger={'kind': 'at', 'at': f'in {m}m'}, requested=True)[0].id for m in (449, 479, 1139)]
    for n in range(4): create(e, kind='at', trigger={'kind': 'at', 'at': f'in {540 + 20 * n}m'}, requested=False)
    finish(e); sent = [i for _, i, said in day(e, '15T23:59') if said]
    assert all(sent.count(i) == 1 for i in once) and sent.count(w.id) >= 3 and not set(sent) - {w.id, *once}, sent


def test_a_reminder_that_ran_without_a_message_is_the_first_thing_the_owner_hears(full):
    """Asked for in chat, it still runs when the day's messages are used up; its result mustn't wait behind those of the roles."""
    from heartbeat2.desk import held_report_lines
    e = full; own_work(e, 'roles'); w = ask(e, '0 9,11,13,15,17 * * *'); day(e, '15T17:30')
    lines, shown = held_report_lines(e.store, KEY); held = e.store.held_reports(KEY)
    assert len(held) > 5 and held[0].wake_id != w.id and w.id in {o.wake_id for o in held}  # the oldest is the agent's
    assert shown[0][0] == w.id and w.id in lines[0], lines


@pytest.mark.parametrize('every, runs', [('8h', 3), ('9h', 3), ('10h', 2), ('5h', 5)])
def test_every_few_hours_at_a_time_counts_the_runs_that_will_come(full, every, runs):
    """The rhythm starts anew at its time of day: `every 9h at 22:00` comes at 07:00, 16:00 and 22:00."""
    e = full; pulse(e, f'add every {every} at 22:00 Drink'); w = next(x for x in e.store.list_wakes() if x.kind == 'every')
    day(e, '16T00:01'); need = e.owner_need(e.store.get_session(KEY)); came = [t for t, i, _ in day(e, '16T23:59') if i == w.id]
    assert need[0] == need[2] == len(came) == runs, came


def test_a_one_time_reminder_that_quiet_hours_move_to_tomorrow_keeps_no_room_today(full):
    """The daily one comes at 23:00 in quiet hours; those set in the afternoon for 22:05 wait until 08:00 (#514)."""
    e = full; limits(e, quiet_hours='22:00-08:00'); e.clock.wall = at('15T15:00'); pulse(e, 'add every 1d at 23:00 Lock the door'); owner_turn(e)
    for m in (425, 430, 435): create(e, kind='at', trigger={'kind': 'at', 'at': f'in {m}m'}, requested=True)
    finish(e); assert e.owner_need(e.store.get_session(KEY)) == (1, 1, 1, 1)


def test_a_turn_under_way_still_counts_for_the_reminder_that_has_it(full):
    """Between the claim and the end nothing falls out of what the reminders need and had (#514)."""
    e = full; w = ask(e, '0 9,12,15 * * *'); s = lambda: e.store.get_session(KEY); assert e.owner_need(s()) == (3, 3, 3, 3)
    e.clock.wall = at('15T09:01'); e.tick(); e._owner_reserve = None; o = e.store.list_occurrences(w.id)[-1]
    assert o.state == 'claimed' and e.owner_need(s()) == (2, 3, 2, 3)
    start(e); assert e.store.list_occurrences(w.id)[-1].state == 'started' and e.owner_need(s()) == (2, 3, 2, 3)
