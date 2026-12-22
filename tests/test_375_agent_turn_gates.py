"""A turn Hermes starts itself is not the owner's turn: the owner-only gates refuse it (#375)."""
import pytest

from heartbeat2.intake import GOAL_PREFIXES, HB_PREFIX
from test_engine import engine, KEY, arm
from test_v0113 import owner_turn

EVERY = {'kind': 'every', 'every': '2h'}
NOTICE = 'Background task finished: the export is ready.'


def agent_turn(e, kind):
    prompt = {'goal': GOAL_PREFIXES[0] + '\nGoal: send the invoice',
              'heartbeat': HB_PREFIX + ', fires every 30m]\nCheck the inbox.',
              # Hermes hermes_cli/loops.py WAKEUP_PROMPT_TEMPLATE, sent by Desktop and the TUI with no display kind (#392).
              'loop': '[/loop wakeup #3, every 10m]\nRecurring task: check the deploy\n\nThis is an automatic wakeup '
                      'from the /loop the user set.',
              # Hermes format_process_notification, also sent by the Desktop/TUI poller with no display kind (#392).
              'process': '[IMPORTANT: Background process proc_1 exited (exit code 0).\nCommand: make build]',
              'display_kind': NOTICE}[kind]
    row = {'role': 'user', 'content': prompt, **({'display_kind': 'internal_notification'} if kind == 'display_kind' else {})}
    e.intake.pre_llm_call(session_id='sid', turn_id=kind, user_message=prompt,
                          conversation_history=[row], platform='telegram')
    assert e.intake.span_agent_turns.get('sid') == e.intake.turns.get('sid') == kind


def turn(e, kind):
    if kind == 'owner':
        owner_turn(e)
        assert e.intake.span_agent_turns.get('sid') is None
    else:
        agent_turn(e, kind)


def handle(e, args):
    return e.tool.handle(args, session_id='sid')


AGENT = ['goal', 'heartbeat', 'loop', 'process', 'display_kind']
TURNS = AGENT + ['owner']


@pytest.mark.parametrize('kind', TURNS)
def test_update_of_an_owner_created_wake(engine, kind):
    w = arm(engine, 'every', creator='user', trigger_json=EVERY)
    turn(engine, kind)
    result = handle(engine, {'action': 'update', 'id': w.id, 'note': 'Check something else.'})
    if kind == 'owner':
        assert result.get('ok'), result
        assert engine.store.get_wake(w.id).note == 'Check something else.'
    else:
        assert result.get('error') == 'owner_item', result
        assert engine.store.get_wake(w.id).note == w.note


@pytest.mark.parametrize('kind', TURNS)
def test_resume_of_a_governor_pause(engine, kind):
    w = arm(engine, 'every', trigger_json=EVERY, status='paused', status_reason='governor:noop')
    turn(engine, kind)
    result = handle(engine, {'action': 'resume', 'id': w.id})
    if kind == 'owner':
        assert result.get('ok'), result
        assert engine.store.get_wake(w.id).status == 'active'
    else:
        assert result.get('error') == 'needs_owner', result
        assert engine.store.get_wake(w.id).status == 'paused'


@pytest.mark.parametrize('kind', TURNS)
def test_resume_of_an_owner_pause(engine, kind):
    w = arm(engine, 'every', trigger_json=EVERY, status='paused', status_reason='command')
    turn(engine, kind)
    result = handle(engine, {'action': 'resume', 'id': w.id})
    if kind == 'owner':
        assert result.get('ok'), result
        assert engine.store.get_wake(w.id).status == 'active'
    else:
        assert result.get('error') == 'needs_owner', result
        assert '/pulse resume' in result['detail'] and 'ask you' in result['detail']
        assert engine.store.get_wake(w.id).status == 'paused'


@pytest.mark.parametrize('kind', TURNS)
def test_setting_babysit_on_update(engine, kind):
    w = arm(engine, 'every', trigger_json=EVERY)
    turn(engine, kind)
    result = handle(engine, {'action': 'update', 'id': w.id, 'babysit': True})
    if kind == 'owner':
        assert result.get('ok'), result
        assert engine.store.get_wake(w.id).babysit is True
    else:
        assert result.get('error') == 'babysit_human_turn', result
        assert engine.store.get_wake(w.id).babysit is False


@pytest.mark.parametrize('kind', TURNS)
def test_creating_a_babysit_wake(engine, kind):
    turn(engine, kind)
    result = handle(engine, {'action': 'create', 'note': 'Watch the deploy.',
                             'trigger': {'kind': 'every', 'every': '10m'}, 'babysit': True})
    if kind == 'owner':
        assert result.get('ok'), result
        assert engine.store.get_wake(result['wake']['id']).babysit is True
    else:
        assert result.get('error') == 'babysit_human_turn', result
        assert "owner's own turn" in result['detail']
        assert engine.store.list_wakes(KEY) == []


