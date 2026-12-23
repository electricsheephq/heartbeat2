"""Resuming wakes orphaned at a session boundary: the owner's /pulse resume, and the agent only for a false boundary."""
import json

import pytest

from test_engine import engine, arm, start, KEY
from test_commands import runtime
from test_u10 import admitted
from heartbeat2 import commands
from heartbeat2.model import Wake


@pytest.fixture(autouse=True)
def temporary_hermes_home(tmp_path, monkeypatch):
    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    # As in a group, or any chat its platform can't call one-to-one: there reminders don't move along (#417).
    monkeypatch.setattr('heartbeat2.intake.is_direct_chat', lambda *a: False)


def reset(e):
    """The gateway's /new: the chat moves from sid to sid2 and wakes armed in sid are orphaned."""
    e.intake.on_session_reset(old_session_id='sid', new_session_id='sid2')
    assert e.store.get_session(KEY).current_session_id == 'sid2'


def turns(e):
    """The occurrences injected so far; an unanswered injection is retried under the same occurrence."""
    return sorted({call[0].split(' a:')[0] for call in e.ctx.calls})


def orphan(e, w, reason='session_switched'):
    """A boundary that turned out false: the chat's live conversation is still the one the wake was armed in."""
    assert e.store.cas_wake(w.id, w.status, status='orphaned', status_reason=reason)
    e.store.set_meta('orphaned_from:' + w.id, w.status)  # as intake records it
    return e.store.get_wake(w.id)


def test_owner_resumes_one_orphan(runtime):
    e = runtime.get_engine()
    due = e.clock.now() + 3600
    w = arm(e, next_due_at=due)
    reset(e)
    assert (e.store.get_wake(w.id).status, e.store.get_wake(w.id).status_reason) == ('orphaned', 'session_reset')
    out = commands.handle(f'resume {w.id}', runtime)
    assert not out.startswith('Error'), out
    back = e.store.get_wake(w.id)
    assert (back.status, back.status_reason, back.armed_session_id, back.next_due_at) == ('active', 'resumed', 'sid2', due)
    e.clock.advance(3601); e.tick()
    assert len(e.ctx.calls) == 1


def test_owner_resumes_all_orphans_in_bulk(runtime):
    e = runtime.get_engine()
    a = arm(e, next_due_at=e.clock.now() + 3600)
    b = arm(e, 'every', next_due_at=e.clock.now() + 3600)
    paused = arm(e, 'every', status='paused', status_reason='command', next_due_at=None, armed_session_id='sid2')
    replied = arm(e, next_due_at=e.clock.now() + 3600)
    reset(e)
    # Orphaned too, but not by a session boundary: bulk leaves it out.
    assert e.store.cas_wake(replied.id, 'orphaned', status_reason='owner_replied')
    out = commands.handle('resume orphaned', runtime)
    listed = {line.split()[0] for line in out.splitlines() if line.startswith('w_')}
    assert listed == {a.id, b.id}, out
    for w in (a, b):
        assert (e.store.get_wake(w.id).status, e.store.get_wake(w.id).armed_session_id) == ('active', 'sid2')
    assert e.store.get_wake(paused.id).status == 'paused' and e.store.get_wake(replied.id).status == 'orphaned'


def owner_turn(e, sid, mid):
    admitted(e, mid)
    e.intake.pre_llm_call(session_id=sid, turn_id=mid, user_message='hi', platform='telegram')
    e.intake.on_session_end(session_id=sid, turn_id=mid, completed=True)


def test_agent_resumes_only_when_armed_in_the_live_conversation(engine):
    e = engine
    e.acquire()
    w = arm(e, 'every', next_due_at=e.clock.now() + 3600)
    owner_turn(e, 'sid2', 'owner-1')  # the chat moved on: a real switch
    assert (e.store.get_wake(w.id).status, e.store.get_wake(w.id).status_reason) == ('orphaned', 'session_switched')
    assert e.tool.orphan_record(e.store.get_wake(w.id))[0] == 'active'
    refused = e.tool.handle({'action': 'resume', 'id': w.id}, session_id='sid2')
    assert refused['error'] == 'not_resumable' and f'/pulse resume {w.id}' in refused['detail']
    bulk = e.tool.handle({'action': 'resume', 'id': 'orphaned'}, session_id='sid2')
    assert [item['id'] for item in bulk['results']] == [w.id] and bulk['results'][0]['error'] == 'not_resumable'
    assert e.store.get_wake(w.id).status == 'orphaned'
    # The chat came back to the conversation the wake was armed in: the boundary was false.
    owner_turn(e, 'sid', 'owner-2')
    assert e.store.get_session(KEY).current_session_id == 'sid' and e.store.get_wake(w.id).status == 'orphaned'
    result = e.tool.handle({'action': 'resume', 'id': w.id}, session_id='sid')
    assert result['ok'] and result['armed'], result
    back = e.store.get_wake(w.id)
    assert (back.status, back.status_reason, back.armed_session_id) == ('active', 'resumed', 'sid')
    assert e.store.get_meta('orphaned_from:' + w.id) is None


