"""Verify HeartBeat's chat routing against the pinned Hermes SQLite lineage."""
from hermes_rows import hermes_rows, require_hermes
from test_backend_wakes import bind, hosts
from test_rotating_compaction import arm, K0, K1, K2


def test_pinned_hermes_public_lineage(hosts, tmp_path, monkeypatch):
    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    require_hermes()
    _, e = hosts
    branch, branch_tip, reset, stale = 'branch', 'branch-tip', 'reset', 'stale-sibling'
    path = tmp_path / 'state.db'
    assert e._compression_tip(K0) is None
    assert not path.exists()
    with hermes_rows(tmp_path) as db:
        db.create(K0, 'desktop')
        bind(monkeypatch, e, K0)
        root_wake = e.store.get_wake(arm(e))
        db.create(stale, 'desktop', parent=K0)
        db.end(stale, 'session_end')
        db.end(K0, 'compression')
        db.create(K1, 'desktop', parent=K0)
        db.create(branch, 'desktop', parent=K1, config={'_branched_from': K1})
        db.create(reset, 'desktop', parent=K1, config={'_reset_from': K1})
        bind(monkeypatch, e, branch)
        branch_wake = e.store.get_wake(arm(e))
        db.end(K1, 'compression')
        db.create(K2, 'desktop', parent=K1)
        db.end(branch, 'compression')
        db.create(branch_tip, 'desktop', parent=branch)

    expected_tips = {K0: K2, K1: K2, branch: branch_tip, reset: reset, 'unknown': 'unknown'}
    with hermes_rows(tmp_path) as db:
        assert {sid: db.tip(sid) for sid in expected_tips} == expected_tips
        assert db.parent(branch_tip) == branch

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
    require_hermes()
    _, e = hosts
    path = tmp_path / 'state.db'
    with hermes_rows(tmp_path) as db:
        db.create('root', 'telegram')
        db.create('d1', 'subagent', parent='root', config={'_delegate_from': 'root'})
        db.end('d1', 'compression')
        # Compression copies model_config, so the continuation names the root delegator, not its own parent.
        db.create('d2', 'subagent', parent='d1', config={'_delegate_from': 'root'})
        db.end('d2', 'compression')
        db.create('d3', 'subagent', parent='d2', config={'_delegate_from': 'root'})
        db.create('nested', 'subagent', parent='d3', config={'_delegate_from': 'd3'})
        db.create('branch', 'subagent', parent='d3', config={'_branched_from': 'd3'})
    assert e._compressed_from('d2', {'d1'}) == 'd1'
    assert e._compressed_from('d3', {'d1'}) == 'd1'
    assert e._compressed_from('d3', {'d1', 'd2'}) == 'd2'
    assert e._compressed_from('nested', {'d1', 'd2', 'd3'}) == ''
    assert e._compressed_from('branch', {'d1', 'd2', 'd3'}) == ''
    assert e._compressed_from('d1', {'root'}) == ''
    assert e._compressed_from('unknown', {'d1'}) == ''
