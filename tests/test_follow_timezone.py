"""follow_timezone on the pulse handler: the owner confirms another zone in another plugin, and HeartBeat follows it (#443)."""
from dataclasses import replace
from datetime import datetime, timedelta, tzinfo
import json
import sys
import types

import pytest

from heartbeat2 import commands, policy
from heartbeat2.model import Session
from heartbeat2.poller import Poller
from heartbeat2.registration import Runtime
from heartbeat2.schedule import next_cron, next_every, zone
from test_engine import GatewayCtx, KEY, arm, end, engine, session, start  # noqa: F401 (engine is a fixture)
from test_v014a import bind
from test_wake_status import handler

SEOUL, BANGKOK, LONDON, NEW_YORK = 'Asia/Seoul', 'Asia/Bangkok', 'Europe/London', 'America/New_York'
NOON = 1760270400.0  # 2025-10-12 12:00 UTC: 21:00 in Seoul, 19:00 in Bangkok, 13:00 in London
APP = 'agent:main:desktop:dm:app'


@pytest.fixture
def hermes(monkeypatch):
    """Hermes' own zone. `name` is what its config says ('' for none), `tz` the zone it uses then; None fails the lookup."""
    fake = types.ModuleType('hermes_time')
    fake.name, fake.tz = SEOUL, None
    def name():
        if fake.name is None: raise RuntimeError('config read failed')
        return fake.name
    fake.get_timezone_name = name
    fake.get_timezone = lambda: zone(name()) if name() else fake.tz
    monkeypatch.setitem(sys.modules, 'hermes_time', fake)
    return fake


def runtime(home, clock, **settings):
    rt = Runtime(GatewayCtx(home, settings={'quiet_hours': '', **settings}), clock=clock)
    rt.restart = lambda: None  # no scheduler thread of its own beside the test's ticks
    bind(rt)
    return rt


@pytest.fixture
def rt(tmp_path, clock, hermes):
    rt = runtime(tmp_path, clock)
    yield rt
    rt.close()


@pytest.fixture
def pulse(rt, monkeypatch):
    monkeypatch.setattr(commands, 'session_env', lambda name: KEY if name == 'HERMES_SESSION_KEY' else '')
    return lambda words: commands.handle(words, rt)


def at(name, *parts):
    return datetime(*parts, tzinfo=zone(name)).timestamp()


def daily(e, hm='18:05', name=SEOUL, **changes):
    return arm(e, 'every', trigger_json={'at': hm}, base_interval_s=86400, eff_interval_s=86400,
               next_due_at=next_every(e.clock.now(), 86400, anchor=hm, timezone=name), **changes)


def cron(e, expression='5 18 * * *', name=SEOUL, **changes):
    return arm(e, 'cron', trigger_json={'cron': expression}, next_due_at=next_cron(expression, now=e.clock.now(), timezone=name), **changes)


def due(e, *wakes):
    return [e.store.get_wake(w.id).next_due_at for w in wakes]


def fires(e, w):
    return len(e.store.list_occurrences(w.id))


def to(e, stamp):
    e.clock.advance(stamp - e.clock.now())
    e.tick()


def stored(e):
    return json.loads(e.store.get_meta('followed_zone') or 'null')


def test_there_and_back(rt):
    e, call = rt.get_engine(), handler(rt).follow_timezone
    wakes = [daily(e, title='Tablets'), cron(e, '10 18 * * *', creator='user', note='Walk\nthe dog.')]
    home = due(e, *wakes)
    assert home == [at(SEOUL, 2025, 10, 13, 18, 5), at(SEOUL, 2025, 10, 13, 18, 10)]
    there = [at(BANGKOK, 2025, 10, 13, 18, 5), at(BANGKOK, 2025, 10, 13, 18, 10)]
    assert call(BANGKOK) == {
        'ok': True, 'zone': BANGKOK, 'source': 'another plugin', 'pinned': False, 'moved': 2, 'one_time_waiting': 0,
        'wakes': [{'id': wakes[0].id, 'title': 'Tablets', 'next': there[0]}, {'id': wakes[1].id, 'title': 'Walk the dog.', 'next': there[1]}]}
    assert due(e, *wakes) == there and stored(e) == {'zone': BANGKOK, 'inherited': {'gateway': SEOUL}, 'at': NOON}
    assert rt.wake_status([wakes[0].id])[wakes[0].id]['due'] == '2025-10-13T18:05:00+07:00'
    e.tick()
    assert due(e, *wakes) == there
    back = call(SEOUL)
    assert (back['zone'], back['source'], back['moved']) == (SEOUL, 'Hermes', 2)
    assert due(e, *wakes) == home and stored(e) is None


