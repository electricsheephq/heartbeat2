"""A few fixed random sequences on every run; .github/workflows/random-sequences.yml plays the many."""
from dataclasses import replace
import json
from pathlib import Path
import re
import sqlite3
import sys

import pytest

from bench.sequences import host, oracle, plan, promises, run
from bench.sequences.world import play, World
from heartbeat2 import commands, delivery, poller, store, tool, wake_text
from heartbeat2.intake import Intake
from heartbeat2.model import Wake
from heartbeat2.policy import Policy
from heartbeat2.poller import Poller

TONIGHT = [['cmd', {'text': 'quiet 11:00-14:00'}]]  # The tests begin at 12:00.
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
def forgets_the_time(self, args, handle=tool.Tool.handle, **more):
    """Every reminder is listed two hours too late."""
    out = handle(self, args, **more)
    for wake in out.get('wakes', ()): wake['next_due_at'] = wake['next_due_at'] and wake['next_due_at'] + 7200
    return out


def tells(change):
    """The list of reminders that moved, as the next turn finds it, changed."""
    def wrong(self, *args, hook=Intake.pre_llm_call, **kwargs):
        key = 'moved_notice:agent:telegram:dm:c0'
        ids = json.loads(self.engine.store.get_meta(key) or '[]')
        if ids: self.engine.store.set_meta(key, json.dumps(change(ids, [w.id for w in self.engine.store.list_wakes()])))
        return hook(self, *args, **kwargs)
    return wrong


def leaves_a_dropped_prompt(self, o, error, method=Poller.refund_claimed): return error != 'session_reset' and method(self, o, error)


def takes_a_stop_for_a_restart(self, o, reason, method=Poller.interrupt, **more): return method(self, o, 'restart' if reason == 'owner_interrupted' else reason, **more)


def with_turn(**turn): return [['write', {'asks': [{**ARM, 'turns': [turn]}]}], ['wait', {'s': 2000}]]


PUT_OFF = {'answer': [{'outcome': 'progress', 'notify': False, 'next_check': 7200}]}
MOVE = {'first': [{'do': 'move', 'ref': 'self', 'in': 7200}]}
SILENT_NOTICE = (Poller, 'notice', lambda self, key, text: None)
LATE = 'after nothing held it any more, and does not say it is late'
GONE_ON = [['write', {'asks': [ARM]}], ['wait', {'s': 60}], ['new', {}], ['write', {}]]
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
    'quiet hours hold what was asked for in them': ('late', 'and the answer says they hold it', TONIGHT + with_turn(), [(commands, 'asked_in_quiet_hours', lambda *a: False)]),
    'the answer keeps the quiet hours to itself': ('late', 'and the answer does not say so', [['cmd', {'text': 'quiet 12:05-14:00'}]] + with_turn(), [(tool.Tool, 'receipt', lambda *a: 'Fires once.')]),
    'quiet hours hold nothing': ('early', 'sent in quiet hours that hold it', [['cmd', {'text': 'quiet 12:05-14:00'}]] + with_turn(), [(commands, 'asked_in_quiet_hours', lambda *a: True)]),
    'a stopped turn comes again': ('stopped', 'came again after the owner had stopped its turn', with_turn(end='stop', slow=True), [(Poller, 'interrupt', takes_a_stop_for_a_restart)]),
    'a dropped prompt is waited for': ('late', 'its prompt went with the old conversation', [['inject', {'mode': 'late', 's': 60}]] + with_turn()[:1] + [['wait', {'s': 610}], ['new', {}], ['wait', {'s': 6000}]], [(poller, 'ACK_TIMEOUT_S', 2400), (Poller, 'refund_claimed', leaves_a_dropped_prompt)]),
    'nobody hears of the move': ('told', 'reminders moved to a new conversation, and it is not told', GONE_ON, [(Intake, 'pre_llm_call', tells(lambda ids, every: []))]),
    'the number is wrong': ('told', 'reminders moved, and it was 1', GONE_ON, [(Intake, 'pre_llm_call', tells(lambda ids, every: ids * 2))]),
    'a later one is counted too': ('told', 'and that counts some set after it began', GONE_ON[:-1] + [['add', {'ref': 'r2', 's': 900}]] + GONE_ON[-1:], [(Intake, 'pre_llm_call', tells(lambda ids, every: every))]),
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
    lines = re.findall(r"self\.breach\('(\w+)', r, f?(.+?)(?:, turn)?\)$", Path(oracle.__file__).read_text(), re.M)
    plain = [(rule, re.sub(r'\{.*?\}', '\0', text)) for rule, text in lines]
    for rule, text in plain:
        parts = [part.strip(" '\"") for part in text.split('\0')]
        assert any(rule == r and any(len(part) > 6 and (part in t or t in part) for part in parts) for r, t, *_ in FAULTS.values()), (rule, text)
    assert len(plain) == 22


def test_quiet_hours_changed_in_the_settings_while_they_hold_a_reminder_is_counted_by_name(tmp_path):
    night = {'start': 1793569800.0, 'quiet': '22:00-08:00'}  # 21:50 UTC: asked for before they begin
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


def test_a_lock_at_the_end_of_a_turn_is_counted_by_name_only_if_it_outlasts_the_wait(tmp_path):
    """The chat then seems busy until HeartBeat gives the turn up."""
    ordinary = lambda s: [['write', {'asks': [ARM]}], ['wait', {'s': 15}], ['lock', {'s': 5 + s}], ['wait', {'s': 36000}]]
    refused = lambda s: with_turn(refused=True)[:1] + [['wait', {'s': 615}], ['lock', {'s': 5 + s}], ['wait', {'s': 900}]]
    assert broken(ordinary(4), tmp_path / 'a') == broken(refused(4), tmp_path / 'b') == []
    (rule, known), = broken(ordinary(30), tmp_path / 'c')
    assert rule == 'late' and 'the chat seemed busy' in known
    (rule, known), = broken(refused(30), tmp_path / 'd')
    assert rule == 'lost' and 'nothing recorded that the chat refused' in known


def test_a_reminder_the_agent_resumes_or_moves_for_the_owner_stays_the_owners(tmp_path):
    """So its failure is told. A move while another reminder's turn runs doesn't count as the owner's, but is told too."""
    failed = {**ARM, 'turns': [{'end': 'fail'}]}
    resumed = lambda *asks: [['write', {'asks': [failed]}], ['wait', {'s': 60}], *[['write', {'asks': [{'do': ask, 'ref': 'r1'}]}] for ask in asks], ['wait', {'s': 2000}]]
    moved = lambda steer: [['write', {'asks': [failed, {**ARM, 'ref': 'r2', 'in': 100}]}], ['wait', {'s': 110}],
                           ['write', {'asks': [{'do': 'move', 'ref': 'r1', 'in': 7200}], 'steer': steer}], ['wait', {'s': 8000}]]
    added = [['add', {'ref': 'r1', 's': 600, 'turns': [{'end': 'fail'}]}], ['write', {'asks': [{'do': 'move', 'ref': 'r1', 'in': 900}]}], ['wait', {'s': 2000}]]
    for n, steps in enumerate((resumed(), moved(False), resumed('pause', 'resume'), added, moved(True))):
        world = play({'steps': steps}, tmp_path / str(n))
        assert world.oracle.broken == [] and world.oracle.counts['cut off, and the owner is told'] == 1


