"""Hermes storage interface and legacy compression-tip compatibility."""
from contextlib import contextmanager, nullcontext
import logging
import sys
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock

import pytest

from heartbeat2 import poller


@pytest.fixture
def engine(tmp_path):
    engine = poller.Poller.__new__(poller.Poller)
    engine.ctx = SimpleNamespace(_manager=SimpleNamespace(home_path=tmp_path))
    return engine


def test_uses_storage_reader(engine, tmp_path, monkeypatch):
    tip = Mock(return_value='tip')
    closed = Mock()

    @contextmanager
    def open_reader(home):
        assert home == tmp_path
        try:
            yield SimpleNamespace(lineage=SimpleNamespace(tip=tip))
        finally:
            closed()

    assembly = ModuleType('persistence_assembly')
    assembly.open_persistence_reader = open_reader
    monkeypatch.setitem(sys.modules, 'persistence_assembly', assembly)
    monkeypatch.setitem(sys.modules, 'hermes_state', None)

    assert engine._compression_tip('root') == 'tip'
    tip.assert_called_once_with('root')
    closed.assert_called_once_with()


def test_uses_read_only_session_db_when_reader_is_absent(engine, tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, 'persistence_assembly', None)
    state = ModuleType('hermes_state')
    db = Mock(get_compression_tip=Mock(return_value='legacy-tip'))
    state.SessionDB = Mock(return_value=nullcontext(db))
    monkeypatch.setitem(sys.modules, 'hermes_state', state)

    assert engine._compression_tip('root') == 'legacy-tip'
    state.SessionDB.assert_called_once_with(db_path=tmp_path / 'state.db', read_only=True)
    db.get_compression_tip.assert_called_once_with('root')


@pytest.mark.parametrize('error', [RuntimeError, AttributeError])
def test_reader_error_returns_none(engine, monkeypatch, caplog, error):
    assembly = ModuleType('persistence_assembly')
    assembly.open_persistence_reader = Mock(side_effect=error)
    monkeypatch.setitem(sys.modules, 'persistence_assembly', assembly)
    state = ModuleType('hermes_state')
    state.SessionDB = Mock()
    monkeypatch.setitem(sys.modules, 'hermes_state', state)
    monkeypatch.setattr(poller, '_compression_tip_attribute_error_logged', False)
    caplog.set_level(logging.DEBUG, logger='heartbeat2')

    assert engine._compression_tip('root') is None
    assert engine._compression_tip('root') is None
    assert assembly.open_persistence_reader.call_count == 2
    state.SessionDB.assert_not_called()
    assert caplog.messages.count('Hermes storage compression tip lookup failed (AttributeError)') == (
        1 if error is AttributeError else 0
    )