def test_none_goes_back_too(rt):
    e, call = rt.get_engine(), handler(rt).follow_timezone
    w = daily(e); home = due(e, w)
    call(BANGKOK)
    back = call(None)
    assert (back['ok'], back['zone'], back['moved']) == (True, SEOUL, 1) and due(e, w) == home and stored(e) is None


def test_from_one_followed_zone_to_the_next_and_back(rt):
    e = rt.get_engine(); w = daily(e)
    rt.follow_timezone(BANGKOK); there = due(e, w)
    assert rt.follow_timezone(LONDON)['moved'] == 1 and due(e, w) == [at(LONDON, 2025, 10, 13, 18, 5)]
    assert rt.follow_timezone(BANGKOK)['moved'] == 1 and due(e, w) == there


def test_the_same_zone_twice_moves_nothing(rt):
    e = rt.get_engine(); w = daily(e)
    assert rt.follow_timezone(BANGKOK)['moved'] == 1
    again, before = rt.follow_timezone(BANGKOK), due(e, w)
    assert (again['ok'], again['zone'], again['moved'], again['wakes']) == (True, BANGKOK, 0, []) and due(e, w) == before


def test_at_most_ten_are_named(rt):
    e = rt.get_engine()
    for n in range(12): daily(e, hm=f'18:{n + 10}', title=f'Wake {n}')
    answer = rt.follow_timezone(BANGKOK)
    assert answer['moved'] == 12 and len(answer['wakes']) == 10


def test_hermes_zone_equal_to_the_new_one_stores_nothing(rt, hermes):
    e = rt.get_engine()
    assert rt.follow_timezone(SEOUL)['source'] == 'Hermes' and stored(e) is None
    hermes.name = LONDON  # so a later change of Hermes' zone still counts
    assert rt.policy().timezone_source() == (LONDON, 'Hermes')


def test_a_later_change_of_hermes_zone_wins_and_there_and_back_does_not_revive_it(rt, hermes):
    e = rt.get_engine(); w = daily(e)
    rt.follow_timezone(BANGKOK)
    hermes.name = LONDON; e.tick()
    assert e.policy.timezone_source() == (LONDON, 'Hermes') and stored(e) is None
    assert due(e, w) == [at(LONDON, 2025, 10, 12, 18, 5)] or due(e, w) == [at(LONDON, 2025, 10, 13, 18, 5)]
    hermes.name = SEOUL; e.tick()
    assert e.policy.timezone_source() == (SEOUL, 'Hermes')


@pytest.mark.parametrize('restart', [False, True])
def test_a_failed_lookup_is_no_change(rt, hermes, tmp_path, clock, restart):
    e = rt.get_engine(); w = daily(e)
    rt.follow_timezone(BANGKOK); there = due(e, w)
    hermes.name = None
    if restart:
        rt.close(); rt = runtime(tmp_path, clock); e = rt.get_engine()
    try:
        e.tick()
        assert e.policy.timezone_source()[0] == BANGKOK and due(e, w) == there and stored(e)
        refused = rt.follow_timezone(LONDON)  # the zone it replaces can't be told now
        assert refused['ok'] is False and refused['error'] and stored(e)['zone'] == BANGKOK and due(e, w) == there
        hermes.name = SEOUL; e.tick()
        assert e.policy.timezone_source()[0] == BANGKOK
    finally:
        rt.close()


class Paris(tzinfo):
    """A zone without an IANA name, as the system's can be: only its abbreviation is known, and that changes with the clocks."""
    def utcoffset(self, when): return zone('Europe/Paris').utcoffset(when.replace(tzinfo=None) if when else None)
    def dst(self, when): return zone('Europe/Paris').dst(when.replace(tzinfo=None) if when else None)
    def tzname(self, when): return zone('Europe/Paris').tzname(when.replace(tzinfo=None) if when else None)


def test_a_clock_change_of_a_zone_known_by_its_abbreviation_is_no_change(rt, hermes):
    e = rt.get_engine()
    hermes.name, hermes.tz = '', Paris()
    rt.follow_timezone(BANGKOK)
    assert stored(e)['inherited'] == {'gateway': 'CEST'}
    e.clock.advance(30 * 86400)
    assert rt.policy().inherited_timezone()[0] == 'CET' and rt.policy().timezone_source()[0] == BANGKOK and stored(e)
    hermes.tz = zone(SEOUL)
    assert rt.policy().timezone_source()[0] == SEOUL and stored(e) is None


def test_a_restart_keeps_it(rt, tmp_path, clock):
    e = rt.get_engine(); w = daily(e)
    rt.follow_timezone(BANGKOK); there = due(e, w)
    rt.close()
    again = runtime(tmp_path, clock)
    try:
        e = again.get_engine()
        assert e.policy.timezone_source()[0] == BANGKOK  # from the first policy on
        e.tick()
        assert due(e, w) == there
    finally:
        again.close()


