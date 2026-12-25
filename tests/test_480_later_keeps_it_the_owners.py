"""The owner answers a reminder while its turn still runs ("tomorrow at 2"): it stays theirs (#480)."""
from heartbeat2.policy import owner_class
from test_458_interrupted_by_a_message import running
from test_engine import admit, engine  # noqa: F401
from test_v0113 import owner_turn

AT = {'kind': 'at', 'at': 'in 20h'}


def move(engine, w, **args):
    r = engine.tool.handle({'action': 'update', 'id': w.id, 'owner_asked': True, **{'trigger': AT, **args}}, session_id='sid')
    assert r.get('ok'), r
    return r, engine.store.get_wake(w.id)


def asked_for(engine, **changes):
    w = running(engine, **changes)
    engine.store.cas_wake(w.id, 'active', creator='agent', owner_requested=True, agent_edited=False)
    return engine.store.get_wake(w.id)


def write(engine):
    engine.clock.advance(2); admit(engine, mid='later', text='Tomorrow at 2, please'); engine.clock.advance(2)


def test_moved_on_their_word_it_stays_theirs(engine):
    w = asked_for(engine); assert owner_class(w); write(engine)
    r, new = move(engine, w)
    assert owner_class(new) and new.next_due_at == engine.clock.now() + 20 * 3600 and 'owner_asked_ignored' not in r


def test_a_new_text_with_it_is_theirs_too(engine):
    w = asked_for(engine); write(engine)
    assert owner_class(move(engine, w, note='Take the pills, with food.')[1])


def test_one_set_by_command_or_a_repeating_one_is_still_not_changed_in_its_turn(engine):
    w = running(engine); write(engine)
    assert engine.tool.handle({'action': 'update', 'id': w.id, 'owner_asked': True, 'trigger': AT}, session_id='sid')['error'] == 'owner_item'
    engine.store.cas_wake(w.id, 'active', creator='agent', owner_requested=True, kind='every', trigger_json={'kind': 'every', 'every': '1d', 'at': '09:00'}, base_interval_s=86400, eff_interval_s=86400)
    assert engine.tool.handle({'action': 'update', 'id': w.id, 'owner_asked': True, 'trigger': {'kind': 'every', 'every': '1d', 'at': '10:00'}}, session_id='sid')['error'] == 'owner_item'


def test_without_a_word_from_them_it_becomes_the_agents_and_the_agent_hears_it(engine):
    r, new = move(engine, asked_for(engine))
    assert not owner_class(new) and r['owner_asked_ignored'] == 'wake_turn' and 'now counts as yours' in r['detail']


def test_a_message_from_before_the_turn_does_not_count(engine):
    admit(engine, mid='before', text='Hello'); engine.clock.advance(60)
    assert not owner_class(move(engine, asked_for(engine))[1])


def test_the_agent_has_to_say_so(engine):
    w = asked_for(engine); write(engine)
    r = engine.tool.handle({'action': 'update', 'id': w.id, 'trigger': AT}, session_id='sid')
    assert r['ok'] and not owner_class(engine.store.get_wake(w.id)) and 'owner_asked_ignored' not in r


def test_another_reminder_is_not_moved_on_that_word(engine):
    """Only the one they were just reminded of: for others there is their next turn."""
    owner_turn(engine); other = engine.tool.handle({'action': 'create', 'note': 'Call', 'owner_asked': True, 'trigger': {'kind': 'at', 'at': 'in 30h'}}, session_id='sid')['wake']['id']
    engine.intake.on_session_end(session_id='sid', turn_id='human', completed=True, failed=False, interrupted=False)
    asked_for(engine); write(engine)
    r, new = move(engine, engine.store.get_wake(other))
    assert not owner_class(new) and r['owner_asked_ignored'] == 'wake_turn'


def test_one_of_the_agents_own_does_not_become_theirs(engine):
    w = asked_for(engine); engine.store.cas_wake(w.id, 'active', owner_requested=False); write(engine)
    assert not owner_class(move(engine, engine.store.get_wake(w.id))[1])