@pytest.mark.parametrize('kind', TURNS)
def test_raising_a_role_budget(engine, kind):
    w = arm(engine, 'self', role=True, title='Notes', budget_turns_per_day=2)
    turn(engine, kind)
    result = handle(engine, {'action': 'update', 'id': w.id, 'budget': {'turns_per_day': 5}})
    assert result.get('ok'), result
    if kind == 'owner':
        assert 'budget.turns_per_day' not in result.get('clamped', {}), result
        assert engine.store.get_wake(w.id).budget_turns_per_day == 5
    else:
        assert result['clamped']['budget.turns_per_day'] == '5 → 2 (agent turn cannot raise budget)', result
        assert engine.store.get_wake(w.id).budget_turns_per_day == 2


@pytest.mark.parametrize('kind', AGENT)
def test_an_agent_turn_lowers_a_role_budget_and_stores_no_new_kind(engine, kind):
    w = arm(engine, 'self', role=True, title='Notes', budget_turns_per_day=4)
    turn(engine, kind)
    result = handle(engine, {'action': 'update', 'id': w.id, 'budget': {'turns_per_day': 1}})
    assert result.get('ok') and 'budget.turns_per_day' not in result.get('clamped', {}), result
    assert engine.store.get_wake(w.id).budget_turns_per_day == 1
    created = handle(engine, {'action': 'create', 'note': 'Check later.', 'trigger': {'kind': 'at', 'at': 'in 1h'}})
    assert created.get('ok'), created
    assert engine.store.get_wake(created['wake']['id']).created_in == 'human_turn'


@pytest.mark.parametrize('kind', TURNS)
def test_a_delegate_inherits_its_parents_turn(engine, kind):
    # Review: a delegate's own pre_llm_call returns early, so it is judged by the turn that started it.
    w = arm(engine, 'every', creator='user', trigger_json=EVERY)
    turn(engine, kind)
    engine.intake.subagent_start(parent_session_id='sid', child_session_id='child')
    result = engine.tool.handle({'action': 'update', 'id': w.id, 'note': 'Check something else.'}, session_id='child')
    if kind == 'owner':
        assert result.get('ok'), result
    else:
        assert result.get('error') == 'owner_item', result
        assert engine.store.get_wake(w.id).note == w.note


def test_a_delegate_of_an_agent_turn_stays_one_after_the_parent_moves_on(engine):
    w = arm(engine, 'every', creator='user', trigger_json=EVERY)
    agent_turn(engine, 'goal')
    engine.intake.subagent_start(parent_session_id='sid', child_session_id='child')
    owner_turn(engine)  # The parent reaches the owner's own turn while its delegate still runs.
    result = engine.tool.handle({'action': 'update', 'id': w.id, 'note': 'Check something else.'}, session_id='child')
    assert result.get('error') == 'owner_item', result


def test_a_delegate_of_an_agent_turn_stays_one_after_compressing(engine):
    # Review: a long delegate can compress its own context to a new session id.
    w = arm(engine, 'every', creator='user', trigger_json=EVERY)
    agent_turn(engine, 'goal')
    engine.intake.subagent_start(parent_session_id='sid', child_session_id='child')
    engine.compression_tip = lambda sid: 'child2' if sid == 'child' else sid
    result = engine.tool.handle({'action': 'update', 'id': w.id, 'note': 'Check something else.'}, session_id='child2')
    assert result.get('error') == 'owner_item', result
    assert engine.intake.agent_children == {'child2': 'sid'}


@pytest.mark.parametrize('kind', TURNS)
@pytest.mark.parametrize('flag', [None, False])
def test_resuming_a_paused_babysit_wake(engine, kind, flag):
    # Review (Codex): resume keeps the stored babysit flag, so passing babysit=false must not get past the gate.
    w = arm(engine, 'every', trigger_json=EVERY, babysit=True, status='paused', status_reason='agent')
    turn(engine, kind)
    result = handle(engine, {'action': 'resume', 'id': w.id, **({} if flag is None else {'babysit': flag})})
    if kind == 'owner':
        assert result.get('ok'), result
        assert engine.store.get_wake(w.id).status == 'active'
    else:
        assert result.get('error') == 'babysit_human_turn', result
        assert engine.store.get_wake(w.id).status == 'paused'