def test_agent_cannot_resume_a_wake_paused_before_the_switch(runtime):
    e = runtime.get_engine()
    e.acquire()
    w = arm(e, 'every', status='paused', status_reason='command', next_due_at=e.clock.now() + 3600)
    owner_turn(e, 'sid2', 'owner-1')
    owner_turn(e, 'sid', 'owner-2')  # back in the conversation it was armed in
    assert e.store.get_wake(w.id).status == 'orphaned' and e.tool.orphan_record(e.store.get_wake(w.id))[0] == 'paused'
    result = e.tool.handle({'action': 'resume', 'id': w.id}, session_id='sid')
    assert result['error'] == 'needs_owner' and f'/pulse resume {w.id}' in result['detail']
    assert e.store.get_wake(w.id).status == 'orphaned'
    # The owner's resume means resume, as for a paused wake.
    assert not commands.handle(f'resume {w.id}', runtime).startswith('Error')
    assert e.store.get_wake(w.id).status == 'active' and e.store.get_meta('orphaned_from:' + w.id) is None


def test_agent_cannot_resume_a_legacy_orphan_without_a_record(runtime):
    e = runtime.get_engine()
    w = arm(e, 'every', creator='user', next_due_at=e.clock.now() + 3600)
    assert e.store.cas_wake(w.id, 'active', status='orphaned', status_reason='session_switched')  # before this version
    assert e.store.get_session(KEY).current_session_id == e.store.get_wake(w.id).armed_session_id == 'sid'
    result = e.tool.handle({'action': 'resume', 'id': w.id}, session_id='sid')
    assert result['error'] == 'not_resumable' and f'/pulse resume {w.id}' in result['detail']
    assert not commands.handle(f'resume {w.id}', runtime).startswith('Error')
    assert e.store.get_wake(w.id).status == 'active'


def test_owner_resume_of_a_proposal_returns_it_to_proposed(runtime):
    e = runtime.get_engine()
    w = arm(e, status='proposed', next_due_at=e.clock.now() + 3600)
    reset(e)
    assert e.tool.orphan_record(e.store.get_wake(w.id))[0] == 'proposed'
    out = commands.handle(f'resume {w.id}', runtime)
    assert not out.startswith('Error') and f'/pulse ok {w.id}' in out, out
    back = e.store.get_wake(w.id)
    assert (back.status, back.armed_session_id) == ('proposed', 'sid2')
    assert e.store.get_meta('orphaned_from:' + w.id) is None
    e.clock.advance(3601); e.tick()
    assert not e.ctx.calls  # nothing runs until the owner approves it
    assert not commands.handle(f'ok {w.id}', runtime).startswith('Error')
    assert e.store.get_wake(w.id).status == 'active'


@pytest.mark.parametrize('kind', ['at', 'every'])
def test_resumed_wake_runs_its_turn_in_the_new_conversation(runtime, kind):
    e = runtime.get_engine()
    e.acquire()
    w = arm(e, kind, creator='user', next_due_at=e.clock.now() + 3600)
    reset(e)
    assert not commands.handle(f'resume {w.id}', runtime).startswith('Error')
    e.clock.advance(3601); e.tick()
    assert len(e.ctx.calls) == 1
    start(e, sid='sid2')
    assert e.tool.handle(dict(action='respond', outcome='no_change', notify=False, summary='same'), session_id='sid2')['ok']
    e.intake.on_session_end(session_id='sid2', turn_id='turn', completed=True)
    assert [o.state for o in e.store.list_occurrences(w.id)] == ['done']
    owner_turn(e, 'sid2', 'owner-1')
    assert e.store.get_wake(w.id).status == ('done' if kind == 'at' else 'active')