HELD = [['write', {'asks': [ARM]}], ['wait', {'s': 60}], ['cmd', {'text': 'pause $ for 60s', 'ref': 'r1'}], ['cmd', {'text': 'pause all'}],
        ['wait', {'s': 800}], ['cmd', {'text': 'resume all'}]]
SET_BACK = [['write', {'asks': [ARM]}], ['wait', {'s': 500}], ['cmd', {'text': 'pause $', 'ref': 'r1'}], ['wait', {'s': 200}], ['jump', {'s': -7200}],
            ['cmd', {'text': 'resume $', 'ref': 'r1'}]]


@pytest.mark.parametrize('steps,name', [(HELD, ''), (SET_BACK, 'the clock was set back')], ids=['a pause replaces a pause', 'the clock is set back before the due time'])
def test_what_holds_a_reminder_is_known_and_a_late_one_is_still_seen(tmp_path, monkeypatch, steps, name):
    """After the clock was set back over a reminder that was held, a late one is only counted by name."""
    assert broken(steps, tmp_path / 'good') == []
    monkeypatch.setattr(Poller, '_time', sends_late)
    monkeypatch.setattr(wake_text, 'render_wake', says_nothing_of_it)
    (rule, known), = broken(steps, tmp_path / 'bad')
    assert rule == 'late' and (known.startswith(name) if name else known == '')


def test_a_reply_or_a_repeated_prompt_under_a_long_lock_is_counted_by_name(tmp_path):
    reply = lambda s: [['write', {'asks': [{**ARM, 'on_reply': True}]}], ['wait', {'s': 500}], ['lock', {'s': s}], ['write', {}], ['wait', {'s': 900}]]
    again = lambda s: [['inject', {'mode': 'twice', 's': 1}], *with_turn()[:1], ['wait', {'s': 636}], ['lock', {'s': s}], ['wait', {'s': 900}]]
    assert broken(reply(4), tmp_path / 'a') == broken(again(4), tmp_path / 'b') == []
    (rule, known), = broken(reply(7), tmp_path / 'c')
    assert rule == 'stopped' and 'when the reply came' in known
    (rule, known), = broken(again(12), tmp_path / 'd')
    assert rule == 'twice' and 'could not silence it' in known


def test_a_second_try_that_fails_at_the_provider_is_counted_by_name(tmp_path):
    """One failed try is told; one after a restart is not."""
    down = lambda **turn: [*with_turn(**turn)[:1], ['wait', {'s': 60}], ['provider', {'s': 120}], ['write', {}], ['wait', {'s': 545}],
                           ['provider', {'s': 1500}], ['wait', {'s': 3000}]]
    assert broken(down(), tmp_path / 'a') == []
    (rule, known), = broken(down(end='kill', slow=True), tmp_path / 'b')
    assert rule == 'lost' and 'leaves that second try out' in known


def test_what_is_parked_after_a_cut_off_is_not_lost(tmp_path, monkeypatch):
    cut = [['write', {'asks': [ARM]}], ['wait', {'s': 610}], ['kill', {}]]
    for n, then in enumerate(([['switch', {}]], [['write', {'asks': [{'do': 'pause', 'ref': 'r1'}]}]])): assert broken(cut + then, tmp_path / str(n)) == []
    monkeypatch.setattr(Poller, 'notice', SILENT_NOTICE[2])
    assert broken(cut, tmp_path / 'bad') == [('lost', '')]


CRASHES = {'as the plugin is loaded again': [['die', {'commits': 1}], ['reload', {}]],
           'as /new stops a turn': [['write', {}], ['die', {'commits': 26}], ['wait', {'s': 1}], ['new', {}]]}


def seen(steps, home, monkeypatch, *patch, **settings):
    """The breaches nobody has a name for, once something in HeartBeat is made wrong."""
    with monkeypatch.context() as wrong:
        wrong.setattr(*patch)
        return {rule for rule, known in broken(steps, home, **settings) if not known}


def test_a_list_that_died_shows_nothing(tmp_path, monkeypatch):
    steps = lambda commits: with_turn()[:1] + [['wait', {'s': 60}], ['die', {'commits': commits}], ['cmd', {'text': 'status'}]]
    worlds = [play({'steps': steps(n)}, tmp_path / str(n)) for n in range(1, 7)]
    assert any(x['event'] == 'died' for world in worlds for x in world.trace) and all(world.oracle.broken == [] for world in worlds)
    assert seen(steps(3)[:2], tmp_path / 'bad', monkeypatch, tool.Tool, 'handle', forgets_the_time) == {'lost'}


NEW = {  # How a reminder stands when the owner types /new, and how long after its time it may come in the new conversation.
    'waits': ([['write', {'asks': [ARM]}], ['wait', {'s': 60}], ['new', {}]], 0),
    'waits, and it happens twice': ([['write', {'asks': [ARM]}], ['wait', {'s': 60}], ['new', {}], ['wait', {'s': 5}], ['new', {}]], 0),
    'waits in the queue': ([['inject', {'mode': 'late', 's': 60}], ['write', {'asks': [ARM]}], ['wait', {'s': 610}], ['new', {}]], 660),
    'is held by a pause': ([['write', {'asks': [ARM]}], ['wait', {'s': 60}], ['cmd', {'text': 'pause $ for 900s', 'ref': 'r1'}], ['new', {}]], 370),
    'is held by quiet hours': ([['cmd', {'text': 'quiet 12:05-12:20'}], ['write', {'asks': [ARM]}], ['wait', {'s': 700}], ['new', {}]], 600),
    'was put off': (with_turn(**PUT_OFF, early=True, dur=60)[:1] + [['wait', {'s': 620}], ['new', {}]], 7210),
    'moves itself': (with_turn(**MOVE, dur=60)[:1] + [['wait', {'s': 620}], ['new', {}]], 7210),
    'runs': (with_turn(slow=True, dur=60)[:1] + [['wait', {'s': 620}], ['new', {}]], 660),
    'runs, and ends late': (with_turn(slow=True, dur=60)[:1] + [['wait', {'s': 620}], ['new', {'hang': 30}]], 660),
}


@pytest.mark.parametrize('name', NEW)
def test_a_reminder_comes_once_in_the_new_conversation(tmp_path, monkeypatch, name):
    steps, late = NEW[name]
    steps = steps + [['write', {}], ['wait', {'s': 9000}]]
    world = play({'steps': steps}, tmp_path / 'good')
    begun = [x for x in world.trace if x['event'] == 'begin' and x.get('ref') == 'r1']
    ended = [x for x in world.trace if x['event'] == 'end' and x.get('posted') and x.get('ref') == 'r1']
    assert world.oracle.broken == [] and len(ended) == 1 and 0 <= begun[-1]['t'] - 660 <= late + 30
    assert world.oracle.counts['told how many moved'] == 1
    assert seen(steps, tmp_path / 'bad', monkeypatch, Intake, '_moves', lambda self, w: False)


def test_a_reminder_moves_along_when_hermes_changes_the_conversation(tmp_path):
    for how in ('switch', 'return'):
        world = play({'steps': [['write', {'asks': [ARM]}], ['wait', {'s': 60}], [how, {}], ['write', {}], ['wait', {'s': 2000}]]}, tmp_path / how)
        assert world.oracle.broken == [] and world.oracle.counts['told how many moved'] == 1 and world.oracle.reminders['r1'].due.said == 1


