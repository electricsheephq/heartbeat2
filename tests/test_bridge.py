"""B2 bridge acceptance through the real store, tool, command and wake hooks."""
from dataclasses import replace
import os
import re
import sqlite3
import sys
from types import SimpleNamespace as NS

import pytest

from conftest import clear_gateway_turn_registry
from heartbeat2 import commands, grants, own_time_file
from heartbeat2.bridge import hook_context_limit
from heartbeat2.intake import Intake
from heartbeat2.model import Session, Span, Wake
from test_dblock_l0 import write_clock
from test_engine import KEY, arm, end, engine, pending
from test_own_time_spans import open_span
from test_telegram_grants import rig
from test_v013b import replay
from test_v03_u3 import own

THREAD = {'title': 'Canary bridge title', 'pointer': 'https://example.invalid/bridge-canary',
          'stopped_at': 'Canary bridge stopping point'}
THREAD_CONTEXT = '\n'.join([f"Active thread: {THREAD['title']}", f"Pointer: {THREAD['pointer']}",
                            f"Where you stopped: {THREAD['stopped_at']}"])


def bridge(e, op, sid='sid', **kwargs):
    return e.tool.handle({'action': 'bridge', 'op': op, **kwargs}, session_id=sid)


def mark(e, key=KEY):
    e.store.set_meta('private_chat:' + key, '1')


def start_private(e, wake, slot='turn', *, row=True, sid='sid'):
    e.dispatch(pending(e, e.store.get_wake(wake.id), slot))
    text, dest = e.ctx.calls[-1]
    assert dest == wake.session_key
    history = [{'role': 'user', 'content': text}] if row is True else row
    result = e.intake.pre_llm_call(session_id=sid, turn_id='turn', user_message=text,
                                   platform=wake.platform, conversation_history=history)
    assert e.store.get_occurrence(wake.id, slot).state == 'started'
    return result


@pytest.mark.parametrize('bad', [
    {'sender': '62'}, {'sender': ''}, {'bot': True}, {'internal': True}, {'ingress': False},
    {'use_rewrite': False}, {'control': False}, {'kind': 'text'}, {'other_task': True},
    {'mid': 'opaque'}, {'source_values': {'thread_id': '12'}},
    {'source_values': {'message_id': '999'}}, {'source_values': {'user_id': '63'}},
    {'source_values': {'internal': True}}, {'live_source_values': {'internal': True}},
    {'live_source_values': {'chat_id': 'other'}}, {'raw': 'ordinary text'},
    {'raw': '/pulse@otherbot private here'},
])
def test_private_group_refusals_write_nothing(rig, bad):
    from heartbeat2.grants import NOT_CHECKED
    before = rig.engine.store.connection.total_changes
    result = rig.send('private here', **bad)
    assert result in ('Only the owner can allow HeartBeat here.', NOT_CHECKED, '')
    # Ordinary human input is still counted by ingress when the purported
    # command has plain text in both the raw and normalized fields.
    if bad == {'raw': 'ordinary text'}:
        assert rig.engine.store.get_meta('private_chat:telegram:-10001234:11') is None
    else:
        assert rig.engine.store.connection.total_changes == before


def test_private_group_scope_actor_suffix_and_redelivery(rig):
    store = rig.engine.store
    assert 'now on' in rig.send('allow here', mid=10)
    assert 'private: on' not in rig.status()
    rig.gating = False
    before = store.connection.total_changes
    assert 'group_allow_admin_from' in rig.send('private here', mid=11)
    assert store.connection.total_changes == before
    rig.gating = True
    assert "can't see who reads" in rig.send('private here alone', mid=11, sender='', actor='61',
                                            raw='/pulse@Ownbot private here alone', text='/pulseprivate here alone')
    assert 'private: on (set by the owner)' in rig.status()
    assert 'private: on' not in rig.status(thread='12')
    assert 'off here' in rig.send('private off here', mid=12)
    assert 'already been handled' in rig.send('private here alone', mid=11)
    assert 'private: on' not in rig.status()
    assert 'who reads' in rig.send('private here alone', mid=13)
    assert 'revoked here' in rig.send('revoke here', mid=14)
    assert store.get_meta('private_chat:telegram:-10001234:11') == '0'
    assert 'predates' in rig.send('private here alone', mid=13)


