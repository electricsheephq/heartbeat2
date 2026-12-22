"""Stall recovery restarts the scheduler once per stall, profile-wide, and tells the owner once (#385)."""
import pytest

from heartbeat2.intake import GOAL_PREFIXES, STALLED
from heartbeat2.model import Session
from heartbeat2.poller import StallRestarts
from test_engine import KEY, admit, engine

GOAL = GOAL_PREFIXES[0] + '\nGoal: ship the release'
OTHER = 'agent:telegram:dm:other'
POLLER_LATE = 'Some wakes were late / scheduler was stalled.'


def stall(e):
    e.store.set_meta('last_tick_at', str(e.clock.now() - 200))
    e.store.set_meta('last_tick_monotonic', str(e.clock.monotonic() - 200))
    restarts = []
    e.restart = lambda: restarts.append(True)
    return restarts


def goal_turn(e, sid='sid', turn_id='goal'):
    result = e.intake.pre_llm_call(session_id=sid, turn_id=turn_id, user_message=GOAL, platform='telegram',
                                   conversation_history=[{'role': 'user', 'content': GOAL}])
    e.intake.on_session_end(session_id=sid, turn_id=turn_id, completed=True)
    return (result or {}).get('context', '')


def owner_turn(e, mid='back', text="I'm back."):
    admit(e, mid=mid, text=text)
    result = e.intake.pre_llm_call(session_id='sid', turn_id=mid, user_message=text, platform='telegram',
                                   conversation_history=[{'role': 'user', 'content': text,
                                                          'platform_message_id': mid}])
    e.intake.on_session_end(session_id='sid', turn_id=mid, completed=True)
    return (result or {}).get('context', '')


def in_chat(e, key, sid):
    e.store.upsert_session(Session(key, 'telegram', 'dm', key.rsplit(':', 1)[1], sid, e.clock.now(),
                                   e.clock.now(), 'episode'))
    e.tool.session_key_fn = lambda: key


def test_two_chats_during_one_stall_restart_the_scheduler_once(engine):
    e = engine
    restarts = stall(e)
    assert 'scheduler was stalled' in owner_turn(e, mid='h1', text='hello')
    in_chat(e, OTHER, 'sid2')
    e.store.set_meta('human_context:' + OTHER, '1')   # the other chat's owner wrote too
    goal_turn(e, sid='sid2')
    assert restarts == [True]
    in_chat(e, KEY, 'sid')
    owner_turn(e, mid='h2', text='hello again')
    assert restarts == [True]


def test_a_goal_turn_with_no_owner_context_restarts_a_stalled_scheduler(engine):
    e = engine
    restarts = stall(e)
    assert not e.store.get_meta('human_context:' + KEY)
    assert 'stalled' not in goal_turn(e)
    assert restarts == [True]


@pytest.mark.parametrize('poller_noticed', [False, True], ids=['stall_only', 'poller_also_noticed'])
def test_the_owners_later_turn_shows_exactly_one_stall_line(engine, poller_noticed):
    e = engine
    admit(e, mid='early', text='hi')                    # owner context is pending while the goal turn runs
    restarts = stall(e)
    goal_turn(e)
    assert restarts == [True]
    if poller_noticed:                                  # the restarted thread found its wakes late
        e.notice(KEY, POLLER_LATE)
    context = owner_turn(e)
    assert context.count('scheduler was stalled') == 1
    assert 'stalled' not in owner_turn(e, mid='later', text='and again')


def test_the_owner_hears_of_the_stall_after_many_other_notices(engine):
    e = engine
    admit(e, mid='early', text='hi')
    stall(e)
    goal_turn(e)
    for i in range(25):
        e.notice(KEY, f'Other notice {i}.')
    context = owner_turn(e)
    assert context.count(STALLED) == 1
    assert 'Other notice 24.' in context
    assert 'stalled' not in owner_turn(e, mid='later', text='and again')


def test_a_healthy_scheduler_is_never_restarted(engine):
    e = engine
    e.store.set_meta('last_tick_at', str(e.clock.now() - 5))
    e.store.set_meta('last_tick_monotonic', str(e.clock.monotonic() - 5))
    restarts = []
    e.restart = lambda: restarts.append(True)
    goal_turn(e)
    context = owner_turn(e)
    in_chat(e, OTHER, 'sid2')
    goal_turn(e, sid='sid2')
    assert restarts == []
    assert 'stalled' not in context


