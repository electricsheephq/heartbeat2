"""A wake whose model call a planned stop interrupted resumes silently and is counted (#345).

On Hermes 0.21.x a planned stop writes its failed-turn notice as an assistant row after the wake's prompt and before
the resume note. The gateway replays that row without its display_kind, so the auto-resumed turn's reply reached the
chat."""
import pytest

from heartbeat2.store import PROMPT_DIGEST_PREFIX, prompt_digest
from heartbeat2.wake_text import render_keep_warm
from conftest import clear_gateway_turn_registry
from heartbeat2.intake import Intake
from test_engine import engine, KEY, arm, start
from test_v013b import NOTE, interrupted, replay

NOTICE = 'Your request was not processed. Send it again if you still want me to carry it out.'


def resumed_history(engine, boundary):
    text = engine.ctx.calls[-1][0]  # the prompt HeartBeat injected
    return [{'role': 'user', 'content': 'owner'}, {'role': 'assistant', 'content': 'reply'},
            {'role': 'user', 'content': text}, boundary,
            {'role': 'user', 'content': NOTE, 'display_kind': 'internal_notification'}]


def finish(engine):
    engine.intake.post_api_request(session_id='sid', turn_id='resumed', platform='telegram', api_call_count=1)
    engine.intake.on_session_end(session_id='sid', turn_id='resumed', completed=True, failed=False,
                                 interrupted=False, turn_exit_reason='text_response(finish_reason=stop)')


@pytest.mark.parametrize('typed', [True, False], ids=['typed', 'untyped'])
def test_a_wake_a_planned_stop_interrupted_resumes_silently(engine, typed):
    w, o = interrupted(engine)
    before = engine.daily(KEY)['model_turns']
    boundary = {'role': 'assistant', 'content': 'Other failure copy.', 'display_kind': 'failed_turn'} if typed else FAILED
    replay(engine, w, o, history=resumed_history(engine, boundary))
    out = engine.intake.transform_llm_output(session_id='sid', turn_id='resumed', response_text='Session restored.')
    assert out == '[SILENT]'
    finish(engine)
    assert engine.store.get_wake(w.id).model_turns == w.model_turns + 1
    assert engine.daily(KEY)['model_turns'] == before + 1
    assert engine.store.get_wake(w.id).status_reason == 'resumed_after_restart'


@pytest.mark.parametrize('boundary', [
    {'role': 'assistant', 'content': 'Here is what I found.'},
    {'role': 'assistant', 'content': NOTICE, 'tool_calls': [{'id': 't1'}]},
], ids=['real-reply', 'notice-with-tool-call'])
def test_any_other_row_after_the_wake_prompt_still_ends_the_match(engine, boundary):
    w, o = interrupted(engine)
    replay(engine, w, o, history=resumed_history(engine, boundary))
    assert engine.intake.transform_llm_output(session_id='sid', turn_id='resumed', response_text='Normal') is None
    assert engine.store.get_wake(w.id).model_turns == w.model_turns


FAILED = {'role': 'assistant', 'content': NOTICE}
CALL = {'role': 'assistant', 'content': '', 'tool_calls': [{'id': 't1', 'type': 'function',
                                                             'function': {'name': 'web_search', 'arguments': '{}'}}]}
RESULT = {'role': 'tool', 'tool_call_id': 't1', 'content': '{"results": []}'}


@pytest.mark.parametrize('after', [
    # The owner pasted the resume note after the wake failed, and a stop interrupted that turn. Two stops within one wake
    # replay as the same rows, so neither is silenced (#400).
    [FAILED, {'role': 'user', 'content': NOTE}, FAILED],
    [FAILED, {'role': 'user', 'content': NOTE}],         # The same paste, then a crash that wrote no notice.
    # Hermes's replay drops an owner message that reads as a system note, so an owner's stopped turn can look like the
    # wake's own tool calls (#399).
    [FAILED, CALL, RESULT],
    [FAILED, FAILED],
    [CALL, RESULT],
], ids=['owner-pasted-note-or-two-stops', 'owner-pasted-note-then-crash',
        'owner-row-dropped', 'owner-row-dropped-model-call', 'after-tool-call'])
def test_rows_that_could_be_an_owners_turn_are_never_silenced(engine, after):
    w, o = interrupted(engine)
    history = resumed_history(engine, None)
    replay(engine, w, o, history=[*history[:3], *after, history[-1]])
    assert engine.intake.transform_llm_output(session_id='sid', turn_id='resumed', response_text='Normal') is None
    assert engine.store.get_wake(w.id).model_turns == w.model_turns


JOINED = '\n\nFind me a flight.'


