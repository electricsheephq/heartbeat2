"""With one wake turn every ten minutes, a busy agent's own wakes form a queue. What the owner set or asked for doesn't wait at its end."""
from dataclasses import replace

import pytest

from test_427_room_for_the_owner import ask, at, day, e, full, limits, own_work  # noqa: F401
from test_475_named_time import pulse
from test_engine import KEY, engine, session  # noqa: F401
from test_v0113 import create, finish, owner_turn


@pytest.fixture
def queue(full):
    """Twelve of the agent's own wakes come due from 01:00 on, one a minute: work for two hours."""
    limits(full, max_model_wakes_per_day=80, max_messages_per_day=40, max_unanswered=99); owner_turn(full)
    for n in range(12): create(full, kind='at', trigger={'kind': 'at', 'at': f'in {59 + n}m'}, requested=False)
    finish(full); return full


def when(got, wake): return [t for t, i, _ in got if i == wake.id]


def test_a_reminder_asked_for_in_chat_goes_first(queue):
    e = queue; owner_turn(e); w, _ = create(e, kind='at', trigger={'kind': 'at', 'at': 'in 74m'}, requested=True); finish(e)
    got = day(e, '15T06:00', step=60); assert '15T01:15' <= when(got, w)[0] <= '15T01:26' and len(got) == 13, got  # at 03:01 before


@pytest.mark.parametrize('text', ['add in 74m Tablet', 'add every 1d at 01:15 Tablet'])
def test_so_does_one_set_with_pulse_add(queue, text):
    e = queue; w = add(e, text); got = day(e, '15T06:00', step=60); assert '15T01:15' <= when(got, w)[0] <= '15T01:26', got


def test_several_of_the_owners_keep_their_order(queue):
    e = queue; owner_turn(e); mine = [create(e, kind='at', trigger={'kind': 'at', 'at': f'in {m}m'}, requested=True)[0] for m in (70, 71, 72)]; finish(e)
    times = [when(day_, w)[0] for day_ in [day(e, '15T06:00', step=60)] for w in mine]; assert times == sorted(times) and times[-1] <= '15T01:42', times


def add(e, text):
    before = {x.id for x in e.store.list_wakes()}; pulse(e, text); return next(x for x in e.store.list_wakes() if x.id not in before)


def test_an_hourly_one_comes_every_hour(queue):
    e = queue; w = add(e, 'add every 1h Drink'); mine = when(day(e, '15T05:00', step=60), w)
    assert len(mine) == 4 and all(t[6:] <= '11' for t in mine), mine  # one was lost before


def test_a_very_frequent_one_waits_its_turn(queue):
    """In chat a rhythm is at most hourly; /pulse add allows every 15 minutes."""
    e = queue; w = add(e, 'add every 10m Drink'); got = day(e, '15T05:00', step=60); assert w.base_interval_s == 900
    assert sum(i != w.id for _, i, _ in got) == 12 and len(when(got, w)) >= 12, got


@pytest.mark.parametrize('kind', ['roles', 'promises'])
def test_a_very_frequent_one_stays_within_the_daily_limits(full, kind):
    e = full; w = add(e, 'add every 10m Drink'); own_work(e, kind); got = day(e, '15T23:59')
    assert len(got) <= 24 and sum(s for *_, s in got) <= 6 and sum(i != w.id for _, i, _ in got) >= 2


def test_the_agents_own_keep_their_order(queue):
    e = queue; got = [i for _, i, _ in day(e, '15T06:00', step=60)]
    due = [o.wake_id for o in sorted((o for o in e.store.list_occurrences() if o.dedupe_key.startswith('t:')), key=lambda o: float(o.dedupe_key[2:]))]; assert got == due


def test_the_agent_waits_when_a_reminder_is_about_to_come(queue):
    """A turn of the agent's at 01:10 would hold a reminder due at 01:15 until 01:20."""
    e = queue; w = add(e, 'add in 74m Tablet'); got = day(e, '15T06:00', step=60); assert when(got, w) == ['15T01:15'] and len(got) == 13, got


@pytest.mark.parametrize('text, first', [('add every 1h Drink', True), ('add every 30m Drink', False), ('add every 1d at 18:00 Tablet', True), ('add in 74m Tablet', True)])
def test_which_ones_go_first(full, text, first):
    w = add(full, text); assert (full.place(w) == 1) is first, (w.kind, w.base_interval_s, w.eff_interval_s)


