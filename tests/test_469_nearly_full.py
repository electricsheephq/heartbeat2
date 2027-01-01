"""From nine tenths of the limit of open wakes on, setting one says so (#469)."""
from dataclasses import replace
from types import SimpleNamespace

from heartbeat2 import commands
from test_engine import KEY, arm, engine  # noqa: F401
from test_v0113 import owner_turn


def create(e):
    out = e.tool.handle({'action': 'create', 'note': 'n', 'trigger': {'kind': 'at', 'at': 'in 2h'}}, session_id='sid'); assert out.get('ok'), out
    return out.get('nearly_full', '')


def test_the_agent_is_told_from_nine_tenths_on(engine):
    owner_turn(engine); engine.policy = replace(engine.policy, max_active=20)
    said = [create(engine) for _ in range(20)]
    assert not any(said[:17]) and [x.split(' open')[0] for x in said[17:]] == [f'This chat has {n} of 20' for n in (18, 19, 20)]
    assert 'Leave everything the owner set or asked for' in said[-1] and 'Only the owner can raise the limit' in said[-1]
    assert engine.tool.handle({'action': 'create', 'note': 'n', 'trigger': {'kind': 'at', 'at': 'in 2h'}}, session_id='sid')['error'] == 'max_active'


def test_the_profile_counts_too(engine):
    owner_turn(engine); engine.policy = replace(engine.policy, max_active_profile=10)
    assert [bool(create(engine)) for _ in range(9)] == [False] * 8 + [True]
    assert 'The chats of this profile together have 10 of 10 open wakes now (max_active_profile)' in create(engine)


def test_the_owner_is_told_after_pulse_add(engine, monkeypatch):
    monkeypatch.setattr(commands, 'session_env', lambda name: KEY if name == 'HERMES_SESSION_KEY' else '')
    engine.policy = replace(engine.policy, max_active=2)
    for _ in range(2): engine.store.add_occurrence(arm(engine, 'at').id, 'x')  # waiting for room: these take none of the owner's places
    first, second = (commands.handle('add in 2h Call the garage', SimpleNamespace(get_engine=lambda: engine)) for _ in range(2))
    assert 'open wakes' not in first and 'This chat has 2 of 2 open wakes now (max_active)' in second and '/pulse list' in second


def test_it_counts_as_the_refusal_does(engine):
    """What waits for room doesn't take the owner's places (0.8.0), so it doesn't fill them here either."""
    owner_turn(engine); engine.policy = replace(engine.policy, max_active=4)
    for _ in range(3): engine.store.add_occurrence(arm(engine, 'at').id, 'x')
    asked = dict(action='create', note='n', trigger={'kind': 'at', 'at': 'in 2h'}, owner_asked=True)
    said = [engine.tool.handle(asked, session_id='sid').get('nearly_full') for _ in range(4)]
    assert said[:3] == [None] * 3 and '4 of 4' in said[3]


def test_built_ins_do_not_count(engine):
    owner_turn(engine); engine.policy = replace(engine.policy, max_active=2)
    arm(engine, 'self', trigger_json={'kind': 'self', 'builtin': True}, creator='user')
    assert not create(engine) and create(engine)