@pytest.mark.parametrize('zone_asked', [BANGKOK, None])
def test_the_timezone_setting_wins(rt, zone_asked):
    e = rt.get_engine(); w = daily(e)
    rt.follow_timezone(LONDON); before = due(e, w)
    rt.ctx.settings['timezone'] = LONDON
    answer = rt.follow_timezone(zone_asked)
    assert answer == {'ok': True, 'zone': LONDON, 'source': 'plugin setting', 'pinned': True, 'moved': 0, 'wakes': [], 'one_time_waiting': 0}
    assert due(e, w) == before and stored(e) is None
    del rt.ctx.settings['timezone']
    assert rt.policy().timezone_source() == (SEOUL, 'Hermes')


def test_one_time_reminders_keep_their_moment(rt):
    e = rt.get_engine(); w = arm(e, creator='user', next_due_at=NOON + 7200)
    arm(e, creator='user', next_due_at=NOON - 60); arm(e, creator='user', next_due_at=NOON + 60, status='paused')
    arm(e, next_due_at=NOON + 60, trigger_json={'builtin': True, 'report_back': True})
    answer = rt.follow_timezone(BANGKOK)
    assert (answer['moved'], answer['one_time_waiting']) == (0, 1) and due(e, w) == [NOON + 7200]


def test_east_past_the_local_time_fires_once_now(rt, hermes):
    hermes.name = BANGKOK
    e = rt.get_engine(); w = daily(e, hm='20:00', name=BANGKOK)  # an hour ahead in Bangkok, an hour ago in Seoul
    answer = rt.follow_timezone(SEOUL)
    assert answer['wakes'][0]['next'] == NOON
    e.tick()
    assert fires(e, w) == 1 and due(e, w) == [at(SEOUL, 2025, 10, 13, 20, 0)]
    to(e, at(BANGKOK, 2025, 10, 12, 20, 0))
    assert fires(e, w) == 1


def test_west_waits_for_the_local_time(rt):
    e = rt.get_engine(); w = daily(e, hm='22:00')  # an hour ahead in Seoul, three in Bangkok
    rt.follow_timezone(BANGKOK)
    to(e, at(SEOUL, 2025, 10, 12, 22, 0))
    assert fires(e, w) == 0
    to(e, at(BANGKOK, 2025, 10, 12, 22, 0))
    assert fires(e, w) == 1 and due(e, w) == [at(BANGKOK, 2025, 10, 13, 22, 0)]


@pytest.mark.parametrize('make', [daily, cron])
def test_one_left_unanswered_does_not_come_again_that_day(rt, make):
    """Six hours after a message nobody answered, the wake is scheduled anew: not for 18:05 today in London too."""
    e = rt.get_engine()
    e.clock.wall = at(SEOUL, 2025, 10, 13, 18, 0); w = make(e)
    to(e, at(SEOUL, 2025, 10, 13, 18, 5)); start(e); end(e, outcome='progress', notify=True)
    rt.follow_timezone(LONDON); there = due(e, w)
    assert there == [at(LONDON, 2025, 10, 14, 18, 5)]
    to(e, e.clock.now() + 6 * 3600 + 60)
    assert e.store.get_wake(w.id).ignored_streak == 1 and due(e, w) == there


@pytest.mark.parametrize('make', [daily, cron])
def test_a_wake_whose_turn_is_running(rt, make):
    e = rt.get_engine()
    e.clock.wall = at(SEOUL, 2025, 10, 13, 18, 0); w = make(e)
    to(e, at(SEOUL, 2025, 10, 13, 18, 5)); start(e)
    assert e.store.list_occurrences(w.id)[0].state == 'started'
    assert rt.follow_timezone(BANGKOK)['moved'] == 1
    end(e, outcome='progress', notify=True); e.tick()
    # 18:05 in Bangkok, two hours after the one it just had in Seoul, is not a second one for that day.
    assert [o.state for o in e.store.list_occurrences(w.id)] == ['done'] and due(e, w) == [at(BANGKOK, 2025, 10, 14, 18, 5)]


def held_by_quiet_hours(e):
    """The agent's own reminder, due at 23:00 in Seoul and held there until 08:00."""
    e.clock.wall = at(SEOUL, 2025, 10, 12, 23, 0)
    w = arm(e); e.tick(); o, = e.store.list_occurrences(w.id)
    assert (o.state, o.error) == ('pending', 'quiet_hours')
    return w


