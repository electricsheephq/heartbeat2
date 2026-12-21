"""A message from a known bot never supplies owner evidence (#378)."""
import json
from types import SimpleNamespace as NS

import pytest

from heartbeat2.intake import ORIGIN
from test_engine import engine, admit, KEY
from test_v0113 import create, flag
from test_v03_u3 import own

ASK = 'Remind me to send the invoice.'


def bot_message(e, mid='bot1', text=ASK):
    source = NS(platform=NS(value='telegram'), chat_id='unit', chat_type='dm', message_id=mid, is_bot=True)
    e.intake.pre_gateway_dispatch(event=NS(internal=False, source=source, message_id=mid, text=text))


def turn(e, mid, turn_id):
    e.intake.pre_llm_call(session_id='sid', turn_id=turn_id, user_message=ASK, platform='telegram',
                          conversation_history=[{'role': 'user', 'content': ASK, 'platform_message_id': mid}])


def test_a_bots_turn_is_not_an_owner_turn(engine):
    bot_message(engine)
    assert engine.store.get_meta('nonhuman:' + KEY + ':bot1')  # the dispatch hook saw a bot
    turn(engine, 'bot1', 'bot-turn')
    w, result = create(engine)
    assert flag(w) is False and result['owner_asked_ignored'] == 'not_owner_turn'


def test_the_owners_turn_still_counts(engine):
    admit(engine, mid='h1', text=ASK)
    turn(engine, 'h1', 'owner-turn')
    w, result = create(engine)
    assert flag(w) is True and 'owner_asked_ignored' not in result


def test_an_owner_turn_after_a_bot_message_still_counts(engine):
    bot_message(engine)
    turn(engine, 'bot1', 'bot-turn')
    admit(engine, mid='h1', text=ASK)
    turn(engine, 'h1', 'owner-turn')
    w, result = create(engine)
    assert flag(w) is True and 'owner_asked_ignored' not in result


def origin_turn(e, mid, turn_id, body):
    content = ORIGIN + '\n' + body + '\n' + ASK
    row = {'role': 'user', 'content': content, **({'platform_message_id': mid} if mid else {})}
    e.intake.pre_llm_call(session_id='sid', turn_id=turn_id, user_message=content, platform='telegram',
                          conversation_history=[row])


@pytest.mark.parametrize('valid', [True, False], ids=['origin_json', 'bad_json'])
def test_a_bots_origin_row_is_not_an_owner_turn(engine, valid):
    own(engine)
    bot_message(engine, text=ORIGIN + '\n' + ASK)
    if valid:  # only the origin JSON names the bot's message
        origin_turn(engine, None, 'bot-turn', json.dumps({'platform': 'telegram', 'chat_id': 'unit', 'message_id': 'bot1'}))
    else:
        origin_turn(engine, 'bot1', 'bot-turn', '{not json')
    assert engine.tool.handle({'action': 'span'}, session_id='sid').get('error') == 'not_owner_turn'
    assert not engine.store.span_list(KEY)
    w, result = create(engine)
    assert flag(w) is False and result['owner_asked_ignored'] == 'not_owner_turn'


def test_a_queued_owner_message_gives_the_bots_turn_no_credit(engine):
    admit(engine, mid='h1', text=ASK)  # queued while the chat is busy
    bot_message(engine)
    turn(engine, 'bot1', 'bot-turn')
    w, result = create(engine)
    assert flag(w) is False and result['owner_asked_ignored'] == 'not_owner_turn'
    turn(engine, 'h1', 'owner-turn')
    w, result = create(engine, note='Send the other invoice.')
    assert flag(w) is True and 'owner_asked_ignored' not in result


@pytest.mark.parametrize('age,credited', [(3601, False), (3599, True)])
def test_a_pending_stamp_gives_credit_only_inside_its_window(engine, age, credited):
    engine.store.set_meta('pending_human:key:' + KEY, json.dumps({'mid': None, 'at': engine.clock.now() - age}))
    engine.intake.pre_llm_call(session_id='sid', turn_id='turn', user_message=ASK, platform='telegram',
                               conversation_history=[{'role': 'user', 'content': ASK}])
    w, result = create(engine)
    assert flag(w) is credited and ('owner_asked_ignored' not in result) is credited


def test_an_owner_row_the_dispatch_hook_never_saw_still_counts(engine):
    turn(engine, 'h9', 'owner-turn')  # no admit(): Hermes started the turn itself (#330)
    w, result = create(engine)
    assert flag(w) is True and 'owner_asked_ignored' not in result


def test_an_owner_message_quoting_a_bots_origin_keeps_its_credit(engine):
    # Review (Codex): the current message's own id decides, not what it quotes.
    own(engine)
    bot_message(engine, text=ASK)
    admit(engine, mid='h1', text=ASK)
    quoted = json.dumps({'platform': 'telegram', 'chat_id': 'unit', 'message_id': 'bot1'})
    origin_turn(engine, 'h1', 'owner-turn', quoted)
    w, result = create(engine)
    assert flag(w) is True and 'owner_asked_ignored' not in result


def test_a_bot_named_only_in_the_second_origin_field_is_still_a_bot(engine):
    # Review (Codex): an ORIGIN header can carry both message_id and source_message_id.
    own(engine)
    bot_message(engine, text=ORIGIN + '\n' + ASK)
    body = json.dumps({'platform': 'telegram', 'chat_id': 'unit', 'message_id': 'other', 'source_message_id': 'bot1'})
    origin_turn(engine, None, 'bot-turn', body)
    assert engine.tool.handle({'action': 'span'}, session_id='sid').get('error') == 'not_owner_turn'
    w, result = create(engine)
    assert flag(w) is False and result['owner_asked_ignored'] == 'not_owner_turn'
