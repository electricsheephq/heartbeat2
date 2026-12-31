"""A turn of the old conversation starts after /new, and no reminder went along (#417)."""
import pytest
from types import SimpleNamespace
from heartbeat2 import commands
from heartbeat2.model import Session, Wake
from test_engine import engine
from test_417_topics import A, SOON, arm, begin, end, fire, prompt, slash_new, talk
from conftest import clock


def old_turn_after_new(e, moves, ends):
    """The reminder's prompt waits in the queue of Hermes when the owner types /new. `moves`: it goes along; otherwise /new, as a reply, cancels it."""
    w = arm(e, A, 'sid', cancel_on_reply=not moves)
    assert fire(e, SOON + 1) == 1
    old = prompt(e); slash_new(e, A, 'sid', 'new')
    assert (e.store.get_wake(w.id).status == 'active') == moves
    e.clock.advance(5); begin(e, A, 'sid', old, turn='late')
    if ends: e.clock.advance(20); end(e, 'sid', 'late')


@pytest.mark.parametrize('moves', [True, False])
def test_the_chat_stays_in_the_new_conversation(engine, moves):
    """True is the control."""
    old_turn_after_new(engine, moves, True)
    assert engine.store.get_session(A).current_session_id == 'new'


def test_a_reminder_made_now_is_not_called_moved(engine):
    old_turn_after_new(engine, False, True)
    arm(engine, A, engine.store.get_session(A).current_session_id)  # As /pulse add does.
    assert 'from the previous conversation' not in talk(engine, A, 'new')


@pytest.mark.parametrize('moves', [True, False])
def test_an_old_turn_whose_end_nobody_reports_does_not_hold_it(engine, moves):
    """Hermes throws a stale turn away and may never say how it ended. True is the control: there the chat isn't busy."""
    old_turn_after_new(engine, moves, False)
    w = arm(engine, A, engine.store.get_session(A).current_session_id, next_due_at=engine.clock.now() + 1300)  # Beyond the ten minutes between two reminders.
    for _ in range(100):
        engine.clock.advance(30); engine.tick()
        if any(w.id in c[0] for c in engine.ctx.calls): return
    pytest.fail(f'not sent {engine.clock.now() - w.next_due_at:.0f} s after its time; busy since {engine.store.get_session(A).busy_since}')


@pytest.mark.parametrize('turns', [1, 3])
def test_going_back_to_an_app_chat_after_new_keeps_its_reminders(engine, turns):
    """HeartBeat sees no message of a terminal app, so there the old conversation must not count as left: nothing could show that the owner is back."""
    e = engine; chat = 'agent:main:tui:dm:x'; now = e.clock.now()
    e.store.upsert_session(Session(chat, 'tui', 'dm', 'x', 'app', now, now, 'ep'))
    e.store.create_wake(Wake(chat, 'Old one.', 'at', platform='tui', chat_type='dm', chat_id='x', armed_session_id='app', creator='user', next_due_at=now + 9e4, expires_at=now + 9e5))
    e.intake.on_session_reset(old_session_id='app', new_session_id='app2', session_id='app2', platform='tui')
    was, e.tool.session_key_fn = e.tool.session_key_fn, lambda: chat
    try:
        for n in range(turns):
            e.clock.advance(60); e.intake.pre_llm_call(session_id='app', turn_id=f'b{n}', user_message='hello', platform='tui'); e.clock.advance(5); end(e, 'app', f'b{n}')
    finally: e.tool.session_key_fn = was
    assert e.store.get_session(chat).current_session_id == 'app'
