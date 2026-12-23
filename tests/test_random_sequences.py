"""A few fixed random sequences on every run; .github/workflows/random-sequences.yml plays the many."""
from dataclasses import replace
from pathlib import Path
import re
import sqlite3

import pytest

from bench.sequences import host, oracle, plan
from bench.sequences.world import play
from heartbeat2 import delivery, poller, store, wake_text
from heartbeat2.intake import Intake
from heartbeat2.model import Wake
from heartbeat2.policy import Policy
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


def later(method, seconds):
    """The same method, and a time that much later in what it returns."""
    def wrong(self, *args):
        out = method(self, *args)
        return (out[0] + seconds, out[1]) if isinstance(out, tuple) else out + seconds
    return wrong


def never_cancels(self, *args, cas=store.Store.cas_wake, **changes):
    return True if changes.get('status') == 'cancelled' else cas(self, *args, **changes)


def misses_the_start(self, *args, hook=Intake.pre_llm_call, **kwargs):
    """The hook fails on the first turn of a reminder: Hermes runs it, and HeartBeat never knows."""
    first = 'pulse o:' in kwargs['user_message'] and not vars(self.engine.ctx).setdefault('missed', False)
    if first: self.engine.ctx.missed = True
    return None if first else hook(self, *args, **kwargs)


def sends_late(self, wake, due=Poller._time):
    if wake.next_due_at is None or self.clock.now() >= wake.next_due_at + 900: due(self, wake)


def says_nothing_of_it(*args, render=wake_text.render_wake, **kwargs): return render(*args, **{**kwargs, 'late_by_s': None})
def spaced_by_an_hour(*args, make=Policy.from_settings, **kwargs): return replace(make(*args, **kwargs), wake_spacing_minutes=60)
def with_turn(**turn): return [['write', {'asks': [{**ARM, 'turns': [turn]}]}], ['wait', {'s': 2000}]]


PUT_OFF = {'answer': [{'outcome': 'progress', 'notify': False, 'next_check': 7200}]}
MOVE = {'first': [{'do': 'move', 'ref': 'self', 'in': 7200}]}
SILENT_NOTICE = (Poller, 'notice', lambda self, key, text: None)
LATE = 'after nothing held it any more, and does not say it is late'
# Every line of the oracle that can report something, and a fault that makes it. A rule nobody has seen at work proves nothing.
FAULTS = {
    'put off without end': ('limit', 'put off 7 times', [['write', {'asks': [{**ARM, 'turns': [PUT_OFF] * 8}]}]], [(poller, 'LATER_MAX', 99)]),
    'a put-off comes an hour late': ('late', LATE, with_turn(**PUT_OFF), [(Poller, 'put_off_until', later(Poller.put_off_until, 3600))]),
    'a plain reminder comes late': ('late', LATE, with_turn(), [(Poller, '_time', sends_late), (wake_text, 'render_wake', says_nothing_of_it)]),
    'the spacing is an hour': ('late', LATE, [['write', {'asks': [ARM, {**ARM, 'ref': 'r2'}]}]], [(Policy, 'from_settings', spaced_by_an_hour)]),
    'the tool names the wrong time': ('late', 'and the tool says it comes back', with_turn(**PUT_OFF), [(Poller, 'comes_back', later(Poller.comes_back, 3600))]),
    'the answer is swallowed': ('lost', 'nothing reached the chat', with_turn(), [(Intake, 'transform_llm_output', lambda self, *a, **k: '[SILENT]')]),
    'a refused reply is hidden': ('lost', 'the chat refused the reply', with_turn(refused=True), [(delivery, 'reconcile', lambda engine: None)]),
    'no answer four times, and nobody hears of it': ('lost', 'the agent never answered', [['write', {'asks': [{**ARM, 'turns': [{'answer': []}] * 4}]}]], [SILENT_NOTICE]),
    'cut off at work': ('lost', 'its turn was cut off (crash)', with_turn(end='kill'), [SILENT_NOTICE]),
    'cut off before its work': ('lost', 'did not come back', with_turn(end='kill', slow=True), [(Poller, '_nothing_done', lambda self, occurrence: False), SILENT_NOTICE]),
    'a move is forgotten': ('lost', 'never said, and /pulse shows it as done', with_turn(**MOVE), [(Poller, 'moved', lambda self, wake, occurrence: False)]),
    'a time moves by itself': ('lost', 'and the tool lists', [['write', {'asks': [{**ARM, 'in': 90000}]}], ['wait', {'s': 60}], ['cmd', {'text': 'status'}]],
                               [(Poller, 'status', lambda self, status=Poller.status: (self.store.connection.execute('UPDATE wakes SET next_due_at=next_due_at+7200'), status(self))[1])]),
    'a cancelled reminder speaks': ('stopped', 'spoke after it was stopped (', with_turn()[:1] + [['wait', {'s': 60}], ['cmd', {'text': 'cancel $', 'ref': 'r1'}]], [(store.Store, 'cas_wake', never_cancels)]),
    'a put-off comes at once': ('early', 'before its due time', with_turn(**PUT_OFF), [(Poller, 'put_off_until', later(Poller.put_off_until, -7000))]),
    'its start is missed': ('twice', '2 messages for one due time', with_turn(), [(Intake, 'pre_llm_call', misses_the_start)]),
    'a lost prompt is waited for': ('wedge', 'still active', [['inject', {'mode': 'lose'}]] + with_turn(), [(Poller, '_queued_behind_turns', lambda self, *a: True)]),
}