def test_orphan_whose_lifetime_ran_out_is_skipped(runtime):
    e = runtime.get_engine()
    gone = arm(e, 'every', next_due_at=e.clock.now() + 3600, expires_at=e.clock.now() + 2 * 86400, armed_session_id='sid')
    ok = arm(e, 'every', next_due_at=e.clock.now() + 3600, armed_session_id='sid')
    for w in (gone, ok):
        orphan(e, w)
    e.clock.advance(3 * 86400)
    bulk = e.tool.handle({'action': 'resume', 'id': 'orphaned'}, session_id='sid')
    assert {item.get('id') or item['wake']['id']: 'error' in item for item in bulk['results']} == {gone.id: True, ok.id: False}
    assert e.store.get_wake(ok.id).status == 'active'
    assert f'{gone.id}: skipped' in commands.handle('resume orphaned', runtime)
    assert e.store.get_wake(gone.id).status == 'orphaned'


def test_other_chat_is_refused(runtime):
    e = runtime.get_engine()
    other = e.store.create_wake(Wake('agent:telegram:dm:other', 'n', 'at', next_due_at=e.clock.now() + 3600,
                                     armed_session_id='sid', status='orphaned', status_reason='session_switched'))
    assert e.tool.handle({'action': 'resume', 'id': other.id}, session_id='sid')['error'] == 'wrong_session'
    assert 'unknown item' in commands.handle(f'resume {other.id}', runtime)
    assert other.id not in commands.handle('resume orphaned', runtime)
    assert e.store.get_wake(other.id).status == 'orphaned'
    # Control: the same orphan in this chat resumes.
    mine = orphan(e, arm(e, next_due_at=e.clock.now() + 3600))
    assert e.tool.handle({'action': 'resume', 'id': mine.id}, session_id='sid')['ok']


@pytest.mark.parametrize('status,reason', [('orphaned', 'owner_replied'), ('cancelled', 'owner_replied'),
                                           ('orphaned', 'session_end')])
def test_other_reasons_are_refused(runtime, status, reason):
    e = runtime.get_engine()
    w = arm(e, next_due_at=e.clock.now() + 3600)
    assert e.store.cas_wake(w.id, 'active', status=status, status_reason=reason)
    result = e.tool.handle({'action': 'resume', 'id': w.id}, session_id='sid')
    assert result['error'] == 'not_resumable'
    out = commands.handle(f'resume {w.id}', runtime)
    if status == 'orphaned':
        assert 'session switch or /new' in result['detail'] and 'session switch or /new' in out, (result, out)
    else:
        assert out == 'Error: item is terminal'
    assert e.store.get_wake(w.id).status == status
    # Control: the same wake, orphaned by a session switch, resumes.
    w = e.store.get_wake(w.id)
    assert e.store.cas_wake(w.id, status, status='orphaned', status_reason='session_switched')
    e.store.set_meta('orphaned_from:' + w.id, 'active')
    assert e.tool.handle({'action': 'resume', 'id': w.id}, session_id='sid')['ok']


@pytest.mark.parametrize('days,resumes', [(6, True), (7.01, False)])
def test_orphans_older_than_seven_days_stay_ended(runtime, days, resumes):
    e = runtime.get_engine()
    w = arm(e, 'every', next_due_at=e.clock.now() + 3600, expires_at=e.clock.now() + 14 * 86400)
    reset(e)
    e.clock.advance(days * 86400)
    out = commands.handle(f'resume {w.id}', runtime)
    assert out.startswith('Error') != resumes, out
    assert e.store.get_wake(w.id).status == ('active' if resumes else 'orphaned')
    if not resumes:
        assert '7 days' in out


@pytest.mark.parametrize('creator', ['agent', 'user'])
def test_missed_one_shot_within_a_day_fires_once_late(runtime, creator):
    e = runtime.get_engine()
    due = e.clock.now() + 3600
    # An agent's one-shot expires an hour after its due; the resume renews that from now.
    w = arm(e, creator=creator, next_due_at=due, expires_at=due + 3600)
    reset(e)
    e.clock.advance(13 * 3600)
    out = commands.handle(f'resume {w.id}', runtime)
    assert not out.startswith('Error'), out
    back = e.store.get_wake(w.id)
    assert (back.status, back.next_due_at) == ('active', None)
    for _ in range(4):
        e.tick(); e.clock.advance(900)
    assert turns(e) == [f'⟦pulse o:{w.id}/t:{due:.17g}']
    assert 'late by 12h' in e.ctx.calls[0][0]
    # The owner's own reminder also gets the late-reminder line it gets after downtime (#230).
    assert ('deliver it now and say it is late' in e.ctx.calls[0][0]) == (creator == 'user')


