"""Verify HeartBeat's chat routing against the pinned Hermes SQLite lineage."""
import os

import pytest

from test_backend_wakes import bind, hosts
from test_rotating_compaction import arm, K0, K1, K2


def test_pinned_hermes_public_lineage(hosts, tmp_path, monkeypatch):
    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    try:
        from hermes_state import SessionDB
    except ModuleNotFoundError as exc:
        if exc.name != 'hermes_state':
            raise
        if os.environ.get('HEARTBEAT2_REQUIRE_HERMES') == '1':
            pytest.fail('HEARTBEAT2_REQUIRE_HERMES=1 but hermes_state is not importable')
        pytest.skip('Hermes state module unavailable')
    try:
        from persistence_assembly import open_persistence_reader
    except ImportError:
        open_persistence_reader = None
    if open_persistence_reader is None and not callable(getattr(SessionDB, 'get_compression_tip', None)):
        if os.environ.get('HEARTBEAT2_REQUIRE_HERMES') == '1':
            pytest.fail('HEARTBEAT2_REQUIRE_HERMES=1 but Hermes has no compression-lineage API')
        pytest.skip('Hermes has no compression-lineage API')

    _, e = hosts
    branch, branch_tip, reset, stale = 'branch', 'branch-tip', 'reset', 'stale-sibling'
    path = tmp_path / 'state.db'
    assert e._compression_tip(K0) is None
    assert not path.exists()
    with SessionDB(db_path=path) as db:
        db.create_session(K0, 'desktop')
        bind(monkeypatch, e, K0)
        root_wake = e.store.get_wake(arm(e))
        db.create_session(stale, 'desktop', parent_session_id=K0)
        db.end_session(stale, 'session_end')
        db.end_session(K0, 'compression')
        db.create_session(K1, 'desktop', parent_session_id=K0)
        db.create_session(branch, 'desktop', parent_session_id=K1, model_config={'_branched_from': K1})
        db.create_session(reset, 'desktop', parent_session_id=K1, model_config={'_reset_from': K1})
        bind(monkeypatch, e, branch)
        branch_wake = e.store.get_wake(arm(e))
        db.end_session(K1, 'compression')
        db.create_session(K2, 'desktop', parent_session_id=K1)
        db.end_session(branch, 'compression')
        db.create_session(branch_tip, 'desktop', parent_session_id=branch)

    expected_tips = {K0: K2, K1: K2, branch: branch_tip, reset: reset, 'unknown': 'unknown'}
    with SessionDB(db_path=path, read_only=True) as db:
        if open_persistence_reader is None:
            assert {sid: db.get_compression_tip(sid) for sid in expected_tips} == expected_tips
        assert db.get_session(branch_tip)['parent_session_id'] == branch
    if open_persistence_reader is not None:
        with open_persistence_reader(tmp_path) as store:
            assert {sid: store.lineage.tip(sid) for sid in expected_tips} == expected_tips

    assert {sid: e._compression_tip(sid) for sid in expected_tips} == expected_tips

    assert e.chat_key(K1, 'desktop') == e.chat_key(K2, 'desktop') == K0
    assert e.chat_key(branch_tip, 'desktop') == branch
    assert e.chat_key(reset, 'desktop') == reset
    assert e.chat_key(stale, 'desktop') == stale
    assert e.deliver_key(root_wake, e.store.get_session(K0)) == K2
    assert e.deliver_key(branch_wake, e.store.get_session(branch)) == branch_tip


def test_pinned_hermes_delegate_compression_lineage(hosts, tmp_path, monkeypatch):
    """A delegate's compression continuation is matched to the delegate; its own delegate and a branch never are (#395)."""
    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    try:
        from hermes_state import SessionDB
    except ModuleNotFoundError as exc:
        if exc.name != 'hermes_state':
            raise
        if os.environ.get('HEARTBEAT2_REQUIRE_HERMES') == '1':
            pytest.fail('HEARTBEAT2_REQUIRE_HERMES=1 but hermes_state is not importable')
        pytest.skip('Hermes state module unavailable')
    _, e = hosts
    path = tmp_path / 'state.db'
    with SessionDB(db_path=path) as db:
        db.create_session('root', 'telegram')
        db.create_session('d1', 'subagent', parent_session_id='root', model_config={'_delegate_from': 'root'})
        db.end_session('d1', 'compression')
        # Compression copies model_config, so the continuation names the root delegator, not its own parent.
        db.create_session('d2', 'subagent', parent_session_id='d1', model_config={'_delegate_from': 'root'})
        db.end_session('d2', 'compression')
        db.create_session('d3', 'subagent', parent_session_id='d2', model_config={'_delegate_from': 'root'})
        db.create_session('nested', 'subagent', parent_session_id='d3', model_config={'_delegate_from': 'd3'})
        db.create_session('branch', 'subagent', parent_session_id='d3', model_config={'_branched_from': 'd3'})
    assert e._compressed_from('d2', {'d1'}) == 'd1'
    assert e._compressed_from('d3', {'d1'}) == 'd1'
    assert e._compressed_from('d3', {'d1', 'd2'}) == 'd2'
    assert e._compressed_from('nested', {'d1', 'd2', 'd3'}) == ''
    assert e._compressed_from('branch', {'d1', 'd2', 'd3'}) == ''
    assert e._compressed_from('d1', {'root'}) == ''
    assert e._compressed_from('unknown', {'d1'}) == ''
