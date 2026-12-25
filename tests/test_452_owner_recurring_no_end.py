"""A recurring reminder the owner set runs until they stop it; every 30 days it asks whether it is still wanted (#452)."""
from dataclasses import replace
from types import SimpleNamespace as N

import pytest

from heartbeat2 import commands, delivery, governor
from heartbeat2.poller import STILL_WANTED_S
from test_408_later import close, respond
from test_engine import KEY, admit, arm, engine, session, start  # noqa: F401
from test_v0113 import owner_turn

DAY = 86400
ASK = 'whether they still want this reminder'


@pytest.fixture(autouse=True)
def chat(monkeypatch):
    monkeypatch.setattr(commands, 'session_env', lambda n: KEY if n == 'HERMES_SESSION_KEY' else '')


def pulse(e, words):
    out = commands.handle(words, N(get_engine=lambda: e)); assert 'Error' not in out, out
    return out


def upgraded(e):
    """HeartBeat starts on this version with what an older one left behind."""
    e.process_start = True; e.reconcile()


def add(e, text='every 1d at 09:00 Take the tablet.'):
    e.policy = replace(e.policy, quiet_hours='', timezone='UTC', wake_spacing_minutes=0)
    session(e, busy_since=None, busy_epoch=None)
    out = pulse(e, f'add {text}')
    return e.store.list_wakes()[-1], out


def run(e, w, answer=None, reply=True):
    """The reminder's next turn, delivered; the owner writes afterwards, so nothing counts as ignored."""
    e.clock.advance(max(1, e.store.get_wake(w.id).next_due_at - e.clock.now() + 1)); n = len(e.ctx.calls)
    e.tick(); assert len(e.ctx.calls) == n + 1, e.store.get_wake(w.id)
    start(e); respond(e, **{'outcome': 'progress', 'notify': True, 'summary': 'Time for the tablet.', **(answer or {})}); close(e)
    if reply: e.clock.advance(60); admit(e, mid=f'm{n}', text='ok')
    session(e, busy_since=None, busy_epoch=None)
    return e.ctx.calls[-1][0]


def test_it_has_no_end_and_says_so(engine):
    w, out = add(engine)
    assert w.expires_at is None and 'Runs until you stop it.' in out and 'Expires' not in out and 'expires' not in out
    for _ in range(100): run(engine, w)
    assert engine.store.get_wake(w.id).status == 'active'


def test_every_30_days_it_asks_once(engine):
    w, _ = add(engine)
    asked = [day for day in range(1, 95) if ASK in run(engine, w)]
    assert len(asked) == 3 and asked[0] in {30, 31} and all(29 <= b - a <= 31 for a, b in zip(asked, asked[1:]))


def test_a_question_that_did_not_get_out_is_asked_again(engine):
    w, _ = add(engine); engine.clock.advance(STILL_WANTED_S)
    assert ASK in run(engine, w, {'outcome': 'done', 'notify': False, 'summary': 'Already taken.'})
    assert ASK in run(engine, w) and ASK not in run(engine, w)


def test_no_answer_means_it_goes_on(engine):
    w, _ = add(engine); engine.clock.advance(STILL_WANTED_S)
    assert ASK in run(engine, w, reply=False)
    assert engine.store.get_wake(w.id).status == 'active' and ASK not in run(engine, w)


def test_a_clear_no_in_the_owners_turn_ends_it(engine):
    w, _ = add(engine); engine.clock.advance(STILL_WANTED_S); assert f'pulse(action="cancel", id="{w.id}")' in run(engine, w)
    admit(engine, mid='no', text='No, stop it.')
    engine.intake.pre_llm_call(session_id='sid', turn_id='own', user_message='No, stop it.', platform='telegram')
    assert engine.tool.handle({'action': 'cancel', 'id': w.id}, session_id='sid').get('ok')
    assert engine.store.get_wake(w.id).status == 'cancelled'


def test_an_end_somebody_chose_counts(engine):
    w, _ = add(engine)
    end = engine.clock.now() + 40 * DAY
    engine.store.cas_wake(w.id, 'active', expires_at=end)
    asked = [ASK in run(engine, w) for _ in range(38)]
    assert engine.store.get_wake(w.id).expires_at == end and not any(asked)
    engine.clock.advance(3 * DAY); engine.tick()
    assert engine.store.get_wake(w.id).status == 'expired'