@pytest.mark.parametrize('platform', ['telegram', 'slack'])
@pytest.mark.parametrize(('dm', 'group', 'sender', 'allowed'), [
    (['61'], [], '61', True), ([], ['61'], '61', True), ([], [], '61', False),
    (['61'], ['62'], '62', False), ([], ['61'], '62', False),
])
def test_private_dm_requires_affirmative_owner(rig, monkeypatch, dm, group, sender, allowed, platform):
    def lookup(gateway, source):
        members = dm if source.chat_type == 'dm' else group
        return NS(enabled=bool(members), is_admin=lambda who: not members or who in members)
    monkeypatch.setattr(sys.modules['gateway.slash_access'], 'policy_for_runner_source', lookup)
    store = rig.engine.store
    route = dict(chat='G-multiparty' if platform == 'slack' else 'dm', platform=platform, chat_type='dm',
                 thread=None, sender=sender, mid='opaque-id')
    before = store.connection.total_changes
    result = rig.send('private here', **route)
    key = 'private_chat:' + rig.env['KEY']
    if allowed:
        assert 'who reads' in result and store.get_meta(key) == '1'
        assert 'off here' in rig.send('private off here', **route) and store.get_meta(key) == '0'
    else:
        assert "Only the owner" in result and store.get_meta(key) is None
        assert store.connection.total_changes == before


def test_telegram_dm_old_private_command_cannot_undo_off(rig):
    store = rig.engine.store
    route = dict(chat='61', chat_type='dm', thread=None)
    assert 'who reads' in rig.send('private here', mid=10, **route)
    key = 'private_chat:' + rig.env['KEY']
    assert store.get_meta(key) == '1'
    assert 'off here' in rig.send('private off here', mid=11, **route)
    before = store.connection.total_changes
    reply = rig.send('private here', mid=10, **route)
    assert store.get_meta(key) == '0'
    assert 'already been handled' in reply
    assert store.connection.total_changes == before


def test_private_in_non_telegram_group_has_specific_refusal(rig):
    store = rig.engine.store
    before = store.connection.total_changes
    assert rig.send('private here', platform='slack') == (
        'Private marking works in a Telegram group or topic, or in a messaging DM.')
    assert store.connection.total_changes == before


@pytest.mark.parametrize('bad', [{'bot': True}, {'internal': True}, {'control': False}, {'ingress': False}])
def test_private_dm_requires_human_slash_ingress(rig, bad):
    before = rig.engine.store.connection.total_changes
    answer = 'Only the owner' if 'bot' in bad else "couldn't check who sent this"
    assert answer in rig.send('private off here', chat_type='dm', thread=None, **bad)
    assert rig.engine.store.connection.total_changes == before


@pytest.mark.parametrize('surface', ['desktop', 'tui'])
def test_local_private_commands_do_not_write(rig, surface):
    e = rig.engine
    before = e.store.connection.total_changes
    for args in ('private here', 'private off here'):
        rig.bind(platform='local', chat_type='dm', thread=None, bound={'SOURCE': surface})
        assert rig.handler(args).startswith('private_local_unsupported:')
    assert e.store.connection.total_changes == before
    local = Session(KEY, surface, 'dm', 'unit', 'sid')
    e.store.cas_session(KEY, {'platform': 'telegram'}, platform=surface)
    mark(e)
    assert not grants.private_chat(e.store, local)
    assert bridge(e, 'list') == {'error': 'private_chat_only'}


@pytest.mark.parametrize(('root', 'child', 'out'), [
    (None, '1', '1'), ('1', None, '1'), ('0', '1', '0'), ('1', '0', '0'), (None, '0', '0'),
])
def test_private_fold_explicit_off_wins(engine, root, child, out):
    s = engine.store
    s.cas_session(KEY, {'platform': 'telegram'}, platform='desktop')
    s.upsert_session(Session('child', 'tui', 'dm', 'child', 'child-sid'))
    for key, flag in [(KEY, root), ('child', child)]:
        if flag is not None:
            s.set_meta('private_chat:' + key, flag)
    assert s.fold_chat(KEY, ['child']) == {'child'}
    assert s.get_meta('private_chat:' + KEY) == out
    assert s.get_meta('private_chat:child') is None
    assert not grants.private_chat(s, s.get_session(KEY))