@pytest.mark.parametrize('then', ['nothing else', 'the provider is down', 'the chat is paused'])
@pytest.mark.parametrize('who', ['another plugin', 'Hermes', 'the settings'])
def test_one_held_by_quiet_hours_follows_the_new_ones(rt, hermes, who, then):
    rt.ctx.settings['quiet_hours'] = '22:00-08:00'
    e = rt.get_engine(); w = held_by_quiet_hours(e)
    if then == 'the provider is down': e.provider_failure('quota'); e.tick()
    if then == 'the chat is paused': session(e, paused_until=e.clock.now() + 60); e.tick()
    if who == 'Hermes': hermes.name = LONDON
    elif who == 'the settings': rt.ctx.settings['quiet_hours'] = '01:00-08:00'  # (#415)
    else: assert rt.follow_timezone(LONDON)['ok']  # 15:00 there
    e.provider_recovered(); e.clock.advance(60); e.tick(); e.tick()
    assert e.store.list_occurrences(w.id)[0].state == 'claimed'


def test_one_held_by_quiet_hours_waits_for_their_new_end(rt):
    rt.ctx.settings['quiet_hours'] = '22:00-08:00'
    e = rt.get_engine(); w = held_by_quiet_hours(e)
    rt.follow_timezone('Asia/Shanghai')  # 22:00 there
    to(e, at(SEOUL, 2025, 10, 13, 8, 0))
    assert e.store.list_occurrences(w.id)[0].state == 'pending'
    to(e, at('Asia/Shanghai', 2025, 10, 13, 8, 0))
    assert e.store.list_occurrences(w.id)[0].state == 'claimed'


@pytest.mark.parametrize('hm, now, first', [
    ('01:30', (2026, 10, 30, 20, 0), (2026, 11, 1, 1, 30)),  # comes twice that night: the first one
    ('02:30', (2026, 3, 6, 20, 0), (2026, 3, 8, 3, 0))])  # doesn't exist that night: the first minute after the gap
def test_a_clock_change_day_in_the_new_zone(rt, hm, now, first):
    e = rt.get_engine(); e.clock.wall = at(NEW_YORK, *now)
    w = daily(e, hm=hm, expires_at=e.clock.now() + 14 * 86400)
    rt.follow_timezone(NEW_YORK)
    assert due(e, w) == [at(NEW_YORK, *first)]
    to(e, at(NEW_YORK, *first))
    assert fires(e, w) == 1
    to(e, at(NEW_YORK, *first) + 3600)
    assert fires(e, w) == 1


def test_a_cron_just_before_a_clock_change_comes_at_the_old_time_first(rt):
    """A known limit of the zone check: within a day of a clock change it leaves a cron's stored time alone. `every … at` moves."""
    e = rt.get_engine(); e.clock.wall = at(NEW_YORK, 2026, 10, 30, 17, 0)
    more = dict(expires_at=e.clock.now() + 14 * 86400)
    w, moves = cron(e, **more), daily(e, **more); old = due(e, w)
    assert rt.follow_timezone(NEW_YORK)['moved'] == 1 and due(e, w, moves) == [old[0], at(NEW_YORK, 2026, 10, 31, 18, 5)]
    to(e, old[0]); assert fires(e, w) == 1 and due(e, w) == [at(NEW_YORK, 2026, 10, 31, 18, 5)]


def test_a_local_day_starts_at_the_new_midnight(rt):
    e = rt.get_engine(); e.clock.wall = at(SEOUL, 2025, 10, 13, 0, 30)
    w = arm(e, next_due_at=e.clock.now() + 9e5); e.ledger(w, delivered=1)
    assert e.daily(KEY)['delivered'] == 1
    e.clock.wall = at(SEOUL, 2025, 10, 14, 0, 30)  # a new day in Seoul; in Bangkok still the 13th
    assert e.daily(KEY)['delivered'] == 0
    rt.follow_timezone(BANGKOK)
    assert e.daily(KEY)['delivered'] == 1


@pytest.fixture
def hosts(rt, tmp_path, clock, monkeypatch):
    """The gateway and the app backend of one profile, each with a daily wake of its own."""
    ctx = GatewayCtx(tmp_path, settings=rt.ctx.settings)
    ctx._manager.has_gateway_message_injector, ctx._manager.has_tui_message_injector = False, True
    monkeypatch.setattr(policy, 'local_injection_supported', lambda: False)
    app = Runtime(ctx, clock=clock); app.restart = lambda: None
    b = app.get_engine(); b.paused = lambda: False
    b.store.stamp_backend(APP); b.store.upsert_session(Session(APP, 'desktop', 'dm', 'app', 'sid2', NOON, NOON, 'ep'))
    mine, theirs = daily(rt.get_engine()), arm(b, 'every', trigger_json={'at': '18:05'}, base_interval_s=86400, eff_interval_s=86400)
    b.store.connection.execute("UPDATE wakes SET session_key=?, platform='desktop', chat_id='app', next_due_at=? WHERE id=?", (APP, mine.next_due_at, theirs.id))
    yield rt, mine, app, theirs
    app.close()


