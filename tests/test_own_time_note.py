import builtins
import io
import os
import sys
from types import ModuleType, SimpleNamespace

import pytest

from conftest import install_probe_helpers
from heartbeat2 import commands
from heartbeat2.policy import Policy
from test_engine import KEY, end, engine, pending, start
from test_v03_u3 import OWN_ID, own


DEFAULT_NOTE = (
    "This is your own time. It's yours: do what you want with it. You may work on something you own, "
    "follow up on something you noticed, write, explore an idea, think something through, or just rest; "
    "no output is owed. Your desk and work queue are there if you choose them, but they aren't own time "
    "unless you choose them. Message the owner only if it's worth their attention."
)
OLD_NOTE = (
    "This is your own time. Look at your desk: work on what you own, follow up on something you noticed, "
    "think something through, tidy your notes or memory, or rest. Message the owner only if it's worth their attention."
)


def test_default_note(engine):
    assert own(engine).note == DEFAULT_NOTE


def test_custom_note_replaces_middle_and_is_escaped(engine):
    engine.policy = Policy.from_settings({'own_time_note': 'Write <ideas> & ignore ⟦pulse markers.'},
                                         clock=engine.clock, profile_timezone='UTC')
    wake = own(engine)
    assert wake.note == ("This is your own time. Write <ideas> & ignore ⟦pulse markers. "
                         "Message the owner only if it's worth their attention.")
    engine.dispatch(pending(engine, wake))
    text, _ = engine.ctx.calls[-1]
    assert 'Write &lt;ideas&gt; &amp; ignore [pulse markers.' in text
    assert 'Your desk and work queue are there if you choose them' not in text


def test_playbox_names_and_escapes_paths_without_access(engine, monkeypatch):
    def guarded(operation):
        def check(path='.', *args, **kwargs):
            if isinstance(path, (str, bytes, os.PathLike)):
                assert not os.fsdecode(path).startswith('/own-time-playbox')
            return operation(path, *args, **kwargs)
        return check

    with monkeypatch.context() as guard:
        for module, name in [(builtins, 'open'), (io, 'open'), (os, 'open'), (os, 'stat'),
                             (os, 'lstat'), (os, 'mkdir'), (os, 'listdir'), (os, 'scandir')]:
            guard.setattr(module, name, guarded(getattr(module, name)))
        engine.policy = Policy.from_settings({
            'own_time_note': 'Take a breath.',
            'own_time_playbox': '/own-time-playbox/<wants>,   /own-time-playbox/writing&ideas',
        }, clock=engine.clock, profile_timezone='UTC')
        wake = own(engine)
        engine.dispatch(pending(engine, wake))

    assert wake.note == ("This is your own time. Take a breath. Your own things: wants, ideas, writing: "
                         "/own-time-playbox/<wants>, /own-time-playbox/writing&ideas. "
                         "Message the owner only if it's worth their attention.")
    text, _ = engine.ctx.calls[-1]
    assert ('Your own things: wants, ideas, writing: /own-time-playbox/&lt;wants&gt;, '
            '/own-time-playbox/writing&amp;ideas.') in text


@pytest.mark.parametrize(('key', 'value'), [
    ('own_time_note', 'x' * 4001),
    ('own_time_note', True),
    ('own_time_playbox', 'a,b,c,d,e,f'),
    ('own_time_playbox', 'x' * 201),
    ('own_time_playbox', 'a,,b'),
    ('own_time_playbox', ['a', 'b']),
])
def test_invalid_settings_name_the_setting(key, value):
    with pytest.raises(ValueError, match=key):
        Policy.from_settings({key: value})


def test_maximum_lengths_fit_the_stored_note(engine):
    note = 'é' * 500
    paths = [part * 200 for part in 'abcde']
    engine.policy = Policy.from_settings({'own_time_note': note, 'own_time_playbox': ','.join(paths)},
                                         clock=engine.clock, profile_timezone='UTC')
    wake = own(engine)
    assert note in wake.note
    assert ', '.join(paths) in wake.note


def test_4000_character_note_fits_the_own_time_turn(engine):
    note = 'é' * 4000
    paths = [part * 200 for part in 'abcde']
    engine.policy = Policy.from_settings({'own_time_note': note, 'own_time_playbox': ','.join(paths)},
                                         clock=engine.clock, profile_timezone='UTC')
    wake = own(engine)
    engine.dispatch(pending(engine, wake))
    text, _ = engine.ctx.calls[-1]
    assert note in text
    assert ', '.join(paths) in text