def test_a_role_and_the_agents_own_do_not(full):
    e = full; r = add(e, 'role every 1d at 09:00 Look'); owner_turn(e); w, _ = create(e, kind='at', trigger={'kind': 'at', 'at': 'in 1h'}, requested=False); finish(e)
    assert e.place(r) == e.place(w) == e.place(None) == 2


@pytest.mark.parametrize('cron, first', [('0 18 * * *', True), ('0 18 * * 1-5', True), ('0 * * * *', True), ('*/15 * * * *', False)])
def test_a_cron_is_judged_by_its_real_rhythm(full, cron, first):
    assert (full.place(replace(ask(full, cron), eff_interval_s=900, base_interval_s=900)) == 1) is first  # the stored interval is only the least


@pytest.mark.parametrize('kind', ['roles', 'promises'])
@pytest.mark.parametrize('hourly, spacing', [((0, 20, 40), 10), ((30,), 30), ((0, 30), 15), (range(0, 60, 10), 10), ((0,), 60)])
def test_the_agent_always_gets_its_turn(full, kind, hourly, spacing):
    """With the owner's reminders closer together than twice the spacing it had none at all."""
    e = full; limits(e, max_model_wakes_per_day=300, max_messages_per_day=300, max_unanswered=99, wake_spacing_minutes=spacing)
    mine = {ask(e, f'{m} * * * *').id for m in hourly}; own_work(e, kind); got = day(e, '15T10:00'); agent = [t for t, i, _ in got if i not in mine]
    gaps = [float(b[3:5]) * 60 + float(b[6:]) - float(a[3:5]) * 60 - float(a[6:]) for a, b in zip(agent, agent[1:])]; assert len(agent) >= (2 if spacing == 60 else 3) and max(gaps) <= max(245, 5 * spacing), agent
    assert len(got) - len(agent) >= .65 * len(mine) * 9, got  # and the owner's come


@pytest.mark.parametrize('broken', ['[1,2]', 'null'])
def test_one_broken_row_does_not_stop_the_order(queue, broken):
    e = queue; w, bad = add(e, 'add in 74m Tablet'), add(e, 'add in 30m Broken'); e.tick(); e.store.add_occurrence(bad.id, 't:5'); e.store.add_occurrence(w.id, 't:6')
    with e.store.atomic(): e.store.connection.execute('UPDATE wakes SET trigger_json=?,next_due_at=NULL WHERE id=?', (broken, bad.id))
    assert [o.wake_id for o in e.waiting()][0] == w.id and e.place(e.store.get_wake(bad.id)) == 2


def test_an_alert_that_fires_all_the_time_waits_its_turn(full):
    e = full; w = add(e, 'add in 5h Tablet'); w = replace(w, kind='file', trigger_json={'kind': 'file', 'path': '/x'}); now = e.clock.now(); assert e.place(w) == 1
    for alerts, place in ((2, 1), (3, 2)):
        e.recent_turns = lambda key, kept=None: [(w, now - 600 * n) for n in range(1, alerts + 1)]; assert e.place(w) == place


def test_pulse_run_and_pulse_test_know_the_order(queue):
    e = queue; e.clock.wall = at('15T01:08'); e.tick(); owner = add(e, 'add in 1m Tablet'); role = add(e, 'role every 1d at 09:00 Look')
    e.clock.wall = at('15T01:10'); e.store.add_occurrence(owner.id, 't:1.5'); pulse(e, f'run {role.id}')
    first = e.waiting()[0]; assert first.wake_id == owner.id and e.waiting()[1].wake_id == role.id
    agents = next(o for o in e.waiting() if o.wake_id not in (owner.id, role.id)); assert e.place(e.store.get_wake(agents.wake_id), agents) == 2


def test_a_frequent_one_of_the_owners_has_its_turn_beside_many_hourly_ones(full):
    e = full; limits(e, max_model_wakes_per_day=300, max_messages_per_day=300, max_unanswered=99); [ask(e, f'{m} * * * *') for m in range(0, 60, 10)]
    w = add(e, 'add every 30m Drink'); own_work(e, 'promises'); got = day(e, '15T10:00'); assert len(when(got, w)) >= 2, when(got, w)  # none at all before


def test_the_guarantee_makes_no_reminder_late_without_need(full):
    """Three reminders in a row, then a wake of the agent's just before the fourth: it can wait the few minutes."""
    e = full; limits(e, max_model_wakes_per_day=80, max_messages_per_day=40, max_unanswered=99); mine = [add(e, f'add every 1d at {t} Tablet') for t in ('02:00', '03:00', '04:00', '04:30')]
    owner_turn(e); w, _ = create(e, kind='at', trigger={'kind': 'at', 'at': 'in 264m'}, requested=False); finish(e); got = day(e, '15T06:00', step=60)
    assert when(got, mine[-1]) == ['15T04:30'] and when(got, w) == ['15T04:40'], got


