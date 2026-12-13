"""A group is private only on the owner's word that nobody else is in it; a stranger's message ends that (#330)."""
import sqlite3
import sys
from types import SimpleNamespace as NS

import pytest

from heartbeat2.grants import (PRIVATE_BEST_EFFORT, PRIVATE_CLOSED, PRIVATE_GROUP_CONFIRM, PRIVATE_GROUP_UNSUPPORTED,
                               private_chat, private_status)
from heartbeat2.model import Session
from heartbeat2.store import Store
from test_engine import KEY, engine
from test_postcards import CARD, SIBLING, TOPIC, cards, own_turn, owner, topic, tucked
from test_telegram_grants import rig

SCOPE = 'telegram:-10001234:11'
ADMINS = NS(enabled=True, is_admin=lambda user: user == '61')


@pytest.fixture
def write(engine, tucked, monkeypatch):
    """One group message through the gateway hook."""
    topic(engine)
    monkeypatch.setitem(sys.modules, 'gateway.slash_access', NS(
        policy_for_runner_source=lambda gateway, source: gateway.policy))

    def run(sender='61', *, text='hello', mid='900', policy=ADMINS, event_user=None, chat_type='group', raw=None, **source):
        source = NS(**{'platform': NS(value='telegram'), 'chat_type': chat_type, 'chat_id': '-10001234',
                       'thread_id': '11', 'user_id': sender, 'is_bot': False, **source})
        engine.intake.pre_gateway_dispatch(
            event=NS(internal=False, source=source, message_id=mid, text=text, user_id=event_user, raw_message=raw),
            gateway=NS(_session_key_for_source=lambda src: SIBLING if src.thread_id == '12' else TOPIC, policy=policy))

    return run


def is_private(e, key=TOPIC):
    return private_chat(e.store, e.store.get_session(key))


def turn(e, name='turn'):
    return str(owner(e, key=TOPIC, sid='topic', turn=name))


def test_the_owner_alone_keeps_it_private_and_gets_the_card(engine, write):
    write('61')
    assert is_private(engine) and CARD in turn(engine)


@pytest.mark.parametrize('message', [
    dict(sender='62'),
    dict(sender='62', text='/pulse list'),
    dict(sender='62', text='[Heartbeat — recurring instruction'),
    dict(sender='1087968824', is_bot=True, raw=NS(sender_chat=NS(id=-10001234))),  # An anonymous group admin.
    dict(sender='61', event_user=''),  # Hermes clears the event's sender when it merges two people's input.
    dict(sender=''),
    dict(policy=NS(enabled=False, is_admin=lambda user: True)),  # No admin list: Hermes calls everyone an admin.
    dict(policy=None),  # The check itself fails.
], ids=['member', 'member-command', 'member-fakes-a-heartbeat', 'anonymous-admin', 'merged-senders', 'no-sender', 'no-admin-list', 'check-fails'])
def test_anyone_else_turns_it_off_and_the_agent_is_told_once(engine, write, message):
    write(**message)
    assert not is_private(engine)
    context = turn(engine)
    assert CARD not in context and context.count(PRIVATE_CLOSED) == 1
    assert cards(engine)[0]['state'] == 'tucked' and cards(engine)[0]['reserved_by'] is None
    write('61', mid='901')  # The owner's next message doesn't turn it back on.
    assert CARD not in turn(engine, 'later')


def test_two_senders_merged_into_the_owners_turn_bring_no_card(engine, write):
    # Hermes can join a member's message to the owner's queued one and keep the owner's id. Both pass the hook first.
    write('61', mid='901')
    write('62', mid='902')
    assert CARD not in turn(engine)


def test_an_edit_by_someone_no_longer_on_the_admin_list_turns_it_off(engine, write):
    write('61', mid='901')
    write('61', mid='901', policy=NS(enabled=True, is_admin=lambda user: False))
    assert not is_private(engine)


@pytest.mark.parametrize('message', [
    dict(sender=None, event_user='61'),  # Observed groups keep the sender only on the event.
    dict(sender='99', is_bot=True),
    dict(sender=None, mid=None),  # A turn Hermes starts itself.
    dict(sender='62', thread_id='12'),  # Another topic of the same group.
], ids=['observed-owner', 'bot', 'no-message-id', 'other-topic'])
def test_what_does_not_turn_it_off(engine, write, message):
    write(**message)
    assert is_private(engine)


