"""No reply is not a no: a recurring reminder the owner set goes on, and says so once (#427)."""
from dataclasses import replace

import pytest

from heartbeat2 import delivery, governor
from test_452_owner_recurring_no_end import ASK, DAY, add, chat, pulse  # noqa: F401
from test_408_later import close, respond
from test_engine import KEY, admit, arm, engine, session, start  # noqa: F401
from test_v0113 import owner_turn

GOES_ON = 'add half a sentence that you keep reminding them until they say stop'


def say(e, w, reply=False, **answer):
    """Its next turn, and whether it was told to say that it goes on. Without a reply the reply window passes."""
    e.clock.advance(max(1, e.store.get_wake(w.id).next_due_at - e.clock.now() + 1)); n = len(e.ctx.calls)
    e.tick(); assert len(e.ctx.calls) == n + 1, e.store.get_wake(w.id)
    start(e); respond(e, **{'outcome': 'progress', 'notify': True, 'summary': 'Time for the tablet.', **answer}); close(e)
    if reply: e.clock.advance(60); admit(e, mid=f'm{n}', text='ok')
    e.clock.advance(6.5 * 3600); e.tick(); session(e, busy_since=None, busy_epoch=None)
    return GOES_ON in e.ctx.calls[-1][0]


@pytest.mark.parametrize('answer', [{}, {'outcome': 'no_change'}], ids=['progress', 'no_change'])
def test_forty_days_without_a_reply(engine, answer):
    w, _ = add(engine); first = w.next_due_at
    said = [say(engine, w, **answer) for _ in range(40)]
    got = engine.store.get_wake(w.id)
    assert got.status == 'active' and got.fires == 40 and got.next_due_at == first + 40 * DAY  # no day left out
    assert [n for n, x in enumerate(said, 1) if x] == [4]


def test_after_a_reply_it_counts_again(engine):
    w, _ = add(engine)
    said = [say(engine, w, reply=n % 6 == 0) for n in range(1, 41)]
    asked = [n for n, x in enumerate(said, 1) if x]
    assert asked[0] == 4 and len(asked) == 2 and asked[1] - 4 >= 30  # a new silence, but not in every one


@pytest.mark.parametrize('end', [dict(expires_at=10**10), dict(max_fires=9)])
def test_one_with_an_end_does_not_promise_to_go_on(engine, end):
    w, _ = add(engine); engine.store.cas_wake(w.id, 'active', **end)
    assert not any(say(engine, w) for _ in range(6))


@pytest.mark.parametrize('asked', [True, False])
def test_a_new_text_after_a_long_silence_does_not_stop_it(engine, asked):
    w, _ = add(engine)
    for _ in range(15): say(engine, w)
    owner_turn(engine)
    assert engine.tool.handle({'action': 'update', 'id': w.id, 'note': 'Take two tablets.', 'owner_asked': asked}, session_id='sid').get('ok')
    session(engine, busy_since=None, busy_epoch=None)
    for _ in range(2): say(engine, w); assert engine.store.get_wake(w.id).status == 'active'


def test_the_setting_says_after_how_many(engine):
    w, _ = add(engine); engine.policy = replace(engine.policy, ignored_pause_after=5)
    assert [say(engine, w) for _ in range(7)] == [False] * 5 + [True, False]


def test_a_line_that_did_not_get_out_comes_with_the_next_one(engine, monkeypatch):
    w, _ = add(engine)
    for _ in range(3): say(engine, w)
    assert say(engine, w, notify=False, summary='') and say(engine, w)
    o = [x for x in engine.store.list_occurrences(w.id) if x.state == 'done'][-1]
    monkeypatch.setattr(delivery.fallback, 'queue_refusal', lambda *a: None); monkeypatch.setattr(delivery, '_ambiguous', lambda *a: False)
    delivery._settle(engine, (None, w.id, o.dedupe_key, KEY, o.ended_at, 1), ('ob', 'failed', 'blocked'), engine.clock.now())
    assert say(engine, w) and not say(engine, w)


