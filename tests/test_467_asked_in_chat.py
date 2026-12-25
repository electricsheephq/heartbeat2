"""A recurring reminder the owner asked for in chat lasts like one set with /pulse add (#467)."""
from dataclasses import replace
from datetime import datetime, timezone

import pytest

from heartbeat2 import governor, policy
from heartbeat2.policy import asked_in_chat
from test_408_later import close, respond
from test_452_owner_recurring_no_end import ASK, DAY, chat, pulse  # noqa: F401
from test_427_silence_is_not_a_no import say
from test_engine import KEY, admit, arm, engine, session, start  # noqa: F401
from test_v0113 import owner_turn

DAILY = {'kind': 'every', 'every': '1d'}
UNTIL = 'Runs until you stop it.'


def ask(e, asked=True, trigger=DAILY, **args):
    owner_turn(e)
    out = e.tool.handle({'action': 'create', 'note': 'Remind them of the tablet.', 'trigger': trigger, 'owner_asked': asked, **args}, session_id='sid')
    assert out.get('ok'), out
    session(e, busy_since=None, busy_epoch=None)
    return e.store.get_wake(out['wake']['id']), out


def change(e, w, **args):
    owner_turn(e); out = e.tool.handle({'action': 'update', 'id': w.id, **args}, session_id='sid')
    session(e, busy_since=None, busy_epoch=None)
    return e.store.get_wake(w.id), out


def silent(e, w, **answer):
    """One turn as the agent answers it, and nothing from the owner."""
    e.clock.advance(max(1, e.store.get_wake(w.id).next_due_at - e.clock.now() + 1)); e.tick(); start(e)
    respond(e, **answer); close(e); e.clock.advance(6.5 * 3600); e.tick(); session(e, busy_since=None, busy_epoch=None)
    return e.store.list_occurrences(w.id)[-1]


@pytest.mark.parametrize('trigger', [DAILY, {'kind': 'cron', 'cron': '0 9 * * *'}], ids=['every', 'cron'])
def test_it_has_no_end_and_says_so(engine, trigger):
    w, out = ask(engine, trigger=trigger)
    assert w.creator == 'agent' and w.owner_requested and w.expires_at is None and UNTIL in out['receipt']
    assert 'not muted or capped' not in out['receipt'] and 'owner_asked_ignored' not in out


@pytest.mark.parametrize('args', [dict(asked=False), dict(role=True), dict(trigger={'kind': 'self'}), dict(babysit=True, trigger={'kind': 'every', 'every': '10m'})],
                         ids=['own idea', 'role', 'self-paced', 'babysit'])
def test_nothing_else_becomes_the_owners(engine, args):
    w, out = ask(engine, **args)
    assert not asked_in_chat(w) and (w.role or w.expires_at is not None) and UNTIL not in out['receipt']
    assert ('owner_asked_ignored' in out) == args.get('asked', True)


def test_the_claim_counts_only_in_the_owners_turn(engine):
    owner_turn(engine); engine.intake.owner_turns.pop('sid')
    out = engine.tool.handle({'action': 'create', 'note': 'n', 'trigger': DAILY, 'owner_asked': True}, session_id='sid')
    assert out['owner_asked_ignored'] == 'not_owner_turn' and not out['wake']['owner_requested'] and out['wake']['expires_at']


def test_not_from_a_wake_of_its_own(engine):
    w = arm(engine, 'at'); engine.clock.advance(61); engine.tick(); start(engine)
    out = engine.tool.handle({'action': 'create', 'note': 'n', 'trigger': DAILY, 'owner_asked': True}, session_id='sid')
    assert not (out.get('wake') or {}).get('owner_requested'), out


def test_forty_days_without_a_reply(engine):
    w, _ = ask(engine); first = w.next_due_at
    said = [say(engine, w) for _ in range(40)]
    got = engine.store.get_wake(w.id)
    assert got.status == 'active' and got.fires == 40 and 0 <= got.next_due_at - (first + 40 * DAY) < 60  # no day left out
    assert [n for n, x in enumerate(said, 1) if x] == [4]
    assert all(o.delivered for o in engine.store.list_occurrences(w.id) if o.state == 'done')


def test_an_own_idea_still_goes_quiet(engine):
    w, _ = ask(engine, asked=False)
    for _ in range(5): silent(engine, w, outcome='progress', notify=True, summary='News.')
    assert engine.store.get_wake(w.id).status != 'active' or not engine.store.list_occurrences(w.id)[-1].delivered


def test_the_same_words_every_day_are_all_said(engine):
    w, _ = ask(engine, trigger={'kind': 'every', 'every': '8h'})
    for _ in range(4): assert silent(engine, w, outcome='progress', notify=True, summary='Tablet.').delivered


def test_settled_this_time_does_not_end_it(engine):
    w, _ = ask(engine)
    for _ in range(8): silent(engine, w, outcome='done', notify=False, summary='Taken already.')
    assert engine.store.get_wake(w.id).status == 'active'


