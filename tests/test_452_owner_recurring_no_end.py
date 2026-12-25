"""A recurring reminder the owner set runs until they stop it; every 30 days it asks whether it is still wanted (#452)."""
from dataclasses import replace
from types import SimpleNamespace as N

import pytest

from heartbeat2 import commands, governor
from heartbeat2.poller import STILL_WANTED_S
from test_408_later import close, respond
from test_engine import KEY, admit, arm, engine, session, start  # noqa: F401

DAY = 86400
ASK = 'whether they still want this reminder'


@pytest.fixture(autouse=True)
def chat(monkeypatch):
    monkeypatch.setattr(commands, 'session_env', lambda n: KEY if n == 'HERMES_SESSION_KEY' else '')


def pulse(e, words):
    out = commands.handle(words, N(get_engine=lambda: e)); assert 'Error' not in out, out
    return out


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


def test_the_date_an_older_version_gave_it_goes_away(engine):
    w, _ = add(engine); engine.store.cas_wake(w.id, 'active', expires_at=w.created_at + 14 * DAY)
    engine.clock.advance(15 * DAY); engine.tick()
    assert engine.store.get_wake(w.id).status == 'active' and engine.store.get_wake(w.id).expires_at is None


def test_two_weeks_said_right_after_setting_it_count(engine):
    w, _ = add(engine); engine.clock.advance(20); end = engine.clock.now() + 14 * DAY
    engine.store.cas_wake(w.id, 'active', expires_at=end); engine.tick()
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