def test_new_ends_what_a_reply_cancels(tmp_path, monkeypatch):
    for on_reply in (True, False):
        world = play({'steps': [['write', {'asks': [{**ARM, 'on_reply': on_reply}]}], ['wait', {'s': 60}], ['new', {}], ['wait', {'s': 2000}]]}, tmp_path / str(on_reply))
        assert world.oracle.broken == [] and world.oracle.reminders['r1'].due.said == (not on_reply)
    monkeypatch.setattr(Intake, 'pre_gateway_dispatch', lambda self, event=None, *args, hook=Intake.pre_gateway_dispatch, **kwargs: None if event.text == '/new' else hook(self, event, *args, **kwargs))
    assert [rule for rule, _ in broken([['write', {'asks': [{**ARM, 'on_reply': True}]}], ['wait', {'s': 60}], ['new', {}], ['wait', {'s': 2000}]], tmp_path / 'bad')] == ['stopped']


def test_a_turn_the_owner_stopped_just_before_new_stays_stopped(tmp_path, monkeypatch):
    steps = with_turn(slow=True, dur=60)[:1] + [['wait', {'s': 620}], ['stop', {}], ['wait', {'s': 5}], ['new', {}], ['wait', {'s': 2000}]]
    assert broken(steps, tmp_path / 'good') == []
    assert seen(steps, tmp_path / 'bad', monkeypatch, Poller, 'interrupt', takes_a_stop_for_a_restart) == {'stopped'}


def test_a_turn_interrupted_by_a_message_just_before_new_is_counted_by_name(tmp_path):
    steps = lambda s: with_turn(end='stop', slow=True)[:1] + [['wait', {'s': 620 + s}], ['new', {}], ['write', {}], ['wait', {'s': 2000}]]
    assert set(broken(steps(20), tmp_path / 'near')) == {('stopped', oracle.INTERRUPTED), ('told', oracle.INTERRUPTED)}
    assert broken(steps(80), tmp_path / 'far') == []


def test_a_stop_after_new_finds_no_turn_to_stop(tmp_path):
    steps = with_turn(slow=True, dur=60)[:1] + [['wait', {'s': 620}], ['new', {'hang': 30}], ['wait', {'s': 5}]]
    for then in ('stop', 'new', 'kill', 'restart'):  # And if Hermes dies then, the ten minutes still count from /new.
        world = play({'steps': [*steps, [then, {}], ['wait', {'s': 2000}]]}, tmp_path / then)
        assert world.oracle.broken == [] and world.oracle.reminders['r1'].dues[-1].said == 1
        assert [name for name in world.oracle.counts if name.startswith('cut off: ')] == ['cut off: new, before the model answered']


def test_quiet_hours_hold_only_what_was_not_asked_for_in_them(tmp_path):
    put_off = {**ARM, 'turns': [{'answer': [{'outcome': 'progress', 'notify': False, 'next_check': 1800}]}]}
    for name, quiet, ask, at in (('tonight', '11:00-14:00', ARM, 660), ('put off', '11:00-14:00', put_off, 2480), ('before', '12:05-14:00', ARM, 7200),
                                 ('for the next night', '11:00-14:00', {**ARM, 'in': 86400}, 93600)):
        world = play({'steps': [['cmd', {'text': f'quiet {quiet}'}], ['write', {'asks': [ask]}], ['wait', {'s': 100000}]]}, tmp_path / name)
        begun = [x['t'] for x in world.trace if x['event'] == 'begin' and x.get('ref') == 'r1']
        assert world.oracle.broken == [] and at <= begun[-1] <= at + 15, (name, begun)


def test_a_put_off_stands_when_its_prompt_comes_twice_over_a_restart(tmp_path, monkeypatch):
    put_off = {'answer': [{'outcome': 'progress', 'notify': False, 'next_check': 7200}], 'early': True, 'dur': 300}
    steps = [['write', {'asks': [{**ARM, 'turns': [put_off, {'slow': True}]}]}], ['wait', {'s': 500}], ['inject', {'mode': 'twice', 's': 5}], ['wait', {'s': 150}], ['kill', {}], ['wait', {'s': 60}]]
    world = play({'steps': steps}, tmp_path / 'good')
    assert world.oracle.broken == [] and world.oracle.counts['the prompt of a turn already put off came once more'] == 1
    assert 'late' in seen(steps, tmp_path / 'late', monkeypatch, Poller, 'put_off_until', later(Poller.put_off_until, 3600))
    assert 'early' in seen(steps, tmp_path / 'early', monkeypatch, Poller, 'put_off_until', later(Poller.put_off_until, -6000))


def test_a_resume_that_skips_a_chat_that_is_off_resumes_nothing(tmp_path, monkeypatch):
    steps = with_turn()[:1] + [['wait', {'s': 400}], ['cmd', {'text': 'pause $ for 900s', 'ref': 'r1'}], ['cmd', {'text': 'off'}], ['cmd', {'text': 'resume all'}], ['cmd', {'text': 'on'}], ['wait', {'s': 2000}]]
    assert broken(steps, tmp_path / 'skipped') == []
    monkeypatch.setattr(wake_text, 'render_wake', says_nothing_of_it)
    assert seen(steps, tmp_path / 'late', monkeypatch, Poller, '_time', sends_late) == {'late'}


def test_a_reply_after_the_clock_was_set_back_still_cancels(tmp_path, monkeypatch):
    steps = [['write', {'asks': [{**ARM, 'on_reply': True, 'turns': [{'dur': 300}]}]}], ['wait', {'s': 700}], ['jump', {'s': -7200}], ['write', {}], ['wait', {'s': 2000}]]
    assert broken(steps, tmp_path / 'good') == []
    assert seen(steps[:1] + [['wait', {'s': 60}]] + steps[2:4] + [['wait', {'s': 9000}]], tmp_path / 'bad', monkeypatch, store.Store, 'cas_wake', never_cancels) == {'stopped'}


def test_a_refused_reply_in_the_same_minute_as_an_older_message_is_counted_by_name(tmp_path, monkeypatch):
    steps = lambda before: [['wait', {'s': before}], ['write', {}], ['wait', {'s': 3000 - before}], ['jump', {'s': -3000}], ['write', {'asks': [{**ARM, 'turns': [{'refused': True}]}]}], ['wait', {'s': 6000}]]
    (rule, known), = broken(steps(630), tmp_path / 'same')
    assert rule == 'lost' and 'an older message' in known
    assert broken(steps(1500), tmp_path / 'other') == []
    assert seen(steps(1500), tmp_path / 'bad', monkeypatch, delivery, 'reconcile', lambda engine: None) == {'lost'}


def test_a_refused_reply_is_missed_only_if_heartbeat_is_off_for_the_whole_day_after(tmp_path, monkeypatch):
    steps = lambda after, down: with_turn(refused=True)[:1] + [['wait', {'s': 620 + after}], ['restart', {'down': down}], ['wait', {'s': 2000}]]
    (rule, known), = broken(steps(60, 90000), tmp_path / 'missed')
    assert rule == 'lost' and 'did not run between six minutes and a day' in known
    ahead = broken(with_turn(refused=True)[:1] + [['wait', {'s': 680}], ['jump', {'s': 90000}], ['wait', {'s': 2000}]], tmp_path / 'ahead')
    assert ahead == [(rule, known)]  # The clock set ahead does the same.
    assert broken(steps(60, 80000), tmp_path / 'back in time') == broken(steps(400, 90000), tmp_path / 'looked before') == []
    assert seen(steps(60, 80000), tmp_path / 'bad', monkeypatch, delivery, 'reconcile', lambda engine: None) == {'lost'}
    assert seen(steps(400, 90000), tmp_path / 'worse', monkeypatch, delivery, 'reconcile', lambda engine: None) == {'lost'}