def test_the_monthly_question_goes_first(engine):
    w, _ = add(engine)
    for _ in range(3): say(engine, w)
    engine.clock.advance(30 * DAY)
    assert not say(engine, w) and ASK in engine.ctx.calls[-1][0] and say(engine, w)


def test_settled_six_times_still_pauses_a_frequent_one(engine):
    w, _ = add(engine, 'every 30m Call the bank.')
    for _ in range(6):
        engine.clock.advance(1801); engine.tick(); start(engine); respond(engine, outcome='done', notify=False, summary='Called.'); close(engine)
        session(engine, busy_since=None, busy_epoch=None)
    assert engine.store.get_wake(w.id).status_reason == 'governor:noop'


def test_one_the_agent_changed_and_its_own_still_pause(engine):
    w, _ = add(engine); owner_turn(engine)
    assert engine.tool.handle({'action': 'update', 'id': w.id, 'note': 'Ask about the day.'}, session_id='sid').get('ok')
    own = arm(engine, creator='agent', kind='every', trigger_json={'every': '1d'})
    for x in (engine.store.get_wake(w.id), own):
        assert not governor.stays_unanswered(x) and governor.pause_rule(engine, replace(x, ignored_streak=3)) == 'ignored'


def test_the_daily_limit_still_holds(engine):
    w, _ = add(engine, 'every 2h Drink water.'); engine.policy = replace(engine.policy, max_messages_per_day=2)
    for _ in range(12): engine.clock.advance(7201); before = len(engine.ctx.calls); engine.tick(); \
        len(engine.ctx.calls) > before and (start(engine), respond(engine, outcome='progress', notify=True, summary='Water!'), close(engine))
    assert engine.store.get_wake(w.id).status == 'active' and engine.store.get_wake(w.id).gated_skips


def test_only_a_message_that_went_out_counts_as_useful(engine):
    w, _ = add(engine)
    for _ in range(6): assert engine.store.get_wake(w.id).status == 'active'; say_nothing(engine, w)
    assert engine.store.get_wake(w.id).status_reason == 'governor:noop'


def say_nothing(e, w):
    e.clock.advance(max(1, e.store.get_wake(w.id).next_due_at - e.clock.now() + 1)); e.tick(); start(e)
    respond(e, outcome='no_change', notify=False, summary=''); close(e); session(e, busy_since=None, busy_epoch=None)


def test_made_a_watcher_after_a_long_silence_it_starts_afresh(engine):
    w, _ = add(engine)
    for _ in range(6): say(engine, w)
    pulse(engine, f'watch {w.id}'); owner_turn(engine)
    out = engine.tool.handle({'action': 'update', 'id': w.id, 'trigger': {'kind': 'file', 'path': '/x/y.log'}}, session_id='sid')
    got = engine.store.get_wake(w.id); assert out.get('ok') and not got.agent_edited and got.kind == 'file', out
    assert got.ignored_streak == 0 and governor.pause_rule(engine, got) is None


def test_errors_still_pause_it(engine):
    w, _ = add(engine)
    assert governor.pause_rule(engine, replace(w, error_streak=engine.policy.error_pause_after)) == 'error'


def test_the_line_says_when_to_stop_and_names_the_reminder(engine):
    w, _ = add(engine)
    for _ in range(4): say(engine, w)
    text = engine.ctx.calls[-1][0]
    assert f'pulse(action="cancel", id="{w.id}")' in text and 'Only if they clearly say so, in a later message' in text and 'name the reminder' in text


def test_after_a_silence_still_pauses(engine):
    w, _ = add(engine, 'when silent 24h Ask how the trip went.')
    assert not governor.stays_unanswered(w) and governor.pause_rule(engine, replace(w, ignored_streak=3)) == 'ignored'


def test_a_held_message_is_no_place_for_it(engine):
    w, _ = add(engine); w = replace(w, ignored_streak=3)
    assert engine.says_it_keeps_on(w) and not engine.says_it_keeps_on(w, 'daily_message_cap')
