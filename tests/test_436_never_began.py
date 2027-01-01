"""A wake whose turn Hermes never began is named, whichever way it failed (#436, #442)."""
from dataclasses import replace
import json

import pytest

from test_engine import KEY, admit, arm, engine, pending, session


@pytest.fixture
def e(engine):
    engine.policy = replace(engine.policy, quiet_hours='', timezone='UTC', max_unanswered=99, wake_spacing_minutes=0)
    session(engine, busy_since=None, busy_epoch=None)
    return engine


def notices(e):
    return json.loads(e.store.get_meta('notice:' + KEY) or '[]')


def refused(e, times=5):
    e.ctx.inject_message = lambda *a, **k: False
    for _ in range(times): e.tick(); e.clock.advance(901)


def unconfirmed(e):
    """Hermes takes the message and never begins the turn."""
    for _ in range(4): e.tick(); e.clock.advance(601)


def reminder(e, note='Take the tablet.', **kw):
    kw = {'creator': 'user', **kw}
    return arm(e, 'at', note=note, trigger_json={'at': e.clock.now()}, next_due_at=e.clock.now(), **kw)


@pytest.mark.parametrize('fail, why', [(refused, 'Hermes refused it five times'),
                                       (unconfirmed, 'Hermes did not confirm its turn after three attempts')])
@pytest.mark.parametrize('creator', ['user', 'agent'])
def test_a_one_time_wake_that_never_began_is_named_once(e, fail, why, creator):
    w = reminder(e, creator=creator); fail(e)
    assert e.store.get_wake(w.id).status == 'failed'
    line, = notices(e)
    asked = ' the owner asked for' if creator == 'user' else ''
    assert line.startswith(f'A one-time wake ({w.id}){asked}, due ') and f'never began: {why}, and it will not run again: "Take the tablet."' in line
    assert line.endswith('Tell the owner.' if creator == 'user' else 'Tell the owner if it still matters.')
    for _ in range(3): e.tick(); e.clock.advance(901)
    assert notices(e) == [line]


def test_four_refusals_say_nothing(e):
    reminder(e); refused(e, 4); assert not notices(e)


def test_the_agent_hears_it_with_the_owners_next_message(e):
    w = reminder(e); refused(e)
    admit(e, mid='m1'); told = e.intake.pre_llm_call(session_id='sid', turn_id='m1', user_message='hello', platform='telegram')
    assert f'({w.id})' in told['context'] and 'never began' in told['context']


def test_a_repeating_wake_refused_for_a_while_is_not_named(e):
    arm(e, 'every', next_due_at=e.clock.now()); refused(e); assert not notices(e)


def test_a_repeating_wake_hermes_does_not_confirm_is_named_once(e):
    w = arm(e, 'every', note='Check the mail.', next_due_at=e.clock.now())
    for _ in range(8): e.tick(); e.clock.advance(3601)
    line, = notices(e)
    assert line.startswith(f'A run of a repeating wake ({w.id}) never began: ') and '"Check the mail."' in line


def test_two_of_them_are_two_lines(e):
    a, b = reminder(e, 'Call.'), reminder(e, 'Tea.'); refused(e, 12)
    assert [w.id in ' '.join(notices(e)) for w in (a, b)] == [True, True] and len(notices(e)) == 2


def test_nothing_is_said_in_a_chat_the_owner_turned_off(e):
    reminder(e); refused(e, 4)
    s = e.store.get_session(KEY); assert e.store.cas_session(KEY, {'enabled': s.enabled}, enabled=False)
    refused(e, 3); assert not notices(e)


def test_nothing_is_said_when_the_chat_was_turned_off_after_hermes_took_the_wake(e):
    w = reminder(e)
    for _ in range(3): e.tick(); e.clock.advance(601)
    assert e.store.list_occurrences(w.id)[-1].attempt == 3
    assert e.store.cas_session(KEY, {'enabled': True}, enabled=False)
    e.acks(); assert e.store.list_occurrences(w.id)[-1].error == 'ack_timeout' and not notices(e)


def test_a_refused_watcher_alert_is_named(e):
    w = arm(e, 'file', note='Tell me when the report is there.', owner_requested=True)
    pending(e, w, 'r:1'); e.ctx.inject_message = lambda *a, **k: False
    for _ in range(5): e.dispatch(e.store.get_occurrence(w.id, 'r:1')); e.clock.advance(901)
    line, = notices(e)
    assert line.startswith(f'A run of a watcher ({w.id})') and 'refused it five times: "Tell me when the report is there."' in line


def test_many_of_the_agents_own_become_one_count_and_the_owners_are_all_named(e):
    for n in range(8): e.never_began(reminder(e, f'Mine {n}.', creator='agent'), None)
    for n in range(8): e.never_began(reminder(e, f'Theirs {n}.'), None)
    told = notices(e)
    assert sum('"Mine ' in line for line in told) == 5 and '3 more wake(s) never got their turn; pulse list shows them.' in told
    assert sum('"Theirs ' in line for line in told) == 8


@pytest.mark.parametrize('creator, via, lines', [('user', 'plugin:chat', 0), ('user', '', 1), ('agent', 'plugin:chat', 1)])
def test_the_app_names_only_what_it_has_no_failure_notice_for(e, creator, via, lines):
    e.policy = replace(e.policy, notify_via=via)
    w = reminder(e, creator=creator); e.store.set_meta('host:' + KEY, 'backend'); e.store.backend = True
    e.never_began(w, None)
    assert len(notices(e)) == lines


@pytest.mark.parametrize('trigger', [{'report_back': True}, {'keep_warm': True}, {'own_time': True}])
def test_heartbeats_own_wakes_are_not_named(e, trigger):
    """They come again by themselves: the report-back with the next held result, the others on their own rhythm."""
    w = arm(e, 'at' if 'report_back' in trigger else 'every', trigger_json={'builtin': True, 'at': e.clock.now(), 'every': '1h', **trigger})
    e.never_began(w, None); assert not notices(e)


def test_a_role_and_a_silence_check_are_named_for_what_they_are(e):
    role, silent = arm(e, 'every', role='Gardener'), arm(e, 'owner_silent', trigger_json={'after': '3h'})
    e.never_began(role, None); e.never_began(silent, None)
    assert notices(e)[0].startswith(f'A run of a role ({role.id}) never began') and notices(e)[1].startswith(f'A run of a silence check ({silent.id}) never began')


def test_a_refused_silence_check_is_named(e):
    """It has no second run while the owner stays silent."""
    session(e, episode_id='e1', last_human_at=e.clock.now() - 4 * 3600)
    w = arm(e, 'owner_silent', trigger_json={'after': '3h'}, note='Ask how the exam went.')
    refused(e, 8); assert [o.state for o in e.store.list_occurrences(w.id)] == ['dead']
    line, = notices(e); assert line.startswith(f'A run of a silence check ({w.id}) never began') and '"Ask how the exam went."' in line
