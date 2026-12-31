"""A reminder the owner set never goes silent without a word (#427), and it stays on once they say so (#450)."""
from dataclasses import replace
from types import SimpleNamespace

import pytest

from heartbeat2 import commands, governor, policy
from test_364_owner_stays import added
from test_408_later import respond, close
from test_engine import KEY, admit, arm, engine, start
from test_v0113 import call, owner_turn
from conftest import clock

DAILY = 'every 1d at 09:00 Take the tablet.'


@pytest.fixture
def e(engine):
    engine.policy = replace(engine.policy, quiet_hours='', timezone='UTC', max_unanswered=99, wake_spacing_minutes=0)
    return engine


def hears(e, mid='owner', text='hello'):
    """What the agent is told with the owner's next message."""
    admit(e, mid=mid)
    told = e.intake.pre_llm_call(session_id='sid', turn_id=mid, user_message=text, platform='telegram') or {}
    e.intake.on_session_end(session_id='sid', turn_id=mid, completed=True, failed=False, interrupted=False)
    return told.get('context', '')


def runs(e, w):
    """Its next run is due. Whether its turn started; if so it speaks, and nobody replies."""
    e.clock.advance(max(1, e.store.get_wake(w.id).next_due_at - e.clock.now() + 1))
    before = len(e.ctx.calls); e.tick()
    if len(e.ctx.calls) == before: return False
    start(e); respond(e, outcome='progress', notify=True, summary='Tablet!'); close(e)
    e.clock.advance(7 * 3600); e.tick()  # the reply window is over
    return True


def ignored(e, w):
    """As older versions left it: three runs without a reply, and it paused. It no longer pauses by itself."""
    for _ in range(3): assert runs(e, w)
    e.store.cas_wake(w.id, 'active', ignored_streak=3); governor.pause(e, e.store.get_wake(w.id), 'ignored')
    assert e.store.get_wake(w.id).status_reason == 'governor:ignored'


def pulse(e, text):
    return commands.handle(text, SimpleNamespace(get_engine=lambda: e))


def by_agent(e, w, **args):
    owner_turn(e); assert call(e, {'action': 'resume', 'id': w.id, **args})['ok']


@pytest.mark.parametrize('go_on', [lambda e, w: pulse(e, 'keep ' + w.id), lambda e, w: pulse(e, 'resume ' + w.id),
                                   lambda e, w: pulse(e, 'resume all'), lambda e, w: pulse(e, 'slow ' + w.id),
                                   lambda e, w: by_agent(e, w, owner_asked=True)], ids=['keep', 'resume', 'resume all', 'slow', 'asked in chat'])
def test_a_reminder_the_owner_wants_to_go_on_goes_on(e, added, go_on):
    w = added(DAILY); ignored(e, w); go_on(e, w)
    assert policy.is_owner(e.store.get_wake(w.id))
    for _ in range(5): assert runs(e, w)
    assert e.store.get_wake(w.id).status == 'active'


@pytest.mark.parametrize('go_on', [lambda e, w: pulse(e, 'resume ' + w.id),
                                   lambda e, w: by_agent(e, w, owner_asked=True)], ids=['resume', 'asked in chat'])
def test_a_daily_reminder_goes_on_however_often_the_owner_says_so(e, added, go_on):
    e.policy = replace(e.policy, max_lifetime_days=90); w = added(DAILY)
    e.store.cas_wake(w.id, 'active', expires_at=e.clock.now() + 90 * 86400)
    for _ in range(6):  # 18 runs without a reply: the rule about useful runs must not take over
        ignored(e, w); go_on(e, w); assert runs(e, w) and runs(e, w)


@pytest.mark.parametrize('go_on', [lambda e, w: pulse(e, 'resume ' + w.id),
                                   lambda e, w: by_agent(e, w, owner_asked=True)], ids=['resume', 'asked in chat'])