def test_unique_index_and_bridge_tool_operations(engine):
    e, s = engine, engine.store
    mark(e)
    start_private(e, own(e))
    assert bridge(e, 'shelve') == {'error': 'no_active_thread'}
    one = bridge(e, 'set', **THREAD)
    assert set(one) == {'ok', 'id', 'state'} and re.fullmatch(r't_[0-9a-f]{8}', one['id'])
    assert one['state'] == 'active'
    with pytest.raises(sqlite3.IntegrityError, match='UNIQUE'):
        s.connection.execute("""INSERT INTO bridge_threads (id,title,stopped_at,state,created_at,updated_at,last_touched_at)
                                VALUES ('t_deadbeef','Two','','active',0,0,0)""")
    assert bridge(e, 'set', **{**THREAD, 'title': 'Edited'}) == one
    assert bridge(e, 'shelve') == {**one, 'state': 'shelved'}
    two = bridge(e, 'set', title='New thread', stopped_at='')
    assert two['id'] != one['id']
    assert bridge(e, 'switch', id=one['id']) == one
    assert bridge(e, 'done', id=one['id']) == {**one, 'state': 'done'}
    rows = {row['id']: row for row in bridge(e, 'list')['threads']}
    assert rows[one['id']] == {**THREAD, 'title': 'Edited', 'id': one['id'], 'state': 'done'}
    assert rows[two['id']]['state'] == 'shelved' and rows[two['id']]['pointer'] is None
    assert bridge(e, 'switch', id='missing') == {'error': 'bridge_thread_required'}
    assert bridge(e, 'done', id='t_deadbeef') == {'error': 'unknown_thread'}
    assert bridge(e, 'bogus') == {'error': 'unknown_bridge_op'}
    assert bridge(e, 'tuck') == {'error': 'invalid_postcard_text'}
    assert bridge(e, 'withdraw') == {'error': 'postcard_id_required'}
    assert bridge(e, 'import') == {'error': 'invalid_import'}
    tucked = bridge(e, 'tuck', text='future card')
    assert tucked['ok'] and tucked['state'] == 'tucked'
    assert bridge(e, 'withdraw', id=tucked['id']) == {**tucked, 'state': 'withdrawn'}
    assert bridge(e, 'import', path='./future.md', split='rule', state='archived')['error'] == 'import_file'
    for key, limit in [('title', 80), ('pointer', 300), ('stopped_at', 2000)]:
        assert bridge(e, 'set', **{**THREAD, key: 'x' * (limit + 1)})['error'] == 'invalid_bridge_text'
    assert not s.bridge_active_id()


@pytest.mark.parametrize('kind', ['ordinary', 'other_wake', 'other_sid', 'invalid', 'replay'])
def test_bridge_rejects_non_own_time_or_invalid_flight(engine, kind):
    e = engine
    mark(e)
    e.store.bridge_set(**THREAD)
    sid = 'sid'
    if kind == 'ordinary':
        assert e.intake.pre_llm_call(session_id=sid, turn_id='turn', user_message='Hello') is None
    else:
        w = arm(e, 'self') if kind == 'other_wake' else own(e)
        if kind == 'other_wake':
            assert start_private(e, w) is None
        else:
            assert start_private(e, w)['context']
        if kind == 'other_sid':
            sid = 'other'
        elif kind == 'invalid':
            e.intake.flights[sid].invalid = True
        elif kind == 'replay':
            o = e.store.get_occurrence(w.id, 'turn')
            e.interrupt(o, 'restart')
            clear_gateway_turn_registry()
            e.intake = Intake(e)
            assert replay(e, w, o) is None and e.intake.flights[sid].invalid
    assert bridge(e, 'list', sid=sid) == {'error': 'own_time_only'}


@pytest.mark.parametrize('row', [None, [], [None], [{'role': 'assistant', 'content': 'text'}],
                                  [{'role': 'user', 'content': [{'type': 'text', 'text': 'media'}]}]])
def test_bridge_only_injects_into_plain_user_rows(engine, row):
    mark(engine)
    engine.store.bridge_set(**THREAD)
    assert start_private(engine, own(engine), row=row) is None


@pytest.mark.parametrize('short_by', [0, 1])
def test_bridge_context_exact_spill_limit(engine, monkeypatch, short_by):
    mark(engine)
    engine.store.bridge_set(**THREAD)
    monkeypatch.setitem(sys.modules, 'tools.hook_output_spill', NS(get_spill_config=lambda: {
        'enabled': True, 'max_chars': len(THREAD_CONTEXT) - short_by,
    }))

    result = start_private(engine, own(engine))
    assert result == (None if short_by else {'context': THREAD_CONTEXT})


