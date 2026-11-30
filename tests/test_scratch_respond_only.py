"""Scratch is written only by respond in the wake's own turn; any other action refuses it instead of answering ok (#265)."""
import pytest

from test_engine import KEY, arm, engine


@pytest.mark.parametrize('args', [
    {'action': 'update', 'scratch': 'new notes'},
    {'action': 'update', 'note': 'new instructions', 'scratch': 'new notes'},
    {'action': 'pause', 'scratch': 'new notes'},
])
def test_scratch_outside_respond_is_refused_without_changes(engine, args):
    w = arm(engine)
    result = engine.tool.handle({'id': w.id, **args}, session_id='sid')
    assert result.get('error') == 'invalid_request', result
    assert 'respond' in result['detail'] and 'note' in result['detail']
    assert engine.store.get_wake(w.id) == w
    assert engine.store.get_session(KEY).enabled


def test_scratch_on_resume_of_a_paused_wake_is_refused(engine):
    w = arm(engine)
    assert engine.tool.handle({'action': 'pause', 'id': w.id}, session_id='sid').get('ok')
    paused = engine.store.get_wake(w.id)
    result = engine.tool.handle({'action': 'resume', 'id': w.id, 'scratch': 'new notes'}, session_id='sid')
    assert result.get('error') == 'invalid_request', result
    assert engine.store.get_wake(w.id) == paused


def test_refused_scratch_does_not_register_a_new_chat(engine, monkeypatch):
    new_key = 'agent:main:telegram:dm:new-chat'
    engine.tool.session_key_fn = lambda: new_key
    assert engine.store.get_session(new_key) is None
    result = engine.tool.handle({'action': 'list', 'scratch': ''}, session_id='other')
    assert result.get('error') == 'invalid_request', result
    assert engine.store.get_session(new_key) is None


def test_scratch_on_create_is_refused(engine):
    before = engine.store.list_wakes(KEY)
    result = engine.tool.handle({'action': 'create', 'note': 'check the build', 'scratch': 'x',
                                 'trigger': {'kind': 'at', 'at': 'in 2h'}}, session_id='sid')
    assert result.get('error') == 'invalid_request', result
    assert engine.store.list_wakes(KEY) == before


def test_update_without_scratch_still_works(engine):
    w = arm(engine)
    result = engine.tool.handle({'action': 'update', 'id': w.id, 'note': 'new instructions'}, session_id='sid')
    assert result.get('ok'), result
    assert engine.store.get_wake(w.id).note == 'new instructions'
