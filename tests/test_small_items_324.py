"""Review follow-ups from v0.6.0 (#324)."""
import json
import sys
from types import ModuleType

import pytest

from heartbeat2 import bridge as bridge_module
from heartbeat2.intake import VOID_TURN
from test_backend_wakes import CHAT, arm_backend_wake, hosts
from test_engine import KEY, arm, end, engine, start
from test_own_time_spans import command, open_span, rows
from test_postcards import bridge, own_turn, seed, tucked, owner as owner_turn
from test_v03_u3 import own


def test_archive_page_after_the_cursor_card_is_withdrawn(engine, own_turn):
    for n in range(25):
        seed(engine, text=f'archive {n}', state='archived')
    last = bridge(engine, 'list')['postcards'][-1]
    engine.store.postcard_withdraw(last['id'])
    page = bridge(engine, 'list', before=last['id'])['postcards']
    assert [card['text'] for card in page] == [f'archive {n}' for n in range(4, -1, -1)]


def test_tuck_reads_only_matching_cards(engine, own_turn):
    for n in range(30):
        seed(engine, text=f'archive {n}', state='archived')
    seen = []
    engine.store.connection.set_trace_callback(seen.append)
    assert bridge(engine, 'tuck', text='A new card')['ok']
    engine.store.connection.set_trace_callback(None)
    reads = [sql for sql in seen if sql.startswith('SELECT id,text_sha256,state FROM postcards')]
    assert reads and all('text_sha256 IN (' in sql for sql in reads)
    assert bridge(engine, 'tuck', text='archive 3')['state'] == 'archived'  # Still found as a duplicate.


@pytest.mark.parametrize('queued', [True, False], ids=['queued-slot', 'no-slot'])
def test_span_status_shows_nothing_next_after_the_deadline(engine, monkeypatch, queued):
    e = engine
    own(e)
    span, _ = open_span(e)
    if queued:
        e.store.span_add_occurrence(span.wake_id, span.id, rows(e, span))
    e.clock.advance(span.ends_at - e.clock.now())  # No tick has closed the span yet.
    assert 'Next: none' in command(e, monkeypatch, 'span')


def test_regular_turn_that_opened_a_span_cannot_undercut_the_close_floor(engine, monkeypatch):
    e = engine
    w = own(e, hours=6)
    e.store.cas_wake(w.id, 'active', next_due_at=e.clock.now())
    e.tick()
    start(e)
    assert e.tool.handle({'action': 'span'}, session_id='sid')['ok']
    command(e, monkeypatch, 'span end')
    closed, = e.store.span_list(KEY)
    end(e, 'progress', next_check='1h')
    assert e.store.get_wake(w.id).next_due_at >= closed.closed_at + w.eff_interval_s
    assert not e.store.span_list(floor_pending=True)


def test_own_time_span_receipt_says_done_closes_it(engine):
    e = engine
    w = own(e)
    e.store.cas_wake(w.id, 'active', next_due_at=e.clock.now())
    e.tick()
    start(e)
    assert 'outcome=done closes the span' in e.tool.handle({'action': 'span'}, session_id='sid')['receipt']


def test_owner_span_receipt_has_no_done_line(engine):
    own(engine)
    assert 'outcome=done' not in open_span(engine)[1]['receipt']


def test_failed_compaction_move_keeps_the_old_turn_for_a_retry(engine, tucked, monkeypatch):
    e = engine
    owner_turn(e)
    e.compression_tip = lambda sid: 'compact' if sid == 'sid' else sid
    real = e.store.postcard_follow

    def busy(*args):
        raise RuntimeError('database is locked')

    monkeypatch.setattr(e.store, 'postcard_follow', busy)
    with pytest.raises(RuntimeError):
        e.intake._follow('compact')
    assert 'compact' not in e.intake.bindings and e.intake.turns['sid'] == 'owner'
    monkeypatch.setattr(e.store, 'postcard_follow', real)
    e.intake._follow('compact')
    assert e.intake.turns['compact'] == 'owner' and 'sid' not in e.intake.bindings
    assert json.loads(e.store.get_meta('postcard_report:compact'))['ids'] == [tucked]