def test_bridge_context_kept_when_spill_config_read_raises(engine, monkeypatch):
    def broken_config():
        raise RuntimeError('synthetic config read failure')

    mark(engine)
    engine.store.bridge_set(**THREAD)
    monkeypatch.setitem(sys.modules, 'tools.hook_output_spill', NS(get_spill_config=broken_config))

    assert start_private(engine, own(engine)) == {'context': THREAD_CONTEXT}
    assert hook_context_limit() == 10_000


@pytest.mark.parametrize(('platform', 'thread', 'private'), [
    ('telegram', None, False), ('slack', None, False), ('telegram', '11', True), ('telegram', '12', False),
])
def test_bridge_context_and_ops_are_scoped(engine, platform, thread, private):
    e, s = engine, engine.store
    chat_type = 'group' if thread else 'dm'
    chat_id = '-10001234' if thread else 'G-multiparty'
    s.upsert_session(Session(KEY, platform, chat_type, chat_id, 'sid', thread_id=thread))
    s.cas_session(KEY, {'current_session_id': 'sid'}, platform=platform, chat_type=chat_type,
                  chat_id=chat_id, thread_id=thread)
    s.set_meta('grant:telegram:-10001234:11', '{}')
    s.set_meta('grant:telegram:-10001234:12', '{}')
    s.set_meta('private_chat:telegram:-10001234:11', 'alone')
    e.policy = replace(e.policy, own_time_hours=2)
    s.set_meta('own_time_on:' + KEY, '1')
    s.bridge_set(**THREAD)
    w = arm(e, 'self', platform=platform, chat_type=chat_type, chat_id=chat_id, thread_id=thread,
            trigger_json={'own_time': True})
    context = start_private(e, w)
    result = bridge(e, 'list')
    if private:
        assert all(value in context['context'] for value in THREAD.values())
        assert result['threads'][0]['title'] == THREAD['title']
    else:
        assert context is None and result == {'error': 'private_chat_only'}


def test_untouched_counts_only_settled_private_own_time_turns(engine, monkeypatch):
    e, s = engine, engine.store
    mark(e)
    w = own(e)
    tid = s.bridge_set(**THREAD)

    def untouched():
        return s.bridge_threads_text(context=True)[0]['untouched_turns']

    for number in range(3):
        ctx = start_private(e, w, f'idle-{number}')
        assert 'shelve or switch?' not in ctx['context']
        end(e)
        e.clock.advance(1800)
    assert untouched() == 3
    ctx = start_private(e, w, 'ask')
    assert "in 3 own-time turns: shelve or switch?" in ctx['context']
    e.intake.on_session_end(session_id='sid', turn_id='turn', failed=True)
    assert untouched() == 3
    e.clock.advance(1800)
    assert 'shelve or switch?' not in start_private(e, w, 'skip')['context']
    s.set_meta('private_chat:' + KEY, '0')
    assert bridge(e, 'list') == {'error': 'private_chat_only'}
    end(e)
    assert untouched() == 3
    e.clock.advance(1800)
    mark(e)
    start_private(e, w, 'touch')
    assert bridge(e, 'set', **THREAD)['id'] == tid
    end(e)
    assert untouched() == 0 and s.bridge_threads_text(context=True)[0]['asked_shelve_at'] is None

    # An own-time completion in another qualifying chat ages the same thread.
    other, sid = 'other-chat', 'other-sid'
    s.upsert_session(Session(other, 'telegram', 'dm', 'other', sid))
    mark(e, other)
    monkeypatch.setattr(e.tool, 'session_key_fn', lambda: other)
    wake = s.create_wake(Wake(other, 'Own time', 'self', platform='telegram', chat_type='dm',
                              chat_id='other', armed_session_id=sid, trigger_json={'own_time': True}))
    start_private(e, wake, 'elsewhere', sid=sid)
    e.intake.on_session_end(session_id=sid, turn_id='turn', completed=True)
    assert untouched() == 1


@pytest.mark.parametrize('touch', [False, True])
def test_legacy_flight_initializes_bridge_touches(engine, touch):
    e, s = engine, engine.store
    mark(e)
    thread_id = s.bridge_set(**THREAD)
    wake = own(e)
    start_private(e, wake, 'legacy')
    vars(e.intake.flights['sid']).pop('bridge_touches', None)
    if touch:
        assert bridge(e, 'set', **THREAD)['id'] == thread_id
    end(e)
    assert s.get_occurrence(wake.id, 'legacy').state == 'done'
    assert s.bridge_threads_text(context=True)[0]['untouched_turns'] == (0 if touch else 1)