def test_a_refused_reply_under_a_long_lock_ends_as_failed_and_is_counted_by_name(tmp_path):
    steps = lambda s: with_turn(refused=True)[:1] + [['wait', {'s': 615}], ['lock', {'s': 5 + s}], ['wait', {'s': 30000}]]
    assert broken(steps(4), tmp_path / 'short') == []
    found = broken(steps(30), tmp_path / 'long')
    assert len(found) == 2 and any('neither the answer nor the refusal' in known for _, known in found) and all(known for _, known in found)


def test_a_second_process_finds_a_turn_a_restart_cut_off_under_a_lock(tmp_path, monkeypatch):
    steps = with_turn(slow=True, dur=600)[:1] + [['wait', {'s': 900}], ['second', {'s': 60}], ['lock', {'s': 8}], ['restart', {'down': 300}], ['wait', {'s': 2000}]]
    assert broken(steps, tmp_path / 'two') == broken(steps[:2] + steps[3:], tmp_path / 'one') == []
    assert seen(steps, tmp_path / 'bad', monkeypatch, poller, 'UNANSWERED_RETRY_S', 420) == {'early'}


def test_a_cancel_ends_a_reminder_whose_failure_a_lock_kept_from_being_recorded(tmp_path):
    steps = with_turn(end='fail')[:1] + [['wait', {'s': 605}], ['lock', {'s': 30}], ['wait', {'s': 60}], ['cmd', {'text': 'cancel $', 'ref': 'r1'}], ['wait', {'s': 40000}]]
    assert broken(steps, tmp_path / 'cancelled') == []
    (rule, known), = broken(steps[:4] + steps[5:], tmp_path / 'not')
    assert rule == 'lost' and known.startswith('the database was locked when its turn was cut off')


def test_new_throws_away_what_a_turn_of_the_old_conversation_still_writes(tmp_path):
    """A turn that compacts gives its new id to the chat only when it has ended, and never after /new."""
    steps = lambda *new: with_turn(compact='new', early=True, dur=60)[:1] + [['wait', {'s': 620}], *new, ['wait', {'s': 2000}]]
    for name, new, posted in (('without', (), 1), ('new', (['new', {'hang': 30}],), 0)):
        world = play({'steps': steps(*new)}, tmp_path / name)
        assert world.oracle.broken == [] and world.oracle.reminders['r1'].dues[0].said == posted
        assert world.chats['c0'].sid.endswith('+') == bool(posted)


@pytest.mark.parametrize('name', CRASHES)
def test_a_crash_leaves_nothing_behind(tmp_path, name):
    alone = play({'steps': with_turn()}, tmp_path / 'alone').oracle.counts
    broken_, _, _ = run.attempt({'steps': CRASHES[name]}, tmp_path / 'crash')
    assert broken_ == [] and play({'steps': with_turn()}, tmp_path / 'after').oracle.counts == alone


def test_a_failure_of_the_test_itself_leaves_nothing_behind(tmp_path, monkeypatch):
    before = store.sqlite3, store._record, commands.session_env, tool.session_env
    with monkeypatch.context() as m:
        m.setattr(host.Process, 'kill', lambda self: 1 / 0)
        (failure,), _, _ = run.attempt({'steps': with_turn()}, tmp_path)
    assert failure['rule'] == 'harness' and before == (store.sqlite3, store._record, commands.session_env, tool.session_env)
    assert not set(host.Process.KEYS) & set(vars(sys)) and broken(with_turn(), tmp_path / 'after') == []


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


def test_a_new_confirmed_late_moves_only_its_own_chat(tmp_path, monkeypatch):
    """Typed in c1, and confirmed more than two minutes later; the one typed in c0 meanwhile is never confirmed."""
    from heartbeat2 import intake
    from bench.sequences.world import World
    look = lambda s: {'answer': [{'outcome': 'progress', 'notify': False, 'next_check': s}]}
    steps = [['add', {'ref': 'r1', 's': 145, 'turns': [look(600), look(2674)]}], ['ask_new', {'chat': 'c1'}], ['wait', {'s': 100}], ['ask_new', {}], ['wait', {'s': 35}],
             ['new', {'chat': 'c1', 'confirms': True}], ['wait', {'s': 2400}]]
    assert play({'chats': 2, 'steps': steps}, tmp_path / 'now').oracle.broken == []
    monkeypatch.setattr(intake, 'NEW_CONFIRM_S', 120)  # As it was: a short memory, and it did not ask where the chats are.
    was = World.__init__
    monkeypatch.setattr(World, '__init__', lambda self, *a, **k: (was(self, *a, **k), setattr(self, 'says_where', False))[0])
    assert 'told' in {b.rule for b in play({'chats': 2, 'steps': steps}, tmp_path / 'before').oracle.broken}


def test_hermes_can_die_at_any_commit_around_new(tmp_path):
    for second in ([], [['second', {'s': 60}]]):
        for commits in range(1, 25):
            steps = [['write', {'asks': [ARM]}], ['wait', {'s': 30}], *second, ['die', {'commits': commits}], ['new', {}], ['write', {}], ['wait', {'s': 2000}]]
            assert [b for b in run.attempt({'steps': steps}, tmp_path)[0] if not b['known']] == [], (second, commits)


def test_a_process_dies_only_once_and_leaves_the_other_one_alone(tmp_path):
    with World(tmp_path, {'steps': []}) as world:
        world.play([['second', {'s': 60}]])
        first, second = world.process, world.second
        world.died(first); world.died(first)
        assert world.second is second and second.alive and world.process is None


def test_a_sequence_that_breaks_the_test_itself_leaves_no_process_behind(tmp_path):
    with pytest.raises(RuntimeError), World(tmp_path, {'steps': []}) as world:
        world.play([['second', {'s': 60}], ['wait', {'s': 30}]])
        world.process, world.second = world.second, None  # Lost sight of, with the poller lock in its hands.
        raise RuntimeError
    assert run.attempt({'steps': [['write', {'asks': [ARM]}], ['wait', {'s': 2000}]]}, tmp_path)[0] == [] and world.processes