@pytest.mark.parametrize('state', ['active', 'paused', 'paused for 10d', 'orphaned'])
def test_the_date_an_older_version_gave_it_goes_away(engine, state):
    w, _ = add(engine); engine.store.cas_wake(w.id, 'active', expires_at=w.created_at + 14 * DAY)
    engine.clock.advance(5 * DAY)
    if state.startswith('paused'): pulse(engine, f'pause {w.id}' + state[6:])
    if state == 'orphaned': engine.store.cas_wake(w.id, 'active', status='orphaned', status_reason='session_reset')
    engine.clock.advance(11 * DAY if state != 'orphaned' else DAY); upgraded(engine); engine.tick()
    assert engine.store.get_wake(w.id).expires_at is None
    if state == 'paused': pulse(engine, f'resume {w.id}')
    if state != 'orphaned': assert engine.store.get_wake(w.id).status == 'active'


def test_only_an_old_recurring_one_of_the_owners_loses_its_date(engine):
    session(engine, busy_since=None, busy_epoch=None)
    ids = [arm(engine, creator=c, kind=k, trigger_json=t).id for c, k, t in (('agent', 'every', {'every': '1d'}), ('user', 'at', {}))]
    for i in ids: engine.store.cas_wake(i, 'active', expires_at=engine.store.get_wake(i).created_at + 14 * DAY)
    upgraded(engine)
    assert all(engine.store.get_wake(i).expires_at for i in ids)


@pytest.mark.parametrize('text', ['in 10d Call mum.', 'when silent 24h Ask how the trip went.'])
@pytest.mark.parametrize('age', [0, 9])
@pytest.mark.parametrize('asked', [True, False])
def test_only_the_owners_word_makes_another_one_endless(engine, asked, age, text):
    w, _ = add(engine, text); engine.clock.advance(age * DAY); owner_turn(engine)
    out = engine.tool.handle({'action': 'update', 'id': w.id, 'trigger': {'kind': 'every', 'every': '1d'}, 'owner_asked': asked}, session_id='sid')
    now = engine.store.get_wake(w.id); assert out.get('ok') and now.kind == 'every', out
    assert ('Runs until you stop it.' in str(out)) == asked and ('Expires' in str(out)) == (not asked)
    upgraded(engine)
    assert engine.store.get_wake(w.id).expires_at == (None if asked else w.expires_at)


def test_the_owner_can_make_a_one_time_one_a_rare_one(engine):
    w, _ = add(engine, 'in 2h Change the water filter.'); owner_turn(engine)
    out = engine.tool.handle({'action': 'update', 'id': w.id, 'trigger': {'kind': 'every', 'every': '30d'}, 'owner_asked': True}, session_id='sid')
    assert out.get('ok') and engine.store.get_wake(w.id).expires_at is None, out


def test_one_without_any_date_gets_an_end_unless_the_owner_asked(engine):
    w, _ = add(engine, 'in 2h Call mum.'); engine.store.cas_wake(w.id, 'active', expires_at=None); owner_turn(engine)
    out = engine.tool.handle({'action': 'update', 'id': w.id, 'trigger': {'kind': 'every', 'every': '1d'}}, session_id='sid')
    assert out.get('ok') and engine.store.get_wake(w.id).expires_at, out


@pytest.mark.parametrize('trigger', [{'kind': 'at', 'at': 'in 2h'}, {'kind': 'file', 'path': '/x/y.log', 'pattern': 'FAILED'}])
def test_an_old_one_cannot_become_a_limited_one_and_says_what_to_do(engine, trigger):
    w, _ = add(engine); engine.clock.advance(20 * DAY); owner_turn(engine)
    out = engine.tool.handle({'action': 'update', 'id': w.id, 'trigger': trigger}, session_id='sid')
    assert out['error'] == 'too_old' and f'cancel {w.id}' in out['detail'] and engine.store.get_wake(w.id).status == 'active'


