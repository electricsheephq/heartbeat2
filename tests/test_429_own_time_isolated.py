"""A fault in own time, spans, postcards or keep-warm never keeps a reminder from running (#429)."""
from dataclasses import replace
import logging
import sqlite3

import pytest

from test_engine import arm, engine, session


@pytest.fixture
def e(engine):
    engine.policy = replace(engine.policy, quiet_hours='', timezone='UTC', max_unanswered=99, wake_spacing_minutes=0, own_time_hours=4)
    session(engine, busy_since=None, busy_epoch=None)
    return engine


def reminder(e):
    return arm(e, 'at', trigger_json={'at': e.clock.now()}, next_due_at=e.clock.now(), creator='user', note='Take the tablet.')


@pytest.mark.parametrize('part', ['own_time', 'spans', 'reap_postcards', 'keep_warm'])
def test_a_fault_in_a_side_feature_does_not_hold_up_a_reminder(e, monkeypatch, caplog, part):
    def broken(): raise ValueError('bad row')
    broken.__name__ = part
    monkeypatch.setattr(e.intake if part == 'reap_postcards' else e, part, broken); r = reminder(e); n = len(e.ctx.calls)
    with caplog.at_level(logging.WARNING, 'heartbeat2'):
        for _ in range(3): e.tick(); e.clock.advance(5)
    assert len(e.ctx.calls) == n + 1 and e.store.list_occurrences(r.id)[-1].state == 'claimed'
    assert e.store.get_meta('last_error') == 'ValueError'  # /pulse status shows it while it lasts
    assert sum('ValueError' in m for m in caplog.messages) == 1
    with monkeypatch.context() as healthy:
        def fine(): pass
        fine.__name__ = part
        healthy.setattr(e.intake if part == 'reap_postcards' else e, part, fine); e.tick(); assert not e.store.get_meta('last_error')
    with caplog.at_level(logging.WARNING, 'heartbeat2'): e.tick()
    assert sum('ValueError' in m for m in caplog.messages) == 2  # it came back, so it is logged again


def test_two_faults_are_each_logged_once(e, monkeypatch, caplog):
    def own_time(): raise ValueError('one')
    def keep_warm(): raise KeyError('two')
    monkeypatch.setattr(e, 'own_time', own_time); monkeypatch.setattr(e, 'keep_warm', keep_warm)
    with caplog.at_level(logging.WARNING, 'heartbeat2'):
        for _ in range(3): e.tick(); e.clock.advance(5)
    assert [r.getMessage() for r in caplog.records if ' failed (' in r.getMessage()] == ['heartbeat2 own_time failed (ValueError)', 'heartbeat2 keep_warm failed (KeyError)']
    assert e.store.get_meta('last_error') == 'ValueError'  # the first of them
    assert all(r.exc_info for r in caplog.records if ' failed (' in r.getMessage())


def test_a_busy_database_still_ends_the_whole_tick(e, monkeypatch):
    def own_time(): raise sqlite3.OperationalError('database is locked')
    monkeypatch.setattr(e, 'own_time', own_time); reminder(e); e.tick()
    assert not e.ctx.calls and e.store.get_meta('last_error') == 'OperationalError'