@pytest.mark.parametrize('args,named', [
    ({'action': 'respond', 'outcome': 'progress', 'notify': False, 'op': '', 'before': ''}, 'before, op'),
    ({'action': 'list', 'colour': 'red'}, 'colour'),
    ({'action': 'bridge', 'op': 'list', 'text': 'x'}, 'text'),
])
def test_unknown_parameter_names_the_field(engine, args, named):
    result = engine.tool.handle(args, session_id='sid')
    assert result['error'] == 'unknown_parameter' and f'Not accepted here: {named}.' in result['detail']


def test_spill_limit_prefers_the_new_hermes_module(monkeypatch):
    for name, limit in (('tools', 9000), ('agent', 4000)):
        module = ModuleType(name + '.hook_output_spill')
        module.get_spill_config = lambda limit=limit: {'enabled': True, 'max_chars': limit}
        monkeypatch.setitem(sys.modules, name, sys.modules.get(name) or ModuleType(name))
        monkeypatch.setitem(sys.modules, module.__name__, module)
    assert bridge_module.hook_context_limit() == 4000
    monkeypatch.setitem(sys.modules, 'agent.hook_output_spill', None)
    assert bridge_module.hook_context_limit() == 9000


def test_a_void_wake_turn_is_told_to_do_nothing(engine):
    e = engine
    w = arm(e, 'at', creator='user')
    e.tick()
    text = e.ctx.calls[0][0]
    o, = e.store.list_occurrences(w.id)
    assert e.refund_claimed(o, 'ack_timeout')  # Sent again later; the first copy arrives now.
    result = e.intake.pre_llm_call(session_id='sid', turn_id='late', user_message=text, platform='telegram')
    assert result == {'context': VOID_TURN}
    assert e.intake.flights['sid'].invalid
    e.intake.on_session_end(session_id='sid', turn_id='late', completed=True, failed=False, interrupted=False)
    e.clock.advance(1800)
    e.tick()
    assert len(e.ctx.calls) == 2
    assert e.intake.pre_llm_call(session_id='sid', turn_id='next', user_message=e.ctx.calls[-1][0],
                                 platform='telegram') is None


@pytest.mark.parametrize('owner_text', [True, False], ids=['merged', 'wake-only'])
def test_no_void_note_when_the_app_merged_the_owners_words_into_the_turn(hosts, monkeypatch, owner_text):
    _, backend = hosts
    wid = arm_backend_wake(backend, monkeypatch)
    backend.clock.advance(61)
    backend.tick()
    (prompt, _), = backend.ctx.calls
    # The chat moved to a session that the wake can't be traced to, so its turn is void.
    w = backend.store.get_wake(wid)
    assert backend.store.cas_wake(wid, w.status, expected_version=w.version, armed_session_id='earlier')
    monkeypatch.setattr(backend, 'compression_tip', lambda sid: None)
    result = backend.intake.pre_llm_call(
        session_id=CHAT, turn_id='wake', user_message=prompt + ('\n\nWhat does this mean?' if owner_text else ''))
    flight = backend.intake.flights[CHAT]
    assert flight.invalid and flight.owner_replied == owner_text
    assert result == (None if owner_text else {'context': VOID_TURN})
    reply = backend.intake.transform_llm_output(session_id=CHAT, turn_id='wake', response_text='It means X.')
    assert reply == (None if owner_text else '[SILENT]')


def test_the_void_note_still_lets_the_agent_answer_the_owner(engine):
    # The owner can write into the turn after the note was given, and that reply is delivered.
    assert 'If the owner also writes in this turn, answer them normally' in VOID_TURN