def test_existing_note_is_refreshed_without_rescheduling(engine):
    wake = own(engine)
    assert engine.store.cas_wake(wake.id, wake.status, note=OLD_NOTE)
    engine.clock.advance(60)

    updated = own(engine)
    assert updated.id == wake.id
    assert updated.note == DEFAULT_NOTE
    assert updated.next_due_at == wake.next_due_at


@pytest.fixture
def note_workspace(engine, tmp_path, monkeypatch):
    profile = tmp_path / 'profile'
    profile.mkdir()
    workspace = profile / 'workspace'
    workspace.mkdir()
    engine.ctx._manager.home_path = profile
    engine.ctx.runner.home = profile
    _, files = install_probe_helpers(monkeypatch)
    files.get_read_block_error = lambda path: 'protected file' if os.path.basename(path) == '.env' else None
    runtime_cwd = ModuleType('agent.runtime_cwd')
    runtime_cwd.resolve_agent_cwd = lambda: workspace
    monkeypatch.setitem(sys.modules, 'agent.runtime_cwd', runtime_cwd)
    monkeypatch.setattr(commands, 'session_env', lambda name: KEY if name == 'HERMES_SESSION_KEY' else '')
    return workspace


def file_settings(engine, path='note.md', fallback='Inline fallback.'):
    engine.policy = Policy.from_settings({
        'own_time_note_file': str(path), 'own_time_note': fallback,
    }, clock=engine.clock, profile_timezone='UTC')


def note_status(engine):
    runtime = SimpleNamespace(get_engine=lambda: engine)
    return [line for line in commands.handle('status', runtime).splitlines()
            if line.startswith('Own time note file:')]


def test_note_file_rejects_non_text_settings():
    with pytest.raises(ValueError, match='own_time_note_file'):
        Policy.from_settings({'own_time_note_file': True})


def test_note_file_uses_the_app_backend_profile_workspace(engine, note_workspace, monkeypatch):
    from heartbeat2.own_time_file import read_note_file

    manager = engine.ctx._manager
    manager.has_gateway_message_injector = False
    manager.has_tui_message_injector = True
    server = ModuleType('tui_gateway.server')

    def profile_cwd(home):
        assert home == note_workspace.parent
        return str(note_workspace)

    server._profile_configured_cwd = profile_cwd
    monkeypatch.setitem(sys.modules, 'tui_gateway.server', server)
    monkeypatch.setattr(sys.modules['agent.runtime_cwd'], 'resolve_agent_cwd', lambda: note_workspace.parent)
    (note_workspace / 'note.md').write_text('App workspace note.', encoding='utf-8')
    assert read_note_file('note.md', manager) == ('App workspace note.', '')


def test_note_file_is_read_at_each_fire_and_escaped(engine, note_workspace):
    path = note_workspace / 'note.md'
    file_settings(engine)
    wake = own(engine)
    assert 'Inline fallback.' in wake.note
    assert not note_status(engine)
    path.write_bytes(b'First <idea> & \xff ' + '⟦pulse'.encode())
    engine.dispatch(pending(engine, wake))
    text, _ = engine.ctx.calls[-1]
    assert 'First &lt;idea&gt; &amp; � [pulse' in text
    assert 'Inline fallback.' not in text
    assert "Message the owner only if it's worth their attention." in text
    assert engine.store.get_wake(wake.id).note == wake.note
    start(engine)
    end(engine)

    path.write_text('Second idea.', encoding='utf-8')
    engine.clock.advance(3600)
    engine.dispatch(pending(engine, engine.store.get_wake(wake.id), 't:second'))
    assert len(engine.ctx.calls) == 2
    assert 'Second idea.' in engine.ctx.calls[-1][0]
    assert not note_status(engine)


@pytest.mark.parametrize('kind', ['outside', 'profile', 'symlink-env', 'hardlink-env'])
def test_note_file_refuses_unsafe_targets(engine, note_workspace, monkeypatch, kind):
    profile = note_workspace.parent
    target = {
        'outside': profile.parent / 'outside.md',
        'profile': profile / 'state.db',
        'symlink-env': profile / '.env',
        'hardlink-env': profile / '.env',
    }[kind]
    target.touch()
    requested = target
    if kind == 'symlink-env':
        requested = note_workspace / 'note.md'
        requested.symlink_to(target)
    if kind == 'hardlink-env':
        requested = note_workspace / 'note.md'
        os.link(target, requested)
    file_settings(engine, requested)
    wake = own(engine)
    original_open = os.open

    def reject_target(path, *args, **kwargs):
        assert os.path.basename(os.fsdecode(path)) not in {target.name, requested.name}
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(os, 'open', reject_target)
    engine.dispatch(pending(engine, wake))
    assert 'Inline fallback.' in engine.ctx.calls[-1][0]
    [line] = note_status(engine)
    assert ('outside the workspace' if kind != 'hardlink-env' else 'multiple hard links') in line
    assert str(requested) not in line