REFUSED = {**ARM, 'in': 1251, 'turns': [{'dur': 1, 'refused': True}]}
PUT_OFF_A_DAY = {'answer': [{'outcome': 'progress', 'notify': False, 'next_check': 63000}], 'early': True, 'dur': 60}
SMALL = {  # Shortest forms of what a million found: the steps, and the name of the limit, or '' where the test itself was wrong.
    'a message just before a refused reply': ([['write', {'asks': [REFUSED]}], ['wait', {'s': 1252}], ['new', {}], ['wait', {'s': 400}]], ''),
    'the list just after a process died': ([['write', {'asks': [{**ARM, 'turns': [PUT_OFF_A_DAY]}]}], ['wait', {'s': 590}], ['second', {'s': 1800}], ['wait', {'s': 5}], ['kill', {}], ['wait', {'s': 25}]], ''),
    'both processes die': ([['write', {'asks': [{**ARM, 'turns': [{'slow': True}]}]}], ['wait', {'s': 598}], ['second', {'s': 7}], ['wait', {'s': 6}], ['kill', {'down': 600}]], ''),
    'a prompt lost after /new': ([['add', {'ref': 'r0', 's': 11767}], ['wait', {'s': 4777}], ['write', {'asks': [{**ARM, 'ref': 'r3', 'in': 6984}]}], ['wait', {'s': 6390}], ['inject', {'mode': 'raise', 's': 1}], ['wait', {'s': 60}],
                                   ['inject', {'mode': 'lose', 's': 1}], ['wait', {'s': 453}], ['write', {'dur': 60}], ['wait', {'s': 47}], ['new', {'hang': 62}], ['wait', {'s': 22}], ['write', {}], ['wait', {'s': 283}]], ''),
    'put off, and another one moved': ([['write', {'asks': [{**ARM, 'in': 4500}]}], ['wait', {'s': 15}], ['write', {'asks': [{**ARM, 'ref': 'r0', 'in': 3593, 'turns': [{**PUT_OFF, 'early': True}]}]}], ['wait', {'s': 3606}],
                                        ['write', {'asks': [{'do': 'move', 'ref': 'r1', 'in': 1}], 'steer': True}], ['stop', {}]], ''),
    'paused in the turn that is stopped': (with_turn(end='stop')[:1] + [['wait', {'s': 605}], ['write', {'asks': [{'do': 'pause', 'ref': 'r1', 'for': 60}], 'steer': True}], ['wait', {'s': 3000}]], ''),
    'paused in that turn, and wanted sooner': (with_turn(end='stop')[:1] + [['wait', {'s': 605}], ['write', {'asks': [{'do': 'pause', 'ref': 'r1', 'for': 9000}], 'steer': True}], ['wait', {'s': 600}],
                                                ['cmd', {'text': 'resume $', 'ref': 'r1'}], ['wait', {'s': 3000}]], ''),
    'a stop nobody could record': (with_turn(slow=True)[:1] + [['wait', {'s': 610}], ['lock', {'s': 10}], ['stop', {}], ['wait', {'s': 3000}]], 'the database was locked when the turn that was stopped'),
    'a /new nobody could record': (with_turn(slow=True)[:1] + [['wait', {'s': 610}], ['lock', {'s': 7}], ['new', {}], ['wait', {'s': 36000}]], 'the database was locked when its turn was cut off'),
    'the clock set back before /resume': ([['write', {'asks': [{**ARM, 'ref': 'r2', 'in': 90000}]}], ['wait', {'s': 60}], ['new', {}], ['write', {'asks': [{**ARM, 'in': 90000}]}], ['wait', {'s': 60}], ['jump', {'s': -40000}], ['return', {}], ['return', {}], ['write', {}], ['wait', {'s': 60}]],
                                          'the clock was set back to before the chat left'),
}


@pytest.mark.parametrize('name', SMALL)
def test_what_a_million_found(tmp_path, name):
    steps, known = SMALL[name]
    seen = broken(steps, tmp_path)
    assert seen == [] if not known else seen and all(k.startswith(known) for _, k in seen), seen


def test_messages_that_waited_together_bring_the_notices_once(tmp_path):
    """The first one can't: the emergency stop is on. The line comes with the owner's next message."""
    steps = [['write', {'asks': [{**ARM, 'in': 90000}]}], ['wait', {'s': 60}], ['estop', {'s': 100}], ['new', {}], ['write', {'dur': 200}], ['write', {}], ['write', {}], ['wait', {'s': 400}], ['write', {}], ['wait', {'s': 60}]]
    world = play({'steps': steps}, tmp_path)
    assert world.oracle.broken == [] and world.oracle.counts['told how many moved'] == 1


# The agent's own promises, with the mute and the daily limits.
OWN = {'do': 'arm', 'ref': 'p1', 'in': 600, 'promise': True}
SECOND = {**OWN, 'ref': 'p2', 'in': 1300}
NO_MESSAGES, ONE_TURN = {'max_messages_per_day': 0}, {'max_model_wakes_per_day': 1}


def own(*asks): return [['write', {'asks': list(asks)}], ['wait', {'s': 3000}]]
def counts_nothing(name): return Poller, 'daily', lambda self, key, daily=Poller.daily: {**daily(self, key), name: 0}


OWN_FAULTS = {
    'a limit drops it': ('lost', 'its time came, it never ran, and /pulse shows it as failed (skipped:daily_message_cap)', own(OWN), NO_MESSAGES, [(poller, 'is_promise', lambda wake: False)]),
    'what it held is forgotten': ('lost', 'its summary never reached a turn that could tell the owner', own(OWN), NO_MESSAGES, [(store.Store, 'held_reports', lambda self, key: [])]),
    'nobody hears that it expired': ('lost', ', and the owner was told of it 0 times', own(OWN, {**SECOND, 'expires': 5000}), ONE_TURN, [(Poller, 'promise_expired', lambda self, wake, now: None)]),
    'nobody hears that its silent turn was cut off': ('lost', 'its silent turn was cut off (stop), and the owner was told of it 0 times', own({**OWN, 'turns': [{'end': 'stop'}]}), NO_MESSAGES, [(Poller, '_silent_promise', lambda wake, occurrence: False)]),
    'what it held comes again': ('twice', 'its summary was handed over', own(OWN), NO_MESSAGES, [(store.Store, 'mark_reported', lambda self, items: None)]),
    'its start is missed': ('twice', 'its work ran 2 times', own(OWN), {}, [(Intake, 'pre_llm_call', misses_the_start)]),
    'the message limit counts nothing': ('limit', 'message 2 of the day', own(OWN, SECOND), {'max_messages_per_day': 1}, [counts_nothing('delivered')]),
    'the turn limit counts nothing': ('limit', 'turn 2 of the day', own(OWN, SECOND), ONE_TURN, [counts_nothing('model_turns')]),
    'the mute holds nothing': ('limit', 'message 3 that nobody answered', own(OWN, SECOND, {**OWN, 'ref': 'p3', 'in': 2000}), {}, [(Policy, 'unanswered_gate', lambda *a: None)]),
    'quiet hours hold nothing': ('limit', 'sent in quiet hours', [['cmd', {'text': 'quiet 12:05-14:00'}]] + own(OWN), {}, [(commands, 'wake_quiet_until', lambda *a, **more: None)]),
    'a cancelled one speaks': ('stopped', 'spoke after it was stopped (', own(OWN)[:1] + [['wait', {'s': 60}], ['cmd', {'text': 'cancel $', 'ref': 'p1'}]], {}, [(store.Store, 'cas_wake', never_cancels)]),
}


@pytest.mark.parametrize('seed', range(12))
def test_a_random_sequence_keeps_the_agents_own_promises(tmp_path, seed):
    world = play(promises.with_promises(plan.make(seed)), tmp_path)
    assert [b for b in world.oracle.broken if not b.known] == []


@pytest.mark.parametrize('name', OWN_FAULTS)
def test_every_rule_of_the_agents_own_promises_sees_its_fault(tmp_path, monkeypatch, name):
    rule, text, steps, limits, patches = OWN_FAULTS[name]
    good = play({'steps': steps, 'limits': limits}, tmp_path / 'good')
    assert good.promises.all and good.oracle.broken == []
    for where, attribute, wrong in patches: monkeypatch.setattr(where, attribute, wrong)
    found = play({'steps': steps, 'limits': limits}, tmp_path / 'bad').oracle.broken
    assert any(b.rule == rule and text in b.text and not b.known for b in found), found