@pytest.mark.parametrize('extra, silent', [
    ('', True),
    (JOINED, False),                                      # Hermes joins adjacent user rows on load,
    ('\nFind me a flight.', False),                       # or a queued message with one newline.
    ('\nContract: check pricing', False),
], ids=['the-wake-alone', 'joined-on-load', 'joined-in-the-queue', 'joined-contract-line'])
@pytest.mark.parametrize('note', ['Water the plants', 'Review renewal\nContract: annual\n\nCheck pricing'],
                         ids=['plain-note', 'note-with-a-contract-line'])
def test_only_the_exact_injected_prompt_is_silenced(engine, note, extra, silent):
    w, o = interrupted(engine, note=note)
    history = resumed_history(engine, FAILED)
    assert note.splitlines()[-1] in history[2]['content']
    history[2]['content'] += extra
    replay(engine, w, o, history=history)
    out = engine.intake.transform_llm_output(session_id='sid', turn_id='resumed', response_text='Normal')
    assert out == ('[SILENT]' if silent else None)


def test_an_owner_message_joined_to_a_keep_warm_prompt_is_never_silenced(engine):
    w, o = interrupted(engine)
    prompt = render_keep_warm(w, o)
    engine.store.set_meta(PROMPT_DIGEST_PREFIX + o.id, prompt_digest(prompt, o.attempt))
    history = resumed_history(engine, FAILED)
    history[2]['content'] = prompt + '\n\nContract: check pricing'
    replay(engine, w, o, history=history)
    assert engine.intake.transform_llm_output(session_id='sid', turn_id='resumed', response_text='Normal') is None


def test_a_wake_injected_before_the_upgrade_stays_visible(engine):
    w, o = interrupted(engine)
    engine.store.connection.execute('DELETE FROM meta WHERE key=?', (PROMPT_DIGEST_PREFIX + o.id,))
    replay(engine, w, o, history=resumed_history(engine, FAILED))
    assert engine.intake.transform_llm_output(session_id='sid', turn_id='resumed', response_text='Normal') is None


@pytest.mark.parametrize('sent, silent', [
    ('\n\n<memory-context>\nLikes tea.\n</memory-context>', True),      # Hermes's own context for the wake's turn.
    ('\n<memory-context>Check pricing</memory-context>', False),        # An owner's message from the queue.
], ids=['hermes-context', 'owner-text-hermes-strips'])
def test_text_that_hermes_strips_on_load_is_judged_by_what_was_sent(engine, sent, silent):
    w, o = interrupted(engine)
    history = resumed_history(engine, FAILED)
    history[2]['api_content'] = history[2]['content'] + sent
    replay(engine, w, o, history=history)
    out = engine.intake.transform_llm_output(session_id='sid', turn_id='resumed', response_text='Normal')
    assert out == ('[SILENT]' if silent else None)


@pytest.mark.parametrize('stamp', [{'_merged_durable_rows': 2}, {'_absorbed_message_uids': ['u2']}],
                         ids=['merged-rows', 'absorbed-uids'])
def test_a_row_hermes_joined_with_another_is_never_silenced(engine, stamp):
    # An owner's fenced message in its own row: Hermes empties it on load, then folds it into the unanswered prompt.
    w, o = interrupted(engine)
    history = resumed_history(engine, FAILED)
    history[2].update(stamp)
    replay(engine, w, o, history=history)
    assert engine.intake.transform_llm_output(session_id='sid', turn_id='resumed', response_text='Normal') is None


def test_an_owner_who_pastes_a_finished_wakes_prompt_is_never_silenced(engine):
    w = arm(engine)
    engine.tick()
    start(engine)
    o, = engine.store.list_occurrences(w.id)
    assert engine.store.finish(w.id, o.dedupe_key, attempt=o.attempt, outcome='done')
    clear_gateway_turn_registry()
    engine.intake = Intake(engine)
    before = engine.store.get_wake(w.id).model_turns
    replay(engine, w, o, history=resumed_history(engine, FAILED))
    assert engine.intake.transform_llm_output(session_id='sid', turn_id='resumed', response_text='Normal') is None
    assert engine.store.get_wake(w.id).model_turns == before


@pytest.mark.parametrize('comes_back', [True, False])
def test_a_replay_of_a_reminder_that_comes_back_is_told_to_stand_down(engine, comes_back):
    from heartbeat2.intake import VOID_TURN
    w = arm(engine, owner_requested=True); engine.tick(); start(engine)
    if comes_back:
        engine.intake.pre_api_request(session_id='sid', turn_id='turn', conversation_history=[], base_url='https://api.example', api_mode='chat')
    o, = engine.store.list_occurrences(w.id); engine.interrupt(o, 'restart')
    clear_gateway_turn_registry(); engine.intake = Intake(engine)
    out = replay(engine, w, o, history=resumed_history(engine, FAILED))
    assert (out == {'context': VOID_TURN}) is comes_back
    assert engine.store.get_wake(w.id).status == ('active' if comes_back else 'failed')
    assert engine.intake.transform_llm_output(session_id='sid', turn_id='resumed', response_text='Restored.') == '[SILENT]'
