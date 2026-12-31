"""Message holds and first-fire feasibility agree for watchers (#260)."""
import json

import pytest

from heartbeat2 import commands
from heartbeat2.model import Wake
from heartbeat2.tool import Infeasible
from test_engine import KEY, arm, end, engine, session, start
from test_v0114 import command, create, night, receipt


WATCH = {'kind':'command', 'command':['git','status'], 'deadline':'in 1h'}
EXPIRY = {'expires':'in 2h'}


def test_agent_watcher_is_accepted_and_runs_silently_at_its_deadline(engine):
    now = night(engine, 22)
    session(engine, last_human_at=now)
    engine.probe_runner = lambda wake: {'fire':False}

    result = create(engine, WATCH, until=EXPIRY)
    assert result.get('ok') and result['armed'], result
    wake = engine.store.get_wake(result['wake']['id'])
    assert (wake.deadline_at, wake.expires_at) == (now+3600, now+7200)
    assert 'Quiet hours hold its messages until' in receipt(result)

    engine.clock.advance(3600)
    engine.tick()
    assert len(engine.ctx.calls) == 1 and engine.ctx.calls[0][1] == KEY
    start(engine)
    occurrence, = engine.store.list_occurrences(wake.id)
    assert occurrence.state == 'started'
    assert occurrence.payload_json == [{'message':'deadline passed — nothing happened'}]
    assert occurrence.force_silent and occurrence.held_reason == 'message_held:quiet_hours'
    assert end(engine, 'progress', True, summary='Checked the report.') == '[SILENT]'


@pytest.mark.parametrize('trigger,label', [({'kind':'at', 'at':'in 1h'}, 'due'), (WATCH, 'deadline')])
def test_owner_wakes_still_refuse_expiry_inside_quiet_hours(engine, trigger, label):
    now = night(engine, 22)
    # Asked for before quiet hours began: one asked for during them comes on time (#418).
    wake = Wake(KEY, 'Check the report.', trigger['kind'], creator='user', created_at=now-3600)
    with pytest.raises(Infeasible, match=f'{label} after expiry'):
        engine.tool.prepare(wake, {'trigger':trigger, 'until':EXPIRY})


def test_folded_all_day_quiet_only_blocks_the_owner_watcher(engine):
    engine.store.set_meta('quiet:'+KEY, json.dumps({'range':'12:00-00:00', 'ranges':['00:00-12:00']}))
    assert commands.quiet_until(engine, KEY) == commands.QUIET_ALL_DAY

    result = create(engine, WATCH, until=EXPIRY)
    assert result.get('ok') and result['armed'], result
    assert 'Quiet hours hold its messages all day.' in receipt(result)

    owner_wake = Wake(KEY, 'Check the report.', 'command', creator='user')
    with pytest.raises(Infeasible, match='deadline held by quiet hours all day'):
        engine.tool.prepare(owner_wake, {'trigger':WATCH, 'until':EXPIRY})


@pytest.mark.parametrize('action', ['update', 'resume', 'keep', 'slow'])
def test_existing_agent_watcher_can_be_changed_during_quiet_hours(engine, command, action):
    now = night(engine, 22)
    wake = arm(engine, 'command', deadline_at=now+3600, expires_at=now+7200,
               trigger_json=WATCH, status='active' if action == 'update' else 'paused',
               status_reason='governor:fixture' if action in {'keep', 'slow'} else '')

    if action in {'keep', 'slow'}:
        reply = command(f'{action} {wake.id}')
        assert reply.startswith(f'{wake.id} active'), reply
    else:
        args = {'action':action, 'id':wake.id}
        if action == 'update':
            args['until'] = {'expires':'in 3h'}
        result = engine.tool.handle(args, session_id='sid')
        assert result.get('ok'), result

    stored = engine.store.get_wake(wake.id)
    assert stored.status == 'active' and stored.deadline_at == now+3600
    assert stored.expires_at == now+(3 if action == 'update' else 2)*3600


def test_governor_keep_still_refuses_an_expired_agent_watcher(engine, command):
    now = engine.clock.now()
    wake = arm(engine, 'command', deadline_at=now+3600, expires_at=now+7200,
               trigger_json=WATCH, status='paused', status_reason='governor:fixture')
    engine.clock.advance(3*3600)

    assert command(f'keep {wake.id}').startswith('Error: deadline after expiry:')
    assert engine.store.get_wake(wake.id) == wake
