"""The agent's own one-time wake is postponed by a limit, never dropped: it works silently, or waits for room."""
from dataclasses import replace
import json
from types import SimpleNamespace

import pytest

from conftest import clock, clear_gateway_turn_registry
from heartbeat2 import commands
from heartbeat2.model import Session
from heartbeat2.poller import Poller
from heartbeat2.store import Store
import test_417_survive_new as test_417
import test_watchdog_retry
from test_backend_wakes import CHAT, hosts, notice_sends  # noqa: F401 (fixtures)
from test_engine import admit, engine, session, arm, start, end, fold, KEY
from test_watchdog_retry import reminder  # noqa: F401 (fixture)

DAY = 86400


def respond(e, **args):
    e.intake.post_api_request(session_id='sid', turn_id='turn', usage={})
    return e.tool.handle({'action': 'respond', 'outcome': 'done', 'notify': True, 'summary': 'The parcel is at the depot.', **args}, session_id='sid')


def close(e):
    out = e.intake.transform_llm_output(response_text='text', session_id='sid', turn_id='turn')
    e.intake.on_session_end(session_id='sid', turn_id='turn', completed=True, failed=False, interrupted=False)
    return out


def turn(e, **args):
    """The turn that the last tick sent: its answer, or [SILENT]."""
    start(e); assert respond(e, **args)['ok']
    return close(e)


def owner_writes(e, text='I am back.'):
    """The owner's own turn; what HeartBeat tells the agent in it."""
    e._n = getattr(e, '_n', 0) + 1
    e.intake.human(KEY, 'telegram')
    told = e.intake.pre_llm_call(session_id='sid', turn_id=f'owner{e._n}', user_message=text, platform='telegram')
    e.intake.transform_llm_output(response_text='Sure.', session_id='sid', turn_id=f'owner{e._n}')
    e.intake.on_session_end(session_id='sid', turn_id=f'owner{e._n}', completed=True, failed=False, interrupted=False)
    return (told or {}).get('context', '')


def restarted(e):
    """The next gateway process: a new poller on the same file."""
    e.close(); clear_gateway_turn_registry()
    path = e.store.path; e.store.close()
    new = Poller(e.ctx, Store(path, e.clock), e.policy, e.clock, session_key_fn=lambda: KEY,
                 paused=lambda: False, jitter=lambda: 0, compression_tip=lambda sid: sid)
    new._n = getattr(e, '_n', 0)
    return new


def same(e): return e


def row(e, w): return e.store.list_occurrences(w.id)[-1]
def status(e, w): return e.store.get_wake(w.id).status
def mute(e): session(e, unanswered_count=5)


def limit(e, **settings): e.policy = replace(e.policy, **settings)


def spend(e, dollars):
    w = arm(e, 'every', next_due_at=e.clock.now() + 90 * DAY, note='Spent it.')
    with e.store.atomic(): e.store.add_agent_spend(w, w.id + '/x', e.policy.resolved_timezone(), int(dollars * 1e6), 0)


@pytest.fixture(params=[same, restarted], ids=['', 'restart'])
def between(request): return request.param


# --- the main cases --------------------------------------------------------------------------------------------------

def test_muted_it_works_silently_and_the_owner_hears_of_it_once(engine, between):
    e = engine; mute(e); w = arm(e)
    e.tick(); assert len(e.ctx.calls) == 1
    assert turn(e) == '[SILENT]'
    assert status(e, w) == 'done' and row(e, w).held_reason == 'message_held:unanswered' and not row(e, w).delivered
    assert e.store.get_session(KEY).unanswered_count == 5 and e.daily(KEY) == {'model_turns': 1, 'delivered': 0}
    e = between(e)
    for _ in range(5): e.clock.advance(3600); e.tick()
    assert len(e.ctx.calls) == 1  # Nothing more while they are away, a report-back included.
    assert owner_writes(e).count('The parcel is at the depot.') == 1
    e = between(e)
    assert 'parcel' not in owner_writes(e)
    for _ in range(5): e.clock.advance(3600); e.tick()
    assert len(e.ctx.calls) == 1


def test_at_the_message_limit_it_works_silently_and_is_reported_when_messages_can_be_sent(engine, between):
    e = engine; limit(e, max_messages_per_day=0); w = arm(e)
    e.tick(); assert len(e.ctx.calls) == 1 and turn(e) == '[SILENT]'
    assert status(e, w) == 'done' and row(e, w).held_reason == 'message_held:daily_message_cap'
    e = between(e)
    e.clock.advance(3600); e.tick(); assert len(e.ctx.calls) == 1
    limit(e, max_messages_per_day=6); e.clock.advance(DAY); e.tick()
    assert len(e.ctx.calls) == 2 and 'The parcel is at the depot.' in e.ctx.calls[-1][0]  # one report-back turn
    assert turn(e, summary='Told them.') is None
    assert 'parcel' not in owner_writes(e) and e.store.held_reports(KEY) == []


def test_the_status_says_how_many_of_todays_turns_were_silent_follow_ups(engine, between, monkeypatch):
    """What the waiting ones cost can be seen, in this chat and on this day only."""
    monkeypatch.setattr(commands, 'session_env', lambda name: KEY if name == 'HERMES_SESSION_KEY' else '')
    e = engine; line = lambda e: next(x for x in commands.handle('status', SimpleNamespace(get_engine=lambda: e)).split('\n') if x.startswith('Today:'))
    arm(e); e.tick(); turn(e); assert 'model wakes 1/24 ·' in line(e)  # it could speak
    mute(e)
    for n in range(3): arm(e, note=f'Promise {n}.'); e.clock.advance(3600); e.tick(); assert turn(e) == '[SILENT]'
    e = between(e); assert 'model wakes 4/24 (3 silent follow-ups) ·' in line(e)
    e.clock.advance(3600); w = arm(e, 'every', base_interval_s=DAY, eff_interval_s=DAY); e.tick(); turn(e, outcome='progress')
    assert row(e, w).held_reason and 'model wakes 5/24 (3 silent follow-ups) ·' in line(e)  # recurring work isn't one
    assert 'parcel' in owner_writes(e) and '(3 silent follow-ups)' in line(e)  # told by now, and still what they cost
    e.clock.advance(DAY); assert 'silent' not in line(e)


def test_at_the_message_limit_the_owner_writes_first(engine):
    e = engine; limit(e, max_messages_per_day=0); arm(e); e.tick(); turn(e)
    assert 'The parcel is at the depot.' in owner_writes(e)
    limit(e, max_messages_per_day=6); e.clock.advance(DAY); e.tick()
    assert len(e.ctx.calls) == 1


@pytest.mark.parametrize('cap', ['turns', 'cost'])
def test_at_a_limit_on_turns_or_cost_it_waits_for_the_next_day(engine, between, cap):
    e = engine
    if cap == 'turns': limit(e, max_model_wakes_per_day=0)
    else: limit(e, daily_cost_limit_usd=1.0); spend(e, 2)
    w = arm(e); e.tick()
    assert not e.ctx.calls and status(e, w) == 'active' and (row(e, w).state, row(e, w).error) == ('pending', 'held_daily_cap')
    e = between(e)
    e.clock.advance(3600); e.tick(); assert not e.ctx.calls and status(e, w) == 'active'
    if cap == 'turns': limit(e, max_model_wakes_per_day=24)
    e.clock.advance(DAY); e.tick()
    assert len(e.ctx.calls) == 1
    text = e.ctx.calls[0][0]
    assert 'late by 1d 01h' in text and 'Held since Sun 12 Oct 12:00 (daily cap).' in text and 'merged' not in text
    assert turn(e) is None and row(e, w).delivered and status(e, w) == 'done'
    e.clock.advance(3600); e.tick(); assert len(e.ctx.calls) == 1


def test_asleep_it_waits_for_the_owner(engine, between):
    e = engine; limit(e, sleep_after_days=1); w = arm(e, next_due_at=e.clock.now() + 2 * DAY)
    e.clock.advance(2 * DAY); e.tick()
    assert not e.ctx.calls and status(e, w) == 'active' and row(e, w).error == 'held_asleep'
    e = between(e)
    for _ in range(3): e.clock.advance(DAY); e.tick()
    assert not e.ctx.calls and status(e, w) == 'active'
    owner_writes(e); e.clock.advance(60); e.tick()
    assert len(e.ctx.calls) == 1 and turn(e) is None and row(e, w).delivered and status(e, w) == 'done'


