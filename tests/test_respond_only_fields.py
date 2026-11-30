"""outcome, notify, summary and next_check belong to respond, like scratch: any other action refuses them instead of answering ok (#267)."""
import pytest

from test_engine import KEY, arm, engine, pending, start

FIELDS = {'next_check': '3h', 'outcome': 'progress', 'notify': True, 'summary': 'done the thing'}


@pytest.mark.parametrize('field', sorted(FIELDS))
@pytest.mark.parametrize('action', ['update', 'pause', 'cancel'])
def test_respond_only_field_on_another_action_is_refused_without_changes(engine, action, field):
    w = arm(engine, 'every')
    result = engine.tool.handle({'action': action, 'id': w.id, field: FIELDS[field]}, session_id='sid')
    assert result.get('error') == 'invalid_request', result
    assert field in result['detail'] and 'respond' in result['detail']
    assert engine.store.get_wake(w.id) == w


@pytest.mark.parametrize('field', sorted(FIELDS))
def test_respond_only_field_on_resume_is_refused(engine, field):
    w = arm(engine, 'every')
    assert engine.tool.handle({'action': 'pause', 'id': w.id}, session_id='sid').get('ok')
    paused = engine.store.get_wake(w.id)
    result = engine.tool.handle({'action': 'resume', 'id': w.id, field: FIELDS[field]}, session_id='sid')
    assert result.get('error') == 'invalid_request', result
    assert engine.store.get_wake(w.id) == paused


@pytest.mark.parametrize('field', sorted(FIELDS))
def test_respond_only_field_on_create_is_refused(engine, field):
    before = engine.store.list_wakes(KEY)
    result = engine.tool.handle({'action': 'create', 'note': 'check the build', field: FIELDS[field],
                                 'trigger': {'kind': 'at', 'at': 'in 2h'}}, session_id='sid')
    assert result.get('error') == 'invalid_request', result
    assert engine.store.list_wakes(KEY) == before


def test_null_counts_as_present_like_scratch(engine):
    w = arm(engine, 'every')
    result = engine.tool.handle({'action': 'update', 'id': w.id, 'next_check': None}, session_id='sid')
    assert result.get('error') == 'invalid_request', result
    assert engine.store.get_wake(w.id) == w


def test_refused_field_does_not_register_a_new_chat(engine):
    new_key = 'agent:main:telegram:dm:new-chat'
    engine.tool.session_key_fn = lambda: new_key
    result = engine.tool.handle({'action': 'list', 'outcome': 'done'}, session_id='other')
    assert result.get('error') == 'invalid_request', result
    assert engine.store.get_session(new_key) is None


def test_hints_name_the_right_action(engine):
    w = arm(engine, 'every')
    detail = engine.tool.handle({'action': 'update', 'id': w.id, 'next_check': '3h'}, session_id='sid')['detail']
    assert 'update trigger' in detail
    detail = engine.tool.handle({'action': 'update', 'id': w.id, 'outcome': 'done', 'summary': 'x'}, session_id='sid')['detail']
    assert 'outcome' in detail and 'summary' in detail and 'cancel' in detail


def test_scratch_refusal_text_is_unchanged(engine):
    w = arm(engine, 'every')
    detail = engine.tool.handle({'action': 'update', 'id': w.id, 'scratch': 'x'}, session_id='sid')['detail']
    assert detail == ("scratch is written with action: respond during the wake's own turn; "
                      'to change standing instructions, update note')


def test_respond_still_takes_every_field(engine):
    w = arm(engine, 'every')
    engine.dispatch(pending(engine, w))
    start(engine)
    result = engine.tool.handle({'action': 'respond', 'outcome': 'progress', 'notify': False,
                                 'summary': 'drafted notes', 'next_check': '3h', 'scratch': 'notes'}, session_id='sid')
    assert result.get('ok'), result