def test_a_restart_that_never_ticks_is_tried_again_after_ten_minutes(engine):
    # Review: with one profile-wide stamp, a failed restart must not leave the scheduler stalled for good.
    e = engine
    restarts = stall(e)
    goal_turn(e, turn_id='g1')
    assert restarts == [True]
    e.clock.advance(300)
    e.store.set_meta('last_tick_monotonic', str(e.clock.monotonic() - 500))  # still stalled, same last tick
    goal_turn(e, turn_id='g2')
    assert restarts == [True]                    # too soon to try again
    e.clock.advance(301)
    e.store.set_meta('last_tick_monotonic', str(e.clock.monotonic() - 800))
    goal_turn(e, turn_id='g3')
    assert restarts == [True, True]


def test_the_restart_limit_belongs_to_the_process_not_the_shared_database(engine):
    # Review: an idle process that shares the profile's database must not hold back the live process's restart.
    e = engine
    restarts = stall(e)
    goal_turn(e, turn_id='g1')
    assert restarts == [True] and not e.store.get_meta('stall_restart_tick')
    e.stall_restarts = StallRestarts()  # another process: its own limit, same database
    goal_turn(e, turn_id='g2')
    assert restarts == [True, True]


def test_a_turn_during_the_replacements_first_tick_does_not_restart_it(engine):
    # Review: the replacement writes last_tick_at when its first tick starts; until that tick completes, needs_restart()
    # still holds. A turn in that window must neither restart the healthy replacement nor tell the owner again.
    e = engine
    restarts = stall(e)
    assert owner_turn(e, mid='h1', text='hello').count(STALLED) == 1
    assert restarts == [True]
    e.clock.advance(30)
    e.store.set_meta('last_tick_at', str(e.clock.now()))   # the replacement's tick has started, not completed
    assert e.needs_restart()
    goal_turn(e, turn_id='g1')
    assert restarts == [True]
    assert 'stalled' not in owner_turn(e, mid='h2', text='hello again')
    assert restarts == [True]


def healthy(e):
    e.store.set_meta('last_tick_at', str(e.clock.now() - 5))
    e.store.set_meta('last_tick_monotonic', str(e.clock.monotonic() - 5))


def test_the_pollers_late_notice_after_the_stall_line_is_not_shown_again_within_the_hour(engine):
    # Review: the restarted thread finds its wakes late and queues LATE after the owner already saw STALLED.
    e = engine
    stall(e)
    assert owner_turn(e, mid='h1', text='hello').count(STALLED) == 1
    healthy(e)
    e.notice(KEY, POLLER_LATE)
    context = owner_turn(e, mid='h2', text='hello again')
    assert 'stalled' not in context and POLLER_LATE not in context
    e.clock.advance(3601)
    healthy(e)
    e.notice(KEY, POLLER_LATE)
    assert POLLER_LATE in owner_turn(e, mid='h3', text='an hour later')


@pytest.mark.parametrize('root_stamp', [False, True], ids=['root_unstamped', 'root_stamped_by_an_older_stall'])
def test_a_folded_chat_that_was_told_is_not_told_again_at_its_root(engine, root_stamp):
    # Review: a compaction fold must carry the child's dedup stamps, or the root repeats the notice during the same stall.
    e = engine
    restarts = stall(e)
    root, child = 'agent:desktop:dm:root', 'agent:desktop:dm:child'
    for key, sid in ((root, 'root-sid'), (child, 'child-sid')):
        e.store.upsert_session(Session(key, 'desktop', 'dm', key.rsplit(':', 1)[1], sid, e.clock.now(),
                                       e.clock.now(), 'episode'))
    if root_stamp:
        e.store.set_meta('stall_notice:' + root, str(e.clock.now() - 90000))
    last_tick = e.store.get_meta('last_tick_at')
    e.store.set_meta('stall_notice:' + child, last_tick)         # the child saw this stall
    e.store.set_meta('stall_shown:' + child, str(e.clock.now()))  # and its owner was told
    assert e.store.fold_chat(root, [child]) == {child}
    e.tool.session_key_fn = lambda: root
    goal_turn(e, sid='root-sid')
    assert restarts == [True]
    assert not e.store.get_meta('stall_pending:' + root)


