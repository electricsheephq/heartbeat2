"""A wake that lands while the owner is mid-conversation triages like a colleague (owner request, 17 Dec)."""
from datetime import datetime, timezone
import json
from types import SimpleNamespace

from heartbeat2.model import Wake, Occurrence, Session
from heartbeat2.poller import Poller, LIVE_THREAD_COUNTS
from heartbeat2.wake_text import render_wake, live_thread, LIVE_THREAD_S
from test_engine import engine  # noqa: F401  (fixture)

NORMAL = 'Contract: this turn is yours to act on.'
LIVE = 'Contract: the owner is in a live conversation with you'


def render(clock, wake, session, **kw):
    return render_wake(wake, Occurrence(wake.id, 't:1', attempt=1), session, clock=clock, timezone='UTC', **kw)


def at_wake(clock, **kw):
    return Wake('s', 'Send the draft to the printer.', 'at', id='w_live0001', created_at=clock.now() - 3600, **kw)


def setup(clock):
    clock.wall = datetime.fromisoformat('2026-12-17T01:00:00+00:00').timestamp()


def test_live_thread_window_and_order(clock):
    setup(clock)
    now = clock.now()
    w = Wake('s', 'n', 'at', id='w_x', created_at=now - 3600)
    assert live_thread(w, Session('s', last_human_at=now - 300), now)
    assert live_thread(w, Session('s', last_human_at=now - LIVE_THREAD_S), now)
    assert not live_thread(w, Session('s', last_human_at=now - LIVE_THREAD_S - 1), now)
    assert not live_thread(w, Session('s', last_human_at=None), now)
    assert not live_thread(w, Session('s', last_human_at=now + 60), now)
    # The owner's last message came before the last wake turn: no conversation is live.
    assert not live_thread(w, Session('s', last_human_at=now - 300, last_wake_turn_at=now - 200), now)
    assert live_thread(w, Session('s', last_human_at=now - 200, last_wake_turn_at=now - 300), now)


def test_quiet_chat_keeps_the_old_contract(clock):
    setup(clock)
    text = render(clock, at_wake(clock, creator='agent'), Session('s', last_human_at=clock.now() - 7200))
    assert NORMAL in text and LIVE not in text


def test_an_agents_own_follow_up_waits_when_in_doubt(clock):
    setup(clock)
    text = render(clock, at_wake(clock, creator='agent'), Session('s', last_human_at=clock.now() - 300), puts_left=3)
    assert LIVE in text and 'does this have to be said at this moment?' in text
    assert 'let it wait when in doubt, and drop it' in text and 'next_check: this same wake then comes back by itself' in text


def test_owner_timed_work_is_done_quietly_and_then_said_or_kept_for_later(clock):
    setup(clock)
    for wake in (at_wake(clock, creator='agent', owner_requested=True), at_wake(clock, creator='user')):
        text = render(clock, wake, Session('s', last_human_at=clock.now() - 300), puts_left=3)
        assert 'If there is work in it, do it now, quietly.' in text and 'If no later time would still be of use, say it now.' in text
        assert 'let it wait when in doubt' not in text


def test_a_wake_that_cannot_be_put_off_again_is_said_or_ended(clock):
    setup(clock)
    text = render(clock, at_wake(clock, creator='agent', owner_requested=True), Session('s', last_human_at=clock.now() - 300), puts_left=0, put_off=3)
    assert "You can't put this off: say it now in one line" in text and 'comes back by itself' not in text
    assert 'fire 4 of 4 · you put it off 3×' in text
    own = render(clock, at_wake(clock, creator='agent'), Session('s', last_human_at=clock.now() - 300), puts_left=0, put_off=3)
    assert 'end it when in doubt.' in own and 'let it wait' not in own


def test_roles_own_time_and_watchers_never_take_the_thread_over(clock):
    setup(clock)
    session = Session('s', last_human_at=clock.now() - 300)
    role = Wake('s', 'Keep the inbox triaged.', 'every', id='w_role0001', role=True, created_at=clock.now() - 3600)
    own = Wake('s', 'Own time.', 'every', id='w_own00001', trigger_json={'builtin': True, 'own_time': True}, created_at=clock.now() - 3600)
    watcher = Wake('s', 'Tell me when the build is green.', 'command', id='w_watch001', creator='agent', created_at=clock.now() - 3600)
    for wake in (role, own, watcher):
        text = render(clock, wake, session)
        assert "Don't take that thread over: do this work quietly (notify=false). Speak only if they must hear something now" in text
        assert 'arm a one-time "at" wake' in text and 'Routine results never need a message.' in text
        assert NORMAL not in text and 'Quick reminder' not in text


def test_a_missed_reminder_stays_report_only_mid_thread(clock):
    setup(clock)
    wake = at_wake(clock, creator='agent', owner_requested=True)
    text = render(clock, wake, Session('s', last_human_at=clock.now() - 300),
                  late_by_s=7200, late_window_s=3600, downtime_s=7200)
    assert 'Contract: report only.' in text and LIVE not in text


def test_counts_per_local_day_are_kept_for_14_calendar_days():
    store = {}
    fake = SimpleNamespace(store=SimpleNamespace(get_meta=store.get, set_meta=store.__setitem__),
                           clock=SimpleNamespace(now=lambda: now), policy=SimpleNamespace(resolved_timezone=lambda: 'UTC'))
    now = datetime.fromisoformat('2026-12-17T01:00:00+00:00').timestamp()
    Poller.count_live_thread(fake, True)
    Poller.count_live_thread(fake, False)
    assert json.loads(store[LIVE_THREAD_COUNTS]) == {'2026-12-17': [1, 2]}
    # Stale November days and a malformed entry for today: old days go by date, today restarts.
    store[LIVE_THREAD_COUNTS] = json.dumps({f'2026-11-{d:02d}': [0, 1] for d in range(1, 21)}
                                           | {'2026-12-04': [1, 1], '2026-12-03': [1, 1], '2026-12-17': 'bad'})
    Poller.count_live_thread(fake, False)
    assert json.loads(store[LIVE_THREAD_COUNTS]) == {'2026-12-04': [1, 1], '2026-12-17': [0, 1]}
    store[LIVE_THREAD_COUNTS] = 'not json'
    Poller.count_live_thread(fake, False)
    assert json.loads(store[LIVE_THREAD_COUNTS]) == {'2026-12-17': [0, 1]}