def test_a_wake_that_can_pause_goes_on_however_often_the_owner_says_so(e, added, go_on):
    e.policy = replace(e.policy, max_lifetime_days=90)
    w = arm(e, 'every', next_due_at=e.clock.now() + 86400, base_interval_s=86400, eff_interval_s=86400, expires_at=e.clock.now() + 90 * 86400)
    for _ in range(6):  # 18 runs without a reply: the rule about useful runs must not take over
        for _ in range(3): assert e.store.get_wake(w.id).status == 'active' and runs(e, w)
        assert e.store.get_wake(w.id).status_reason == 'governor:ignored'; go_on(e, w)


@pytest.mark.parametrize('go_on', ['keep', 'resume', 'slow'])
def test_older_messages_do_not_pause_it_again(e, added, go_on):
    """Several messages lie in the reply window when it pauses. The owner's word answers those too."""
    e.policy = replace(e.policy, max_messages_per_day=6); w = added('every 1h Stretch.')
    while e.store.get_wake(w.id).ignored_streak < 3:
        e.clock.advance(600); before = len(e.ctx.calls); e.tick()
        if len(e.ctx.calls) > before: start(e); respond(e, outcome='progress', notify=True, summary='Stretch!'); close(e)
    governor.pause(e, e.store.get_wake(w.id), 'ignored'); assert e.store.get_wake(w.id).status_reason == 'governor:ignored'
    pulse(e, f'{go_on} {w.id}'); e.policy = replace(e.policy, max_messages_per_day=0)
    for _ in range(40): e.clock.advance(600); e.tick()
    got = e.store.get_wake(w.id); assert (got.status, got.ignored_streak) == ('active', 0)


def test_the_agent_alone_does_not_count_as_a_reply(e, added):
    w = added(DAILY); ignored(e, w); by_agent(e, w)
    assert not e.store.get_meta('ratio_since:' + w.id)
    assert runs(e, w) and e.store.get_wake(w.id).ignored_streak == 4


def test_after_another_pause_the_count_goes_on(e, added):
    w = added(DAILY); assert runs(e, w) and runs(e, w)
    pulse(e, 'pause ' + w.id); pulse(e, 'resume ' + w.id)
    assert e.store.get_wake(w.id).ignored_streak == 2


def test_the_agent_asks_whether_a_paused_reminder_goes_on(e, added):
    w = added(DAILY); ignored(e, w)
    told, = [line for line in hears(e).splitlines() if w.id in line]
    assert told.startswith(f'The owner\'s reminder "Take the tablet." ({w.id}) is paused: nobody replied to its last messages.')
    assert 'Ask them' in told and 'owner_asked=true' in told and '/pulse watch' not in told
    e.clock.advance(60); assert w.id not in hears(e, 'again')


def test_it_waits_for_a_turn_of_the_owners_in_which_it_may_speak(e, added):
    w = added(DAILY); ignored(e, w)
    e.injection_allowed = lambda: False; assert w.id not in hears(e, 'one')
    e.injection_allowed = lambda: True; assert w.id in hears(e, 'two')


def test_a_turn_the_owner_did_not_start_gets_neither_line(e, added):
    """Their reaction marks the chat, or their message waits in the queue, while a turn of the agent's runs first."""
    w = added(DAILY); ignored(e, w)
    e.policy = replace(e.policy, max_messages_per_day=0); other = added('every 1h Drink water.'); assert not runs(e, other)
    before = e.store.get_meta('limit_skip:' + other.id)
    told = hears(e, 'goal', '[Continuing toward your standing goal]\nGoal: tidy the notes')
    assert w.id not in told and other.id not in told
    e.intake.pre_llm_call(session_id='sid', turn_id='last', user_message='hello', platform='telegram')
    e.store.set_meta('card:' + w.id, 'ignored'); e.store.set_meta('limit_skip:' + other.id, before)
    e.intake.gateway_platform_event(platform='telegram', event_type='reaction', payload={'chat_id': 'unit', 'emoji': 'ok'})
    assert e.store.get_meta('human_context:' + KEY)
    told = str(e.intake.pre_llm_call(session_id='sid', turn_id='auto', user_message='go on', platform='telegram'))
    assert w.id not in told and other.id not in told
    told = hears(e, 'owner'); assert w.id in told and other.id in told