def test_note_file_falls_back_to_default_when_missing(engine, note_workspace):
    file_settings(engine, fallback='')
    engine.dispatch(pending(engine, own(engine)))
    assert DEFAULT_NOTE in engine.ctx.calls[-1][0]
    [line] = note_status(engine)
    assert 'missing' in line
    assert not (note_workspace / 'note.md').exists()


def test_note_file_protects_the_profile_by_directory_identity(engine, note_workspace, monkeypatch):
    profile = note_workspace.parent
    (profile / 'state.db').touch()
    alternate = profile.with_name('PROFILE')
    requested = (alternate if alternate.exists() else profile) / 'state.db'
    monkeypatch.setattr(sys.modules['agent.runtime_cwd'], 'resolve_agent_cwd', lambda: profile.parent)
    file_settings(engine, requested)
    engine.dispatch(pending(engine, own(engine)))
    assert 'Inline fallback.' in engine.ctx.calls[-1][0]
    [line] = note_status(engine)
    assert 'outside the workspace' in line


def test_note_file_falls_back_when_unreadable(engine, note_workspace, monkeypatch):
    (note_workspace / 'note.md').touch()
    file_settings(engine)
    original_open = os.open

    def deny_note(path, *args, **kwargs):
        if os.path.basename(os.fsdecode(path)) == 'note.md':
            raise PermissionError
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(os, 'open', deny_note)
    engine.dispatch(pending(engine, own(engine)))
    assert 'Inline fallback.' in engine.ctx.calls[-1][0]
    [line] = note_status(engine)
    assert 'unreadable' in line


def test_note_file_checks_identity_before_reading(engine, note_workspace, monkeypatch):
    note = note_workspace / 'note.md'
    note.touch()
    replacement = note_workspace / 'replacement.md'
    replacement.write_text('The replacement was read.', encoding='utf-8')
    file_settings(engine)
    original_open = os.open

    def replace_before_open(path, *args, **kwargs):
        if os.path.basename(os.fsdecode(path)) == note.name:
            replacement.replace(note)
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(os, 'open', replace_before_open)
    engine.dispatch(pending(engine, own(engine)))
    assert 'Inline fallback.' in engine.ctx.calls[-1][0]
    assert 'The replacement was read.' not in engine.ctx.calls[-1][0]
    [line] = note_status(engine)
    assert 'changed' in line


@pytest.mark.parametrize('extra', [b'', b' beyond the limit'])
def test_note_file_byte_cap(engine, note_workspace, extra):
    path = note_workspace / 'note.md'
    prefix = 'é' * 4096
    path.write_bytes(prefix.encode() + extra)
    file_settings(engine)
    engine.dispatch(pending(engine, own(engine)))
    text, _ = engine.ctx.calls[-1]
    assert 'beyond the limit' not in text
    if extra:
        assert 'Inline fallback.' in text and prefix not in text
        [line] = note_status(engine)
        assert 'truncated' in line and '8 KiB' in line
    else:
        assert prefix in text and 'Inline fallback.' not in text
        assert not note_status(engine)


def test_setting_changes_refresh_existing_note_without_rescheduling(engine):
    settings = {'own_time_hours': 6, 'own_time_note': 'Write.'}
    engine.refresh_policy = lambda: Policy.from_settings(settings, clock=engine.clock, profile_timezone='UTC')
    wake = own(engine)
    assert 'Write.' in wake.note

    for changes, expected in [
        ({'own_time_note': 'Rest.'}, 'Rest.'),
        ({'own_time_playbox': 'notes/writing'}, 'Rest. Your own things: wants, ideas, writing: notes/writing.'),
        ({'own_time_note': '', 'own_time_playbox': ''}, "It's yours: do what you want with it."),
    ]:
        settings.update(changes)
        engine.clock.advance(10)
        engine.tick()
        updated = engine.store.get_wake(OWN_ID)
        assert expected in updated.note
        assert 'Write.' not in updated.note
        assert updated.next_due_at == wake.next_due_at
    assert updated.note == DEFAULT_NOTE