@pytest.mark.parametrize('kind', ['roles', 'promises'])
@pytest.mark.parametrize('hourly, every, spacing', [((0, 20, 40), '15m', 10), ((0,), '30m', 30), ((0, 30), '15m', 15)])
def test_hourly_and_frequent_ones_together_leave_the_agent_its_turn(full, kind, hourly, every, spacing):
    """The frequent one took every gap that the agent left for the hourly ones."""
    e = full; limits(e, max_model_wakes_per_day=300, max_messages_per_day=300, max_unanswered=99, wake_spacing_minutes=spacing)
    mine = {ask(e, f'{m} * * * *').id for m in hourly}; often = add(e, f'add every {every} Drink'); own_work(e, kind); got = day(e, '15T10:00')
    assert sum(i not in mine | {often.id} for _, i, _ in got) >= 5 and len(when(got, often)) >= 5, got


def test_pulse_test_names_the_owners_as_the_one_ahead(queue):
    e = queue; e.clock.wall = at('15T01:05'); e.policy = replace(e.policy, wake_spacing_minutes=0); owner = add(e, 'add in 9h Tablet'); agents = next(x for x in e.store.list_wakes() if x.id != owner.id)
    e.store.add_occurrence(agents.id, 't:1'); e.store.add_occurrence(owner.id, 't:2'); rows = e.store.list_occurrences()
    assert f'another wake ({owner.id}) takes the turn first' in pulse(e, f'test {agents.id}') and 'Would run now: yes' in pulse(e, f'test {owner.id}') and e.store.list_occurrences() == rows


def aside(e, w, span=None):
    """Whether the agent's wake lets a reminder of the owner's go first now."""
    return e.steps_aside(w, None, e.store.get_session(KEY), e.daily(KEY), span)


def agents(e): return next(x for x in e.store.list_wakes() if x.creator == 'agent' and not x.owner_requested)


def one(e, trigger, **changes):
    owner_turn(e); w, _ = create(e, kind='at', trigger={'kind': 'at', 'at': trigger}, requested=False); finish(e)
    if changes: e.store.cas_wake(w.id, 'active', **changes)
    return w


# What the agent's wake must not lose by stepping aside (found by an independent reader of 0.8.2)

def test_it_keeps_its_last_place_before_quiet_hours(full):
    e = full; limits(e, quiet_hours='22:00-08:00'); e.clock.wall = at('15T21:30'); w = one(e, 'in 25m', expires_at=at('15T22:30')); add(e, 'add in 28m Tablet')
    assert when(day(e, '16T09:00', step=60), w) == ['15T21:55']


def test_it_keeps_its_last_place_before_its_lifetime_ends(full):
    e = full; limits(e, max_model_wakes_per_day=80); w = one(e, 'in 24h'); e.clock.wall = at('16T00:01') - 300; limits(e, max_model_wakes_per_day=80, max_lifetime_days=1, max_reminder_days=1)
    s = e.store.get_session(KEY); add(e, 'add in 3m Tablet'); w = e.store.get_wake(w.id); assert not aside(e, replace(w, created_at=e.clock.now() - 86400 + 300)) and aside(e, replace(w, created_at=e.clock.now(), expires_at=None))


def test_it_keeps_its_share_of_a_small_daily_limit(full):
    e = full; limits(e, quiet_hours='22:00-08:00', max_model_wakes_per_day=2); w = one(e, 'in 479m'); [add(e, f'add every 1d at {t} Tablet') for t in ('08:01', '08:11')]
    got = day(e, '15T12:00', step=60); assert when(got, w) == ['15T08:00'] and len(got) == 2


def test_it_uses_the_place_after_the_reminder_when_it_still_can(full):
    e = full; limits(e, max_model_wakes_per_day=80); w = one(e, 'in 56m', expires_at=at('15T01:13')); mine = add(e, 'add in 59m Tablet'); got = day(e, '15T02:00', step=60)
    assert when(got, mine) == ['15T01:00'] and when(got, w) == ['15T01:10']


def test_exactly_the_spacing_apart_is_far_enough(full):
    e = full; limits(e, max_model_wakes_per_day=80); w = one(e, 'in 49m'); mine = add(e, 'add in 59m Tablet'); got = day(e, '15T02:00', step=60)
    assert when(got, w) == ['15T00:50'] and when(got, mine) == ['15T01:00']