@pytest.mark.parametrize('condition', ['ready', 'too_recent', 'only_two', 'older_than_week', 'other_thread', 'unassigned'])
def test_still_this_one_needs_matching_recent_profile_history(engine, condition):
    e, s = engine, engine.store
    w = own(e)
    mark(e)
    tid = s.bridge_set(**THREAD)
    week = 7 * 86400
    now = e.clock.now()
    count = 2 if condition == 'only_two' else 3
    for index in range(count):
        age = {'too_recent': week - 3600, 'older_than_week': week + 3600}.get(condition, week)
        opened = now - age + index
        closed = now - index - 60 if condition != 'older_than_week' else now - week - 1
        thread_id = {'other_thread': 't_deadbeef', 'unassigned': None}.get(condition, tid) if index == 1 else tid
        s.span_create(Span(f'profile-chat-{index}', w.id, opened, closed, 1, 900, id=f'sp_{index:08x}',
                           thread_id=thread_id, closed_at=closed, close_reason='done'))
    # A regular own-time turn does not consume the question.
    assert 'still this one?' not in start_private(e, w, 'regular')['context']
    end(e)
    e.clock.advance(1800)
    span, _ = open_span(e, turns=2)
    result = start_private(e, w, f'span:{span.id}:1')
    if condition == 'ready':
        assert "Your last 3 spans all went to 'Canary bridge title': still this one?" in result['context']
    else:
        assert 'still this one?' not in result['context']
    assert s.span_get(span.id).thread_id == tid
    end(e)
    e.clock.advance(1800)
    if condition == 'ready':
        s.bridge_set(**THREAD)
        assert s.bridge_threads_text(context=True)[0]['asked_still_at'] == now + 1800
    assert bridge(e, 'list')['error'] == 'own_time_only'
    assert 'still this one?' not in start_private(e, w, f'span:{span.id}:2')['context']


def test_span_records_thread_at_each_start_and_can_clear_it(engine):
    e, s = engine, engine.store
    w = own(e)
    mark(e)
    one = s.bridge_set(**THREAD)
    span, _ = open_span(e, turns=3)
    start_private(e, w, f'span:{span.id}:1')
    assert s.span_get(span.id).thread_id == one
    assert bridge(e, 'shelve')['ok']
    two = bridge(e, 'set', **THREAD)['id']
    end(e)
    e.clock.advance(900)
    start_private(e, w, f'span:{span.id}:2')
    assert s.span_get(span.id).thread_id == two
    assert bridge(e, 'done', id=two)['ok']
    end(e)
    e.clock.advance(900)
    assert start_private(e, w, f'span:{span.id}:3')['context'].startswith('Shelf')
    assert s.span_get(span.id).thread_id is None


def test_pointer_checks_confined_files_and_directories_without_reading(monkeypatch, tmp_path):
    workspace = tmp_path / 'work'
    home = workspace / '.profile'
    home.mkdir(parents=True)
    (workspace / 'inside.md').write_text('must never read')
    (workspace / 'single.md').touch()
    (workspace / 'empty').mkdir()
    os.mkfifo(workspace / 'pipe')
    os.link(workspace / 'inside.md', workspace / 'linked.md')
    (workspace / 'escape').symlink_to(tmp_path / 'outside.md')
    (home / 'secret').touch()
    manager = NS(home_path=home)
    monkeypatch.setattr(own_time_file, '_workspace', lambda _: workspace)
    real_open = os.open

    def open_directory(path, flags, **kwargs):
        assert flags & os.O_DIRECTORY and flags & os.O_NOFOLLOW
        assert path != 'playbox'
        return real_open(path, flags, **kwargs)

    stat = own_time_file.stat_workspace_path
    # Restore os.open before pytest removes this test's temporary directory.
    with monkeypatch.context() as fs_patch:
        fs_patch.setattr(os, 'open', open_directory)
        assert stat('./absent/file', manager) == ('missing', '')
        assert stat('./empty', manager) == ('found', '')
        assert stat('./inside.md', manager) == ('not_checked', 'file has multiple hard links')
        assert stat('./escape', manager) == ('not_checked', 'outside the workspace')
        assert stat('../missing', manager) == ('not_checked', 'outside the workspace')
        assert stat('./.profile/secret', manager) == ('not_checked', 'inside the Hermes home')
        assert stat('./.profile/absent', manager) == ('not_checked', 'inside the Hermes home')
        assert stat('./pipe', manager) == ('not_checked', 'not a file or directory')
        assert stat('~/not-checked', manager) == ('not_checked', "home-relative paths aren't checked")
        assert stat('./playbox/document', manager, playbox=['playbox']) == ('not_checked', 'playbox paths are not checked')

        assert stat(str(workspace / 'single.md'), manager) == ('found', '')
    def protected(_):
        raise ValueError('protected file')
    monkeypatch.setattr(own_time_file, 'check_file_read', protected)
    assert stat('./single.md', manager) == ('not_checked', 'file unreadable or protected')
    monkeypatch.setattr(own_time_file, '_workspace', lambda _: None)
    assert stat('./absent', manager) == ('not_checked', 'the terminal runs on another host')


