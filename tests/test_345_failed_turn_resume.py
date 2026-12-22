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


@pytest.mark.parametrize('boundary', [
    {'role': 'assistant', 'content': 'Here is what I found.'},
    {'role': 'assistant', 'content': NOTICE, 'tool_calls': [{'id': 't1'}]},
], ids=['real-reply', 'notice-with-tool-call'])
def test_any_other_row_after_the_wake_prompt_still_ends_the_match(engine, boundary):
    w, o = interrupted(engine)
    replay(engine, w, o, history=resumed_history(w, o, boundary))
    assert engine.intake.transform_llm_output(session_id='sid', turn_id='resumed', response_text='Normal') is None
    assert engine.store.get_wake(w.id).model_turns == w.model_turns