def test_only_the_topic_that_was_written_in_is_turned_off(engine, write):
    topic(engine, SIBLING, sid='sibling')
    write('62')
    assert not is_private(engine) and is_private(engine, SIBLING)
    assert PRIVATE_CLOSED not in (engine.store.get_meta('notice:' + SIBLING) or '')


def test_older_hermes_has_no_private_groups(engine, tucked, monkeypatch):
    topic(engine)
    assert is_private(engine)
    monkeypatch.setitem(sys.modules, 'gateway.platforms.event', None)
    assert not is_private(engine) and is_private(engine, KEY)
    assert CARD in str(owner(engine))


def test_status_says_why_and_the_owner_can_turn_it_on_again(rig, monkeypatch):
    rig.send('allow here', mid=9)
    assert 'who reads' in rig.send('private here alone', mid=10)
    store = rig.engine.store
    store.set_meta('private_chat:' + SCOPE, '0')
    store.set_meta('private_closed:' + SCOPE, '1')
    assert 'private: off (someone else wrote here' in rig.status()
    assert 'who reads' in rig.send('private here alone', mid=11)
    assert 'private: on' in rig.status() and not store.get_meta('private_closed:' + SCOPE)
    monkeypatch.setitem(sys.modules, 'gateway.platforms.event', None)
    assert rig.send('private here alone', mid=12) == PRIVATE_GROUP_UNSUPPORTED
    assert 'off here' in rig.send('private off here', mid=13)


@pytest.mark.parametrize('command', ['private here', 'private here alone', 'allow here', 'private off here'])
def test_a_members_refused_command_also_turns_it_off(rig, command):
    rig.send('allow here', mid=9)
    assert 'who reads' in rig.send('private here alone', mid=10)
    assert 'Only the owner' in rig.send(command, mid=11, sender='62')
    assert 'private: off (someone else wrote here' in rig.status()


def test_a_turn_from_a_message_hermes_never_showed_brings_no_card(engine, write):
    # A member's skill command sent while the agent is busy starts a turn without passing the dispatch hook.
    write('61')
    assert CARD not in str(owner(engine, key=TOPIC, sid='topic', turn='skill', mid='777'))
    assert is_private(engine)
    write('61', mid='901')
    assert CARD in str(owner(engine, key=TOPIC, sid='topic', turn='next', mid='901'))


def test_marking_again_drops_the_waiting_notice(rig):
    rig.send('allow here', mid=9)
    rig.send('private here alone', mid=10)
    store, key = rig.engine.store, rig.env['KEY']
    store.upsert_session(Session(key, 'telegram', 'group', '-10001234', 'sid', thread_id='11'))
    rig.engine.notice(key, 'Another waiting line')
    rig.send('private here', mid=11, sender='62')
    assert PRIVATE_CLOSED in store.get_meta('notice:' + key)
    assert 'who reads' in rig.send('private here alone', mid=12)
    assert store.get_meta('notice:' + key) == '["Another waiting line"]'


def test_a_group_needs_the_owners_word_that_nobody_else_is_in_it(rig):
    store = rig.engine.store
    rig.send('allow here', mid=9)
    before = store.connection.total_changes
    assert rig.send('private here', mid=10) == PRIVATE_GROUP_CONFIRM
    assert store.connection.total_changes == before and 'private: on' not in rig.status()
    assert 'who reads' in rig.send('private here alone', mid=10)
    assert 'private: on' in rig.status()
    assert 'off here' in rig.send('private off here', mid=11)
    assert 'private: on' not in rig.status()


def test_a_group_marked_before_this_rule_needs_the_new_command(engine, write, rig):
    engine.store.set_meta('private_chat:' + SCOPE, '1')  # How 0.6.0 stored it.
    assert not is_private(engine) and CARD not in turn(engine)


def test_status_explains_an_old_group_mark(rig):
    rig.send('allow here', mid=9)
    rig.engine.store.set_meta('private_chat:' + SCOPE, '1')
    assert 'private: off (marked before groups needed /pulse private here alone)' in rig.status()


def test_a_dm_accepts_both_forms(rig):
    for mid, command in enumerate(('private here', 'private here alone'), 10):
        assert 'who reads' in rig.send(command, mid=mid, chat='61', chat_type='dm', thread=None)
        assert rig.engine.store.get_meta('private_chat:' + rig.env['KEY']) == '1'