def test_a_second_stall_inside_the_quiet_hour_is_announced_once_the_hour_is_over(engine):
    # Review: a stall seen while the owner was just told must not be stamped as told, or it is never announced.
    e = engine
    stall(e)
    assert STALLED in owner_turn(e, mid='m1')                # first stall, shown
    e.clock.advance(900)
    e.store.set_meta('last_tick_at', str(e.clock.now() - 200))       # a second stall, new frozen tick
    e.store.set_meta('last_tick_monotonic', str(e.clock.monotonic() - 200))
    assert STALLED not in owner_turn(e, mid='m2')            # inside the hour: not announced again
    e.clock.advance(3000)                                    # past the hour; the same stall still lasts
    e.store.set_meta('last_tick_monotonic', str(e.clock.monotonic() - 3200))
    goal_turn(e, turn_id='g-late')
    assert STALLED in owner_turn(e, mid='m3')


def test_every_engine_view_of_a_runtime_shares_one_restart_record(tmp_path, clock):
    # Review: a serving-state switch can hand hooks a second engine view; it must see the first view's restart.
    from heartbeat2.registration import Runtime
    from test_engine import GatewayCtx
    rt = Runtime(GatewayCtx(tmp_path / 'p'), clock=clock)
    try:
        first = rt.get_engine()
        rt._engine = None  # the next call builds a fresh view, as a serving-state switch does
        second = rt.get_engine()
        assert first is not second
        assert first.stall_restarts is rt.stall_restarts is second.stall_restarts
    finally:
        rt.close()


def test_a_fold_keeps_the_newer_stall_stamps(engine):
    # Review: a stale root stamp must not win over the child's newer one.
    e = engine
    root, child = 'agent:desktop:dm:root', 'agent:desktop:dm:child'
    for key, sid in ((root, 'root-sid'), (child, 'child-sid')):
        e.store.upsert_session(Session(key, 'desktop', 'dm', key.rsplit(':', 1)[1], sid, e.clock.now(),
                                       e.clock.now(), 'episode'))
    now = e.clock.now()
    e.store.set_meta('stall_notice:' + root, str(now - 90000)); e.store.set_meta('stall_shown:' + root, str(now - 90000))
    e.store.set_meta('stall_notice:' + child, str(now - 60)); e.store.set_meta('stall_shown:' + child, str(now))
    assert e.store.fold_chat(root, [child]) == {child}
    assert e.store.get_meta('stall_notice:' + root) == str(now - 60)
    assert e.store.get_meta('stall_shown:' + root) == str(now)
    e.store.set_meta('stall_shown:' + child, str(now - 99999))  # an older child stamp never replaces the root's
    e.store.upsert_session(Session(child, 'desktop', 'dm', 'child', 'child-sid', now, now, 'episode'))
    e.store.fold_chat(root, [child])
    assert e.store.get_meta('stall_shown:' + root) == str(now)


def test_a_fold_that_joins_a_pending_notice_with_a_shown_one_tells_the_owner_once(engine):
    # Review (CodeRabbit, Codex): the child's pending flag survives the fold beside the root's recent display record.
    e = engine
    stall(e)
    root, child = 'agent:desktop:dm:root', 'agent:desktop:dm:child'
    for key, sid in ((root, 'root-sid'), (child, 'child-sid')):
        e.store.upsert_session(Session(key, 'desktop', 'dm', key.rsplit(':', 1)[1], sid, e.clock.now(),
                                       e.clock.now(), 'episode'))
    last_tick = e.store.get_meta('last_tick_at')
    e.store.set_meta('stall_notice:' + child, last_tick); e.store.set_meta('stall_pending:' + child, '1')
    e.store.set_meta('stall_notice:' + root, last_tick); e.store.set_meta('stall_shown:' + root, str(e.clock.now()))
    assert e.store.fold_chat(root, [child]) == {child}
    assert e.store.get_meta('stall_pending:' + root) == '1'  # the fold keeps the flag
    in_chat(e, root, 'sid')
    assert STALLED not in owner_turn(e, mid='after-fold')  # inside the hour after the owner was told: not again
    assert e.store.get_meta('stall_pending:' + root) == '1'  # it waits: the folded stall may be a different one
    e.clock.advance(3601)
    assert STALLED in owner_turn(e, mid='after-hour')       # after the hour it is shown, once
    assert STALLED not in owner_turn(e, mid='later')
