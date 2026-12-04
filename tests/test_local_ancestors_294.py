"""Session-parent walks read Hermes' storage interface first, hermes_state.SessionDB second (#294)."""
from contextlib import contextmanager
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

from heartbeat2.poller import Poller


def poller(platforms):
    p = Poller.__new__(Poller)
    p.ctx = SimpleNamespace(_manager=SimpleNamespace(home_path=Path('/nonexistent-hermes-home')))
    p.store = SimpleNamespace(get_session=lambda sid: SimpleNamespace(platform=platforms[sid]) if sid in platforms else None)
    return p


@pytest.fixture
def storage(monkeypatch):
    """A persistence_assembly stand-in whose reader serves SessionRecord-like rows."""
    rows, opened, reads = {}, [], []

    class Sessions:
        def get(self, sid):
            reads.append(sid)
            parent = rows.get(sid, KeyError)
            return None if parent is KeyError else SimpleNamespace(session_id=sid, parent_session_id=parent)

    @contextmanager
    def open_persistence_reader(home):
        opened.append(home)
        yield SimpleNamespace(sessions=Sessions())

    monkeypatch.setitem(sys.modules, 'persistence_assembly', SimpleNamespace(open_persistence_reader=open_persistence_reader))

    class NoSessionDB:
        def __init__(self, **kwargs):
            raise AssertionError('hermes_state.SessionDB must not be used when the storage interface exists')

    monkeypatch.setitem(sys.modules, 'hermes_state', SimpleNamespace(SessionDB=NoSessionDB))
    return SimpleNamespace(rows=rows, opened=opened, reads=reads)


def test_storage_interface_walks_every_parent_and_keeps_local_ones(storage):
    # live <- c2 (desktop) <- fork (gateway platform) <- c0 (tui) <- root
    storage.rows.update({'live': 'c2', 'c2': 'fork', 'fork': 'c0', 'c0': None})
    p = poller({'c2': 'desktop', 'fork': 'telegram', 'c0': 'tui'})
    assert p._local_ancestors('live') == ['c2', 'c0']
    assert storage.opened == [Path('/nonexistent-hermes-home')]
    assert storage.reads == ['live', 'c2', 'fork', 'c0']


def test_storage_interface_missing_live_row_is_none(storage):
    assert poller({})._local_ancestors('new-session') is None


def test_storage_interface_missing_parent_row_ends_the_walk(storage):
    storage.rows.update({'live': 'gone'})
    assert poller({'gone': 'desktop'})._local_ancestors('live') == ['gone']


def test_storage_interface_loop_is_invalid(storage):
    storage.rows.update({'live': 'a', 'a': 'b', 'b': 'a'})
    with pytest.raises(ValueError, match='invalid session lineage'):
        poller({})._local_ancestors('live')


def test_storage_interface_hop_cap(storage):
    storage.rows.update({f's{i}': f's{i + 1}' for i in range(300)})
    with pytest.raises(ValueError, match='invalid session lineage'):
        poller({})._local_ancestors('s0')


def test_fallback_to_session_db_without_storage_interface(monkeypatch):
    monkeypatch.setitem(sys.modules, 'persistence_assembly', None)  # import raises ImportError
    rows = {'live': {'parent_session_id': 'c1'}, 'c1': {'parent_session_id': ''}}
    seen = []

    class SessionDB:
        def __init__(self, *, db_path, read_only):
            assert read_only and db_path == Path('/nonexistent-hermes-home') / 'state.db'

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def get_session(self, sid):
            seen.append(sid)
            return rows.get(sid)

    monkeypatch.setitem(sys.modules, 'hermes_state', SimpleNamespace(SessionDB=SessionDB))
    p = poller({'c1': 'desktop'})
    assert p._local_ancestors('live') == ['c1']
    assert p._local_ancestors('unknown') is None
    assert seen == ['live', 'c1', 'unknown']