@pytest.mark.parametrize('early', [False, True], ids=['before its answer', 'after its answer'])
@pytest.mark.parametrize('end', ['fail', 'limit', 'stop', 'new', 'restart', 'kill', 'reboot'])
def test_a_silent_turn_that_is_cut_off_is_told_of_once(tmp_path, end, early):
    """Before its answer the owner's agent hears that it was cut off; after it, only the result."""
    world = play({'steps': own({**OWN, 'turns': [{'end': end, 'early': early}]}), 'limits': NO_MESSAGES}, tmp_path)
    how = {'kill': 'crash', 'reboot': 'restart'}.get(end, end)
    assert world.oracle.broken == [] and world.promises.all['p1'].cut == (not early)
    assert world.oracle.counts['promise: ' + ('worked silently, and its summary was handed over' if early else f'its silent turn was cut off ({how}), and the owner is told')] == 1


@pytest.mark.parametrize('end', ['fail', 'restart', 'kill', 'reboot', 'new', 'stop', 'provider'])
def test_a_turn_that_could_speak_and_is_cut_off_is_told_of_once(tmp_path, monkeypatch, end):
    """Not after a /stop, which was the owner's choice, and not after a failure of the provider, which Hermes shows. The fault is seen."""
    how = {'kill': 'crash', 'reboot': 'restart'}.get(end, end)
    steps = own({**OWN, 'turns': [{'end': end}]})
    if end == 'new': steps = own(OWN)[:1] + [['wait', {'s': 610}], ['new', {}], ['wait', {'s': 900}]]
    if end == 'provider': steps = own(OWN)[:1] + [['wait', {'s': 500}], ['provider', {'s': 3600}], ['wait', {'s': 9000}]]
    world = play({'steps': steps}, tmp_path / 'good')
    assert world.oracle.broken == [] and world.promises.all['p1'].runs and world.promises.all['p1'].cut == (how in promises.CUT_BY)
    if how not in promises.CUT_BY: return
    notice = Poller.notice
    monkeypatch.setattr(Poller, 'notice', lambda self, key, text: None if 'cut off a one-time wake' in text else notice(self, key, text))
    found = play({'steps': steps}, tmp_path / 'bad').oracle.broken
    assert any(b.rule == 'lost' and f'its turn was cut off ({how}), and the owner was told of it 0 times' in b.text and not b.known for b in found), found


def test_after_five_that_were_cut_off_the_rest_are_only_counted(tmp_path, monkeypatch):
    steps = own(*({**OWN, 'ref': f'p{n}', 'in': 600 * n, 'turns': [{'end': 'fail'}]} for n in range(1, 8)))[:1] + [['wait', {'s': 9000}], ['write', {}]]
    good = play({'steps': steps}, tmp_path / 'good')
    assert good.oracle.broken == [] and sorted((p.cut, p.counted) for p in good.promises.all.values()) == [(0, True)] * 2 + [(1, True)] * 5
    monkeypatch.setattr(promises, 'COUNTED', 'a line that never comes')
    assert len(play({'steps': steps}, tmp_path / 'bad').oracle.broken) == 2


def test_no_rule_of_the_agents_own_promises_is_left_out():
    lines = re.findall(r"self\.breach\('(\w+)', [\w.]+, f?(.+)\)$", Path(promises.__file__).read_text(), re.M)
    for rule, text in lines:
        parts = [part.strip(" '\"") for part in re.sub(r'\{.*?\}', '\0', text).split('\0')]
        assert any(rule == r and any(len(part) > 5 and (part in t or t in part) for part in parts) for r, t, *_ in OWN_FAULTS.values()), (rule, text)
    assert len(lines) == len(OWN_FAULTS)


# What forty thousand found: the test knew too little. The shortest forms are clean now, and the same symptom from another cause is still seen.
ON_REPLY = {**OWN, 'on_reply': True}
SOON = {'first': [{'do': 'move', 'ref': 'self', 'in': 1}]}
INTO_QUIET = {'quiet': '10:00-12:05', 'steps': own({**OWN, 'turns': [{'answer': [{'outcome': 'progress', 'notify': False, 'next_check': 79200}]}]})[:1]}
NEVER_BEGUN = {'steps': [['inject', {'mode': 'lose'}]] * 3 + own(OWN)[:1] + [['wait', {'s': 15000}]]}
UNTOLD = (Poller, '_silent_promise', lambda wake, occurrence: False)


def gives_way(due):
    """The reminder the agent moved can't speak at 1860 s, and lets one of the owner's go first that is due soon; at 2000 s the owner writes."""
    return [['add', {'ref': 'r2', 's': due}], ['write', {'asks': [{**ARM, 'turns': [SOON, SOON]}]}], ['wait', {'s': 1940}], ['stop', {}], ['wait', {'s': 600}]]


def waits_for_all(self, chat, soon, first=Poller.owner_first): return first(self, chat, soon + 7200)


KNEW_TOO_LITTLE = {  # the shortest form; and what is broken when something else causes it: the rule, the text, a plan that is clean too, and the faults
    'the reply it was to wait for is /new, and cuts its silent turn off': (
        {'limits': NO_MESSAGES, 'steps': own(ON_REPLY)[:1] + [['wait', {'s': 610}], ['new', {}]]},
        'lost', 'its silent turn was cut off (fail), and the owner was told of it 0 times', {'limits': NO_MESSAGES, 'steps': own({**ON_REPLY, 'turns': [{'end': 'fail'}]})}, [UNTOLD]),
    'the reply it was to wait for interrupts its silent turn': (
        {'limits': NO_MESSAGES, 'steps': own({**ON_REPLY, 'turns': [{'end': 'stop'}]})[:1] + [['wait', {'s': 610}], ['write', {}]]},
        'lost', 'its silent turn was cut off (stop), and the owner was told of it 0 times', {'limits': NO_MESSAGES, 'steps': own({**ON_REPLY, 'turns': [{'end': 'stop'}]})}, [UNTOLD]),
    'put off into quiet hours, and the test ends before they do': (
        INTO_QUIET, 'lost', 'its time came, it never ran, and /pulse shows it as active (none)', INTO_QUIET, [(Poller, 'put_off_until', later(Poller.put_off_until, 3 * 86400))]),
    'what /new drops is the second prompt of a time already said': (
        {'limits': ONE_TURN, 'steps': [['inject', {'mode': 'late', 's': 900}], ['write', {'asks': [{**ARM, 'turns': [SOON]}]}], ['wait', {'s': 1300}], ['new', {}]]},
        'late', 'its prompt went with the old conversation', {'steps': [['write', {'asks': [{**ARM, 'turns': [SOON]}]}], ['wait', {'s': 1100}], ['inject', {'mode': 'late', 's': 500}], ['wait', {'s': 200}], ['new', {}], ['wait', {'s': 6000}]]},
        [(poller, 'ACK_TIMEOUT_S', 2400), (Poller, 'refund_claimed', leaves_a_dropped_prompt)]),
    'Hermes began none of three prompts in time, and the notice names no wake': (
        NEVER_BEGUN, 'lost', 'its time came, it never ran, and /pulse shows it as failed (dead:ack_timeout)', NEVER_BEGUN, [SILENT_NOTICE]),
    'muted, it lets a reminder of the owner go first': (
        {'steps': gives_way(2200)}, 'late', LATE, {'steps': gives_way(8000)}, [(Poller, 'owner_first', waits_for_all)]),
}