def test_a_span_that_is_about_to_end_does_not_step_aside(queue):
    from types import SimpleNamespace as NS
    e = queue; add(e, 'add in 74m Tablet'); e.clock.wall = at('15T01:08'); w = agents(e)
    assert aside(e, w) and not aside(e, w, NS(ends_at=at('15T01:12'))) and aside(e, w, NS(ends_at=at('15T03:00')))


# When a reminder of the owner's will really start

@pytest.mark.parametrize('text, waits', [('add every 1d at 01:15 Tablet', False), ('add in 74m Tablet', True)])
def test_nobody_waits_for_a_reminder_that_the_message_limit_stops(queue, text, waits):
    e = queue; w = add(e, text); e.clock.wall = at('15T01:08'); a = agents(e); assert aside(e, a); e.ledger(w, delivered=40)
    times = e.owners_times(e.store.get_session(KEY), at('15T02:00')); assert bool(times) is waits


def test_the_next_day_has_its_own_message_limit(queue):
    e = queue; w = add(e, 'add every 1d at 00:05 Tablet'); e.clock.wall = at('15T23:58'); e.store.cas_wake(w.id, 'active', next_due_at=at('16T00:05')); e.ledger(w, delivered=40); assert e.owners_times(e.store.get_session(KEY), at('16T01:00')) == [at('16T00:05')]


def test_one_that_waits_for_the_end_of_quiet_hours_counts_from_then(full):
    e = full; limits(e, quiet_hours='22:00-08:00'); e.clock.wall = at('15T12:00'); owner_turn(e); w, _ = create(e, kind='at', trigger={'kind': 'at', 'at': 'in 11h'}, requested=True); finish(e)
    day(e, '16T07:55'); assert when([], w) == [] and e.store.list_occurrences(w.id)[0].state == 'pending'
    assert set(e.owners_times(e.store.get_session(KEY), at('16T09:00'))) == {at('16T08:00')}


def test_an_unreadable_wake_does_not_stop_the_others(queue):
    """Broken JSON in a wake with a waiting occurrence stopped every tick before the first start."""
    e = queue; w, bad = add(e, 'add in 74m Tablet'), one(e, 'in 30m'); e.tick(); e.clock.wall = at('15T01:16'); e.store.add_occurrence(bad.id, 't:5')
    e.store.add_occurrence(w.id, f"t:{at('15T01:15')}"); e.store.cas_wake(w.id, 'active', next_due_at=None)
    with e.store.atomic(): e.store.connection.execute("UPDATE wakes SET probe_state_json='{broken',status='cancelled' WHERE id=?", (bad.id,))
    n = len(e.ctx.calls); e.dispatch_pending(); assert len(e.ctx.calls) == n + 1 and next(o for o in e.store.list_occurrences(w.id)).state == 'claimed'


def test_the_queue_is_read_at_once(queue, monkeypatch):
    e = queue; [e.store.add_occurrence(w.id, f't:{n}') for n, w in enumerate(e.store.list_wakes())]; e.clock.wall = at('15T05:00'); asked = []
    turns, one_ = e.store.turns_since, e.store.get_wake; monkeypatch.setattr(e.store, 'turns_since', lambda *a: asked.append('turns') or turns(*a)); monkeypatch.setattr(e.store, 'get_wake', lambda i: asked.append('wake') or one_(i))
    assert len(e.waiting()) == 12 and asked == ['turns']


def test_a_follow_up_that_cannot_speak_fits_into_the_gaps(full):
    """Muted, the agent's follow-ups let the owner's reminders go first. With three of those an hour they waited for hours."""
    e = full; limits(e, max_model_wakes_per_day=80, max_messages_per_day=6, max_unanswered=99); mine = {ask(e, f'{m} * * * *').id for m in (0, 20, 40)}
    own_work(e, 'promises'); got = day(e, '15T07:00', step=60); assert sum(i not in mine and not sent for _, i, sent in got) >= 4, got


def test_a_silent_one_never_starts_just_before_the_owners(full):
    """The owner's don't keep the distance to a silent turn, so one that has waited for an hour must not start when theirs is due."""
    e = full; limits(e, max_model_wakes_per_day=80, max_messages_per_day=3, max_unanswered=99); mine = [add(e, f'add in {m}m Tablet') for m in (59, 69, 79, 89)]
    w = one(e, 'in 5m'); e.ledger(w, delivered=3); session(e, busy_since=e.clock.now(), busy_epoch='x'); e.clock.wall = at('15T00:59'); session(e, busy_since=None, busy_epoch=None)
    got = [(t, i) for t, i, _ in day(e, '15T02:00', step=60)]; assert [t for t, i in got if i != w.id] == ['15T01:00', '15T01:10', '15T01:20', '15T01:30'] and dict((i, t) for t, i in got)[w.id] >= '15T01:31', got


