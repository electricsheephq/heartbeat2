"""From v1.1.0 Hermes shows the owner a card before a model changes one of their scheduled jobs. In a turn HeartBeat
started nobody may be there to tap it, and the chat would wait for the whole approvals.timeout. So such a change is
refused in those turns, at once and without the database."""
import sqlite3

import pytest

from heartbeat2 import registration
from heartbeat2.registration import Runtime
from test_engine import GatewayCtx, arm
from test_v014a import bind

SETTINGS = {'quiet_hours': '', 'timezone': 'UTC'}


@pytest.fixture
def rt(tmp_path, clock, monkeypatch):
    monkeypatch.setattr(registration, 'job_cards', lambda: True)
    rt = Runtime(GatewayCtx(tmp_path, settings=SETTINGS), clock=clock)
    yield rt
    rt.close()


def wake(rt):
    e = bind(rt)
    arm(e)
    e.tick()
    rt.hook('pre_llm_call', session_id='sid', turn_id='turn', user_message=e.ctx.calls[-1][0], platform='telegram')
    assert e.intake.flights['sid']
    return e


def change(rt, action='update', sid='sid', tool='cronjob_manage', **kw):
    return rt.hook('pre_tool_call', tool_name=tool, args={'action': action, 'job_id': 'j'}, session_id=sid, turn_id='turn', **kw)


@pytest.mark.parametrize('action', ['update', 'resume', ' Update '])
def test_a_change_in_a_wake_is_refused_with_what_to_do_instead(rt, action):
    wake(rt)
    answer = change(rt, action)
    assert answer['action'] == 'block'
    assert 'Nothing was changed' in answer['message'] and 'ask' in answer['message']


@pytest.mark.parametrize('action', ['create', 'list', 'pause', 'remove', 'run', '', None])
def test_actions_without_a_card_pass(rt, action):
    wake(rt)
    assert change(rt, action) is None


def test_other_tools_pass_whatever_their_arguments(rt):
    wake(rt)
    assert change(rt, tool='pulse') is None
    for args in (None, 'update', ['update']):
        assert rt.hook('pre_tool_call', tool_name='cronjob_manage', args=args, session_id='sid') is None


def test_the_owners_own_turn_passes(rt):
    e = wake(rt)
    assert change(rt, sid='another chat') is None
    rt.hook('on_session_end', session_id='sid', turn_id='turn', completed=True, failed=False, interrupted=False)
    rt.hook('pre_llm_call', session_id='sid', turn_id='own', user_message='change my job', platform='telegram')
    assert change(rt) is None


def test_an_owner_who_wrote_into_the_wake_can_answer_the_card(rt):
    e = wake(rt)
    e.intake.flights['sid'].owner_replied = True
    assert change(rt) is None


def test_a_delegate_of_the_wake_is_refused_too(rt):
    e = wake(rt)
    e.intake.children['child'] = e.intake.flights['sid']
    assert change(rt, sid='child')['action'] == 'block'


def test_a_hermes_without_the_card_changes_the_job_as_before(rt, monkeypatch):
    wake(rt)
    monkeypatch.setattr(registration, 'job_cards', lambda: False)
    assert change(rt) is None


def test_no_answer_waits_for_the_database_or_the_engine(rt, monkeypatch):
    # Hermes blocks every tool for a minute when this hook hangs, so it must not read, wait or open anything.
    e = wake(rt)

    def never(*a, **k): raise AssertionError('the hook touched the engine')
    for name in ('get_engine', '_hook_engine', 'inactive'): monkeypatch.setattr(rt, name, never)
    monkeypatch.setattr(e.intake, 'engine', None)
    other = sqlite3.connect(e.store.path, isolation_level=None)
    other.execute('BEGIN EXCLUSIVE')
    try:
        assert change(rt)['action'] == 'block'
        assert change(rt, tool='terminal') is None
    finally:
        other.execute('ROLLBACK')
        other.close()


def test_nothing_is_opened_before_the_first_wake(rt, monkeypatch):
    monkeypatch.setattr(rt, 'get_engine', lambda: pytest.fail('opened the store'))
    assert change(rt) is None


def test_the_card_is_recognised_by_its_module(monkeypatch):
    seen = []
    monkeypatch.setattr(registration.importlib.util, 'find_spec', lambda name: seen.append(name) or None)
    registration.job_cards.cache_clear()
    try:
        assert registration.job_cards() is False and registration.job_cards() is False
        assert seen == ['tools.cronjob_consent']
    finally: registration.job_cards.cache_clear()