@pytest.mark.parametrize('name', KNEW_TOO_LITTLE)
def test_what_the_test_did_not_know_is_no_fault_and_the_same_symptom_still_is(tmp_path, monkeypatch, name):
    small, rule, text, other, patches = KNEW_TOO_LITTLE[name]
    for n, right in enumerate((small, other)): assert play(right, tmp_path / str(n)).oracle.broken == []
    for where, attribute, wrong in patches: monkeypatch.setattr(where, attribute, wrong)
    found = play(other, tmp_path / 'bad').oracle.broken
    assert any(b.rule == rule and text in b.text and not b.known for b in found), found


# What a million more found: the shortest forms; the name of the limit, or '' where the test itself was wrong; and what still shows the same
# symptom from another cause: one of the faults above, or a rule, its text, a plan that is clean too, and the fault.
def silent_five(*names): return [['write', {'asks': [{**OWN, 'in': 1}, *({**ARM, 'ref': name, 'in': 1} for name in names)]}], ['wait', {'s': 5}], ['provider', {'s': 3600}], ['wait', {'s': 3600}]]
def full_for_an_hour(self, key, daily=Poller.daily): return {**daily(self, key), **({'model_turns': 99} if self.clock.now() < 1791806400 + 5400 else {})}


LATE_AFTER_NEW = {'steps': [['inject', {'mode': 'late', 's': 60}], *with_turn()[:1], ['wait', {'s': 610}], ['new', {'begun': 'old'}], ['wait', {'s': 600}]]}
NOTHING_HELD = ('lost', 'nothing reached the chat', {'steps': gives_way(8000)[1:2] + [['wait', {'s': 2600}]]}, [(store.Store, 'held_reports', lambda self, key: [])])
NO_MISS = ('lost', 'its silent turn was cut off (limit), and the owner was told of it 0 times', {'limits': NO_MESSAGES, 'steps': silent_five('r1', 'r2')}, [(Poller, 'record_provider_miss', lambda self, wake, occurrence: None)])
NEW_UNSEEN = ('lost', 'its turn was cut off (new)', LATE_AFTER_NEW, [(Intake, 'on_session_reset', lambda self, *a, **k: None), (Intake, 'pre_gateway_dispatch', lambda self, *a, **k: None)])
FULL_DAY = ('late', LATE, {'steps': [['write', {'asks': [{**ARM, 'turns': [{'first': [{'do': 'move', 'ref': 'self', 'in': 1}]}]}]}], ['wait', {'s': 9000}]]},
            [(Poller, 'daily', full_for_an_hour), (wake_text, 'render_wake', says_nothing_of_it)])