def test_a_compressed_delegate_passes_its_status_to_its_own_delegate(engine):
    # Review (Codex): an orchestrator delegate may compress, then delegate again.
    w = arm(engine, 'every', creator='user', trigger_json=EVERY)
    agent_turn(engine, 'goal')
    engine.intake.subagent_start(parent_session_id='sid', child_session_id='child')
    engine.compression_tip = lambda sid: 'child2' if sid == 'child' else sid
    engine.intake.subagent_start(parent_session_id='child2', child_session_id='grandchild')
    result = engine.tool.handle({'action': 'cancel', 'id': w.id}, session_id='grandchild')
    assert result.get('error') == 'owner_item', result
    assert engine.store.get_wake(w.id).status == 'active'


def test_a_running_delegate_is_kept_while_finished_ones_are_dropped(engine):
    # Review (Codex): many later delegates must not push out one that is still running.
    w = arm(engine, 'every', creator='user', trigger_json=EVERY)
    agent_turn(engine, 'goal')
    engine.intake.subagent_start(parent_session_id='sid', child_session_id='long')
    for n in range(300):
        engine.intake.subagent_start(parent_session_id='sid', child_session_id=f'short{n}')
        engine.intake.event('subagent_done', parent_session_id='sid', child_session_id=f'short{n}', child_status='completed')
    assert engine.intake.agent_children == {'long': 'sid'}
    result = engine.tool.handle({'action': 'cancel', 'id': w.id}, session_id='long')
    assert result.get('error') == 'owner_item', result


@pytest.mark.parametrize('status', ['interrupted', 'timeout', 'failed', ''])
def test_a_delegate_reported_stopped_but_not_completed_keeps_its_status(engine, status):
    # Review (Codex): an interrupted parent reports its pending workers stopped while they may still run.
    w = arm(engine, 'every', creator='user', trigger_json=EVERY)
    agent_turn(engine, 'goal')
    engine.intake.subagent_start(parent_session_id='sid', child_session_id='worker')
    engine.intake.event('subagent_done', parent_session_id='sid', child_session_id='worker', child_status=status)
    assert engine.intake.agent_children == {'worker': 'sid'}
    result = engine.tool.handle({'action': 'cancel', 'id': w.id}, session_id='worker')
    assert result.get('error') == 'owner_item', result
    assert engine.store.get_wake(w.id).status == 'active'


@pytest.mark.parametrize('kind', TURNS)
def test_clearing_babysit_on_update(engine, kind):
    # Review (CodeRabbit): clearing babysit also lifts its 4-hour bound, so it is the owner's too.
    w = arm(engine, 'every', trigger_json=EVERY, babysit=True)
    turn(engine, kind)
    result = handle(engine, {'action': 'update', 'id': w.id, 'babysit': False})
    if kind == 'owner':
        assert result.get('ok'), result
        assert engine.store.get_wake(w.id).babysit is False
    else:
        assert result.get('error') == 'babysit_human_turn', result
        assert engine.store.get_wake(w.id).babysit is True


@pytest.mark.parametrize('text', [
    '[/loop wakeup #1, self-paced]\nRecurring task: tidy the inbox\n\nStop condition: inbox empty',
    '[IMPORTANT: Background process proc_1 matched watch pattern "ERROR".\nLine: ERROR disk full]',
    '[Background process proc_1 heartbeat #2 — still running after 5m]',
    '[IMPORTANT: Watch patterns disabled for process proc_1 — too many matches]',
    '[IMPORTANT: Watch-pattern overflow: >20 notifications in 60s across all processes.]',
    '[IMPORTANT: Watch-pattern notifications resumed. 3 match event(s) were suppressed during the flood.]'])
def test_hermes_notices_with_no_display_kind_are_agent_turns(engine, text):
    # Desktop and the TUI send these as list content too; only the history row may carry the text.
    row = {'role': 'user', 'content': [{'type': 'text', 'text': text}]}
    engine.intake.pre_llm_call(session_id='sid', turn_id='notice', user_message=[{'type': 'text', 'text': text}],
                               conversation_history=[row], platform='desktop')
    assert engine.intake.span_agent_turns.get('sid') == 'notice'


def test_a_bots_loop_text_is_still_recorded_as_a_bots(engine):
    # Review (Codex, #393): a bot posting loop-wakeup text must still get its bot marker; in a shared thread Hermes then
    # shows the hook the text behind a "[BotName] " prefix, which no agent-turn prefix matches.
    from test_384_bot_markers import dispatch
    from test_v0113 import create, flag
    text = '[/loop wakeup #1, every 10m]\nRecurring task: post the status'
    dispatch(engine, text=text, mid='bot9', source_mid='bot9')
    shown = '[Helper] ' + text
    engine.intake.pre_llm_call(session_id='sid', turn_id='bot-turn', user_message=shown, platform='telegram',
                               conversation_history=[{'role': 'user', 'content': shown, 'platform_message_id': 'bot9'}])
    w, result = create(engine)
    assert flag(w) is False and result['owner_asked_ignored'] == 'not_owner_turn'