def test_one_shot_due_before_the_boundary_fires_once_late(runtime):
    e = runtime.get_engine()
    w = arm(e, next_due_at=e.clock.now())
    e.tick()
    assert len(e.ctx.calls) == 1 and e.store.get_wake(w.id).next_due_at is None
    reset(e)  # its pending turn ends with the old conversation
    e.clock.advance(2 * 3600)
    assert not commands.handle(f'resume {w.id}', runtime).startswith('Error')
    e.tick()
    assert len(turns(e)) == 2 and 'late by 1h 59m' in e.ctx.calls[-1][0]


def test_one_shot_more_than_a_day_late_is_listed_not_fired(runtime):
    e = runtime.get_engine()
    late = arm(e, next_due_at=e.clock.now() + 3600)
    ok = arm(e, 'every', next_due_at=e.clock.now() + 3600, expires_at=e.clock.now() + 14 * 86400)
    reset(e)
    e.clock.advance(26 * 3600)
    assert commands.handle(f'resume {late.id}', runtime).startswith('Error')
    out = commands.handle('resume orphaned', runtime)
    assert f'{late.id}: skipped' in out and e.store.get_wake(ok.id).status == 'active'
    assert e.store.get_wake(late.id).status == 'orphaned'
    assert not [o for o in e.store.list_occurrences(late.id) if o.state == 'pending']
    e.tick()
    assert not e.ctx.calls or all(late.id not in call[0] for call in e.ctx.calls)
    # The agent's own bulk lists it the same way.
    session = e.store.get_session(KEY)
    assert e.store.cas_wake(late.id, 'orphaned', armed_session_id=session.current_session_id)
    item = e.tool.handle({'action': 'resume', 'id': 'orphaned'}, session_id='sid2')['results'][0]
    assert (item['id'], item['skipped']) == (late.id, 'too_late')


def test_paused_resume_unchanged(runtime):
    e = runtime.get_engine()
    agent = arm(e, 'every', status='paused', status_reason='agent', next_due_at=e.clock.now() + 3600)
    owner = arm(e, 'every', status='paused', status_reason='command', next_due_at=e.clock.now() + 3600)
    assert e.tool.handle({'action': 'resume', 'id': agent.id}, session_id='sid')['ok']
    assert not commands.handle(f'resume {owner.id}', runtime).startswith('Error')
    for w in (agent, owner):
        back = e.store.get_wake(w.id)
        assert (back.status, back.status_reason, back.armed_session_id) == ('active', '', 'sid')


def test_paused_queued_one_shot_more_than_a_day_late_is_listed_not_fired(runtime):
    e = runtime.get_engine()
    w = arm(e, next_due_at=e.clock.now())
    e.tick()
    assert len(e.ctx.calls) == 1 and e.store.get_wake(w.id).next_due_at is None
    assert not commands.handle(f'pause {w.id}', runtime).startswith('Error')
    assert e.store.get_wake(w.id).status == 'paused'
    reset(e)
    e.clock.advance(5 * 86400)
    out = commands.handle(f'resume {w.id}', runtime)
    assert out.startswith('Error') and '24 h' in out, out
    assert f'{w.id}: skipped' in commands.handle('resume orphaned', runtime)
    for _ in range(3):
        e.tick(); e.clock.advance(900)
    assert len(turns(e)) == 1 and e.store.get_wake(w.id).status == 'orphaned'


def test_turn_started_before_the_boundary_is_not_fired_again(runtime):
    e = runtime.get_engine()
    w = arm(e, next_due_at=e.clock.now())
    e.tick()
    start(e, sid='sid')  # the wake turn is running when the owner sends /new
    reset(e)
    out = commands.handle(f'resume {w.id}', runtime)
    assert out.startswith('Error') and 'already started' in out, out
    assert f'{w.id}: skipped' in commands.handle('resume orphaned', runtime)
    session = e.store.get_session(KEY)
    assert e.store.cas_wake(w.id, 'orphaned', armed_session_id=session.current_session_id)
    item = e.tool.handle({'action': 'resume', 'id': 'orphaned'}, session_id='sid2')['results'][0]
    assert (item['id'], item['skipped']) == (w.id, 'started_before_boundary')
    for _ in range(3):
        e.tick(); e.clock.advance(900)
    assert len(turns(e)) == 1 and e.store.get_wake(w.id).status == 'orphaned'


@pytest.mark.parametrize('late_h,fires', [(24.0, True), (24.01, False)])
def test_late_limit_is_twenty_four_hours(runtime, late_h, fires):
    e = runtime.get_engine()
    due = e.clock.now() + 3600
    w = arm(e, next_due_at=due)
    reset(e)
    e.clock.advance(3600 + late_h * 3600)
    out = commands.handle(f'resume {w.id}', runtime)
    assert out.startswith('Error') != fires, out
    e.tick()
    assert len(turns(e)) == int(fires)
    if fires:
        assert 'late by 1d' in e.ctx.calls[0][0]
    else:
        assert e.store.get_wake(w.id).status == 'orphaned'