@pytest.mark.parametrize(('playbox', 'directory'), [('~/mind', 'mind'), ('tests', 'TESTS')])
def test_pointer_refuses_playbox_spellings_before_resolving(monkeypatch, tmp_path, playbox, directory):
    (tmp_path / directory).mkdir()
    (tmp_path / directory / 'x').touch()
    home = tmp_path / '.profile'
    home.mkdir()
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setattr(own_time_file, '_workspace', lambda _: tmp_path)
    resolve = own_time_file.Path.resolve

    def reject_playbox_resolve(path, *args, **kwargs):
        assert path != tmp_path / directory / 'x', 'resolved a playbox pointer'
        return resolve(path, *args, **kwargs)

    monkeypatch.setattr(own_time_file.Path, 'resolve', reject_playbox_resolve)
    assert own_time_file.stat_workspace_path(f'./{directory}/x', NS(home_path=home), playbox=[playbox]) == (
        'not_checked', 'playbox paths are not checked')


@pytest.mark.parametrize(('playbox', 'pointer', 'expected'), [
    pytest.param('~/TESTS', './TESTS/x', ('not_checked', 'playbox paths are not checked'), id='home'),
    pytest.param('TESTS', './TESTS/x', ('not_checked', 'playbox paths are not checked'), id='relative'),
    pytest.param('{workspace}/TESTS', './TESTS/x', ('not_checked', 'playbox paths are not checked'), id='absolute'),
    pytest.param('~/TESTS', './public.md', ('found', ''), id='non-playbox'),
])
def test_pointer_checks_playboxes_in_symlinked_workspace(monkeypatch, tmp_path, playbox, pointer, expected):
    real_workspace = tmp_path / 'real'
    (real_workspace / 'TESTS').mkdir(parents=True)
    (real_workspace / 'TESTS' / 'x').touch()
    (real_workspace / 'public.md').touch()
    workspace = tmp_path / 'linked'
    workspace.symlink_to(real_workspace, target_is_directory=True)
    home = tmp_path / '.profile'
    home.mkdir()
    monkeypatch.setenv('HOME', str(workspace))
    monkeypatch.setattr(own_time_file, '_workspace', lambda _: workspace)
    resolve = own_time_file.Path.resolve
    playbox_roots = (workspace / 'TESTS', real_workspace / 'TESTS')

    def reject_playbox_resolve(path, *args, **kwargs):
        assert not any(path.is_relative_to(root) for root in playbox_roots), 'resolved a playbox path'
        return resolve(path, *args, **kwargs)

    monkeypatch.setattr(own_time_file.Path, 'resolve', reject_playbox_resolve)
    assert own_time_file.stat_workspace_path(
        pointer, NS(home_path=home), playbox=[playbox.format(workspace=workspace)],
    ) == expected


