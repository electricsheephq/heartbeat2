"""A wake whose model call a planned stop interrupted resumes silently and is counted (#345).

On Hermes 0.21.x a planned stop writes its failed-turn notice as an assistant row after the wake's prompt and before
the resume note. The gateway replays that row without its display_kind, so the auto-resumed turn's reply reached the
chat."""
import pytest

from test_engine import engine, KEY
from test_v013b import NOTE, interrupted, replay

NOTICE = 'Your request was not processed. Send it again if you still want me to carry it out.'


def resumed_history(w, o, boundary):
    text = f'⟦pulse o:{w.id}/{o.dedupe_key} a:{o.attempt}⟧\nWake instructions'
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
    boundary = {'role': 'assistant', 'content': NOTICE, **({'display_kind': 'failed_turn'} if typed else {})}
    replay(engine, w, o, history=resumed_history(w, o, boundary))
    out = engine.intake.transform_llm_output(session_id='sid', turn_id='resumed', response_text='Session restored.')
    assert out == '[SILENT]'
    finish(engine)
    assert engine.store.get_wake(w.id).model_turns == w.model_turns + 1
    assert engine.daily(KEY)['model_turns'] == before + 1
    assert engine.store.get_wake(w.id).status_reason == 'resumed_after_restart'


def test_a_finished_answer_after_the_wake_prompt_still_ends_the_match(engine):
    w, o = interrupted(engine)
    replay(engine, w, o, history=resumed_history(w, o, {'role': 'assistant', 'content': 'Here is what I found.'}))
    assert engine.intake.transform_llm_output(session_id='sid', turn_id='resumed', response_text='Normal') is None
    assert engine.store.get_wake(w.id).model_turns == w.model_turns


CALL = {'role': 'assistant', 'content': '', 'tool_calls': [{'id': 't1', 'type': 'function',
                                                             'function': {'name': 'web_search', 'arguments': '{}'}}]}
RESULT = {'role': 'tool', 'tool_call_id': 't1', 'content': '{"results": []}'}
OLD_NOTE = {'role': 'user', 'content': NOTE}  # Hermes replays an earlier note as a plain row.


def wake_rows(w, o, *after):
    text = f'⟦pulse o:{w.id}/{o.dedupe_key} a:{o.attempt}⟧\nWake instructions'
    return [{'role': 'user', 'content': 'owner'}, {'role': 'assistant', 'content': 'reply'},
            {'role': 'user', 'content': text}, *after,
            {'role': 'user', 'content': NOTE, 'display_kind': 'internal_notification'}]


@pytest.mark.parametrize('after', [
    [CALL, RESULT],                                          # Stopped after a tool call: Hermes writes no notice (#399).
    [CALL, RESULT, CALL],                                    # Stopped while a second call ran.
    [{'role': 'assistant', 'content': NOTICE}, OLD_NOTE, {'role': 'assistant', 'content': NOTICE}],  # Two stops (#400).
    [CALL, RESULT, OLD_NOTE, {'role': 'assistant', 'content': NOTICE}],
], ids=['after-tool-call', 'mid-second-call', 'two-stops', 'tool-call-then-second-stop'])
def test_a_wake_stopped_mid_turn_resumes_silently(engine, after):
    w, o = interrupted(engine)
    before = engine.daily(KEY)['model_turns']
    replay(engine, w, o, history=wake_rows(w, o, *after))
    out = engine.intake.transform_llm_output(session_id='sid', turn_id='resumed', response_text='Session restored.')
    assert out == '[SILENT]'
    finish(engine)
    assert engine.store.get_wake(w.id).model_turns == w.model_turns + 1
    assert engine.daily(KEY)['model_turns'] == before + 1
    assert engine.store.get_wake(w.id).status_reason == 'resumed_after_restart'


def test_an_owner_turn_stopped_after_a_tool_call_is_never_silenced(engine):
    # The walk ends at the owner's own message, which carries no wake marker.
    w, o = interrupted(engine)
    text = f'⟦pulse o:{w.id}/{o.dedupe_key} a:{o.attempt}⟧\nWake instructions'
    history = [{'role': 'user', 'content': text}, {'role': 'assistant', 'content': 'done'},
               {'role': 'user', 'content': 'Find me a flight.'}, CALL, RESULT,
               {'role': 'user', 'content': NOTE, 'display_kind': 'internal_notification'}]
    replay(engine, w, o, history=history)
    assert engine.intake.transform_llm_output(session_id='sid', turn_id='resumed', response_text='Normal') is None
    assert engine.store.get_wake(w.id).model_turns == w.model_turns