def test_no_message_and_no_turn_beyond_the_limits(engine):
    """A dozen promises at once, 6 messages and 4 turns a day allowed, and an owner who never answers."""
    e = engine; limit(e, max_messages_per_day=6, max_model_wakes_per_day=4, max_unanswered=2)
    made = [arm(e, note=f'Promise {n}.', next_due_at=e.clock.now() + 60 * n) for n in range(12)]
    spoken, days = 0, {}
    for _ in range(6 * 24 * 6):
        n = len(e.ctx.calls); e.tick(); assert len(e.ctx.calls) - n <= 1
        if len(e.ctx.calls) > n:
            spoken += turn(e, summary=f'Result {n}.') is None
            day = int(e.clock.now() // DAY); days[day] = days.get(day, 0) + 1
        e.clock.advance(600)
    assert spoken == 2 and e.store.get_session(KEY).unanswered_count == 2  # Two went out, and then the mute held the rest.
    # Was 4 a day: those that can't speak leave half of the day's turns to the owner's reminders, roles and watchers.
    assert list(days.values()) == [2] * 6 and all(status(e, w) == 'done' for w in made)
    assert len({c[0].split('Your note: ')[1].split('\n')[0] for c in e.ctx.calls}) == 12  # Each ran once.
    assert len(e.store.held_reports(KEY)) == 10


# --- the owner's own reminders come first ----------------------------------------------------------------------------

def play(e, hours, step=60, answer=lambda e, wid: respond(e)):
    """Tick on, each turn answered at once: (minutes since the start, wake id) of every turn."""
    began, turns = e.clock.now(), []
    for _ in range(int(hours * 3600 / step)):
        n = len(e.ctx.calls); e.tick(); assert len(e.ctx.calls) - n <= 1
        if len(e.ctx.calls) > n:
            start(e); wid = e.intake.flights['sid'].wake_id; answer(e, wid); close(e)
            turns.append(((e.clock.now() - began) / 60, wid))
        e.clock.advance(step)
    return turns


def owners(e, kind='at', after=0, every=DAY, **changes):
    more = {} if kind == 'at' else dict(base_interval_s=every, eff_interval_s=every)
    return arm(e, kind, note="The owner's.", creator='user', next_due_at=e.clock.now() + after, **more, **changes)


def test_a_promise_that_moves_itself_every_turn_leaves_the_owner_their_daily_reminder(engine):
    e = engine; mute(e); w = arm(e); daily = owners(e, 'every', after=10 * 3600)
    def again(e, wid):
        if wid == w.id: assert e.tool.handle({'action': 'update', 'id': wid, 'trigger': {'kind': 'at', 'at': 'in 15m'}}, session_id='sid')['ok']
        respond(e, outcome='progress', notify=False)
    turns = play(e, 5 * 24, 300, again)
    assert [at for at, wid in turns if wid == daily.id] == [(10 + 24 * n) * 60 for n in range(5)]
    days = [int((12 * 60 + at) // 1440) for at, wid in turns if wid == w.id]
    assert [days.count(day) for day in range(5)] == [12] * 5


@pytest.mark.parametrize('cap, kind, changes, fires', [
    (24, 'every', dict(every=3600), 15), (1, 'every', dict(after=9 * 3600), 1), (4, 'cron', dict(after=6 * 3600, every=900, trigger_json={'cron': '0 18-20 * * *'}), 3)])
def test_the_owners_recurring_reminders_never_lack_a_turn(engine, cap, kind, changes, fires):
    """Half of the turns is not enough for all of these: what they still need today is theirs."""
    e = engine; e.clock.advance(-3 * 3600); limit(e, max_model_wakes_per_day=cap); mute(e)  # 09:00
    for n in range(30): arm(e, note=f'Promise {n}.', next_due_at=e.clock.now() + 60)
    w = owners(e, kind, **changes)
    turns = play(e, 15, 300, lambda e, wid: respond(e, outcome='progress', notify=False))
    assert sum(wid == w.id for _, wid in turns) == fires and not e.store.list_occurrences(w.id, state='skipped')
    assert len(turns) == min(cap, fires + cap // 2) == len({wid for _, wid in turns} - {w.id}) + fires


def test_one_that_could_speak_and_does_not_leaves_the_owners_reminder_its_turn(engine):
    """No mute here: the limit on what can't speak doesn't count, and what the owner's reminder still needs does."""
    e = engine; w = arm(e); daily = owners(e, 'every', after=10 * 3600)
    def again(e, wid):
        if wid == w.id: assert e.tool.handle({'action': 'update', 'id': wid, 'trigger': {'kind': 'at', 'at': 'in 15m'}}, session_id='sid')['ok']
        respond(e, outcome='progress', notify=False)
    turns = play(e, 3 * 24, 300, again)
    assert [at for at, wid in turns if wid == daily.id] == [(10 + 24 * n) * 60 for n in range(3)]
    assert not e.store.list_occurrences(daily.id, state='skipped')
    assert sum(wid == w.id and 720 <= at < 720 + 1440 for at, wid in turns) == 23  # All the others of a whole day are its own.


def no_message(e, wid): respond(e, outcome='progress', notify=False)


@pytest.mark.parametrize('every', [900, 1800])
def test_one_that_can_speak_comes_beside_a_reminder_that_needs_every_turn(engine, every):
    """Such a reminder loses ticks to the turn limit anyway: a quarter of the turns is there for what the agent promised."""
    e = engine; owners(e, 'every', every=every); w = arm(e, next_due_at=e.clock.now() + 3 * 3600)
    at, = [at for at, wid in play(e, 6, 300, no_message) if wid == w.id]
    assert 180 <= at <= 240 and status(e, w) == 'done'


def test_one_that_comes_due_after_the_last_turn_of_the_day_runs_the_next_day(engine):
    e = engine; owners(e, 'every', every=900); w = arm(e, next_due_at=e.clock.now() + 8 * 3600)  # 20:00; none left since 18:00
    at, = [at for at, wid in play(e, 14, 300, no_message) if wid == w.id]
    assert 720 <= at <= 780


@pytest.mark.parametrize('cap, share', [(24, 6), (6, 1), (3, 1)])
def test_those_that_can_speak_take_at_most_a_quarter_from_the_owners_reminder(engine, cap, share):
    """An hourly reminder without quiet hours needs all 24 turns of a day."""
    e = engine; limit(e, max_model_wakes_per_day=cap)
    e.clock.advance(-12 * 3600); w = owners(e, 'every', every=DAY // cap)  # from midnight
    for n in range(cap): arm(e, note=f'Promise {n}.')
    turns = play(e, 24, 300, no_message)
    assert len(turns) == cap and sum(wid != w.id for _, wid in turns) == share


@pytest.mark.parametrize('others', [18, 20])
def test_a_reminder_once_a_day_keeps_its_turn_when_other_work_used_most_of_them(engine, others):
    """The share is only for a day that the owner's reminders fill by themselves."""
    e = engine; limit(e, max_unanswered=99); e.clock.advance(-12 * 3600); w = owners(e, 'every', after=18 * 3600)
    e.ledger(arm(e, 'every', note='Own work.', next_due_at=e.clock.now() + 9 * DAY), model_turns=others)
    for n in range(8): arm(e, note=f'Promise {n}.')
    turns = play(e, 24, 300, no_message)
    assert [at for at, wid in turns if wid == w.id] == [18 * 60] and len(turns) == 24 - others


@pytest.mark.parametrize('quiet, every, first, others', [('22:00-08:00', 3000, 8, 7), ('09:00-17:00', 3600, 1, 9)])
def test_times_that_quiet_hours_skip_do_not_open_the_share(engine, quiet, every, first, others):
    """Every 50 minutes in the day and none at night needs 17 turns, not 24: with the 7 of other work that fills the day exactly."""
    e = engine; limit(e, max_unanswered=99, quiet_hours=quiet); e.clock.advance((first - 12) * 3600); w = owners(e, 'every', every=every)
    e.ledger(arm(e, 'every', note='Own work.', next_due_at=e.clock.now() + 9 * DAY), model_turns=others)
    for n in range(8): arm(e, note=f'Promise {n}.', next_due_at=e.clock.now() + 60)
    play(e, 24 - first, 300, no_message)
    assert not [o for o in e.store.list_occurrences(w.id) if o.error == 'daily_model_cap']


def test_the_only_turn_of_a_day_is_for_the_owners_reminder(engine):
    e = engine; limit(e, max_model_wakes_per_day=1); e.clock.advance(-12 * 3600); w = owners(e, 'every', after=18 * 3600)
    waits = arm(e, expires_at=e.clock.now() + 40 * 3600)
    assert play(e, 48, 300, no_message) == [(18 * 60, w.id), (42 * 60, w.id)]
    assert status(e, waits) == 'expired' and 'Check the task.' in owner_writes(e)


def test_one_that_cannot_speak_has_no_share_of_its_own(engine):
    e = engine; mute(e); w = owners(e, 'every', every=1800); arm(e)
    assert {wid for _, wid in play(e, 12, 300, no_message)} == {w.id}


def test_what_the_owner_still_needs_today_is_counted_once_a_tick(engine, monkeypatch):
    e = engine; mute(e); limit(e, max_model_wakes_per_day=1); w = owners(e, 'every', after=3600)
    made = [arm(e, note=f'Promise {n}.') for n in range(5)]
    asked, read = [], e.store.owner_wakes
    monkeypatch.setattr(e.store, 'owner_wakes', lambda key: asked.append(key) or read(key))
    e.tick(); assert asked == [KEY] and {row(e, p).error for p in made} == {'held_for_reminders'}
    e.store.cas_wake(w.id, 'active', status='cancelled'); e.tick(); assert len(e.ctx.calls) == 1  # The next tick counts anew.
    asked.clear(); e.owner_need(e.store.get_session(KEY)); e.owner_need(e.store.get_session(KEY)); assert len(asked) == 2  # Outside a tick too.


def test_one_that_can_speak_keeps_the_whole_turn_limit(engine):
    e = engine; limit(e, max_model_wakes_per_day=4, max_unanswered=99)
    for n in range(6): arm(e, note=f'Promise {n}.')
    assert len(play(e, 11, 600)) == 4


@pytest.mark.parametrize('held', ['mute', 'message limit'])
def test_at_half_of_the_turn_limit_one_that_cannot_speak_waits_for_the_next_day(engine, held):
    e = engine; limit(e, max_model_wakes_per_day=5)
    mute(e) if held == 'mute' else limit(e, max_messages_per_day=0)
    made = [arm(e, note=f'Promise {n}.') for n in range(3)]
    assert len(play(e, 2, 600)) == 2
    waits, = [w for w in made if status(e, w) == 'active']
    assert row(e, waits).error == 'held_daily_cap'
    assert len(play(e, 24, 600)) == 1 and status(e, waits) == 'done'


@pytest.mark.parametrize('kind', ['at', 'every'])
@pytest.mark.parametrize('n', [1, 5, 20])
def test_the_owners_reminder_comes_on_time_behind_silent_promises(engine, n, kind):
    e = engine; mute(e); made = [arm(e, note=f'Promise {i}.') for i in range(n)]; w = owners(e, kind, after=300)
    turns = play(e, 6)
    assert [at for at, wid in turns if wid == w.id] == [5]
    assert len(turns) == 1 + min(n, 11) and turns[1][0] == 15  # They follow it, up to their share of the turns.
    assert all(status(e, x) in ('done', 'active') for x in made)


def test_the_owners_reminder_made_as_a_silent_promise_runs_comes_on_time(engine):
    """Due a minute after the promise began, when it was too late to let it go first."""
    e = engine; mute(e); arm(e); e.tick(); turn(e)
    w = owners(e, after=60); other = arm(e, note='Another.', next_due_at=e.clock.now() + 60)
    assert 'spacing holds' not in e.tool.receipt(w, e.store.get_session(KEY))
    turns = play(e, 1)
    assert turns == [(1, w.id), (11, other.id)]  # The spacing still counts for everything else.


def test_the_owners_reminder_still_keeps_its_distance_from_a_turn_that_can_speak(engine):
    e = engine; arm(e); e.tick(); assert turn(e) is None
    e.clock.advance(60); mute(e); arm(e, note='Silent.'); w = owners(e)
    assert play(e, 1)[0] == (9, w.id)


@pytest.mark.parametrize('kind, changes', [('file', dict(trigger_json={'path': 'x', 'check_every': 60})), ('subagent_done', dict(next_due_at=None))])
def test_an_owners_watcher_goes_first_only_when_it_has_something_to_say(engine, kind, changes):
    e = engine; mute(e); e.probe_runner = lambda w: {}
    w = arm(e, kind, creator='user', **changes); p = arm(e)
    e.tick(); assert turn(e) == '[SILENT]' and status(e, p) == 'done'  # Its next check, a minute away, is not a turn.
    e.clock.advance(1200); p = arm(e, note='Second.'); e.store.add_occurrence(w.id, 'e:1'); e.tick()
    start(e); assert e.intake.flights['sid'].wake_id == w.id


def test_an_owners_wake_that_is_itself_held_does_not_hold_promises(engine):
    e = engine; limit(e, max_messages_per_day=0); w = arm(e, 'subagent_done', creator='user', next_due_at=None)
    e.store.add_occurrence(w.id, 'e:1'); p = arm(e)
    e.tick(); assert row(e, w).error == 'held_daily_cap' and turn(e) == '[SILENT]' and status(e, p) == 'done'


def test_an_owner_who_wants_something_every_5_minutes_holds_a_promise_for_an_hour(engine):
    """Before 0.8.2 it waited until it expired."""
    e = engine; mute(e); limit(e, max_model_wakes_per_day=1000)
    p = arm(e, expires_at=e.clock.now() + DAY); w = owners(e, 'every', every=300, expires_at=e.clock.now() + 2 * DAY)
    limit(e, min_interval_minutes=5)
    busy = lambda e, wid: respond(e, outcome='done' if wid == p.id else 'progress', notify=wid == p.id, summary='It is done.')
    first = play(e, .9, 300, busy); assert {wid for _, wid in first} == {w.id} and (status(e, p), row(e, p).state, row(e, p).error) == ('active', 'pending', 'wake_spacing')
    later = play(e, .5, 300, busy); assert [wid for _, wid in later].count(p.id) == 1 and status(e, p) == 'done' and 'It is done.' in owner_writes(e)


def test_the_check_of_a_waiting_one_never_reads_the_history_of_the_chat(engine, monkeypatch):
    e = engine; mute(e); limit(e, max_model_wakes_per_day=0); w = arm(e); e.tick(); e.clock.advance(5)
    asked, read = [], e.store.list_occurrences
    monkeypatch.setattr(e.store, 'list_occurrences', lambda wid=None, **by: asked.append((wid, by.get('state'))) or read(wid, **by))
    e.dispatch(row(e, w)); asked = asked[1:]  # row() itself asks for one wake's
    assert row(e, w).error == 'held_daily_cap' and all(wid or state for wid, state in asked)


# --- quiet hours -----------------------------------------------------------------------------------------------------

@pytest.mark.parametrize('muted', [False, True])
def test_quiet_hours_still_hold_it_and_then_the_mute_applies(engine, muted):
    e = engine; e.store.set_meta('quiet:' + KEY, json.dumps({'until': e.clock.now() + 3 * 3600}))
    if muted: mute(e)
    w = arm(e); e.tick()
    assert not e.ctx.calls and (row(e, w).state, row(e, w).error, row(e, w).force_silent) == ('pending', 'quiet_hours', False)
    e.clock.advance(3 * 3600); e.tick(); assert len(e.ctx.calls) == 1
    assert (turn(e) == '[SILENT]') is muted and row(e, w).delivered is not muted


# --- nothing ends silently, nothing comes twice ----------------------------------------------------------------------

@pytest.mark.parametrize('why', ['turns', 'asleep', 'quiet', 'never queued'])
def test_one_that_expires_while_it_waits_is_named_once(engine, between, why):
    e = engine; w = arm(e, title='Ask about the parcel', expires_at=e.clock.now() + 7200)
    if why == 'turns': limit(e, max_model_wakes_per_day=0)
    if why == 'asleep': limit(e, sleep_after_days=1); session(e, last_human_at=e.clock.now() - 2 * DAY)
    if why == 'quiet': e.store.set_meta('quiet:' + KEY, json.dumps({'until': e.clock.now() + 3 * DAY}))
    if why != 'never queued': e.tick(); assert status(e, w) == 'active'
    e = between(e); e.clock.advance(7200); e.tick(); e.tick()
    assert not e.ctx.calls and status(e, w) == 'expired'
    told = owner_writes(e)
    assert told.count(w.id) == 1 and 'Ask about the parcel' in told and 'due Sun 12 Oct 12:00' in told and 'expired' in told
    assert w.id not in owner_writes(e)


@pytest.mark.parametrize('n', [10, 11, 50])
def test_however_many_expire_all_are_accounted_for(engine, between, n):
    e = engine; limit(e, max_model_wakes_per_day=0); e.notice(KEY, 'Something else to know.')
    made = [arm(e, note=f'Promise {i}.', expires_at=e.clock.now() + 3600 + i // 25, **(EDITED if i % 3 else {})) for i in range(n)]
    e.tick(); e.clock.advance(3600); e.tick(); e = between(e); e.clock.advance(60); e.tick()
    told = owner_writes(e)
    assert sum(w.id in told for w in made) == 10 and 'Something else to know.' in told
    assert [line for line in told.split('\n') if 'more one-time' in line] == ([f'{n - 10} more one-time wake(s) expired while they waited, and will not run; pulse list shows them.'] if n > 10 else [])
    assert 'expired' not in owner_writes(e)


def test_an_expiry_the_dispatch_sees_first_is_named_too(engine):
    e = engine; limit(e, max_model_wakes_per_day=0); w = arm(e, expires_at=e.clock.now() + 60); e.tick()
    e.clock.advance(60); e.dispatch(row(e, w))
    e.tick(); assert status(e, w) == 'expired' and owner_writes(e).count(w.id) == 1


def test_one_that_expires_in_its_own_turn_still_ends_that_turn(engine):
    e = engine; mute(e); w = arm(e, expires_at=e.clock.now() + 60); e.tick(); start(e); respond(e)
    e.clock.advance(120); e.tick(); assert close(e) == '[SILENT]'
    e.tick(); told = owner_writes(e)
    assert 'The parcel is at the depot.' in told and 'expired' not in told and status(e, w) == 'done'


@pytest.mark.parametrize('kind', ['owner', 'every', 'not due'])
def test_no_other_expiry_is_named(engine, kind):
    e = engine; limit(e, max_model_wakes_per_day=0)
    changes = {'owner': dict(creator='user'), 'every': dict(), 'not due': dict(next_due_at=e.clock.now() + DAY)}[kind]
    w = arm(e, 'every' if kind == 'every' else 'at', expires_at=e.clock.now() + 60, **changes)
    if kind == 'owner': e.store.set_meta('quiet:' + KEY, json.dumps({'until': e.clock.now() + 3 * DAY}))
    e.tick(); e.clock.advance(60); e.tick(); assert 'expired' not in owner_writes(e)


def test_paused_while_it_waits_and_resumed_it_runs_once(engine):
    e = engine; limit(e, max_model_wakes_per_day=0); w = arm(e); e.tick()
    assert e.tool.handle({'action': 'pause', 'id': w.id})['ok']; e.clock.advance(DAY); e.tick()
    limit(e, max_model_wakes_per_day=24); e.tick(); assert not e.ctx.calls
    assert e.tool.handle({'action': 'resume', 'id': w.id})['ok']; e.tick(); assert len(e.ctx.calls) == 1
    start(e); respond(e, outcome='progress', notify=False, next_check='3h'); close(e)
    e.clock.advance(3600); e.tick(); assert len(e.ctx.calls) == 1  # No second row that comes before its time.
    e.clock.advance(7200); e.tick(); assert len(e.ctx.calls) == 2


def test_moved_while_it_waits_it_comes_at_the_new_time_only(engine):
    e = engine; limit(e, max_model_wakes_per_day=0); w = arm(e); e.tick()
    assert e.tool.handle({'action': 'update', 'id': w.id, 'trigger': {'kind': 'at', 'at': 'in 30h'}})['ok']
    limit(e, max_model_wakes_per_day=24); e.clock.advance(DAY); e.tick(); assert not e.ctx.calls
    e.clock.advance(6 * 3600); e.tick(); assert len(e.ctx.calls) == 1 and turn(e) is None and status(e, w) == 'done'


def test_put_off_from_its_silent_turn_it_comes_back_and_can_speak(engine):
    e = engine; mute(e); w = arm(e, max_fires=1); e.tick(); start(e)
    assert 'comes back about' in respond(e, outcome='progress', notify=False, next_check='2h')['later']
    assert close(e) == '[SILENT]' and status(e, w) == 'active' and e.store.held_reports(KEY) == []
    owner_writes(e); e.clock.advance(7200); e.tick()
    assert len(e.ctx.calls) == 2 and turn(e) is None and status(e, w) == 'done'


def test_the_sweeps_leave_a_waiting_one_alone(engine):
    e = engine; limit(e, max_model_wakes_per_day=0); w = arm(e, max_fires=1); e.tick()
    for _ in range(12):
        e.clock.advance(3600); e.terminal_one_shot(e.store.get_wake(w.id)); e.end_max_fires(e.store.get_wake(w.id)); e.acks(); e.tick()
    assert status(e, w) == 'active' and len(e.store.list_occurrences(w.id)) == 1 and not e.ctx.calls


def test_many_at_once_run_once_each_and_the_list_shows_five(engine):
    e = engine; mute(e); made = [arm(e, note=f'Promise {n}.') for n in range(8)]
    for n in range(8):
        e.tick(); assert len(e.ctx.calls) == n + 1; turn(e, summary=f'Result {n}.')
        e.clock.advance(300); e.tick(); assert len(e.ctx.calls) == n + 1  # wake spacing
        e.clock.advance(300)
    e.tick(); assert len(e.ctx.calls) == 8 and all(status(e, w) == 'done' for w in made)
    first, second = owner_writes(e), owner_writes(e)
    assert [n for n in range(8) if f'Result {n}.' in first] == [0, 1, 2, 3, 4] and '3 more after these' in first
    assert [n for n in range(8) if f'Result {n}.' in second] == [5, 6, 7] and 'Result' not in owner_writes(e)


def test_the_owner_writes_while_the_silent_turn_runs(engine):
    """Their message waits behind the turn: their own turn has the result, and no other turn repeats it."""
    e = engine; mute(e); arm(e); e.tick(); start(e); respond(e)
    e.intake.human(KEY, 'telegram'); assert close(e) == '[SILENT]'
    told = e.intake.pre_llm_call(session_id='sid', turn_id='o', user_message='Hi', platform='telegram')['context']
    e.intake.on_session_end(session_id='sid', turn_id='o', completed=True, failed=False, interrupted=False)
    assert told.count('The parcel is at the depot.') == 1
    for _ in range(3): e.clock.advance(3600); e.tick()
    assert len(e.ctx.calls) == 1 and 'parcel' not in owner_writes(e)


def cut(e, how):
    """The turn that is running ends badly, after its answer."""
    if how == 'restart': return restarted(e)
    if how == 'failed': e.intake.on_session_end(session_id='sid', turn_id='turn', completed=False, failed=True, interrupted=False)
    if how == 'stopped': e.intake.on_session_end(session_id='sid', turn_id='turn', completed=False, failed=False, interrupted=True, turn_exit_reason='interrupted_by_user')
    if how == 'never ended': e.clock.advance(86400)
    if how == '/new': e.intake.on_session_reset(old_session_id='sid', new_session_id='sid2'); e.intake.on_session_reset(old_session_id='sid2', new_session_id='sid')
    return e


@pytest.mark.parametrize('how', ['restart', 'failed', 'stopped', 'never ended', '/new'])
@pytest.mark.parametrize('held', ['mute', 'message limit'])
def test_a_finished_result_survives_a_turn_that_ends_badly(engine, how, held):
    e = engine; mute(e) if held == 'mute' else limit(e, max_messages_per_day=0)
    w = arm(e); e.tick(); start(e); respond(e)
    e = cut(e, how); e.tick(); e.tick()
    assert status(e, w) == 'done' and (row(e, w).state, row(e, w).delivered) == ('done', False)
    assert len(e.ctx.calls) == 1 and e.daily(KEY)['delivered'] == 0
    told = owner_writes(e); assert told.count('The parcel is at the depot.') == 1 and 'cut off' not in told
    e = restarted(e); assert 'parcel' not in owner_writes(e)
    for _ in range(5): e.clock.advance(3600); e.tick()
    assert len(e.ctx.calls) == 1


def in_a_group(e):
    session(e, chat_type='group', thread_id=''); limit(e, dm_only=False)
    w = arm(e, chat_type='group', thread_id=''); e.tick(); start(e); return w


def leaves(e, w, how):
    if how == '/new': e.intake.on_session_reset(old_session_id='sid', new_session_id='sid2')
    else: e.intake._session_switch(e.store.get_wake(w.id), 'sid2'); session(e, current_session_id='sid2')


def writes_in(e, sid, n):
    e.intake.human(KEY, 'telegram')
    told = e.intake.pre_llm_call(session_id=sid, turn_id=f'g{n}', user_message='Hi', platform='telegram')
    e.intake.on_session_end(session_id=sid, turn_id=f'g{n}', completed=True, failed=False, interrupted=False)
    return (told or {}).get('context', '')


@pytest.mark.parametrize('how', ['/new', 'switch'])
@pytest.mark.parametrize('held', ['mute', 'message limit'])
def test_in_a_group_a_finished_result_survives_a_new_conversation(engine, how, held):
    e = engine; mute(e) if held == 'mute' else limit(e, max_messages_per_day=0)
    other = 'agent:telegram:group:other'; e.store.upsert_session(Session(other, 'telegram', 'group', 'other', 'sid9', e.clock.now(), e.clock.now(), 'ep9'))
    w = in_a_group(e); respond(e); leaves(e, w, how)
    assert (status(e, w), row(e, w).state) == ('done', 'done') and 'orphaned' not in (e.store.get_meta('notice:' + KEY) or '')
    assert close(e) == '[SILENT]'  # Its late end changes nothing.
    e.tool.handle({'action': 'resume', 'id': 'orphaned'}); e.clock.advance(1200); e.tick(); assert len(e.ctx.calls) == 1  # Its work is done: never again.
    assert e.store.held_reports(other) == [] and len(e.store.held_reports(KEY)) == 1
    assert writes_in(e, 'sid2', 1).count('The parcel is at the depot.') == 1 and 'parcel' not in writes_in(e, 'sid2', 2)


def test_in_a_group_the_message_that_opens_another_conversation_has_the_result(engine):
    e = engine; mute(e); w = in_a_group(e); respond(e)
    assert writes_in(e, 'sid2', 1).count('The parcel is at the depot.') == 1 and status(e, w) == 'done'
    assert 'parcel' not in writes_in(e, 'sid2', 2)


@pytest.mark.parametrize('how', ['/new', 'switch'])
@pytest.mark.parametrize('case', ['no answer', 'moved'])
def test_in_a_group_the_rest_still_stops_with_its_conversation(engine, how, case):
    e = engine; mute(e); w = in_a_group(e)
    if case == 'moved':  # Its result is kept, and its next time goes with the old conversation.
        assert e.tool.handle({'action': 'update', 'id': w.id, 'trigger': {'kind': 'at', 'at': 'in 3h'}}, session_id='sid')['ok']; respond(e, outcome='progress')
    leaves(e, w, how)
    assert status(e, w) == 'orphaned' and row(e, w).state == ('done' if case == 'moved' else 'superseded')
    assert ('parcel' in writes_in(e, 'sid2', 1)) is (case == 'moved')
    e.clock.advance(4 * 3600); e.tick(); assert len(e.ctx.calls) == 1


@pytest.mark.parametrize('args', [dict(notify=False), dict(summary=''), dict(outcome='no_change'), None])
def test_a_turn_cut_off_with_nothing_for_the_owner_still_reads_as_cut_off(engine, args):
    e = engine; mute(e); w = arm(e); e.tick(); start(e)
    if args is not None: respond(e, **args)
    e = restarted(e); e.tick()
    assert status(e, w) == 'failed' and row(e, w).state == 'interrupted' and 'parcel' not in owner_writes(e)


def test_a_finished_result_survives_and_the_new_time_it_set_too(engine):
    e = engine; mute(e); w = arm(e); e.tick(); start(e)
    assert e.tool.handle({'action': 'update', 'id': w.id, 'trigger': {'kind': 'at', 'at': 'in 3h'}}, session_id='sid')['ok']; respond(e, outcome='progress')
    e = restarted(e); e.tick()
    assert status(e, w) == 'active' and 'parcel' in owner_writes(e)
    e.clock.advance(3 * 3600); e.tick(); assert len(e.ctx.calls) == 2


def test_the_owner_is_there_again_before_the_silent_turn_starts(engine):
    """Their turn came first and found nothing: the mute is over, so one report-back turn tells them, as for a watcher."""
    e = engine; mute(e); arm(e); e.tick(); assert 'parcel' not in owner_writes(e)
    assert turn(e) == '[SILENT]'
    e.clock.advance(1200); e.tick()
    assert len(e.ctx.calls) == 2 and 'The parcel is at the depot.' in e.ctx.calls[-1][0] and turn(e, summary='Told.') is None


def test_the_owner_talks_into_the_silent_turn(engine):
    """Their words join that turn and its reply goes out: no extra turn repeats it, and their next message still has it."""
    e = engine; mute(e); arm(e); e.tick(); start(e); fold(e); respond(e); assert close(e) is None
    for _ in range(3): e.clock.advance(3600); e.tick()
    assert len(e.ctx.calls) == 1
    assert 'parcel' in owner_writes(e) and 'parcel' not in owner_writes(e)


# --- what the agent and the owner are told ---------------------------------------------------------------------------

def test_the_silent_turn_says_how_a_one_time_wake_reaches_the_owner(engine):
    e = engine; mute(e); arm(e); e.tick(); muted = e.ctx.calls[-1][0]
    held = next(line for line in muted.split('\n') if line.startswith('Messages are held right now'))
    assert "hands it back on the owner's next message." in held and 'role' not in held and 'report-back' not in held
    assert 'ends with this turn' in held and 'your notes too' not in held
    turn(e); owner_writes(e); limit(e, max_messages_per_day=0); e.clock.advance(3600); arm(e); e.tick()
    assert "or in one report-back turn once messages can be sent" in e.ctx.calls[-1][0]


@pytest.mark.parametrize('args', [dict(summary=''), dict(outcome='no_change')])
def test_an_answer_that_would_not_be_kept_says_so(engine, args):
    e = engine; mute(e); arm(e); e.tick(); start(e)
    assert 'Respond again' in respond(e, **args)['held'] and 'held' not in respond(e)
    close(e); assert 'parcel' in owner_writes(e)


def test_a_put_off_while_messages_are_held_does_not_say_they_are_told_now(engine):
    e = engine; mute(e); arm(e); e.tick(); start(e)
    assert 'telling the owner now' not in respond(e, outcome='progress', next_check='2h')['clamped']['next_check']


def test_the_receipt_is_true(engine):
    e = engine; mute(e)
    receipt = e.tool.handle({'action': 'create', 'note': 'n', 'trigger': {'kind': 'at', 'at': 'in 2h'}})['receipt']
    assert 'dropped' not in receipt and "Muted: it runs silently; the result waits for your reply." in receipt
    assert len(receipt) <= 240


# --- places in the chat's list ---------------------------------------------------------------------------------------

def test_waiting_ones_take_no_place_from_the_owner(engine, monkeypatch):
    e = engine; limit(e, max_model_wakes_per_day=0, max_active=5, max_active_profile=5)
    for n in range(5): arm(e, note=f'Promise {n}.')
    monkeypatch.setattr(commands, 'session_env', lambda name: KEY if name == 'HERMES_SESSION_KEY' else '')
    add = lambda: commands.handle('add in 2h call mum', SimpleNamespace(get_engine=lambda: e))
    assert 'max_active' in add()  # They are not due yet, and then each has its place, as before.
    e.tick(); assert 'Error' not in add()
    make = lambda **more: e.tool.handle({'action': 'create', 'note': 'Call mum.', 'trigger': {'kind': 'at', 'at': 'in 2h'}, **more}, session_id='sid')
    admit(e, 'h1', 'remind me in 2h'); e.intake.pre_llm_call(session_id='sid', turn_id='o1', user_message='remind me in 2h', platform='telegram')
    assert make()['error'] == 'max_active'  # The agent's own creates stay limited, so the list can't grow without end.
    for _ in range(4): assert make(owner_asked=True).get('ok')
    assert make(owner_asked=True)['error'] == 'max_active' and 'max_active' in add()


# --- a reminder of the owner's that the agent changed on its own ------------------------------------------------------

EDITED = dict(creator='user', agent_edited=True)

@pytest.mark.parametrize('why', ['mute', 'message limit', 'turns', 'cost', 'asleep'])
def test_the_owners_reminder_that_the_agent_changed_waits_too(engine, between, why):
    e = engine
    if why == 'mute': mute(e)
    if why == 'message limit': limit(e, max_messages_per_day=0)
    if why == 'turns': limit(e, max_model_wakes_per_day=0)
    if why == 'cost': limit(e, daily_cost_limit_usd=1.0); spend(e, 2)
    if why == 'asleep': limit(e, sleep_after_days=1); session(e, last_human_at=e.clock.now() - 2 * DAY)
    w = arm(e, note='Pay the rent.', **EDITED); e.tick()
    if why in ('mute', 'message limit'):
        assert turn(e) == '[SILENT]' and status(e, w) == 'done'; e = between(e)
        assert 'parcel' in owner_writes(e)
    else:
        assert not e.ctx.calls and status(e, w) == 'active' and row(e, w).error == ('held_asleep' if why == 'asleep' else 'held_daily_cap')
        e = between(e); owner_writes(e); limit(e, max_model_wakes_per_day=24); e.clock.advance(DAY - 3600); e.tick()
        assert len(e.ctx.calls) == 1 and turn(e) is None and row(e, w).delivered


def test_one_of_the_owners_that_expires_is_named_as_theirs(engine):
    e = engine; limit(e, max_model_wakes_per_day=0); w = arm(e, expires_at=e.clock.now() + 60, **EDITED); e.tick(); e.clock.advance(60); e.tick()
    told = owner_writes(e); assert told.count(w.id) == 1 and "A one-time reminder of the owner's that you changed" in told


# --- what must not change --------------------------------------------------------------------------------------------

def test_an_owner_silence_wake_is_still_dropped(engine):
    e = engine; mute(e); w = arm(e, 'owner_silent')
    e.store.add_occurrence(w.id, 'x'); e.dispatch(row(e, w))
    assert (row(e, w).state, row(e, w).error) == ('skipped', 'unanswered') and not e.ctx.calls


def test_a_reply_and_pulse_off_still_end_it(engine):
    e = engine; limit(e, max_model_wakes_per_day=0)
    w = arm(e, cancel_on_reply=True); e.tick(); assert status(e, w) == 'active'
    owner_writes(e); assert (status(e, w), row(e, w).state) == ('cancelled', 'superseded')
    w = arm(e); e.tick(); session(e, enabled=False); e.tick(); assert status(e, w) == 'cancelled'


# --- the second review: a watcher the owner asked for, whole results, silent turns that are cut off --------------------

@pytest.mark.parametrize('trigger', ['match', 'deadline'])
@pytest.mark.parametrize('n', [0, 1, 10])
def test_a_watcher_the_owner_asked_for_does_not_wait_behind_promises(engine, n, trigger):
    e = engine; mute(e); made = [arm(e, note=f'Promise {i}.') for i in range(n)]
    e.clock.advance(1); w = arm(e, 'subagent_done', owner_requested=True, next_due_at=None, note='The flight.')
    if trigger == 'deadline': e.store.cas_wake(w.id, 'active', deadline_at=e.clock.now() + 300)
    play(e, 5 / 60)
    if trigger == 'match': e.store.add_occurrence(w.id, 'e:1')
    turns = play(e, 1)
    assert turns[0] == (0, w.id) and row(e, w).delivered and not any(wid == w.id for _, wid in turns[1:])
    assert len(turns) == 1 + min(n - (n > 0 and trigger == 'match'), 5)  # The promises still come, one every ten minutes.


def test_a_watcher_the_owner_asked_for_holds_no_promise_back_until_it_has_a_match(engine):
    e = engine; mute(e); arm(e, 'url', owner_requested=True, next_due_at=e.clock.now() + 60, note='The flight.', trigger_json={'check_every': '5m'})
    w = arm(e); e.tick(); assert row(e, w).state == 'claimed'


LONG = ('The visa office said yes. ' * 20)[:230] + ' and the deadline is 14 January at 09:00.'

def test_a_held_result_reaches_the_owners_turn_whole(engine):
    e = engine; mute(e); w = arm(e); e.tick(); turn(e, summary=LONG)
    e.tool.handle({'action': 'update', 'id': w.id, 'trigger': {'kind': 'at', 'at': 'in 3h'}}, session_id='sid')
    assert len(LONG) <= 280 and LONG in owner_writes(e)


def test_a_held_result_reaches_the_report_back_turn_whole(engine):
    e = engine; limit(e, max_messages_per_day=0); arm(e); e.tick(); turn(e, summary=LONG)
    limit(e, max_messages_per_day=6); e.clock.advance(DAY); e.tick()
    assert len(e.ctx.calls) == 2 and LONG in e.ctx.calls[-1][0]


def errs(e, turn_id='turn'):
    """The model provider refuses, and that ends the turn."""
    e.intake.api_request_error(session_id='sid', turn_id=turn_id, reason='quota', status_code=429)
    e.intake.on_session_end(session_id='sid', turn_id=turn_id, completed=False, failed=True, interrupted=False)


def test_a_silent_turn_the_provider_refused_is_not_counted(engine, monkeypatch):
    """Its model turn was given back, so the status doesn't name it either."""
    monkeypatch.setattr(commands, 'session_env', lambda name: KEY if name == 'HERMES_SESSION_KEY' else '')
    e = engine; line = lambda: next(x for x in commands.handle('status', SimpleNamespace(get_engine=lambda: e)).split('\n') if x.startswith('Today:'))
    mute(e); w = arm(e); e.tick(); start(e); errs(e)
    assert row(e, w).held_reason.startswith('message_held:') and 'model wakes 0/24 ·' in line()
    assert e.store.silent_promise_turns_today(KEY, e.policy.resolved_timezone()) == 0


def works_again(e):
    e.intake.human(KEY, 'telegram'); e.intake.pre_llm_call(session_id='sid', turn_id='again', user_message='Hi', platform='telegram')
    e.intake.post_api_request(session_id='sid', turn_id='again', usage={}); e.intake.on_session_end(session_id='sid', turn_id='again', completed=True, failed=False, interrupted=False)


@pytest.mark.parametrize('asked', [False, True], ids=['', 'after a model answer'])
@pytest.mark.parametrize('how', ['restart', 'failed', 'provider'])
@pytest.mark.parametrize('held', ['mute', 'message limit'])
def test_a_silent_turn_cut_off_before_its_answer_is_named_once_and_not_run_again(engine, held, how, asked):
    e = engine; mute(e) if held == 'mute' else limit(e, max_messages_per_day=0)
    w = arm(e); e.tick(); start(e)
    e.intake.pre_api_request(session_id='sid', turn_id='turn', conversation_history=[])
    if asked: e.intake.post_api_request(session_id='sid', turn_id='turn', usage={})
    if how == 'provider': errs(e)
    else: e = cut(e, how)
    for _ in range(3): e.clock.advance(3600); e.tick()
    assert status(e, w) == 'failed' and len(e.ctx.calls) == 1
    if how == 'provider': works_again(e)
    assert owner_writes(e).count(w.id) == 1 and w.id not in owner_writes(e)


def test_a_silent_turn_that_tried_the_provider_again_is_named_too(engine):
    """It waited while the provider was away, and was the turn that tried it."""
    e = engine; mute(e); e.provider_failure('quota'); w = arm(e); e.tick(); assert not e.ctx.calls
    e.clock.advance(1000); e.tick(); assert len(e.ctx.calls) == 1
    start(e); errs(e); works_again(e); assert owner_writes(e).count(w.id) == 1 and w.id not in owner_writes(e)


@pytest.mark.parametrize('urgent', [False, True])
@pytest.mark.parametrize('case', ['kept', 'chose silence', 'moved', 'could speak'])
def test_after_a_provider_error_nothing_is_said_twice_or_for_nothing(engine, case, urgent):
    e = engine
    if case != 'could speak': mute(e)
    w = arm(e, urgent=urgent); e.tick(); start(e)
    if case == 'kept': respond(e)
    if case == 'chose silence' and not urgent: respond(e, notify=False)
    if case == 'moved': assert e.tool.handle({'action': 'update', 'id': w.id, 'trigger': {'kind': 'at', 'at': 'in 9h'}}, session_id='sid')['ok']
    errs(e); e.intake.human(KEY, 'telegram')
    told = (e.intake.pre_llm_call(session_id='sid', turn_id='again', user_message='Hi', platform='telegram') or {}).get('context', '')
    e.intake.post_api_request(session_id='sid', turn_id='again', usage={}); e.intake.on_session_end(session_id='sid', turn_id='again', completed=True, failed=False, interrupted=False)
    told += owner_writes(e)
    assert told.count('The parcel is at the depot.') == (case == 'kept')
    if case == 'kept' or not urgent: assert "couldn't run" not in told and 'cut off' not in told


def test_the_owner_may_resume_beside_waiting_promises(engine):
    e = engine; limit(e, max_model_wakes_per_day=0, max_active=5); mine = arm(e, 'every', creator='user', status='paused', status_reason='agent')
    own = arm(e, 'every', status='paused', status_reason='agent')
    for n in range(5): arm(e, note=f'Promise {n}.')
    e.tick(); admit(e, 'h1', 'resume it'); e.intake.pre_llm_call(session_id='sid', turn_id='o1', user_message='resume it', platform='telegram')
    resume = lambda w, **more: e.tool.handle({'action': 'resume', 'id': w.id, **more}, session_id='sid')
    assert resume(own)['error'] == 'max_active' and resume(mine, owner_asked=True).get('ok')


def test_one_cancelled_by_the_owners_reply_gets_no_report_back_turn(engine):
    e = engine; mute(e); w = arm(e, cancel_on_reply=True); e.tick(); start(e); respond(e)
    e.clock.advance(5); e.intake.human(KEY, 'telegram'); assert status(e, w) == 'cancelled'; close(e)
    for _ in range(3): e.clock.advance(1200); e.tick()
    assert len(e.ctx.calls) == 1 and owner_writes(e).count('The parcel is at the depot.') == 1  # Their own turn has it.


def test_one_whose_turn_was_void_is_named_when_it_expires(engine):
    e = engine; due = e.clock.now(); w = arm(e, expires_at=due + 3 * DAY); e.tick(); assert row(e, w).state == 'claimed'
    e.compression_tip = lambda sid: None
    e.intake.pre_llm_call(session_id='sid2', turn_id='turn', user_message=e.ctx.calls[-1][0], platform='telegram')
    e.intake.on_session_end(session_id='sid2', turn_id='turn', completed=True, failed=False, interrupted=False); e.compression_tip = lambda sid: sid
    assert (status(e, w), row(e, w).error) == ('active', 'stale_turn')
    for _ in range(4 * 24): e.clock.advance(3600); e.tick()
    told = owner_writes(e); assert status(e, w) == 'expired' and told.count(w.id) == 1 and 'due Sun 12 Oct 12:00' in told and w.id not in owner_writes(e)


def test_one_that_dispatch_finds_expired_is_named_once(engine):
    e = engine; limit(e, max_model_wakes_per_day=0); w = arm(e, expires_at=e.clock.now() + 60); e.tick(); e.clock.advance(60)
    e.dispatch(row(e, w)); told = e.store.get_meta('notice:' + KEY); assert told.count(w.id) == 1
    for _ in range(3): e.tick(); e.clock.advance(3600)
    assert owner_writes(e).count(w.id) == 1


# --- a silent turn that ends in any other way before its answer --------------------------------------------------------

BY_USER = dict(completed=False, failed=False, interrupted=True, turn_exit_reason='interrupted_by_user')

def ends(e, how):
    """The silent turn that is running ends without its answer."""
    if how == 'owner_interrupted': e.intake.human(KEY, 'telegram'); e.intake.on_session_end(session_id='sid', turn_id='turn', **BY_USER)
    if how == 'interrupted': e.intake.on_session_end(session_id='sid', turn_id='turn', completed=False, failed=False, interrupted=True)
    if how == 'no_session_end': e.clock.advance(86400); e.tick()


@pytest.mark.parametrize('how', ['owner_interrupted', 'interrupted', 'no_session_end'])
@pytest.mark.parametrize('worked', [False, True], ids=['', 'after a model answer'])
def test_a_silent_turn_that_ends_in_any_other_way_is_named_once_too(engine, between, how, worked):
    e = engine; mute(e); w = arm(e); e.tick(); start(e)
    if worked: e.intake.post_api_request(session_id='sid', turn_id='turn', usage={})
    ends(e, how); assert (status(e, w), row(e, w).error) == ('failed', how)
    e = between(e); e.tick()  # Also when the gateway starts again before anybody has heard of it.
    told = owner_writes(e); assert told.count(w.id) == 1 and 'An interruption cut off a one-time wake' in told
    e = between(e); assert w.id not in owner_writes(e)
    for _ in range(3): e.clock.advance(3600); e.tick()
    assert len(e.ctx.calls) == 1


@pytest.mark.parametrize('how', ['owner_interrupted', 'interrupted', 'no_session_end'])
@pytest.mark.parametrize('case', ['answered', 'chose silence', 'could speak'])
def test_one_that_answered_or_that_the_owner_stopped_while_it_could_speak_is_not_named(engine, how, case):
    e = engine
    if case != 'could speak': mute(e)
    w = arm(e); e.tick(); start(e)
    if case != 'could speak': respond(e, notify=case == 'answered')
    ends(e, how); told = owner_writes(e) + owner_writes(e)
    assert told.count('cut off') == (case == 'could speak' and how != 'owner_interrupted') and told.count('The parcel is at the depot.') == (case == 'answered')


CUT_BY = {'failed': 'An error', 'restart': 'A restart', 'shutdown': 'A restart'}

def stops(e, how):
    """The turn that is running is cut off: by an error, by a crash that the next start finds, or by a gateway that stops."""
    if how != 'shutdown': return cut(e, how)
    e.intake.on_session_end(session_id='sid', turn_id='turn', completed=False, interrupted=True, turn_exit_reason='interrupted_during_api_call(gateway_shutdown)')
    return e


@pytest.mark.parametrize('how', CUT_BY)
@pytest.mark.parametrize('worked', [False, True], ids=['', 'after a model answer'])
def test_one_that_could_speak_and_is_cut_off_is_named_once_and_not_run_again(engine, between, how, worked):
    e = engine; w = arm(e); e.tick(); start(e)
    e.intake.pre_api_request(session_id='sid', turn_id='turn', conversation_history=[])
    if worked: e.intake.post_api_request(session_id='sid', turn_id='turn', usage={})
    e = between(stops(e, how)); e.tick(); assert status(e, w) == 'failed'
    told = owner_writes(e); assert told.count(w.id) == 1 and f'{CUT_BY[how]} cut off a one-time wake ({w.id}): "' in told
    e = between(e); assert w.id not in owner_writes(e)
    for _ in range(3): e.clock.advance(3600); e.tick()
    assert len(e.ctx.calls) == 1


def test_one_that_could_speak_had_its_answer_ready_and_is_cut_off_is_named(engine):
    e = engine; w = arm(e); e.tick(); start(e); respond(e); e = cut(e, 'failed')
    assert owner_writes(e).count(w.id) == 1 and w.id not in owner_writes(e)


@pytest.mark.parametrize('how', ['chose silence', 'stop', 'off', 'cancel', 'reply', 'provider'])
def test_one_that_could_speak_is_not_named_when_it_ended_on_purpose_or_is_told_elsewhere(engine, monkeypatch, how):
    """A stop of the owner's says nothing, as for a reminder of theirs: they saw that turn, and ended it."""
    e = engine; w = arm(e, cancel_on_reply=how == 'reply'); e.tick(); start(e); act = lambda **args: e.tool.handle({'id': w.id, **args}, session_id='sid')
    if how == 'chose silence': respond(e, notify=False)
    monkeypatch.setattr(commands, 'session_env', lambda name: KEY if name == 'HERMES_SESSION_KEY' else '')
    pulse = lambda word: commands.handle(word, SimpleNamespace(get_engine=lambda: e))
    if how == 'off': assert 'off for this chat' in pulse('off')
    if how == 'cancel': assert act(action='cancel')['ok']
    if how == 'reply': e.intake.human(KEY, 'telegram')
    if how == 'provider': errs(e)
    elif how in ('stop', 'reply'): ends(e, 'owner_interrupted')
    else: e = cut(e, 'failed')
    if how == 'off': pulse('on')
    e.tick(); assert status(e, w) != 'active' and w.id not in owner_writes(e) + owner_writes(e)


@pytest.mark.parametrize('n', [5, 6, 30])
def test_many_that_are_cut_off_leave_room_for_other_notices(engine, n):
    """Nothing mutes a wake whose turns all fail, so a day can bring 24 of them."""
    e = engine; limit(e, max_model_wakes_per_day=99, max_active=99); e.notice(KEY, 'Something else to know.'); made = []
    asked = arm(e, owner_requested=True, note='The passport.'); e.tick(); start(e); respond(e); cut(e, 'failed')
    for _ in range(n): e.clock.advance(700); made.append(arm(e)); e.tick(); start(e); cut(e, 'failed')
    told = owner_writes(e); named = [w.id for w in made if w.id in told]
    assert 'Something else to know.' in told and asked.id in told and len(named) == min(n, 4)
    assert [line for line in told.split('\n') if 'more one-time' in line] == ([f'{n - 4} more one-time wake(s) of yours were cut off, and will not run again; pulse list shows them.'])


def test_a_report_back_turn_that_is_cut_off_is_not_named(engine):
    """What it had to pass on is still held, and comes with the owner's next turn."""
    e = engine; limit(e, max_messages_per_day=0); arm(e); e.tick(); turn(e); limit(e, max_messages_per_day=6); e.clock.advance(DAY); e.tick(); assert len(e.ctx.calls) == 2
    start(e); cut(e, 'failed'); told = owner_writes(e); assert 'cut off' not in told and 'The parcel is at the depot.' in told


@pytest.mark.parametrize('order', ['stop hook', 'stop first', 'reset first'])
@pytest.mark.parametrize('chat', ['dm', 'group'])
def test_new_during_a_silent_turn_is_told_in_one_line(engine, order, chat):
    e = engine; mute(e); w = in_a_group(e) if chat == 'group' else arm(e)
    if chat == 'dm': e.tick(); start(e)
    test_417.cut(e, order); told = writes_in(e, 'new', 1)
    assert sum('cut off' in line or 'orphaned' in line for line in told.splitlines()) == 1 and 'parcel' not in told
    assert w.id not in writes_in(e, 'new', 2) and status(e, w) == ('orphaned' if chat == 'group' and order == 'reset first' else 'failed')
    e.clock.advance(3600); e.tick(); assert len(e.ctx.calls) == 1


@pytest.fixture
def app(reminder, monkeypatch):
    """A muted app chat, in which a one-time wake of the agent's runs."""
    def run(urgent=False):
        e, wid, sends = reminder(owner=False, urgent=urgent, start_turn=False)
        s = e.store.get_session(CHAT); assert e.store.cas_session(CHAT, {'unanswered_count': s.unanswered_count}, unanswered_count=5)
        test_watchdog_retry.start(e); o, = e.store.list_occurrences(wid); assert o.state == 'started' and o.held_reason == 'message_held:unanswered'
        def end(how):
            stop = lambda **more: e.intake.on_session_end(session_id=CHAT, turn_id='wake', **more)
            if how == 'restart': monkeypatch.setattr(e, '_own_claim', lambda o: False); e.process_start = True; e.reconcile()
            if how == 'no_session_end': monkeypatch.setenv('HERMES_AGENT_TIMEOUT', '600'); e.clock.advance(7201); e.acks()
            if how == 'watchdog': e.intake.post_api_request(session_id=CHAT, turn_id='wake', usage={}); stop(interrupted=True, turn_exit_reason=test_watchdog_retry.WATCHDOG)
            if how == 'app_invalidation': e.intake.agent_loop_stopped(session_key=CHAT, invalidation_reason='session_interrupt')
            if how == 'failed': stop(failed=True)
            if how == 'owner_interrupted': stop(interrupted=True, turn_exit_reason='interrupted_by_user')
            assert e.store.list_occurrences(wid)[-1].error == how
        def told(n):
            e.intake.human(CHAT, '')
            context = (e.intake.pre_llm_call(session_id=CHAT, turn_id=f'o{n}', user_message='Hi') or {}).get('context', '')
            e.intake.on_session_end(session_id=CHAT, turn_id=f'o{n}', completed=True, failed=False, interrupted=False)
            return context
        def sent(): e.notifications.tick(e); assert e.notifications.idle.wait(2); return sends
        return SimpleNamespace(e=e, wid=wid, end=end, told=told, sent=sent)
    return run


@pytest.mark.parametrize('how', ['restart', 'no_session_end', 'watchdog', 'app_invalidation', 'failed'])
@pytest.mark.parametrize('urgent', [False, True])
def test_in_an_app_chat_it_is_said_in_one_place(app, how, urgent):
    """An urgent one has the app's own notice, except when the app itself ended the turn: nothing came then."""
    a = app(urgent); a.end(how); notice = urgent and how != 'app_invalidation'
    assert len(a.sent()) == notice and a.told(1).count(a.wid) == (not notice)
    assert a.wid not in a.told(2) and len(a.sent()) == notice and len(a.e.ctx.calls) == 1


@pytest.mark.parametrize('urgent', [False, True])
def test_in_an_app_chat_a_stop_is_on_purpose(app, urgent):
    a = app(urgent); a.end('owner_interrupted')
    assert a.e.store.get_wake(a.wid).status == 'cancelled' and a.sent() == [] and a.wid not in a.told(1)


@pytest.mark.parametrize('how', ['restart', 'no_session_end', 'watchdog', 'app_invalidation'])
def test_in_an_app_chat_a_result_it_gave_is_all_that_is_told(app, how):
    a = app(); a.e.intake.post_api_request(session_id=CHAT, turn_id='wake', usage={})
    assert a.e.tool.handle({'action': 'respond', 'outcome': 'done', 'notify': True, 'summary': 'The parcel is at the depot.'}, session_id=CHAT)['ok']
    a.e.interrupt(a.e.store.list_occurrences(a.wid)[-1], how); told = a.told(1)
    assert told.count('The parcel is at the depot.') == 1 and 'cut off' not in told and a.sent() == [] and a.wid not in a.told(2)


@pytest.mark.parametrize('whose', ["the agent's", "the owner's"])
@pytest.mark.parametrize('error', ['interrupted', 'no_session_end'])
def test_a_turn_that_nobody_reported_the_end_of_is_named(engine, whose, error):
    """An interruption without a reason, or a turn whose end never came: neither is run again, so somebody has to say so."""
    e = engine; w = arm(e, owner_requested=whose == "the owner's"); e.tick(); start(e)
    e.intake.pre_api_request(session_id='sid', turn_id='turn', conversation_history=[]); e.intake.post_api_request(session_id='sid', turn_id='turn', usage={})
    o, = e.store.list_occurrences(w.id, state='started'); e.interrupt(o, error); e.tick(); assert status(e, w) == 'failed'
    told = owner_writes(e); assert told.count(w.id) == 1 and f'An interruption cut off a one-time wake ({w.id})' in told
    assert w.id not in owner_writes(e)


def test_pulse_off_says_nothing_about_a_silent_turn_either(engine, monkeypatch):
    e = engine; limit(e, max_messages_per_day=0); w = arm(e); e.tick(); start(e)
    monkeypatch.setattr(commands, 'session_env', lambda name: KEY if name == 'HERMES_SESSION_KEY' else '')
    pulse = lambda word: commands.handle(word, SimpleNamespace(get_engine=lambda: e))
    pulse('off'); e = cut(e, 'failed'); pulse('on'); e.tick(); assert status(e, w) != 'active' and w.id not in owner_writes(e)


def test_the_owners_own_stays_named_beside_every_other_kind_of_notice(engine):
    """Cut off, unanswered and expired ones each have a bound of their own; together they must not push the owner's line out."""
    e = engine; e.notice(KEY, 'A restart cut off a one-time wake (w_owner) the owner asked for: "The passport."')
    for n in range(23): e.notice(KEY, f'Another line, number {n}.')
    assert 'w_owner' in owner_writes(e)


@pytest.mark.parametrize('whose', ["the agent's", "the owner's"])
@pytest.mark.parametrize('answered', [True, False])
def test_a_turn_that_used_up_its_model_calls_is_no_interruption_when_its_reply_went_out(engine, whose, answered):
    """Hermes then says `completed=False`, but neither failed nor interrupted, and sends a summary as the reply."""
    e = engine; w = arm(e, owner_requested=whose == "the owner's"); e.tick(); start(e)
    e.intake.post_api_request(session_id='sid', turn_id='turn', usage={})
    if answered: respond(e)
    out = e.intake.transform_llm_output(response_text='The parcel is at the depot.', session_id='sid', turn_id='turn')
    e.intake.on_session_end(session_id='sid', turn_id='turn', completed=False, failed=False, interrupted=False, turn_exit_reason='max_iterations_reached(60/60)')
    o = e.store.list_occurrences(w.id)[-1]; e.tick()
    if answered:
        assert out != '[SILENT]' and (o.state, bool(o.delivered)) == ('done', True) and status(e, w) == 'done' and w.id not in owner_writes(e)
    else: assert out == '[SILENT]' and owner_writes(e).count(w.id) == 1