@pytest.mark.parametrize('quiet, age', [('', 0), ('', 30), ('00:00-08:00', 30)])
def test_a_role_steps_aside_however_old_it_is_and_also_in_quiet_hours(full, quiet, age):
    """No lifetime ends a role, and in quiet hours it goes on silently: it loses nothing by waiting."""
    e = full; limits(e, quiet_hours=quiet, max_model_wakes_per_day=80); role, mine = add(e, 'role every 1h at 00:55 Look'), add(e, 'add every 1d at 02:00 Tablet')
    e.store.cas_wake(role.id, 'active', next_due_at=at('15T01:55')); e.store.connection.execute('UPDATE wakes SET created_at=created_at-? WHERE id=?', (age * 86400, role.id))
    got = day(e, '15T02:30', step=60); assert when(got, mine) == ['15T02:00'] and '15T02:10' in when(got, role), got


def test_two_that_wait_do_not_count_on_the_same_place(full):
    e = full; limits(e, max_model_wakes_per_day=80); a, b = one(e, 'in 94m', expires_at=at('15T02:02')), one(e, 'in 94m', expires_at=at('15T02:02')); mine = add(e, 'add in 102m Tablet')
    got = day(e, '15T03:00', step=60); assert len(when(got, a) + when(got, b)) == 2 and when(got, mine)[0] <= '15T01:45', got


def test_nobody_waits_for_a_reminder_that_has_ended(queue):
    e = queue; w = add(e, 'add every 1d at 01:15 Tablet'); s, until = e.store.get_session(KEY), at('15T02:00'); assert e.owners_times(s, until) == [at('15T01:15')]
    e.store.cas_wake(w.id, 'active', expires_at=at('15T01:10')); assert e.owners_times(s, until) == []
    e.store.cas_wake(w.id, 'active', expires_at=None, max_fires=1, fires=1); assert e.owners_times(s, until) == []


@pytest.mark.parametrize('turns, yields', [(1, False), (2, True)])
def test_after_midnight_the_new_days_limit_counts(full, turns, yields):
    e = full; limits(e, max_model_wakes_per_day=turns); add(e, 'add every 1d at 00:00 Tablet'); w = one(e, 'in 2h'); e.clock.wall = at('15T23:55')
    for x in e.store.list_wakes():
        if x.id != w.id: e.store.cas_wake(x.id, 'active', next_due_at=at('16T00:00'))
    assert aside(e, e.store.get_wake(w.id)) is yields


@pytest.mark.parametrize('quiet, free, came', [('22:00-08:00', '21:55', '15T21:55'), ('', '21:55', '15T21:55')])
def test_the_guarantee_never_passes_a_reminder_that_was_waiting_already(full, quiet, free, came):
    """Three turns of the owner's, then a busy chat: their fourth reminder, due a minute before the agent's wake, lost its last place before the night."""
    e = full; limits(e, quiet_hours=quiet, max_model_wakes_per_day=80, max_messages_per_day=40, max_unanswered=99); mine = [add(e, f'add every 1d at {t} Tablet') for t in ('19:30', '20:00', '20:30', '20:52')]
    e.clock.wall = at('15T19:00'); w = one(e, 'in 113m'); day(e, '15T20:40', step=60); session(e, busy_since=e.clock.now(), busy_epoch='x')
    while e.clock.now() < at('15T' + free): e.clock.advance(60); session(e, busy_since=e.clock.now(), busy_epoch='x'); e.tick()
    session(e, busy_since=None, busy_epoch=None); got = day(e, '15T22:30', step=60); assert when(got, mine[-1])[0] <= '15T21:56' and got[0][1] == mine[-1].id, got


def test_reading_the_owners_times_does_not_read_their_history(queue, monkeypatch):
    e = queue; w = add(e, 'add every 1d at 01:15 Tablet'); asked, read = [], e.store.list_occurrences
    monkeypatch.setattr(e.store, 'list_occurrences', lambda *a, **by: asked.append(by.get('state')) or read(*a, **by)); assert e.owners_times(e.store.get_session(KEY), at('15T02:00')) and set(asked) == {'pending'}
