"""Read a bounded owner note from the Hermes workspace at dispatch."""
from contextlib import ExitStack
import os
from pathlib import Path
import stat

from .probes import check_file_read

NOTE_FILE_LIMIT = 8192
NOTE_FILE_STATUS = 'own_time_note_file_status'


def _workspace(manager):
    if not getattr(manager, 'has_gateway_message_injector', False) and getattr(manager, 'has_tui_message_injector', False):
        from tui_gateway.server import _profile_configured_cwd
        if cwd := _profile_configured_cwd(manager.home_path):
            return Path(cwd)
    injector = getattr(manager, '_gateway_message_injector', None)
    if injector and getattr(getattr(injector[0], 'config', None), 'multiplex_profiles', False):
        # A poller thread has no routed turn's terminal scope. Use this profile's
        # configured cwd instead of the launch profile's process environment.
        from hermes_cli.config import load_config_readonly
        cwd = Path(load_config_readonly()['terminal']['cwd']).expanduser()
        if not cwd.is_absolute():
            raise ValueError
        return cwd
    from agent.runtime_cwd import resolve_agent_cwd
    return resolve_agent_cwd()


def read_note_file(raw, manager):
    try:
        workspace = _workspace(manager).resolve(strict=True)
        root = workspace.stat()
        home = Path(manager.home_path).stat()
    except Exception:
        return None, 'Hermes workspace unavailable'
    try:
        path = (workspace / raw).resolve(strict=True)
        if not path.is_relative_to(workspace):
            return None, 'outside the workspace'
        profile = next((p for p in path.parents if os.path.samestat(p.stat(), home)), None)
        if profile is not None:
            if not workspace.is_relative_to(profile):
                return None, 'outside the workspace'
            if path.relative_to(profile).parts[0].casefold() in {'config.yaml', 'state.db', 'sessions', 'plugin-data'}:
                return None, 'protected Hermes file'
        check_file_read(path)
        before = path.stat()
        if before.st_nlink > 1:
            return None, 'file has multiple hard links'
        if not stat.S_ISREG(before.st_mode):
            return None, 'unreadable (requires a regular file)'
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
                    return None, 'read truncated at 8 KiB (file too large)'
    except FileNotFoundError:
        return None, 'file missing'
    except (OSError, ValueError, RuntimeError):
        return None, 'file unreadable or protected'
    return data.decode('utf-8', errors='replace'), ''
