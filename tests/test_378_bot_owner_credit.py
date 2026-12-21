"""A message from a known bot never supplies owner evidence (#378)."""
from types import SimpleNamespace as NS

from test_engine import engine, admit, KEY
from test_v0113 import create, flag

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