def test_it_runs_while_the_owner_is_away(engine):
    w, _ = ask(engine); mine, _ = ask(engine, asked=False)
    assert not policy.sleeps(w) and policy.sleeps(mine)


def test_the_agent_cannot_end_it_from_its_wake(engine):
    w, _ = ask(engine); engine.clock.advance(w.next_due_at - engine.clock.now() + 1); engine.tick(); start(engine)
    for action in ({'action': 'cancel'}, {'action': 'pause'}, {'action': 'update', 'note': 'x'}):
        assert engine.tool.handle({**action, 'id': w.id}, session_id='sid')['error'] == 'owner_item'


@pytest.mark.parametrize('args', [dict(note='Two tablets.'), dict(trigger={'kind': 'every', 'every': '2d'}), dict(until={'max_fires': 9}), dict(urgent=True)],
                         ids=['text', 'time', 'end', 'urgent'])
def test_what_the_owner_asks_to_change_leaves_it_theirs(engine, args):
    w, _ = ask(engine); got, out = change(engine, w, owner_asked=True, **args)
    assert out.get('ok') and policy.owner_recurring(got) and got.expires_at is None and governor.stays_unanswered(got) and 'owner_asked_ignored' not in out


def test_what_the_agent_changes_by_itself_makes_it_the_agents_but_never_ends_it(engine):
    w, _ = ask(engine); got, out = change(engine, w, note='And drink water.')
    assert out.get('ok') and got.agent_edited and got.expires_at is None and not policy.owner_recurring(got) and policy.only_owner_ends(got)
    assert not governor.stays_unanswered(got)


def test_a_new_text_for_one_set_with_pulse_add(engine):
    pulse(engine, 'add every 1d Take the tablet'); w, = engine.store.list_wakes(KEY)
    assert not change(engine, w, note='Take two tablets.', owner_asked=True)[0].agent_edited
    assert change(engine, w, note='Take three tablets.')[0].agent_edited


def test_an_idea_of_its_own_is_not_made_the_owners_later(engine):
    w, _ = ask(engine, asked=False)
    got, out = change(engine, w, note='Every day, as you said.', owner_asked=True)
    assert not got.owner_requested and got.expires_at is not None and not engine.store.get_meta('asked_by:' + w.id)
    assert out['owner_asked_ignored'] == 'set_by_you' and f'cancel {w.id}' in out['detail']


def test_a_one_time_reminder_they_asked_for_can_become_a_daily_one(engine):
    w, _ = ask(engine, trigger={'kind': 'at', 'at': 'in 2h'})
    got, out = change(engine, w, trigger=DAILY, owner_asked=True)
    assert asked_in_chat(got) and got.expires_at is None and UNTIL in out['receipt'] and engine.store.get_meta('asked_by:' + w.id)
    w, _ = ask(engine, trigger={'kind': 'at', 'at': 'in 2h'})
    got, _ = change(engine, w, trigger=DAILY)
    assert not got.owner_requested and got.expires_at == w.expires_at


@pytest.mark.parametrize('days', [5, 20])
def test_self_paced_again_it_has_an_end(engine, days):
    w, _ = ask(engine); engine.clock.advance(days * DAY)
    got, out = change(engine, w, trigger={'kind': 'self'}, owner_asked=True)
    if days > 14: assert out['error'] == 'too_old' and asked_in_chat(got)
    else: assert out.get('ok') and not got.owner_requested and got.expires_at is not None


def test_an_end_the_owner_named_survives_a_restart(engine):
    w, out = ask(engine, until={'expires': 'in 14d'}); assert w.expires_at and UNTIL not in out['receipt']
    engine.reconcile(); assert engine.store.get_wake(w.id).expires_at == w.expires_at


def test_the_list_names_the_message(engine):
    owner_turn(engine); mid = engine.intake.owner_messages.get('sid'); w, _ = ask(engine); own, _ = ask(engine, asked=False)
    lines = {x.split()[0]: x for x in pulse(engine, 'list').splitlines() if x.startswith('w_')}
    assert ' · you asked ' in lines[w.id] and f'(message {mid})' in lines[w.id] and 'you asked' not in lines[own.id]
    assert 'you asked in chat' in pulse(engine, 'why ' + w.id)


@pytest.mark.parametrize('stored', ['', 'x', '[1, null]'])
def test_the_list_without_a_message(engine, stored):
    w, _ = ask(engine); engine.store.set_meta('asked_by:' + w.id, stored)
    assert ' · you asked' in pulse(engine, 'list') and '(message' not in pulse(engine, 'list')


def test_a_long_receipt_keeps_that_line(engine):
    engine.policy = replace(engine.policy, quiet_hours='22:00-08:00', wake_spacing_minutes=30, timezone='America/Argentina/Buenos_Aires')
    w, out = ask(engine, trigger={'kind': 'cron', 'cron': '0 23 * * *'})
    assert UNTIL in out['receipt'], out['receipt']