@pytest.mark.parametrize('caller', ['gateway', 'app backend'])
def test_both_hosts_follow_and_each_answers_for_its_own(hosts, caller):
    rt, mine, app, theirs = hosts
    first, second = ((rt, mine), (app, theirs)) if caller == 'gateway' else ((app, theirs), (rt, mine))
    answer = first[0].follow_timezone(BANGKOK)
    assert [w['id'] for w in answer['wakes']] == [first[1].id] and answer['moved'] == 1
    e = second[0].get_engine(); e.tick()
    assert due(e, second[1]) == [at(BANGKOK, 2025, 10, 13, 18, 5)] and stored(e)


@pytest.mark.parametrize('caller', ['gateway', 'app backend'])
def test_a_host_that_reads_another_hermes_zone_keeps_the_confirmed_one(hosts, hermes, caller):
    """Each host caches Hermes' zone: after a config change, one may still have the old one. That is no later change."""
    rt, _, app, _ = hosts
    first, second = (rt, app) if caller == 'gateway' else (app, rt)
    hermes.name = LONDON; assert first.follow_timezone(BANGKOK)['ok']
    for _ in range(2):
        hermes.name = SEOUL; assert second.policy().timezone_source()[0] == BANGKOK
        hermes.name = LONDON; assert first.policy().timezone_source()[0] == BANGKOK
    hermes.name = NEW_YORK; assert second.policy().timezone_source() == (NEW_YORK, 'Hermes')  # A change either host sees is newer.
    hermes.name = LONDON; assert first.policy().timezone_source() == (LONDON, 'Hermes')


@pytest.mark.parametrize('bad', ['', 5, 'Mars/Base', 'America', '../etc/passwd', ['Asia/Seoul'], ' ' + SEOUL])
def test_anything_but_a_zone_is_refused(rt, bad):
    e = rt.get_engine(); w = daily(e)
    rt.follow_timezone(BANGKOK); before = due(e, w)
    answer = handler(rt).follow_timezone(bad)
    assert answer['ok'] is False and 'IANA' in answer['error']
    assert due(e, w) == before and stored(e)['zone'] == BANGKOK


def test_a_host_that_can_not_do_it_says_so_and_never_raises(rt, monkeypatch):
    refused = lambda runtime: (lambda a: a['ok'] is False and bool(a['error']))(handler(runtime).follow_timezone(BANGKOK))
    e = rt.get_engine()
    assert refused(None)  # Hermes only records what the plugin registers
    rt.ctx.runner.served = False
    assert refused(rt)
    rt._served_once = True  # it served this profile earlier: hooks still settle its turns, but no tick runs here
    assert refused(rt)
    rt.ctx.runner.served = True
    with monkeypatch.context() as m:
        m.setattr(rt, 'get_engine', lambda: 1 / 0)
        assert refused(rt)
    assert stored(e) is None
    rt.close()
    assert refused(rt)


@pytest.mark.parametrize('text', ['not json', '[]', '{"zone": "Mars/Base", "inherited": {"gateway": "Asia/Seoul"}, "at": 1.0}', '{"zone": "Asia/Bangkok", "inherited": "Asia/Seoul", "at": 1.0}', '{"zone": 5}'])
def test_a_damaged_row_never_stops_a_tick(rt, text):
    e = rt.get_engine(); w = daily(e); e.store.set_meta('followed_zone', text)
    to(e, at(SEOUL, 2025, 10, 13, 18, 5))
    assert e.policy.timezone_source() == (SEOUL, 'Hermes') and fires(e, w) == 1


def test_a_tick_between_the_steps_moves_nothing_twice(rt, monkeypatch):
    e = rt.get_engine(); wakes = [daily(e), daily(e), daily(e)]
    runner = Poller(e.ctx, e.store, e.policy, e.clock, paused=lambda: False, jitter=lambda: 0, compression_tip=lambda sid: sid)
    runner.refresh_policy = rt.policy
    follow, seen = e.follow_zone, []
    def one_step(w, *args):
        out = follow(w, *args); seen.append(w.id)
        if len(seen) == 1: e.store.after_commit(runner.tick)
        return out
    monkeypatch.setattr(e, 'follow_zone', one_step)
    try: answer = rt.follow_timezone(BANGKOK)
    finally: runner.close()
    assert answer['moved'] == 3 and [w['next'] for w in answer['wakes']] == due(e, *wakes) == [at(BANGKOK, 2025, 10, 13, 18, 5)] * 3
    assert [fires(e, w) for w in wakes] == [0] * 3


