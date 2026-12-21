"""Every message the dispatch hook sees from a bot is recorded as nonhuman, and a bot's steer is not the owner replying (#384)."""
import hashlib
import json
from types import SimpleNamespace as NS

import pytest

from heartbeat2.intake import HB_PREFIX
from test_engine import engine, KEY
from test_378_bot_owner_credit import ASK, turn
from test_u11 import ORIGIN, count, wake
from test_v0113 import create, flag


def hashed(mid):
    return hashlib.sha256(mid.encode()).hexdigest()[:12]


def dispatch(e, text=ASK, mid='bot1', source_mid='bot1', is_bot=True):
    source = NS(platform=NS(value='telegram'), chat_id='unit', chat_type='dm', message_id=source_mid, is_bot=is_bot)
    e.intake.pre_gateway_dispatch(event=NS(internal=False, source=source, message_id=mid, text=text))


def header(**ids):
    return ORIGIN + '\n' + json.dumps({'platform': 'telegram', 'chat_id': 'unit', **ids}) + '\n'


def test_a_bot_message_with_the_heartbeat_prefix_is_recorded(engine):
    dispatch(engine, text=HB_PREFIX + ' recurring instruction]\nCheck.')
    turn(engine, 'bot1', 'bot-turn')
    w, result = create(engine)
    assert flag(w) is False and result['owner_asked_ignored'] == 'not_owner_turn'


def test_a_bot_message_whose_id_is_only_on_the_source_is_recorded(engine):
    dispatch(engine, mid='', source_mid='bot1')
    turn(engine, 'bot1', 'bot-turn')
    w, result = create(engine)
    assert flag(w) is False and result['owner_asked_ignored'] == 'not_owner_turn'


def test_a_redacted_origin_header_naming_a_bot_is_a_bot_turn(engine):
    dispatch(engine)
    content = header(message_id=hashed('bot1')) + ASK  # Hermes hashes ids when it redacts personal data
    engine.intake.pre_llm_call(session_id='sid', turn_id='bot-turn', user_message=content, platform='telegram',
                               conversation_history=[{'role': 'user', 'content': content}])
    w, result = create(engine)
    assert flag(w) is False and result['owner_asked_ignored'] == 'not_owner_turn'


def test_a_leftover_bot_steer_the_hook_never_saw_is_a_bot_turn(engine):
    # Review: a steer that reaches a busy chat skips the dispatch hook and can be left over as its own turn; only its
    # header says bot. (A queued plain message has no header: #391.)
    content = header(message_id='ev1', source_message_id='bot1', from_bot=True) + ASK
    engine.intake.pre_llm_call(session_id='sid', turn_id='bot-turn', user_message=content, platform='telegram',
                               conversation_history=[{'role': 'user', 'content': content}])
    count(engine)  # no human_message event for either id
    w, result = create(engine)
    assert flag(w) is False and result['owner_asked_ignored'] == 'not_owner_turn'


def test_a_header_marked_from_bot_never_overrides_an_owner_id(engine):
    # An owner message already recorded keeps its credit even if a later header names its id as a bot's.
    dispatch(engine, text=ASK, mid='h1', source_mid='h1', is_bot=False)
    content = header(message_id='h1', from_bot=True) + ASK
    engine.intake.pre_llm_call(session_id='sid', turn_id='owner-turn', user_message=content, platform='telegram',
                               conversation_history=[{'role': 'user', 'content': content, 'platform_message_id': 'h1'}])
    assert not any(engine.store.get_meta('nonhuman:' + KEY + ':' + v) for v in ('h1', hashed('h1')))


def steer(e, row, text, uid=None):
    baseline = [row]
    e.intake.pre_llm_call(session_id='sid', turn_id='wake', user_message=row['content'], conversation_history=baseline)
    folded = {'role': 'user', 'content': '[OUT-OF-BAND USER MESSAGE — respond]\n' + text + '\n[/OUT-OF-BAND USER MESSAGE]',
              'display_kind': 'steer', **({'message_uid': uid} if uid else {})}
    history = baseline + [{'role': 'assistant', 'content': ''}, {'role': 'tool', 'content': 'result'}, folded]
    e.intake.pre_api_request(session_id='sid', turn_id='wake', conversation_history=history, platform='telegram')


@pytest.mark.parametrize('uid', [None, 'u-steer'], ids=['untracked_row', 'message_uid_row'])
def test_a_bots_steer_folded_into_a_wake_is_not_the_owner_replying(engine, uid):
    e = engine
    w, row = wake(e)
    dispatch(e, text='Status: green', mid='bot7', source_mid='bot7')
    steer(e, row, header(message_id='bot7') + 'Status: green', uid)
    assert not e.intake.flights['sid'].owner_replied
    count(e)


@pytest.mark.parametrize('uid', [None, 'u-steer'], ids=['untracked_row', 'message_uid_row'])
def test_a_bot_steer_the_hook_never_saw_is_not_the_owner_replying(engine, uid):
    # Review: Hermes steers a message into a running turn without the dispatch hook; its header says from_bot.
    e = engine
    w, row = wake(e)
    steer(e, row, header(message_id='bot7', from_bot=True) + 'Status: green', uid)
    assert not e.intake.flights['sid'].owner_replied
    count(e)


@pytest.mark.parametrize('uid', [None, 'u-steer'], ids=['untracked_row', 'message_uid_row'])
def test_an_owner_steer_beside_a_bots_still_folds(engine, uid):
    e = engine
    w, row = wake(e)
    dispatch(e, text='Status: green', mid='bot7', source_mid='bot7')
    text = header(message_id='bot7', from_bot=True) + 'Status: green\n\n' + header(message_id='h8') + 'Stop that.'
    steer(e, row, text, uid)
    assert e.intake.flights['sid'].owner_replied
    count(e, 'h8')


@pytest.mark.parametrize('text', [ASK, HB_PREFIX + ' recurring instruction]\nCheck.'])
def test_an_owner_message_is_not_marked(engine, text):
    dispatch(engine, text=text, mid='h1', source_mid='h1', is_bot=False)
    assert not any(engine.store.get_meta('nonhuman:' + KEY + ':' + v) for v in ('h1', hashed('h1')))


@pytest.mark.parametrize('uid', [None, 'u-steer'], ids=['untracked_row', 'message_uid_row'])
def test_a_bot_header_whose_first_id_is_unmarked_neither_counts_nor_folds(engine, uid):
    # Review (Codex): only source_message_id was marked; the header's message_id is one the hook never saw.
    e = engine
    w, row = wake(e)
    dispatch(e, text='Status: green', mid='', source_mid='bot1')
    steer(e, row, header(message_id='other', source_message_id='bot1', from_bot=True) + 'Status: green', uid)
    assert not e.intake.flights['sid'].owner_replied
    count(e)