@pytest.mark.parametrize('until', [{'expires': 'in 40d'}, {'max_fires': 60}])
def test_an_end_the_owner_asks_for_leaves_it_theirs(engine, until):
    w, _ = add(engine, 'every 30m Drink water.'); owner_turn(engine)
    out = engine.tool.handle({'action': 'update', 'id': w.id, 'until': until, 'owner_asked': True}, session_id='sid')
    now = engine.store.get_wake(w.id); assert out.get('ok'), out
    assert not now.agent_edited and now.eff_interval_s == 1800 and 'Runs until you stop it.' not in str(out)
    engine.store.cas_wake(w.id, 'active', next_due_at=engine.clock.now() + STILL_WANTED_S)
    assert ASK not in run(engine, w)


def test_three_more_times_is_counted_from_now(engine):
    w, _ = add(engine)
    for _ in range(5): run(engine, w)
    owner_turn(engine)
    ask = lambda n: engine.tool.handle({'action': 'update', 'id': w.id, 'until': {'max_fires': n}, 'owner_asked': True}, session_id='sid')
    out = ask(3); assert out['error'] == 'already_run' and 'set max_fires to 8' in out['detail'] and engine.store.get_wake(w.id).max_fires is None
    assert ask(8).get('ok')
    for _ in range(3): run(engine, w)
    engine.clock.advance(2 * DAY); engine.tick()
    assert engine.store.get_wake(w.id).status != 'active' and engine.store.get_wake(w.id).fires == 8


@pytest.mark.parametrize('kind, limit', [('at', 1), ('every', 3)])
def test_the_agents_own_count_is_not_questioned(engine, kind, limit):
    session(engine, busy_since=None, busy_epoch=None); owner_turn(engine)
    w = arm(engine, creator='agent', kind=kind, max_fires=limit, next_due_at=engine.clock.now() + 3600)
    engine.store.cas_wake(w.id, 'active', fires=limit)
    out = engine.tool.handle({'action': 'update', 'id': w.id, 'note': 'New note', 'until': {'max_fires': limit}}, session_id='sid')
    assert out.get('ok') and engine.store.get_wake(w.id).note == 'New note', out


def test_the_owners_unchanged_count_is_not_questioned(engine):
    w, _ = add(engine); owner_turn(engine); engine.store.cas_wake(w.id, 'active', fires=3, max_fires=3)
    assert engine.tool.handle({'action': 'update', 'id': w.id, 'title': 'Tablet', 'until': {'max_fires': 3}}, session_id='sid').get('ok')


def test_an_end_set_in_chat_ends_it_on_that_day(engine):
    w, _ = add(engine); owner_turn(engine)
    assert engine.tool.handle({'action': 'update', 'id': w.id, 'until': {'expires': 'in 5d'}, 'owner_asked': True}, session_id='sid').get('ok')
    end = engine.store.get_wake(w.id).expires_at; upgraded(engine)
    while engine.store.get_wake(w.id).next_due_at < end: run(engine, w)
    engine.clock.advance(DAY); engine.tick()
    assert engine.store.get_wake(w.id).status == 'expired' and engine.store.get_wake(w.id).fires in {4, 5}


def test_a_chosen_end_wins_when_a_one_time_one_becomes_recurring(engine):
    w, _ = add(engine, 'in 2h Call mum.'); owner_turn(engine)
    out = engine.tool.handle({'action': 'update', 'id': w.id, 'trigger': {'kind': 'every', 'every': '1d'}, 'until': {'expires': 'in 20d'},
                              'owner_asked': True}, session_id='sid')
    assert out.get('ok') and engine.store.get_wake(w.id).expires_at == engine.clock.now() + 20 * DAY, out


def test_an_end_the_agent_sets_by_itself_makes_it_the_agents(engine):
    w, _ = add(engine); owner_turn(engine)
    assert engine.tool.handle({'action': 'update', 'id': w.id, 'until': {'expires': 'in 40d'}}, session_id='sid').get('ok')
    assert engine.store.get_wake(w.id).agent_edited


def test_an_end_years_away_shows_its_year(engine):
    w, _ = add(engine); owner_turn(engine)
    out = engine.tool.handle({'action': 'update', 'id': w.id, 'until': {'expires': 'in 3000d'}, 'owner_asked': True}, session_id='sid')
    assert ' 2034.' in str(out) or ' 2033.' in str(out), out


