"""A delegate of an agent turn stays one after its compression starts a new session (#395).

Hermes's tip lookup (v1.0.7 lineage.tip) skips a delegate's own compression continuations, since they carry the
delegate marker, so HeartBeat matches the new segment from below, through Hermes's stored session parents."""
from contextlib import contextmanager

import test_375_agent_turn_gates as gates
from test_382_agent_turn_create_limits import create_in
from test_engine import engine, KEY, arm
from test_v0113 import admit

EVERY = {'kind': 'every', 'every': '2h'}


def stored_parents(e, parents, fail=False):
    @contextmanager
    def session_parents():
        def parent_of(sid):
            if fail: raise OSError('state.db is busy')
            return (True, parents[sid]) if sid in parents else (False, None)
        yield parent_of
    e._session_parents = session_parents
    e.compression_tip = lambda sid: sid  # A delegate's continuation is never its tip.


def update(e, w, sid):
    return e.tool.handle({'action': 'update', 'id': w.id, 'note': 'Check something else.'}, session_id=sid)


def test_a_compressed_delegate_of_an_agent_turn_is_still_one(engine):
    w = arm(engine, 'every', creator='user', trigger_json=EVERY)
    gates.agent_turn(engine, 'goal')
    engine.intake.subagent_start(parent_session_id='sid', child_session_id='child')
    stored_parents(engine, {'child2': 'child', 'child': 'sid'})
    assert update(engine, w, 'child2').get('error') == 'owner_item'
    assert engine.intake.agent_children["child2"] == "sid"


def test_a_delegate_compressed_more_than_once_is_still_one(engine):
    w = arm(engine, 'every', creator='user', trigger_json=EVERY)
    gates.agent_turn(engine, 'goal')
    engine.intake.subagent_start(parent_session_id='sid', child_session_id='child')
    stored_parents(engine, {'child3': 'child2', 'child2': 'child', 'child': 'sid'})
    assert update(engine, w, 'child3').get('error') == 'owner_item'


def test_a_compressed_delegate_still_charges_its_goal_turns_limit(engine):
    gates.agent_turn(engine, 'goal')
    assert create_in(engine, 'sid', 0).get('ok')
    engine.intake.subagent_start(parent_session_id='sid', child_session_id='child')
    stored_parents(engine, {'child2': 'child', 'child': 'sid'})
    assert create_in(engine, 'child2', 1).get('ok')
    assert create_in(engine, 'child2', 2).get('error') == 'rearm_child'
    assert len(engine.store.list_wakes(KEY)) == 2


def test_a_compressed_delegates_own_delegate_is_one_too(engine):
    w = arm(engine, 'every', creator='user', trigger_json=EVERY)
    gates.agent_turn(engine, 'goal')
    engine.intake.subagent_start(parent_session_id='sid', child_session_id='child')
    stored_parents(engine, {'child2': 'child', 'child': 'sid'})
    engine.intake.subagent_start(parent_session_id='child2', child_session_id='grandchild')
    result = engine.tool.handle({'action': 'cancel', 'id': w.id}, session_id='grandchild')
    assert result.get('error') == 'owner_item', result
    assert engine.store.get_wake(w.id).status == 'active'


def test_an_owners_compressed_delegate_is_not_an_agent_turn(engine):
    gates.turn(engine, 'owner')
    engine.intake.subagent_start(parent_session_id='sid', child_session_id='child')
    stored_parents(engine, {'child2': 'child', 'child': 'sid'})
    assert not engine.intake.agent_turn('child2')


def test_a_session_that_never_descends_from_an_agent_delegate_is_not_one(engine):
    gates.agent_turn(engine, 'goal')
    engine.intake.subagent_start(parent_session_id='sid', child_session_id='child')
    stored_parents(engine, {'other2': 'other', 'loop': 'loop2', 'loop2': 'loop'})
    assert not engine.intake.agent_turn('other2')
    assert not engine.intake.agent_turn('loop')  # A cycle in stored parents ends the walk.
    assert engine.intake.agent_children == {'child': 'sid'}


def test_an_unreadable_state_db_leaves_the_session_as_before(engine):
    gates.agent_turn(engine, 'goal')
    engine.intake.subagent_start(parent_session_id='sid', child_session_id='child')
    stored_parents(engine, {}, fail=True)
    assert not engine.intake.agent_turn('child2')
    assert engine.intake.agent_children == {'child': 'sid'}


def test_a_running_delegate_keeps_its_status_when_a_session_below_it_is_matched(engine):
    # Review: the walk also reaches a branch or a nested delegate whose start was missed; moving the record left the
    # running delegate itself free to act as the owner.
    w = arm(engine, 'every', creator='user', trigger_json=EVERY)
    gates.agent_turn(engine, 'goal')
    engine.intake.subagent_start(parent_session_id='sid', child_session_id='child')
    stored_parents(engine, {'branch': 'child', 'child': 'sid'})
    assert update(engine, w, 'branch').get('error') == 'owner_item'
    assert update(engine, w, 'child').get('error') == 'owner_item'


def test_an_owners_delegate_from_an_adopted_delegate_chat_is_the_owners(engine):
    # Review: an interrupted agent delegate keeps its record; an owner who resumes a chat on its row and delegates from
    # it is not an agent turn.
    gates.agent_turn(engine, 'goal')
    engine.intake.subagent_start(parent_session_id='sid', child_session_id='child')
    admit(engine, mid='adopt', text='Carry on with this.')
    engine.intake.pre_llm_call(session_id='child', turn_id='adopt', user_message='Carry on with this.', platform='telegram')
    assert not engine.intake.agent_turn('child')
    engine.intake.subagent_start(parent_session_id='child', child_session_id='od')
    stored_parents(engine, {'od': 'child', 'child': 'sid'})
    assert not engine.intake.agent_turn('od')