@pytest.mark.parametrize(('workspace', 'user_home', 'playbox', 'directory'), [
    pytest.param('other/../linked', 'home', 'TESTS', 'TESTS', id='normalized-workspace'),
    pytest.param('linked', 'home', '{tmp}/LINKED/TESTS', 'TESTS', id='casefolded-workspace'),
    pytest.param('real', 'linked', '~/TESTS', 'TESTS', id='home-rebase-only'),
    pytest.param('linked', 'home', '{tmp}/linked/TESTS', 'TESTS', id='workspace-rebase-only'),
    pytest.param('opt/sqlite/bin/..', 'home', 'include', 'include', id='symlink-before-parent'),
    pytest.param('opt/sqlite', 'home', '{tmp}/opt/SQLITE/include', 'include', id='casefolded-nested-symlink'),
])
def test_pointer_rebases_playbox_lexically(monkeypatch, tmp_path, workspace, user_home, playbox, directory):
    real_workspace = tmp_path / 'real'
    (real_workspace / directory).mkdir(parents=True)
    (real_workspace / directory / 'x').touch()
    (real_workspace / 'public.md').touch()
    (real_workspace / 'bin').mkdir()
    for name in ('other', 'opt', 'home', '.profile'):
        (tmp_path / name).mkdir()
    aliases = ('linked', 'opt/sqlite')
    for alias in aliases:
        (tmp_path / alias).symlink_to(real_workspace, target_is_directory=True)
    monkeypatch.setenv('HOME', str(tmp_path / user_home))
    monkeypatch.setattr(own_time_file, '_workspace', lambda _: tmp_path / workspace)
    resolve = own_time_file.Path.resolve
    playbox_roots = tuple(str(tmp_path / base / directory).casefold() for base in ('real', *aliases))

    def reject_playbox_resolve(path, *args, **kwargs):
        spelling = os.path.normpath(path).casefold()
        assert not any(spelling == root or spelling.startswith(root + os.sep) for root in playbox_roots), (
            'resolved a playbox path')
        return resolve(path, *args, **kwargs)

    monkeypatch.setattr(own_time_file.Path, 'resolve', reject_playbox_resolve)
    assert own_time_file.stat_workspace_path(
        f'./{directory}/x', NS(home_path=tmp_path / '.profile'), playbox=[playbox.format(tmp=tmp_path)],
    ) == ('not_checked', 'playbox paths are not checked')
    assert own_time_file.stat_workspace_path(
        './public.md', NS(home_path=tmp_path / '.profile'), playbox=[playbox.format(tmp=tmp_path)],
    ) == ('found', '')


def test_bridge_workspace_lookup_is_named_in_slow_write(engine, write_clock, monkeypatch, tmp_path, caplog):
    mark(engine)
    workspace = tmp_path / 'work'
    workspace.mkdir()
    (workspace / 'x').touch()
    engine.ctx._manager.home_path = tmp_path

    def slow_workspace(_):
        write_clock.advance(0.5)
        return workspace

    monkeypatch.setattr(own_time_file, '_workspace', slow_workspace)
    engine.store.bridge_set('Active', './x', 'Continue here')
    with caplog.at_level('INFO', logger='heartbeat2'):
        assert 'Pointer: ./x (found)' in start_private(engine, own(engine))['context']
    assert any(message.startswith('heartbeat2 slow write ') and 'bridge_pointer=0.500s' in message
               for message in caplog.messages)


def test_shelf_titles_only_newest_five_and_pointer_label(engine, monkeypatch, tmp_path):
    e, s = engine, engine.store
    mark(e)
    e.ctx._manager.home_path = tmp_path
    workspace = tmp_path / 'work'
    workspace.mkdir()
    monkeypatch.setattr(own_time_file, '_workspace', lambda _: workspace)
    for i in range(6):
        s.bridge_set(f'Shelved title {i}', '/not-on-shelf', 'private shelf body')
        s.bridge_change_state('shelve', None)
    s.bridge_set('Active', './missing.md', 'Continue here')
    ctx = start_private(e, own(e))['context']
    assert '(missing: it isn\'t there now; say so and pick up from where you stopped)' in ctx
    assert ctx.splitlines()[-5:] == [f'- Shelved title {i}' for i in range(5, 0, -1)]
    assert 'Shelved title 0' not in ctx and 'private shelf body' not in ctx and '/not-on-shelf' not in ctx


def test_disabled_and_unused_preserves_ordinary_wake(engine, monkeypatch):
    e = engine
    e.policy = replace(e.policy, own_time_span_minutes=0)
    w = own(e)
    assert start_private(e, w) is None
    assert end(e) == '[SILENT]'
    assert not e.store.span_list(KEY)
    monkeypatch.setattr(commands, 'session_env', lambda name: KEY if name == 'HERMES_SESSION_KEY' else '')
    status = commands.handle('status', NS(get_engine=lambda: e))
    assert 'private:' not in status and 'span open' not in status