def locked(store, monkeypatch, name, prefix):
    """Make one store call fail for some keys, as a locked database does."""
    real = getattr(store, name)

    def call(key, *args):
        if key.startswith(prefix):
            raise sqlite3.OperationalError('database is locked')
        return real(key, *args)

    monkeypatch.setattr(store, name, call)
    return lambda: monkeypatch.setattr(store, name, real)


@pytest.mark.parametrize('name', ['get_meta', 'set_meta'])
def test_a_locked_database_still_ends_private_mode(engine, write, monkeypatch, name):
    unlock = locked(engine.store, monkeypatch, name, 'private_')
    write('62')
    unlock()
    write('61', mid='901')  # The owner's next message doesn't bring it back.
    assert not is_private(engine) and CARD not in turn(engine)
    assert 'someone else wrote here' in private_status(engine.store, engine.store.get_session(TOPIC))
    reloaded = Store(engine.store.path, engine.clock)  # A plugin reload opens the same file again.
    assert not private_chat(reloaded, reloaded.get_session(TOPIC))
    reloaded.close()
    write('62', mid='902')  # The next message from them writes it down.
    assert engine.store.get_meta('private_chat:' + SCOPE) == '0'


@pytest.mark.parametrize('command', ['private here alone', 'private off here'])
def test_a_failed_command_does_not_turn_it_back_on(rig, monkeypatch, command):
    store, key = rig.engine.store, rig.bind()
    rig.send('allow here', mid=9)
    rig.send('private here alone', mid=10)
    store.upsert_session(Session(key, 'telegram', 'group', '-10001234', 'sid', thread_id='11'))
    store.private_closing.add(SCOPE)  # As a failed write leaves it.
    unlock = locked(store, monkeypatch, 'set_meta', 'private_closed:')
    with pytest.raises(sqlite3.OperationalError):
        rig.send(command, mid=11)
    unlock()
    assert not private_chat(store, store.get_session(key))
    assert 'who reads' in rig.send('private here alone', mid=12)
    assert private_chat(store, store.get_session(key))


def test_every_group_reply_about_private_mode_says_what_it_cannot_promise(rig):
    rig.send('allow here', mid=9)
    assert PRIVATE_BEST_EFFORT in PRIVATE_GROUP_CONFIRM
    assert PRIVATE_BEST_EFFORT in rig.send('private here alone', mid=10)
    assert 'only safe while nobody else is in this group' in rig.status()
    assert 'if nobody else is in the group' in PRIVATE_CLOSED
    reply = rig.send('private here', mid=10, chat='61', chat_type='dm', thread=None)
    assert 'who reads' in reply and PRIVATE_BEST_EFFORT not in reply


def test_the_first_message_after_marking_a_new_topic_can_bring_the_card(engine, tucked, monkeypatch):
    # HeartBeat has no session for the topic yet, so the dispatch hook parks the message until its turn starts.
    monkeypatch.setitem(sys.modules, 'gateway.slash_access', NS(policy_for_runner_source=lambda gateway, source: ADMINS))
    engine.store.set_meta('private_chat:' + SCOPE, 'alone')
    source = NS(platform=NS(value='telegram'), chat_type='group', chat_id='-10001234', thread_id='11', user_id='61',
                is_bot=False)
    engine.intake.pre_gateway_dispatch(
        event=NS(internal=False, source=source, message_id='900', text='hello', user_id=None, raw_message=None),
        gateway=NS(_session_key_for_source=lambda _: TOPIC, policy=ADMINS))
    topic(engine)
    assert CARD in str(owner(engine, key=TOPIC, sid='topic', turn='first', mid='900'))


def test_revoke_clears_the_reason(rig):
    rig.send('allow here', mid=9)
    rig.send('private here alone', mid=10)
    rig.send('private here', mid=11, sender='62')
    assert 'someone else wrote here' in rig.status()
    rig.engine.store.private_closing.add(SCOPE)  # As a failed write leaves it.
    rig.send('revoke here', mid=12)
    assert SCOPE not in rig.engine.store.private_closing
    rig.send('allow here', mid=13)
    assert 'someone else wrote here' not in rig.status()


def test_a_database_that_cannot_open_keeps_the_commands_rewrite(rig, monkeypatch):
    rig.send('allow here', mid=9)

    def broken(session_id):
        raise sqlite3.OperationalError('unable to open database file')

    monkeypatch.setattr(rig.runtime, '_hook_engine', broken)
    assert 'who reads' in rig.send('private here alone', mid=10)