def test_an_error_while_moving_leaves_the_rest_to_the_next_tick(rt, monkeypatch):
    e = rt.get_engine(); wakes = [daily(e), daily(e)]; step, calls = e.step, []
    with monkeypatch.context() as m:
        m.setattr(e, 'step', lambda fn: step(fn) if not calls.append(1) and len(calls) < 2 else 1 / 0)
        answer = rt.follow_timezone(BANGKOK)
    assert (answer['ok'], answer['zone'], answer['moved']) == (True, BANGKOK, 1)
    e.tick()
    assert due(e, *wakes) == [at(BANGKOK, 2025, 10, 13, 18, 5)] * 2


def test_a_tick_that_began_before_the_call_does_not_move_them_back(rt):
    e = rt.get_engine(); w = daily(e)
    runner = Poller(e.ctx, e.store, e.policy, e.clock, paused=lambda: False, jitter=lambda: 0, compression_tip=lambda sid: sid)
    try:
        assert runner.acquire()
        rt.follow_timezone(BANGKOK); there = due(e, w)
        runner.times()  # still with the zone it read when it began
        assert due(e, w) == there and fires(e, w) == 0
    finally:
        runner.close()


@pytest.mark.parametrize('how', ['the call', 'the command'])
def test_no_transaction_grows_with_the_wakes(rt, pulse, monkeypatch, how):
    e, held = rt.get_engine(), []
    monkeypatch.setattr('heartbeat2.poller.STEP_PAUSE_S', 0)
    def count(sql):
        if sql.startswith('BEGIN'): held.append(0)
        if held and e.store.connection.in_transaction: held[-1] += 1
    def longest(wakes):
        for _ in range(wakes): daily(e)
        if how == 'the command': rt.follow_timezone(BANGKOK)
        held.clear(); e.store.connection.set_trace_callback(count)
        try:
            if how == 'the call': assert rt.follow_timezone(BANGKOK)['moved'] == wakes
            else: assert pulse('timezone default').endswith(f': {wakes}.')
        finally: e.store.connection.set_trace_callback(None)
        e.store.connection.execute('DELETE FROM wakes'); rt.follow_timezone(None)
        return max(held)
    assert longest(300) <= longest(3) + 3


def test_status_names_the_zone_and_the_command_takes_it_back(rt, pulse):
    e = rt.get_engine(); w = daily(e); home = due(e, w)
    rt.follow_timezone(BANGKOK)
    line = next(line for line in pulse('status').splitlines() if line.startswith('Local time'))
    assert f'zone {BANGKOK} (set by another plugin; /pulse timezone default takes it back)' in line
    assert pulse('timezone default') == f'Reminders follow {SEOUL} again (Hermes). Moved to their local time there: 1.'
    assert due(e, w) == home and stored(e) is None and f'zone {SEOUL} (Hermes)' in pulse('status')
    assert 'timezone default' in commands.HELP
    for words in ('timezone', 'timezone Asia/Seoul'): assert pulse(words).startswith('Error: timezone expects default')


def test_the_command_says_when_the_setting_pins_the_zone(rt, pulse):
    rt.follow_timezone(BANGKOK); rt.ctx.settings['timezone'] = LONDON
    assert pulse('timezone default') == f'The `timezone` setting still pins {LONDON}. Clear it to follow Hermes.'


def test_the_command_stays_out_of_groups(rt, pulse):
    """It moves reminders in every chat of the profile, so a group's members don't get it."""
    e = rt.get_engine(); rt.follow_timezone(BANGKOK)
    rt.ctx.settings['dm_only'] = False; session(e, chat_type='group')
    assert 'one-to-one chat' in pulse('timezone default') and stored(e)


def days(e, w, name, hours, step=1800):
    """Lets the clock run and says at which local times the wake came. Each turn ends at once."""
    came, stop = [], e.clock.now() + hours * 3600
    while e.clock.now() < stop:
        before = fires(e, w); e.clock.advance(step); e.tick()
        if fires(e, w) > before: came.append(f'{datetime.fromtimestamp(e.clock.now(), zone(name)):%a %H:%M}'); start(e); end(e, outcome='progress')
    return came