def test_arming_message_alone_is_not_a_live_thread(clock):
    setup(clock)
    now = clock.now()
    wake = at_wake(clock, creator='agent')
    wake = Wake(wake.session_key, wake.note, 'at', id=wake.id, creator='agent', created_at=now - 600)
    # The owner's last message armed this wake ("in 10 min check the deploy") and they have gone quiet since.
    assert not live_thread(wake, Session('s', last_human_at=now - 601), now)
    assert NORMAL in render(clock, wake, Session('s', last_human_at=now - 601))
    assert live_thread(wake, Session('s', last_human_at=now - 60), now)


def test_held_messages_report_backs_and_builtins_keep_the_old_contract(clock):
    setup(clock)
    session = Session('s', last_human_at=clock.now() - 300)
    assert NORMAL in render(clock, at_wake(clock, creator='agent'), session, message_held='quiet_hours')
    for trigger in ({'report_back': True}, {'builtin': True}):
        wake = Wake('s', 'Pass on what still matters.', 'at', id='w_rb000001', creator='agent',
                    trigger_json=trigger, created_at=clock.now() - 3600)
        assert NORMAL in render(clock, wake, session) and LIVE not in render(clock, wake, session)


def test_owner_asked_watcher_reports_in_the_flow(clock):
    setup(clock)
    watcher = Wake('s', 'Tell me when the build is green.', 'command', id='w_watch002', creator='user',
                   created_at=clock.now() - 3600)
    text = render(clock, watcher, Session('s', last_human_at=clock.now() - 300))
    assert "Don't take that thread over" not in text
    assert 'does this have to be said at this moment?' in text and 'say it now in one short line, kindly placed' in text
    assert 'let it wait' not in text and 'this same wake' not in text and 'not waiting for this' not in text


def test_only_an_accepted_first_attempt_is_counted(engine):
    from test_engine import arm, pending
    e = engine
    w = arm(e, 'every')
    e.ctx.accept = False
    e.dispatch(pending(e, w))
    assert e.store.get_meta(LIVE_THREAD_COUNTS) is None
    e.ctx.accept = True
    w2 = arm(e, 'every')
    e.dispatch(pending(e, w2))
    assert sum(total for _, total in json.loads(e.store.get_meta(LIVE_THREAD_COUNTS)).values()) == 1



def test_count_retention_uses_local_calendar_days_across_dst():
    from zoneinfo import ZoneInfo
    store = {}
    now = datetime(2026, 11, 2, 23, 30, tzinfo=ZoneInfo('America/New_York')).timestamp()
    fake = SimpleNamespace(store=SimpleNamespace(get_meta=store.get, set_meta=store.__setitem__),
                           clock=SimpleNamespace(now=lambda: now),
                           policy=SimpleNamespace(resolved_timezone=lambda: 'America/New_York'))
    store[LIVE_THREAD_COUNTS] = json.dumps({'2026-10-19': [0, 1], '2026-10-20': [0, 1], '2026-10-21': [0, 1]})
    Poller.count_live_thread(fake, True)
    # 13 calendar days before 2 Nov is 20 Oct, though the clocks went back on 1 Nov.
    assert sorted(json.loads(store[LIVE_THREAD_COUNTS])) == ['2026-10-20', '2026-10-21', '2026-11-02']



def test_a_broken_count_never_undoes_an_accepted_turn(engine):
    from test_engine import arm, pending
    e = engine
    day = datetime.fromtimestamp(e.clock.now(), timezone.utc).date().isoformat()
    e.store.set_meta(LIVE_THREAD_COUNTS, '{"%s": [Infinity, 1]}' % day)
    w = arm(e, 'every')
    o = pending(e, w)
    e.dispatch(o)
    assert e.store.get_occurrence(w.id, o.dedupe_key).state in {'claimed', 'started'}
    assert len(e.ctx.calls) == 1
    # The malformed entry is replaced, so later counts that day work again.
    live, total = json.loads(e.store.get_meta(LIVE_THREAD_COUNTS))[day]
    assert type(live) is int and live in (0, 1) and total == 1
    e.count_live_thread(False)
    assert json.loads(e.store.get_meta(LIVE_THREAD_COUNTS))[day] == [live, 2]


def test_a_late_reminder_is_not_told_to_wait_any_longer(clock):
    setup(clock)
    text = render(clock, at_wake(clock, creator='agent', owner_requested=True), Session('s', last_human_at=clock.now() - 300), puts_left=3,
                  late_by_s=1800, late_window_s=3600, downtime_s=1800)
    assert 'deliver it now and say it is late' in text and "don't let it wait any longer" in text and 'comes back by itself' not in text


def test_the_agents_own_watcher_waits_with_a_new_wake_and_says_it_if_refused(clock):
    setup(clock)
    own = Wake('s', 'Look at the build.', 'every', id='w_every001', creator='agent', created_at=clock.now() - 3600)
    text = render(clock, own, Session('s', last_human_at=clock.now() - 300))
    assert 'not waiting' not in text and 'If your note says they asked for this, say it now in one short line.' in text and 'If it is refused or only proposed, say it now.' in text
