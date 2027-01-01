"""With one wake turn every ten minutes, a busy agent's own wakes form a queue. What the owner set or asked for doesn't wait at its end."""
from dataclasses import replace

import pytest

from test_427_room_for_the_owner import ask, at, day, e, full, limits, own_work  # noqa: F401
from test_475_named_time import pulse
from test_engine import KEY, engine  # noqa: F401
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


@pytest.mark.parametrize('quiet', ['', '01:10-02:00'])
def test_it_does_not_wait_for_one_that_quiet_hours_hold(queue, quiet):
    e = queue; limits(e, quiet_hours=quiet, max_model_wakes_per_day=80, max_messages_per_day=40, max_unanswered=99, quiet_hours_urgent=True)
    w = add(e, 'add in 74m Tablet'); e.clock.wall = at('15T01:08'); s = e.store.get_session(KEY); agents = next(x for x in e.store.list_wakes() if x.id != w.id)
    assert e.owner_due(agents, None, s, 600) is (not quiet) and not e.owner_due(w, None, s, 600)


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
    assert len(got) - len(agent) >= len(got) / 2


def test_a_wake_that_would_expire_does_not_step_aside(full):
    e = full; limits(e, max_model_wakes_per_day=80, max_messages_per_day=40); owner_turn(e)
    w, _ = create(e, kind='at', trigger={'kind': 'at', 'at': 'in 55m'}, requested=False); finish(e); e.store.cas_wake(w.id, 'active', expires_at=at('15T01:06'))
    add(e, 'add in 62m Tablet'); assert when(day(e, '15T02:00', step=60), w) == ['15T00:56']


@pytest.mark.parametrize('broken', ['[1,2]', 'null'])
def test_one_broken_row_does_not_stop_the_order(queue, broken):
    e = queue; w, bad = add(e, 'add in 74m Tablet'), add(e, 'add in 30m Broken'); e.tick(); e.store.add_occurrence(bad.id, 't:5'); e.store.add_occurrence(w.id, 't:6')
    with e.store.atomic(): e.store.connection.execute('UPDATE wakes SET trigger_json=?,next_due_at=NULL WHERE id=?', (broken, bad.id))
    assert [o.wake_id for o in e.waiting()][0] == w.id and e.place(e.store.get_wake(bad.id)) == 2


def test_an_alert_that_fires_all_the_time_waits_its_turn(full):
    e = full; w = add(e, 'add in 5h Tablet'); w = replace(w, kind='file', trigger_json={'kind': 'file', 'path': '/x'}); now = e.clock.now(); assert e.place(w) == 1
    e.recent_turns = lambda key: [(w, now - 60 * n) for n in (10, 20, 30)]; assert e.place(w) == 2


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


def test_a_span_that_is_about_to_end_does_not_step_aside(queue):
    from types import SimpleNamespace as NS
    e = queue; add(e, 'add in 74m Tablet'); e.clock.wall = at('15T01:08'); s = e.store.get_session(KEY); w = next(x for x in e.store.list_wakes() if x.creator == 'agent')
    assert e.owner_due(w, None, s, 600) and not e.owner_due(w, None, s, 600, NS(ends_at=at('15T01:12'))) and e.owner_due(w, None, s, 600, NS(ends_at=at('15T03:00')))


@pytest.mark.parametrize('text, waits', [('add every 1d at 01:15 Tablet', False), ('add in 74m Tablet', True)])
def test_nobody_waits_for_a_reminder_that_the_message_limit_stops(queue, text, waits):
    e = queue; w = add(e, text); e.clock.wall = at('15T01:08'); s = e.store.get_session(KEY); agents = next(x for x in e.store.list_wakes() if x.creator == 'agent')
    assert e.owner_due(agents, None, s, 600); e.ledger(w, delivered=40); assert e.owner_due(agents, None, s, 600) is waits


def test_a_follow_up_that_cannot_speak_has_its_turn_too(full):
    """Muted, the agent's follow-ups let the owner's reminders go first. With three of those an hour they waited for hours."""
    e = full; limits(e, max_model_wakes_per_day=80, max_messages_per_day=6, max_unanswered=99); mine = {ask(e, f'{m} * * * *').id for m in (0, 20, 40)}
    own_work(e, 'promises'); got = day(e, '15T10:00'); assert sum(i not in mine and not sent for _, i, sent in got) >= 4, got