def test_in_quiet_hours_its_message_waits_and_is_not_lost(engine):
    """One that comes every two hours: at a time of day named for once a day it would come (#475)."""
    engine.policy = replace(engine.policy, quiet_hours='22:00-08:00', timezone='UTC')
    engine.clock.wall = datetime(2025, 10, 12, 23, tzinfo=timezone.utc).timestamp()
    w, out = ask(engine, trigger={'kind': 'cron', 'cron': '0 */2 * * *'}); assert 'Quiet hours hold its messages until' in out['receipt']
    engine.clock.advance(w.next_due_at - engine.clock.now() + 1); engine.tick(); start(engine)
    respond(engine, outcome='progress', notify=True, summary='Time for the tablet.'); close(engine)
    o, = [o for o in engine.store.list_occurrences(w.id) if o.state == 'done']; assert not o.delivered
    engine.clock.advance(9 * 3600); admit(engine, mid='m9', text='morning')
    told = engine.intake.pre_llm_call(session_id='sid', turn_id='t9', user_message='morning', platform='telegram')
    assert 'Time for the tablet.' in str(told)


def test_an_hourly_one_does_not_pause_itself_at_night(engine):
    engine.policy = replace(engine.policy, quiet_hours='22:00-08:00', timezone='UTC')
    w, _ = ask(engine, trigger={'kind': 'every', 'every': '1h'}); runs = 0
    for _ in range(30):
        engine.clock.advance(max(1, engine.store.get_wake(w.id).next_due_at - engine.clock.now() + 1)); n = len(engine.ctx.calls); engine.tick()
        if len(engine.ctx.calls) == n: continue
        start(engine); respond(engine, outcome='done', notify=True, summary='Stretch.'); close(engine); runs += 1
        session(engine, busy_since=None, busy_epoch=None)
    done = [o for o in engine.store.list_occurrences(w.id) if o.state == 'done']
    assert engine.store.get_wake(w.id).status == 'active' and runs > 20 and sum(not o.delivered for o in done) > 6


def test_a_run_the_daily_turns_leave_out_is_named(engine):
    w, _ = ask(engine); own, _ = ask(engine, asked=False)
    for x in (w, own): governor.limit_skipped(engine, x, 'daily_model_cap')
    assert "the owner's reminder" in governor.limit_notice(engine, w) and not governor.limit_notice(engine, own)


def test_a_run_the_spending_limit_skips_is_named(engine):
    w, _ = ask(engine); engine.policy = replace(engine.policy, daily_cost_limit_usd=2.0)
    engine.clock.advance(w.next_due_at - engine.clock.now() + 1)
    engine.store.add_agent_spend(engine.store.get_wake(ask(engine, asked=False)[0].id), 'x', engine.policy.resolved_timezone(), 2_500_000, 0)
    n = len(engine.ctx.calls); engine.tick(); assert len(engine.ctx.calls) == n
    assert '2.0 dollars for turns the agent started (daily_cost_limit_usd) was used up' in governor.limit_notice(engine, w)


def test_a_closed_app_window_and_a_lost_answer_treat_it_as_the_owners(engine):
    from heartbeat2.notifier import _accepted_notice_eligible
    w, _ = ask(engine); own, _ = ask(engine, asked=False)
    assert _accepted_notice_eligible(w) and not _accepted_notice_eligible(own)
    for x, says in ((w, True), (own, False)):
        engine.store.set_meta('notice:' + KEY, ''); o = engine.store.add_occurrence(x.id, 't:1')
        engine.name_unanswered(engine.store.get_wake(x.id), engine.store.list_occurrences(x.id)[-1])
        assert ('the owner asked for' in engine.store.get_meta('notice:' + KEY)) is says


def test_roles_and_babysitting_never_count(engine):
    w, _ = ask(engine); assert asked_in_chat(w) and not asked_in_chat(replace(w, babysit=True)) and not asked_in_chat(replace(w, role=True))


def test_its_costs_stay_the_agents(engine):
    w, _ = ask(engine)
    assert not policy.owner_class(w) and not policy.is_owner(w)


def test_its_wake_says_that_the_owner_asked(engine):
    texts = []
    for asked in (True, False):
        w, _ = ask(engine, asked=asked); engine.clock.advance(w.next_due_at - engine.clock.now() + 1)
        session(engine, last_human_at=engine.clock.now() - 60); engine.tick()  # in the middle of a chat
        texts.append(engine.ctx.calls[-1][0]); start(engine); respond(engine, outcome='no_change', notify=False, summary=''); close(engine)
        engine.store.cas_wake(w.id, 'active', status='cancelled'); session(engine, busy_since=None, busy_epoch=None)
    assert "you at the owner's request" in texts[0] and "you at the owner's request" not in texts[1]
    told = 'They asked to be told and this wake can\'t be put off'
    assert told in texts[0] and told not in texts[1]


def test_the_tool_text_asks_for_the_line():
    from heartbeat2.tool import SCHEMA
    assert 'a recurring one runs until they stop it: tell them so in one line' in SCHEMA['description']