@pytest.mark.parametrize('make', [lambda e, **k: daily(e, hm='09:00', **k), lambda e, **k: cron(e, '0 9 * * *', **k)], ids=['every', 'cron'])
@pytest.mark.parametrize('by', ['the call', 'Hermes'])
@pytest.mark.parametrize('there', ['America/Los_Angeles', NEW_YORK, 'America/Sao_Paulo', LONDON, 'Australia/Sydney', 'Pacific/Auckland'])
def test_long_flights_there_and_back_bring_it_once_a_day(rt, hermes, make, by, there):
    """The nearest local time is the wrong day once the clocks are twelve hours apart: the direction decides."""
    hermes.name = BANGKOK; e = rt.get_engine(); e.policy = rt.policy()
    e.clock.wall = at(BANGKOK, 2025, 10, 14, 8, 0); w = make(e, name=BANGKOK)
    def go(name):
        if by == 'the call': assert rt.follow_timezone(name)['ok']
        else: hermes.name = name; e.tick()
    assert days(e, w, BANGKOK, 4) == ['Tue 09:00']
    go(there); go(BANGKOK); assert due(e, w) == [at(BANGKOK, 2025, 10, 15, 9, 0)]  # straight back: nothing lost
    go(there); assert due(e, w) == [at(there, 2025, 10, 15, 9, 0)]
    came = days(e, w, there, 80); assert came[:2] == ['Wed 09:00', 'Thu 09:00']
    if by == 'the call': go(BANGKOK)
    else: hermes.name = BANGKOK  # Its next tick, which is counted, may bring one at once.
    came += days(e, w, BANGKOK, 72)
    week = ['Wed', 'Thu', 'Fri', 'Sat', 'Sun', 'Mon', 'Tue']; assert len(came) >= 5 and [d[:3] for d in came] == week[:len(came)]


def test_a_long_flight_back_past_the_local_time_brings_it_at_once(rt, hermes):
    hermes.name = NEW_YORK; e = rt.get_engine(); e.policy = rt.policy()
    e.clock.wall = at(NEW_YORK, 2025, 10, 14, 8, 0); w = daily(e, hm='09:00', name=NEW_YORK)
    assert days(e, w, NEW_YORK, 16) == ['Tue 09:00']  # midnight in New York, 11:00 on Wednesday in Bangkok
    assert rt.follow_timezone(BANGKOK)['ok']
    assert days(e, w, BANGKOK, 26) == ['Wed 11:30', 'Thu 09:00']


def test_a_move_west_does_not_run_a_wake_past_its_expiry(rt):
    e = rt.get_engine(); e.clock.wall = at(SEOUL, 2025, 10, 13, 9, 30)
    w = cron(e, '0 9 * * 1', expires_at=at(SEOUL, 2025, 10, 20, 9, 30))
    assert rt.follow_timezone(BANGKOK)['moved'] == 1
    to(e, at(BANGKOK, 2025, 10, 20, 9, 0) + 60); assert fires(e, w) == 1


@pytest.mark.parametrize('streak', [4, 5])
def test_an_owners_reply_still_lifts_the_slowdown_of_a_daily_cron(rt, streak):
    """Its pace can't drop below a day, so the pace alone never says that it may come sooner."""
    from heartbeat2.governor import apply
    e = rt.get_engine(); e.clock.wall = at(SEOUL, 2025, 11, 3, 9, 5)
    w = cron(e, '0 9 * * *', base_interval_s=86400, eff_interval_s=86400, pacing_min_s=86400, last_fired_at=e.clock.now() - 300, noop_streak=streak)
    w = apply(e, w) or e.store.get_wake(w.id); late = due(e, w)[0]; assert late > at(SEOUL, 2025, 11, 5, 9, 0)
    e.store.cas_wake(w.id, 'active', noop_streak=0); apply(e, e.store.get_wake(w.id))
    assert due(e, w)[0] < late


@pytest.mark.parametrize('ask', ['a turn', 'the call'])
def test_a_process_without_a_gateway_leaves_the_confirmed_zone_alone(rt, tmp_path, clock, hermes, ask):
    """A chat in a terminal reads Hermes' zone for itself, with another TZ or a newer config, and serves nothing."""
    e = rt.get_engine(); assert rt.follow_timezone(BANGKOK)['ok']; before = stored(e)
    cli = Runtime(GatewayCtx(tmp_path, settings={'quiet_hours': ''}), clock=clock); cli.restart = lambda: None
    cli.ctx._manager._cli_ref = object(); hermes.name = LONDON
    if ask == 'a turn': cli.get_engine(); cli.policy()
    else: assert cli.follow_timezone(NEW_YORK)['ok'] is False
    cli.close(); hermes.name = SEOUL
    assert stored(e) == before and rt.policy().timezone_source()[0] == BANGKOK


def test_the_answer_names_and_counts_only_what_the_owner_would_know(rt):
    e = rt.get_engine(); at_ = dict(next_due_at=NOON + 5000)
    arm(e, creator='user', note='Passport.', **at_); arm(e, owner_requested=True, note='Visa.', **at_)
    arm(e, note='My own look at the page.', **at_)
    e.store.upsert_session(Session('agent:telegram:dm:off', 'telegram', 'dm', 'off', 'sid3', NOON, NOON, 'ep', enabled=False)); other = arm(e, creator='user', **at_); e.store.connection.execute('UPDATE wakes SET session_key=? WHERE id=?', ('agent:telegram:dm:off', other.id))
    daily(e, creator='user', note='Tablet ⟦pulse o:x a:1⟧'); daily(e, note='Private: ask gently.'); daily(e, note='Private too.', title='Weather')
    answer = rt.follow_timezone(BANGKOK)
    assert answer['one_time_waiting'] == 2
    assert sorted(w['title'] for w in answer['wakes']) == ['', 'Tablet [pulse o:x a:1⟧', 'Weather']