@pytest.mark.parametrize('name', FAULTS)
def test_every_rule_sees_its_fault(tmp_path, monkeypatch, name):
    rule, text, steps, patches = FAULTS[name]
    assert play({'steps': steps}, tmp_path / 'good').oracle.broken == []
    for where, attribute, wrong in patches: monkeypatch.setattr(where, attribute, wrong)
    found = play({'steps': steps}, tmp_path / 'bad').oracle.broken
    assert any(b.rule == rule and text in b.text and not b.known for b in found), found


def test_no_line_of_the_oracle_is_left_out():
    lines = re.findall(r"self\.breach\('(\w+)', r, f?(.+)\)", Path(oracle.__file__).read_text())
    plain = [(rule, re.sub(r'\{.*?\}', '\0', text)) for rule, text in lines]
    for rule, text in plain:
        parts = [part.strip(" '\"") for part in text.split('\0')]
        assert any(rule == r and any(len(part) > 6 and (part in t or t in part) for part in parts) for r, t, *_ in FAULTS.values()), (rule, text)
    assert len(plain) == 14


def test_quiet_hours_changed_in_the_settings_while_they_hold_a_reminder_is_counted_by_name(tmp_path):
    night = {'start': 1793570400.0, 'quiet': '22:00-08:00'}  # 22:00 UTC
    steps = lambda change: [['write', {'asks': [ARM]}], ['wait', {'s': 1200}], change]
    assert broken(steps(['cmd', {'text': 'quiet off'}]), tmp_path / 'command', **night) == []
    (rule, known), = broken(steps(['setting', {'quiet': ''}]), tmp_path / 'settings', **night)
    assert rule == 'late' and 'waited for the old end' in known


def test_a_late_reminder_that_says_so_is_no_fault(tmp_path, monkeypatch):
    monkeypatch.setattr(Poller, '_time', sends_late)
    assert broken(with_turn(), tmp_path) == []


@pytest.mark.parametrize('how', ['kill', 'reboot'])
@pytest.mark.parametrize('slow', [True, False])
def test_a_reminder_cut_off_by_a_restart_comes_back_or_is_reported(tmp_path, monkeypatch, how, slow):
    steps = [['write', {'asks': [{**ARM, 'turns': [{'end': how, 'slow': slow}]}]}], ['wait', {'s': 2000}]]
    counts = play({'steps': steps}, tmp_path / 'good').oracle.counts
    assert counts.get('said' if slow else 'cut off, and the owner is told') == 1
    monkeypatch.setattr(Poller, '_nothing_done', lambda self, occurrence: False)
    monkeypatch.setattr(Poller, 'notice', lambda self, key, text: None)
    assert broken(steps, tmp_path / 'bad') == [('lost', '')]


def test_a_short_lock_costs_nothing_and_a_long_one_is_counted_by_name(tmp_path):
    """HeartBeat waits five seconds for its database."""
    steps = lambda s: [['write', {'asks': [ARM]}], ['wait', {'s': 599}], ['lock', {'s': s}], ['wait', {'s': 2000}]]
    late = [['inject', {'mode': 'late', 's': 60}]]
    lock_at_start = lambda s: late + [['write', {'asks': [ARM]}], ['wait', {'s': 659}], ['lock', {'s': s}], ['wait', {'s': 2000}]]
    assert broken(steps(3), tmp_path / 'a') == broken(steps(60), tmp_path / 'b') == broken(lock_at_start(4), tmp_path / 'c') == []
    (rule, known), = broken(lock_at_start(60), tmp_path / 'd')
    assert rule == 'twice' and known.startswith('its turn began while the database was locked')


@pytest.mark.parametrize('answered_first', [True, False])
def test_a_reply_silences_a_reminder_that_has_not_answered_yet(tmp_path, monkeypatch, answered_first):
    turn = {'dur': 60, 'early': True} if answered_first else {'dur': 60}
    steps = [['write', {'asks': [{**ARM, 'on_reply': True, 'turns': [turn]}]}], ['wait', {'s': 630}], ['write', {}], ['wait', {'s': 900}]]
    assert broken(steps, tmp_path / 'good') == []
    cas = store.Store.cas_wake
    monkeypatch.setattr(store.Store, 'cas_wake', lambda self, *a, **k: True if k.get('status_reason') == 'owner_replied' else cas(self, *a, **k))
    monkeypatch.setattr(Poller, 'cancel_occurrences', lambda self, *a, **k: None)
    monkeypatch.setattr('heartbeat2.intake.mark_fold', lambda flight: None)
    assert broken(steps, tmp_path / 'bad') == ([] if answered_first else [('stopped', '')])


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
