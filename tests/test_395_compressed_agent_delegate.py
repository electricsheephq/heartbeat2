"""A delegate of an agent turn stays one after its compression starts a new session (#395).

Hermes's tip lookup (lineage.tip / get_compression_tip) skips a delegate's own compression continuations, since they
carry the delegate marker. HeartBeat matches the new segment from below through Hermes's verified compression lineage,
which stops at a delegation, branch, reset or tool child, so only a true continuation inherits a delegate's record."""
import test_375_agent_turn_gates as gates
from test_382_agent_turn_create_limits import create_in
from test_engine import engine, KEY, arm
from test_v0113 import admit

EVERY = {'kind': 'every', 'every': '2h'}


def lineages(e, chains, fail=False):
    """Hermes's verified compression lineage per session; any other session is alone in its own."""
    def lineage(sid):
        if fail: raise OSError('state.db is busy')
        return chains.get(sid, [sid])
    e._compression_lineage = lineage
    e.compression_tip = lambda sid: sid  # A delegate's continuation is never its tip.


def update(e, w, sid):
    return e.tool.handle({'action': 'update', 'id': w.id, 'note': 'Check something else.'}, session_id=sid)


def goal_with_delegate(e):
    w = arm(e, 'every', creator='user', trigger_json=EVERY)
    gates.agent_turn(e, 'goal')
    e.intake.subagent_start(parent_session_id='sid', child_session_id='child')
    return w


def adopt(e, sid):
    """The owner resumes a chat on a delegate's row and runs a turn there."""
    admit(e, mid='adopt-' + sid, text='Carry on with this.')
    e.intake.pre_llm_call(session_id=sid, turn_id='adopt-' + sid, user_message='Carry on with this.', platform='telegram')


def test_a_compressed_delegate_of_an_agent_turn_is_still_one(engine):
    w = goal_with_delegate(engine)
    lineages(engine, {'child2': ['child', 'child2']})
    assert update(engine, w, 'child2').get('error') == 'owner_item'
    assert engine.intake.agent_children == {'child2': 'sid'}


def test_a_delegate_compressed_more_than_once_is_still_one(engine):
    w = goal_with_delegate(engine)
    lineages(engine, {'child3': ['child', 'child2', 'child3']})
    assert update(engine, w, 'child3').get('error') == 'owner_item'


def test_a_compressed_delegate_still_charges_its_goal_turns_limit(engine):
    gates.agent_turn(engine, 'goal')
    assert create_in(engine, 'sid', 0).get('ok')
    engine.intake.subagent_start(parent_session_id='sid', child_session_id='child')
    lineages(engine, {'child2': ['child', 'child2']})
    assert create_in(engine, 'child2', 1).get('ok')
    assert create_in(engine, 'child2', 2).get('error') == 'rearm_child'
    assert len(engine.store.list_wakes(KEY)) == 2


def test_a_compressed_delegates_own_delegate_is_one_too(engine):
    w = goal_with_delegate(engine)
    lineages(engine, {'child2': ['child', 'child2']})
    engine.intake.subagent_start(parent_session_id='child2', child_session_id='grandchild')
    result = engine.tool.handle({'action': 'cancel', 'id': w.id}, session_id='grandchild')
    assert result.get('error') == 'owner_item', result
    assert engine.store.get_wake(w.id).status == 'active'


def test_an_owners_compressed_delegate_is_not_an_agent_turn(engine):
    goal_with_delegate(engine)
    gates.turn(engine, 'owner')
    engine.intake.subagent_start(parent_session_id='sid', child_session_id='od')
    lineages(engine, {'od2': ['od', 'od2']})
    assert not engine.intake.agent_turn('od2')
    assert engine.intake.agent_children == {'child': 'sid'}


def test_a_child_of_an_agent_delegate_that_is_no_continuation_takes_nothing_from_it(engine):
    # Review: a branch, or a delegate whose start HeartBeat missed, has the delegate as its stored parent. It is alone in
    # its verified lineage, so the running delegate keeps its own record.
    w = goal_with_delegate(engine)
    lineages(engine, {})
    engine.intake.agent_turn('branch')
    assert update(engine, w, 'child').get('error') == 'owner_item'
    assert engine.intake.agent_children == {'child': 'sid'}


def test_an_owner_continuing_a_finished_grandchild_leaves_the_running_delegate_alone(engine):
    # Review (Codex): A compresses to A2 and starts B; B completes; the owner continues B while A2 still runs.
    w = goal_with_delegate(engine)
    lineages(engine, {'child2': ['child', 'child2']})
    assert engine.intake.agent_turn('child2')
    engine.intake.subagent_start(parent_session_id='child2', child_session_id='b')
    engine.intake.subagent_stopped(child_session_id='b', child_status='completed')
    engine.intake.agent_turn('b')
    assert update(engine, w, 'child2').get('error') == 'owner_item'


def test_an_owners_delegate_from_an_adopted_delegate_chat_is_the_owners(engine):
    goal_with_delegate(engine)
    adopt(engine, 'child')
    assert not engine.intake.agent_turn('child')
    engine.intake.subagent_start(parent_session_id='child', child_session_id='od')
    lineages(engine, {})
    assert not engine.intake.agent_turn('od')


def test_an_agent_delegation_of_an_adopted_row_holds_after_compression(engine):
    # Review (Codex): the owner adopted the row earlier; a later agent turn delegates on it, and it compresses.
    w = arm(engine, 'every', creator='user', trigger_json=EVERY)
    gates.agent_turn(engine, 'goal')
    adopt(engine, 'child')
    engine.intake.subagent_start(parent_session_id='sid', child_session_id='child')
    lineages(engine, {'child2': ['child', 'child2']})
    assert update(engine, w, 'child2').get('error') == 'owner_item'


def test_a_completed_compressed_delegate_leaves_no_record_behind(engine):
    # Review (Codex): the record moves to the continuation, so completing it retires it; an owner who continues it
    # later is not held to the finished goal.
    goal_with_delegate(engine)
    lineages(engine, {'child2': ['child', 'child2']})
    assert engine.intake.agent_turn('child2')
    engine.intake.subagent_stopped(child_session_id='child2', child_status='completed')
    assert engine.intake.agent_children == {} and engine.intake.agent_child_turns == {}
    assert not engine.intake.agent_turn('child2')


def test_an_unreadable_state_db_leaves_the_session_as_before(engine):
    goal_with_delegate(engine)
    lineages(engine, {}, fail=True)
    assert not engine.intake.agent_turn('child2')
    assert engine.intake.agent_children == {'child': 'sid'}