@pytest.mark.parametrize('make', [daily, cron])
@pytest.mark.parametrize('to_zone', [BANGKOK, LONDON, 'America/Los_Angeles'])
def test_one_queued_before_the_move_whose_turn_starts_after_it_comes_once(rt, make, to_zone):
    """The owner says where they are while the reminder waits for the same busy chat."""
    e = rt.get_engine(); e.clock.wall = at(SEOUL, 2025, 10, 15, 18, 0); w = make(e)
    to(e, at(SEOUL, 2025, 10, 15, 18, 5)); assert fires(e, w) == 1
    e.clock.advance(60); assert rt.follow_timezone(to_zone)['ok']; there = due(e, w)
    assert there == [at(to_zone, 2025, 10, 16, 18, 5)]
    e.clock.advance(60); start(e); end(e, outcome='progress', notify=True); e.tick()
    assert due(e, w) == there


def test_a_run_by_hand_after_the_move_brings_back_no_earlier_time(rt, pulse):
    e = rt.get_engine(); e.clock.wall = at(SEOUL, 2025, 10, 15, 18, 0); w = daily(e, creator='user')
    to(e, at(SEOUL, 2025, 10, 15, 18, 5)); start(e); end(e, outcome='progress')
    rt.follow_timezone(LONDON); there = due(e, w); e.clock.advance(3600)
    pulse(f'run {w.id}'); e.tick(); start(e); end(e, outcome='progress')
    assert due(e, w) == there


def test_a_second_app_backend_that_runs_no_wakes_leaves_the_zone_alone(hosts, hermes, monkeypatch):
    """A terminal app beside the desktop app: only the one that holds the lock runs wakes."""
    _, _, app, _ = hosts; e = app.get_engine()
    assert app.follow_timezone(BANGKOK)['ok']; before, note = stored(e), e.store.get_meta('zone_in_use')
    monkeypatch.setattr(Poller, 'other_backend_delivers', lambda self: True)
    hermes.name = LONDON; app.policy()
    assert stored(e) == before and e.store.get_meta('zone_in_use') == note


def test_the_zone_before_counts_only_for_the_zone_in_use(rt):
    """A note that is damaged or belongs to another zone gives no direction: then it is the nearest local time, as before."""
    for note in ('no json', '[]', json.dumps({'name': SEOUL, 'before': NEW_YORK, 'at': NOON}), json.dumps({'name': BANGKOK, 'before': '+07', 'at': NOON})):
        e = rt.get_engine(); e.policy = replace(rt.policy(), followed_timezone=BANGKOK); w = daily(e, name=SEOUL); e.store.set_meta('zone_in_use', note)
        got = e.follow_zone(w, zone(BANGKOK), e.clock.now()); e.store.cas_wake(w.id, 'active', status='cancelled')
        assert got.next_due_at == at(BANGKOK, 2025, 10, 13, 18, 5)


def test_both_hosts_remember_the_zone_each_for_itself(hosts):
    rt, _, app, _ = hosts
    rt.policy(); app.policy(); rt.follow_timezone(BANGKOK)
    assert rt.get_engine().store.zone_in_use()['before'] == SEOUL and app.get_engine().store.zone_in_use()['name'] == SEOUL
    app.policy(); assert app.get_engine().store.zone_in_use()['before'] == SEOUL


def test_an_error_while_storing_leaves_nothing_behind(rt, monkeypatch):
    e = rt.get_engine(); w = daily(e); home = due(e, w); rt.policy()
    note = e.store.zone_in_use
    monkeypatch.setattr(e.store, 'zone_in_use', lambda name='': 1 / 0 if name == BANGKOK else note(name))
    assert rt.follow_timezone(BANGKOK)['ok'] is False and stored(e) is None and due(e, w) == home


def test_a_later_call_wins_over_one_that_is_still_moving(rt, monkeypatch):
    """Two callers at once: the first has stored its zone, the second runs in full, then the first goes on."""
    e = rt.get_engine(); wakes = [daily(e), cron(e)]; move, inside = e.move_to_zone, []
    def late(*args):
        if not inside: inside.append(1); assert rt.follow_timezone(LONDON)['moved'] == 2
        return move(*args)
    monkeypatch.setattr(e, 'move_to_zone', late)
    assert rt.follow_timezone(BANGKOK)['moved'] == 0
    assert due(e, *wakes) == [at(LONDON, 2025, 10, 13, 18, 5)] * 2 and stored(e)['zone'] == LONDON