def test_other_wakes_and_other_pauses_keep_their_card(e, added):
    w = arm(e, 'every'); governor.pause(e, w, 'ignored')
    news, = [w for w in [added('every 15m Check for news.')] + e.store.list_wakes(KEY) if w.note == 'Check for news.'][:1]
    governor.pause(e, news, 'noop'); told = hears(e)
    assert f'({w.id}) paused (ignored' in told and f'({news.id}) paused (noop' in told and f'/pulse watch {news.id}' in told


@pytest.mark.parametrize('limit, words', [('max_messages_per_day', '1 messages'), ('max_model_wakes_per_day', '1 turns')])
def test_a_run_a_daily_limit_dropped_is_named_once_that_day(e, added, limit, words):
    e.policy = replace(e.policy, **{limit: 1}); w = added('every 2h at 14:00 Drink water.')
    def at(hours):
        e.clock.advance(hours * 3600); before = len(e.ctx.calls); e.tick()
        if len(e.ctx.calls) > before: start(e); respond(e, outcome='progress', notify=True, summary='Water!'); close(e)
        return len(e.ctx.calls) - before
    assert at(2.01) and not at(2) and not at(2)
    told, = [line for line in hears(e).splitlines() if w.id in line]
    assert told.startswith(f'2 runs of the owner\'s reminder "Drink water." ({w.id}) were skipped since Sun 12 Oct 16:00: ')
    assert f'the daily limit of {words} ({limit}) was used up' in told
    assert not at(2) and w.id not in hears(e, 'again')  # Told today: this one waits for tomorrow, it isn't lost.
    assert not at(2) and at(2)  # The new day has one run at midnight; the next is at 14:00.
    assert f'2 runs of the owner\'s reminder "Drink water." ({w.id}) were skipped since Sun 12 Oct 20:00' in hears(e, 'tomorrow')


def test_a_limit_used_up_every_evening_is_named_every_morning(e, added):
    e.policy = replace(e.policy, max_messages_per_day=0); w = added('every 1d at 20:30 Take the tablet.')
    e.clock.advance(20 * 3600)
    for day in range(5):
        e.tick(); assert ('1 run of the owner' in hears(e, f'morning{day}')) is True
        for _ in range(24): e.clock.advance(3600); e.tick()


def test_the_line_waits_while_heartbeat_may_not_speak_and_names_the_limit_of_that_time(e, added):
    e.policy = replace(e.policy, max_messages_per_day=0); w = added(DAILY); assert not runs(e, w)
    e.policy = replace(e.policy, max_messages_per_day=20)
    e.injection_allowed = lambda: False; assert w.id not in hears(e, 'one')
    e.injection_allowed = lambda: True; assert 'the daily limit of 0 messages (max_messages_per_day)' in hears(e, 'two')


def test_only_the_owners_own_recurring_reminders_are_named(e, added):
    e.policy = replace(e.policy, max_model_wakes_per_day=0)
    agents = arm(e, 'every', next_due_at=e.clock.now()); added('in 1h Call.'); added('every 1h Drink water.')
    theirs, = [w for w in e.store.list_wakes(KEY) if w.note == 'Drink water.']
    e.clock.advance(3700); e.tick()
    assert e.store.get_wake(agents.id).gated_skips and e.store.get_wake(theirs.id).gated_skips
    line, = [line for line in hears(e).splitlines() if 'skipped' in line]
    assert theirs.id in line


def test_runs_skipped_before_a_pause_are_named_once_it_goes_on(e, added):
    e.policy = replace(e.policy, max_messages_per_day=0); w = added(DAILY); assert not runs(e, w)
    pulse(e, 'pause ' + w.id); assert w.id not in hears(e, 'one')
    pulse(e, 'resume ' + w.id); assert '1 run of the owner' in hears(e, 'two')


def test_a_cancelled_reminder_is_not_named(e, added):
    e.policy = replace(e.policy, max_messages_per_day=0); w = added(DAILY)
    assert not runs(e, w); pulse(e, 'cancel ' + w.id)
    assert w.id not in hears(e)
