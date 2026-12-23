"""A few fixed random sequences on every run; .github/workflows/random-sequences.yml plays the many."""
from pathlib import Path
import sqlite3

import pytest

from bench.sequences import host, oracle, plan
from bench.sequences.world import play
from heartbeat2 import store
from heartbeat2.model import Wake
from heartbeat2.poller import Poller

ARM = {'do': 'arm', 'ref': 'r1', 'in': 600}


def broken(steps, home, **settings):
    world = play({'steps': steps, **settings}, home)
    assert world.oracle.reminders
    return [(b.rule, b.known) for b in world.oracle.broken]


@pytest.mark.parametrize('seed', range(12))
def test_a_random_sequence_keeps_every_promise(tmp_path, seed):
    world = play(plan.make(seed), tmp_path)
    assert [b for b in world.oracle.broken if not b.known] == []


def test_the_same_seed_is_the_same_sequence(tmp_path):
    assert plan.make(7) == plan.make(7) != plan.make(8)
    in_memory, on_disk = play(plan.make(7), tmp_path), play(plan.make(7), tmp_path / 'disk', on_disk=True)
    assert in_memory.oracle.counts == on_disk.oracle.counts and len(in_memory.trace) == len(on_disk.trace)


def test_the_oracle_sees_a_moved_reminder_that_is_lost(tmp_path, monkeypatch):
    steps = [['write', {'asks': [{**ARM, 'turns': [{'first': [{'do': 'move', 'ref': 'self', 'in': 7200}]}]}]}], ['wait', {'s': 700}]]
    assert broken(steps, tmp_path / 'good') == []
    monkeypatch.setattr(Poller, 'moved', lambda self, wake, occurrence: False)
    assert broken(steps, tmp_path / 'bad') == [('lost', '')]


def test_the_oracle_sees_a_reminder_that_speaks_after_it_was_cancelled(tmp_path, monkeypatch):
    steps = [['write', {'asks': [ARM]}], ['wait', {'s': 60}], ['cmd', {'text': 'cancel $', 'ref': 'r1'}]]
    assert broken(steps, tmp_path / 'good') == []
    cas = store.Store.cas_wake
    monkeypatch.setattr(store.Store, 'cas_wake', lambda self, *a, **k: True if k.get('status') == 'cancelled' else cas(self, *a, **k))
    assert broken(steps, tmp_path / 'bad') == [('stopped', '')]


@pytest.mark.parametrize('how', ['kill', 'reboot'])
@pytest.mark.parametrize('slow', [True, False])
def test_a_reminder_cut_off_by_a_restart_comes_back_or_is_reported(tmp_path, monkeypatch, how, slow):
    steps = [['write', {'asks': [{**ARM, 'turns': [{'end': how, 'slow': slow}]}]}], ['wait', {'s': 2000}]]
    counts = play({'steps': steps}, tmp_path / 'good').oracle.counts
    assert counts.get('said' if slow else 'cut off, and the owner is told') == 1
    monkeypatch.setattr(Poller, '_nothing_done', lambda self, occurrence: False)
    monkeypatch.setattr(Poller, 'notice', lambda self, key, text: None)
    assert broken(steps, tmp_path / 'bad') == [('lost', '')]


def test_a_failing_sequence_shrinks_to_what_matters():
    steps = [['wait', {'s': 5000}], ['write', {'chat': 'c0', 'asks': [ARM, {'do': 'arm', 'ref': 'r2', 'in': 90}]}], ['wait', {'s': 9}], ['kill', {'down': 40}]]
    whole = {'start': 1, 'zone': 'Asia/Kolkata', 'quiet': '', 'chats': 1, 'steps': steps}
    small = plan.shrink(whole, lambda p: any(name == 'kill' for name, _ in p['steps']) and "'r1'" in str(p))
    assert [name for name, _ in small['steps']] == ['write', 'kill'] and "'r2'" not in str(small) and small['zone'] == 'UTC'


def test_the_quick_row_reader_reads_what_the_store_reads(tmp_path, clock):
    with store.Store(tmp_path / 'pulse.db', clock) as s:
        w = s.create_wake(Wake('agent:telegram:dm:x', 'Note.', 'at', owner_requested=True, trigger_json={'at': 'in 5m'}))
        s.add_occurrence(w.id, 't:1', payload=[{'a': None}])
        for table, cls in (('wakes', store.Wake), ('occurrences', store.Occurrence)):
            row = s.connection.execute(f'SELECT * FROM {table}').fetchone()
            assert host.read_row(cls, row) == store._record(cls, row) and isinstance(row, sqlite3.Row)


def test_the_oracle_never_looks_at_the_engine():
    assert 'heartbeat2' not in Path(oracle.__file__).read_text().split('"""', 2)[2]