NEVER_SENT_AGAIN = ('lost', 'and /pulse shows it as active (none)', {'steps': [['inject', {'mode': 'lose'}], *own(OWN)]}, [(Poller, '_queued_behind_turns', lambda self, *a: True)])
PUT_OFF_EARLY = [['write', {'asks': [{**ARM, 'turns': [{'answer': [{'outcome': 'progress', 'notify': False, 'next_check': 900}], 'early': True}]}]}], ['wait', {'s': 607}]]
NOT_PUT_OFF = ('early', 'spoke before its due time', {'steps': PUT_OFF_EARLY + [['stop', {}]]}, [(Poller, 'put_off_until', later(Poller.put_off_until, -600))])
A_MILLION_MORE = {
    'muted, its result waits, and the chat is switched off': (
        {'steps': [['write', {'chat': 'c0', 'asks': [{'do': 'arm', 'ref': 'r3', 'in': 60, 'turns': [{'first': [{'do': 'move', 'ref': 'self', 'in': 1}]}]}]}], ['wait', {'s': 30}], ['add', {'ref': 'r1', 's': 1, 'chat': 'c0'}], ['wait', {'s': 1800}], ['cmd', {'chat': 'c0', 'text': 'off'}]]},
        '', NOTHING_HELD),
    "muted, its result comes after the owner's last turn": (
        {'steps': [['write', {'chat': 'c0', 'asks': [{'do': 'arm', 'ref': 'r8', 'in': 1, 'promise': True}]}], ['write', {'chat': 'c0', 'asks': [{'do': 'arm', 'ref': 'r4', 'in': 1, 'turns': [{'first': [{'do': 'move', 'ref': 'self', 'in': 1}]}]}]}], ['write', {'chat': 'c0', 'asks': [{'do': 'arm', 'ref': 'r6', 'in': 169008}]}]], 'limits': {'max_messages_per_day': 0, 'max_model_wakes_per_day': 2, 'sleep_after_days': 1}},
        '', NOTHING_HELD),
    'more than five are missed while the provider is down': (
        {'steps': [['write', {'chat': 'c0', 'asks': [{'do': 'arm', 'ref': 'r2', 'in': 1, 'promise': True}]}], ['write', {'chat': 'c0', 'asks': [{'do': 'arm', 'ref': 'r6', 'in': 60}]}], ['write', {'chat': 'c0', 'asks': [{'do': 'arm', 'ref': 'r0', 'in': 30}]}], ['wait', {'s': 60}], ['add', {'ref': 'r1', 's': 1, 'chat': 'c0'}], ['write', {'chat': 'c0', 'asks': [{'do': 'arm', 'ref': 'r8', 'in': 1}]}], ['write', {'chat': 'c0', 'asks': [{'do': 'arm', 'ref': 'r7', 'in': 1}]}], ['wait', {'s': 30}], ['provider', {'s': 3600}], ['wait', {'s': 3600}]], 'limits': {'max_messages_per_day': 0, 'max_model_wakes_per_day': 24, 'sleep_after_days': 1}},
        '', NO_MISS),
    'the database is locked as /new comes': (
        {'steps': [['add', {'ref': 'r2', 's': 98095, 'chat': 'c0'}], ['wait', {'s': 97674}], ['inject', {'mode': 'late', 's': 60}], ['wait', {'s': 478}], ['lock', {'s': 7}], ['new', {'chat': 'c0', 'begun': 'old'}]]},
        'the database was locked when /new came', NEW_UNSEEN),
    '/new is confirmed later, and the conversation was compacted twice meanwhile': (
        {'steps': [['write', {'chat': 'c0', 'asks': [{'do': 'arm', 'ref': 'r2', 'in': 664}]}], ['wait', {'s': 652}], ['ask_new', {'chat': 'c0'}], ['wait', {'s': 14}], ['compact', {'chat': 'c0'}], ['wait', {'s': 1}], ['new', {'chat': 'c0', 'begun': 'old', 'compact': 'after', 'confirms': True}]]},
        'Hermes asked whether to carry out /new', NEW_UNSEEN),
    '/new is confirmed later, after a reload, and another chat asked for one too': (  # Seed 5: Hermes does not say where a chat is.
        {'chats': 2, 'seed': 5, 'steps': [['inject', {'mode': 'late', 's': 14}], ['ask_new', {'chat': 'c0'}], ['reload', {}], ['write', {'chat': 'c0', 'asks': [{'do': 'arm', 'ref': 'r8', 'in': 60}]}], ['wait', {'s': 38}], ['ask_new', {'chat': 'c1'}], ['wait', {'s': 33}], ['new', {'chat': 'c0', 'begun': 'old', 'confirms': True}], ['wait', {'s': 1}]]},
        'Hermes asked whether to carry out /new', NEW_UNSEEN),
    '/new is confirmed later, and Hermes had reset the chat meanwhile': (
        {'steps': [['ask_new', {'chat': 'c0'}], ['switch', {'chat': 'c0'}], ['new', {'chat': 'c0', 'confirms': True}], ['add', {'ref': 'r3', 's': 7, 'chat': 'c0'}]], 'limits': {'max_messages_per_day': 6, 'max_model_wakes_per_day': 24, 'sleep_after_days': 0}},
        'Hermes asked whether to carry out /new', 'a later one is counted too'),
    "half of the day's turns are used, and it can't speak": (
        {'start': 1794139220, 'zone': 'Europe/Paris', 'steps': [['wait', {'s': 7248}], ['sleep', {'s': 1106}], ['wait', {'s': 585}], ['sleep', {'s': 275}], ['wait', {'s': 5420}], ['write', {'chat': 'c0', 'asks': [{'do': 'arm', 'ref': 'r0', 'in': 1}]}], ['wait', {'s': 22031}], ['write', {'chat': 'c0', 'dur': 132}], ['wait', {'s': 68}], ['write', {'chat': 'c0', 'asks': [{'do': 'arm', 'ref': 'r5', 'in': 286, 'turns': [{'first': [{'do': 'move', 'ref': 'self', 'in': 2072}], 'slow': True}]}]}], ['wait', {'s': 298}], ['write', {'chat': 'c0', 'dur': 340}], ['wait', {'s': 600}]], 'limits': {'max_messages_per_day': 1, 'max_model_wakes_per_day': 4, 'sleep_after_days': 0}},
        '', FULL_DAY),
    'paused without an end in the turn the owner stops, and wanted again': (
        {'steps': [['write', {'chat': 'c0', 'asks': [{'do': 'arm', 'ref': 'r1', 'in': 84}]}], ['wait', {'s': 93}], ['write', {'chat': 'c0', 'asks': [{'do': 'pause', 'ref': 'r1'}], 'steer': True}], ['stop', {'chat': 'c0'}], ['cmd', {'chat': 'c0', 'ref': 'r1', 'text': 'resume $'}]], 'limits': {'max_messages_per_day': 6, 'max_model_wakes_per_day': 24, 'sleep_after_days': 1}},
        '', 'a stopped turn comes again'),
    'the clock is set back into the quiet hours it was asked for in': (
        {'start': 1806775360.0, 'zone': 'Australia/Lord_Howe', 'quiet': '22:00-08:00', 'steps': [['add', {'ref': 'r5', 's': 1, 'chat': 'c0'}], ['jump', {'s': -39499}], ['cmd', {'chat': 'c0', 'text': 'pause all'}], ['write', {'chat': 'c0', 'asks': [{'do': 'move', 'ref': 'r5', 'in': 1}]}], ['wait', {'s': 15633}], ['cmd', {'chat': 'c0', 'text': 'resume all'}]]},
        'the clock was set back into the quiet hours', 'quiet hours hold nothing'),
    'its turn is about to begin as the test ends': (
        {'start': 1804252986, 'zone': 'Asia/Kolkata', 'quiet': '22:00-08:00', 'steps': [['wait', {'s': 4969}], ['write', {'chat': 'c0', 'asks': [{'do': 'arm', 'ref': 'r8', 'in': 1, 'promise': True}]}], ['wait', {'s': 2133}], ['write', {'chat': 'c0', 'asks': [{'do': 'arm', 'ref': 'r4', 'in': 1, 'promise': True}]}], ['wait', {'s': 2517}], ['write', {'chat': 'c0', 'asks': [{'do': 'arm', 'ref': 'r0', 'in': 1, 'turns': [{'answer': [{'outcome': 'progress', 'notify': False, 'next_check': 1}]}], 'promise': True}]}], ['wait', {'s': 6890}], ['write', {'chat': 'c0', 'asks': [{'do': 'arm', 'ref': 'r1', 'in': 1, 'promise': True}]}], ['wait', {'s': 130}], ['sleep', {'s': 8078}], ['wait', {'s': 11527}], ['write', {'chat': 'c0', 'asks': [{'do': 'arm', 'ref': 'r6', 'in': 1, 'promise': True}]}], ['wait', {'s': 11386}]], 'limits': {'max_messages_per_day': 6, 'max_model_wakes_per_day': 2, 'sleep_after_days': 0}},
        '', NEVER_SENT_AGAIN),
    'quiet hours end as the test does': (
        {'start': 1804993014.0, 'quiet': '22:00-08:00', 'steps': [['wait', {'s': 5608}], ['write', {'chat': 'c0', 'asks': [{'do': 'arm', 'ref': 'r5', 'in': 95108}]}], ['wait', {'s': 12462}]], 'limits': {'max_messages_per_day': 6, 'max_model_wakes_per_day': 4, 'sleep_after_days': 0}},
        '', 'a lost prompt is waited for'),
    'put off, then paused by the owner for less, and cut off in the same turn': (
        {'steps': PUT_OFF_EARLY + [['write', {'asks': [{'do': 'pause', 'ref': 'r1', 'for': 60}], 'steer': True}], ['stop', {}]]}, 'put off by the agent and paused by the owner', NOT_PUT_OFF),
    'a long lock as another turn ends': (
        {'chats': 2, 'steps': [['second', {'s': 3600}], ['write', {'chat': 'c1', 'asks': [{'do': 'arm', 'ref': 'r5', 'in': 1583}]}], ['wait', {'s': 114}], ['die', {'commits': 1}], ['wait', {'s': 1483}], ['lock', {'s': 23}], ['wait', {'s': 30}], ['write', {'chat': 'c1', 'asks': [{'do': 'arm', 'ref': 'r1', 'in': 1}]}], ['wait', {'s': 600}]]},
        'the database was locked when a turn began or ended', 'a plain reminder comes late'),
    'the plugin is loaded again in a turn, beside a second process': (
        {'steps': [['second', {'s': 900}], ['write', {'chat': 'c0', 'asks': [{'do': 'arm', 'ref': 'r5', 'in': 1, 'turns': [{'end': 'kill', 'slow': True}]}]}], ['wait', {'s': 60}], ['write', {'chat': 'c0'}], ['wait', {'s': 1}], ['reload', {}], ['wait', {'s': 600}]]},
        'the plugin was loaded again in a running turn', 'a plain reminder comes late'),
}


@pytest.mark.parametrize('name', A_MILLION_MORE)
def test_what_a_million_more_found_is_no_fault_or_has_a_name(tmp_path, monkeypatch, name):
    small, known, planted = A_MILLION_MORE[name]
    seen = [b.known for b in play(small, tmp_path / 'small').oracle.broken]
    assert seen == [] if not known else seen and all(k.startswith(known) for k in seen), seen
    if isinstance(planted, str): return FAULTS[planted]  # That one is tried above.
    rule, text, other, patches = planted
    assert play(other, tmp_path / 'good').oracle.broken == []
    for where, attribute, wrong in patches: monkeypatch.setattr(where, attribute, wrong)
    found = play(other, tmp_path / 'bad').oracle.broken
    assert any(b.rule == rule and text in b.text and not b.known for b in found), found
