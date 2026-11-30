"""Read a bounded owner note from the Hermes workspace at dispatch."""
from contextlib import ExitStack
from hashlib import sha256
import os
from pathlib import Path
import stat

from .probes import check_file_read

NOTE_FILE_LIMIT = 8192
NOTE_FILE_STATUS = 'own_time_note_file_status'


def note_file_digest(setting):
    return sha256(setting.encode('utf-8', 'surrogatepass')).hexdigest()


def is_config_refusal(exc):
    try:
        from hermes_cli.config_backend import ConfigBackendUnavailable
    except ImportError:
        return isinstance(exc, SystemExit) and type(exc) is not SystemExit
    return isinstance(exc, ConfigBackendUnavailable)


def _workspace(manager):
    from tools.terminal_scope import build_profile_terminal_scope, terminal_env

    tui = (not getattr(manager, 'has_gateway_message_injector', False)
           and getattr(manager, 'has_tui_message_injector', False))
    injector = getattr(manager, '_gateway_message_injector', None)
    multiplex = injector and getattr(getattr(injector[0], 'config', None), 'multiplex_profiles', False)
    scope = build_profile_terminal_scope(manager.home_path)
    backends = [terminal_env('TERMINAL_ENV'), scope.get('TERMINAL_ENV'), os.environ.get('TERMINAL_ENV')]
    try:
        from tui_gateway import launch_profile_policy
    except ImportError as exc:
        if exc.name not in {'tui_gateway', 'tui_gateway.launch_profile_policy'}:
            raise
    else:
        # Read Hermes's launch snapshot only if Hermes has already frozen it; never call a function that captures
        # it (the first capture wins process-wide). Until then the live env above is what Hermes would freeze.
        snapshot = getattr(launch_profile_policy, '_snapshot', None)
        if isinstance(snapshot, dict):
            overlay = {k: v for k, v in snapshot.items() if k.startswith('TERMINAL_')}
            launch_scope = build_profile_terminal_scope(manager.home_path, env_overlay=overlay)
            backends.append(launch_scope.get('TERMINAL_ENV'))
    # A remote launch backend may also block a local secondary profile's note.
    if any((backend or '').strip().lower() not in ('', 'local') for backend in backends):
        return None
    if multiplex:
        cwd = (scope.get('TERMINAL_CWD') or '').strip()
        if cwd in {'', '.', 'auto', 'cwd'}:
            try:
                from gateway.cwd_placeholder import resolve_placeholder_terminal_cwd
            except ImportError:
                cwd = str(Path.home())
            else:
                cwd = resolve_placeholder_terminal_cwd(
                    configured_cwd=cwd, terminal_backend='local', messaging_cwd=None,
                    docker_mount_cwd_to_workspace=False, home_fallback=str(Path.home()),
                )
        return Path(cwd).expanduser()
    if tui:
        from tui_gateway.server import _profile_configured_cwd
        if cwd := _profile_configured_cwd(manager.home_path):
            return Path(cwd)
    from agent.runtime_cwd import resolve_agent_cwd
    return resolve_agent_cwd()


def _hermes_dir_stats(home):
    try:
        from hermes_constants import get_default_hermes_root
    except ImportError:
        root = home.parent.parent if home.parent.name == 'profiles' else home
    else:
        root = get_default_hermes_root(home=home)
    yield home.stat()
    yield root.stat()
    profiles = root / 'profiles'
    if profiles.is_dir():
        for profile in profiles.iterdir():
            try:
                info = profile.stat()
            except FileNotFoundError:
                continue
            if stat.S_ISDIR(info.st_mode):
                yield info


def read_note_file(raw, manager):
    try:
        workspace = _workspace(manager)
    except (Exception, SystemExit) as exc:
        if is_config_refusal(exc):
            return None, 'Hermes config unavailable'
        if isinstance(exc, SystemExit):
            raise
        return None, 'Hermes workspace unavailable'
    if workspace is None:
        return None, 'the terminal runs on another host'
    try:
        workspace = workspace.resolve(strict=True)
        root = workspace.stat()
    except Exception:
        return None, 'Hermes workspace unavailable'
    try:
        path = (workspace / raw).resolve(strict=True)
        if not path.is_relative_to(workspace):
            return None, 'outside the workspace'
        # Only Hermes directories strictly above the workspace may contain a readable note.
        parents = [p.stat() for p in path.parents if p.is_relative_to(workspace)]
        if any(os.path.samestat(home, parent) for home in _hermes_dir_stats(Path(manager.home_path))
               for parent in parents):
            return None, 'inside the Hermes home'
        check_file_read(path)
        before = path.stat()
        if not stat.S_ISREG(before.st_mode):
            return None, 'not a regular file'
        if before.st_nlink > 1:
            return None, 'file has multiple hard links'
        # Walk the resolved names from an open root so directory swaps can't redirect the read.
        flags = os.O_DIRECTORY | os.O_NOFOLLOW
        with ExitStack() as stack:
            directory = os.open(workspace, flags)
            stack.callback(os.close, directory)
            if not os.path.samestat(root, os.fstat(directory)):
                return None, 'workspace changed before reading'
            for part in path.relative_to(workspace).parts[:-1]:
                directory = os.open(part, flags, dir_fd=directory)
                stack.callback(os.close, directory)
            fd = os.open(path.name, os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
            with os.fdopen(fd, 'rb', buffering=0) as source:
                opened = os.fstat(fd)
                if not os.path.samestat(before, opened) or opened.st_nlink != 1:
                    return None, 'file changed before reading'
                data = source.read(NOTE_FILE_LIMIT)
                if max(opened.st_size, os.fstat(fd).st_size) > NOTE_FILE_LIMIT:
                    return None, 'file is larger than 8 KiB'
    except FileNotFoundError:
        return None, 'file missing'
    except (OSError, ValueError, RuntimeError):
        return None, 'file unreadable or protected'
    text = data.decode('utf-8', errors='replace')
    return (text, '') if text.strip() else (None, 'file is empty')