def test_the_question_says_when_to_stop_and_only_then(engine):
    w, _ = add(engine); engine.clock.advance(STILL_WANTED_S); text = run(engine, w)
    assert 'No answer means it goes on.' in text and 'Only if they clearly say no, in a later message' in text


def test_its_own_turn_cannot_cancel_it(engine):
    w, _ = add(engine); engine.clock.advance(max(1, w.next_due_at - engine.clock.now() + 1)); engine.tick(); start(engine)
    assert engine.tool.handle({'action': 'cancel', 'id': w.id, 'owner_asked': True}, session_id='sid').get('error')
    assert engine.store.get_wake(w.id).status == 'active'


def test_a_held_message_is_no_place_for_the_question(engine):
    w, _ = add(engine); engine.clock.advance(STILL_WANTED_S)
    assert engine.asks_still_wanted(w) and not engine.asks_still_wanted(w, 'daily_message_cap')


def test_the_old_date_follows_the_setting(engine):
    w, _ = add(engine); engine.policy = replace(engine.policy, max_lifetime_days=30)
    engine.store.cas_wake(w.id, 'active', expires_at=w.created_at + 30 * DAY); upgraded(engine)
    assert engine.store.get_wake(w.id).expires_at is None


def test_after_a_silence_keeps_its_lifetime(engine):
    w, out = add(engine, 'when silent 24h Ask how the trip went.')
    assert w.expires_at and 'Runs until you stop it.' not in out


def test_a_question_the_platform_refused_is_asked_again(engine, monkeypatch):
    w, _ = add(engine); engine.clock.advance(STILL_WANTED_S); assert ASK in run(engine, w)
    o = [x for x in engine.store.list_occurrences(w.id) if x.state == 'done'][-1]
    monkeypatch.setattr(delivery.fallback, 'queue_refusal', lambda *a: None)
    monkeypatch.setattr(delivery, '_ambiguous', lambda *a: False)
    delivery._settle(engine, (None, w.id, o.dedupe_key, KEY, o.ended_at, 1), ('ob', 'failed', 'blocked'), engine.clock.now())
    assert not engine.store.get_occurrence(w.id, o.dedupe_key).delivered and ASK in run(engine, w)


def test_one_that_comes_every_45_days_is_not_asked_about_each_time(engine):
    w, _ = add(engine, 'every 45d at 09:00 Change the filter.')
    asked = [ASK in run(engine, w) for _ in range(6)]
    assert not asked[0] and 2 <= sum(asked) <= 3


def test_the_question_does_not_use_up_the_hint_how_to_stop(engine):
    w, _ = add(engine); engine.policy = replace(engine.policy, stop_hint='once'); engine.clock.advance(STILL_WANTED_S)
    first, second = run(engine, w), run(engine, w)
    assert ASK in first and 'stop checking in' not in first and 'stop checking in' in second


def test_two_weeks_said_right_after_setting_it_count(engine):
    w, _ = add(engine); engine.clock.advance(20); end = engine.clock.now() + 14 * DAY
    engine.store.cas_wake(w.id, 'active', expires_at=end); upgraded(engine); engine.tick()
    assert engine.store.get_wake(w.id).expires_at == end


@pytest.mark.parametrize('answer', ['resume', 'keep', 'slow'])
def test_a_pause_does_not_bring_a_date_back(engine, answer):
    w, _ = add(engine)
    pulse(engine, f'pause {w.id}') if answer == 'resume' else governor.pause(engine, w, 'ignored')
    pulse(engine, f'{answer} {w.id}')
    assert engine.store.get_wake(w.id).status == 'active'
    assert engine.store.get_wake(w.id).expires_at is None


@pytest.mark.parametrize('kind', [dict(creator='agent', kind='every', trigger_json={'every': '1d'}), dict(creator='user', kind='at')])
def test_the_agents_own_and_one_time_ones_still_end(engine, kind):
    session(engine, busy_since=None, busy_epoch=None)
    w = arm(engine, **kind); w = engine.policy.clamp(replace(w, expires_at=None)).wake
    assert w.expires_at is not None