def test_agent_cannot_resume_a_former_proposal(runtime):
    e = runtime.get_engine()
    e.acquire()
    w = arm(e, status='proposed', next_due_at=e.clock.now() + 3600)
    owner_turn(e, 'sid2', 'owner-1')
    owner_turn(e, 'sid', 'owner-2')  # back in the conversation it was proposed in
    assert e.store.get_wake(w.id).status == 'orphaned' and e.tool.orphan_record(e.store.get_wake(w.id))[0] == 'proposed'
    result = e.tool.handle({'action': 'resume', 'id': w.id}, session_id='sid')
    assert result['error'] == 'not_resumable' and f'/pulse resume {w.id}' in result['detail']
    assert e.store.get_wake(w.id).status == 'orphaned'


@pytest.mark.parametrize('changes', [dict(role=True), dict(trigger_json={'builtin': True})])
def test_roles_and_builtins_are_not_resumed(runtime, changes):
    e = runtime.get_engine()
    w = orphan(e, arm(e, 'every', next_due_at=e.clock.now() + 3600, **changes))
    result = e.tool.handle({'action': 'resume', 'id': w.id}, session_id='sid')
    assert result['error'] == 'not_resumable' and 'session switch or /new' in result['detail']
    assert 'session switch or /new' in commands.handle(f'resume {w.id}', runtime)
    assert e.store.get_wake(w.id).status == 'orphaned'


def legacy_orphan(e, w):
    """Orphaned before this version: no record of what it was."""
    assert e.store.cas_wake(w.id, w.status, status='orphaned', status_reason='session_switched')
    assert e.store.get_meta('orphaned_from:' + w.id) is None
    return e.store.get_wake(w.id)


@pytest.mark.parametrize('bulk', [False, True])
def test_legacy_agent_orphan_comes_back_proposed(runtime, bulk):
    e = runtime.get_engine()
    w = legacy_orphan(e, arm(e, 'every', next_due_at=e.clock.now() + 3600))
    out = commands.handle('resume orphaned' if bulk else f'resume {w.id}', runtime)
    assert f'/pulse ok {w.id}' in out, out
    assert e.store.get_wake(w.id).status == 'proposed'
    e.clock.advance(3601); e.tick()
    assert not e.ctx.calls


@pytest.mark.parametrize('bulk', [False, True])
def test_legacy_owner_orphan_comes_back_active(runtime, bulk):
    e = runtime.get_engine()
    w = legacy_orphan(e, arm(e, 'every', creator='user', next_due_at=e.clock.now() + 3600))
    out = commands.handle('resume orphaned' if bulk else f'resume {w.id}', runtime)
    assert '/pulse ok' not in out and e.store.get_wake(w.id).status == 'active', out


def test_window_counts_from_the_orphan_time_not_later_writes(runtime):
    e = runtime.get_engine()
    w = arm(e, 'every', next_due_at=e.clock.now() + 3600, expires_at=e.clock.now() + 14 * 86400)
    reset(e)
    record = json.loads(e.store.get_meta('orphaned_from:' + w.id))
    assert record == {'status': 'active', 'at': e.clock.now()}
    e.clock.advance(5 * 86400)
    assert e.store.cas_wake(w.id, 'orphaned', ignored_streak=1)  # a later write refreshes updated_at
    e.clock.advance(2.01 * 86400)
    assert e.clock.now() - e.store.get_wake(w.id).updated_at < 7 * 86400
    out = commands.handle(f'resume {w.id}', runtime)
    assert out.startswith('Error') and '7 days' in out, out
    assert e.store.get_wake(w.id).status == 'orphaned'


def test_proposal_past_its_expiry_can_still_be_approved(runtime):
    e = runtime.get_engine()
    due = e.clock.now() + 3600
    w = arm(e, status='proposed', next_due_at=due, expires_at=due + 3600)  # an agent proposal's default expiry
    reset(e)
    e.clock.advance(3 * 3600)
    out = commands.handle(f'resume {w.id}', runtime)
    assert f'/pulse ok {w.id}' in out and e.store.get_wake(w.id).status == 'proposed', out
    assert e.store.get_wake(w.id).expires_at > e.clock.now()
    out = commands.handle(f'ok {w.id}', runtime)
    assert not out.startswith('Error'), out
    assert e.store.get_wake(w.id).status == 'active'
    e.tick()
    assert len(turns(e)) == 1
