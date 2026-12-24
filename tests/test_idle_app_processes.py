"""The gateway and an app backend as two real processes on one profile, each with its own scheduler loop."""
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

import heartbeat2

CHILD = r'''
import json, os, sys, time
from pathlib import Path
from heartbeat2 import policy, tool
from heartbeat2.registration import Runtime
from heartbeat2.store import Session, Wake
from test_backend_wakes import ARM, CHAT
from test_engine import GatewayCtx

side, home, parent = sys.argv[1], Path(sys.argv[2]), int(sys.argv[3])
ctx = GatewayCtx(home, settings={'quiet_hours': '', 'timezone': 'UTC', 'own_time_hours': 1})
if side == 'app':
    ctx._manager.has_gateway_message_injector = False
    ctx._manager.has_tui_message_injector = True
    policy.local_injection_supported = lambda: False
rt = Runtime(ctx, bootstrap_interval=.05, tick_interval=.1)
e = rt.get_engine()
begun = []
e.store.connection.set_trace_callback(lambda sql: begun.append(sql) if sql.lstrip().upper().startswith('BEGIN') else None)
rt.start()
orders, state = home / f'{side}.order', home / f'{side}.json'
while os.getppid() == parent:  # A killed test run must not leave this process behind.
    order = orders.read_text() if orders.exists() else ''
    if order:
        orders.unlink()
        if order == 'remind':  # Each in a chat of its own: two in one chat keep some minutes apart.
            now, key = e.clock.now(), f'agent:main:telegram:dm:{time.time_ns()}'
            e.store.upsert_session(Session(key, 'telegram', 'dm', 'unit', key, now, now, 'episode'))
            e.store.create_wake(Wake(key, 'Take the tablet.', 'at', platform='telegram', chat_type='dm', chat_id='unit',
                                     armed_session_id=key, next_due_at=now, expires_at=now + 86400))
        else:
            values = {'KEY': CHAT, 'SOURCE': 'desktop', 'ID': CHAT}
            tool.session_env = lambda name: values.get(name.removeprefix('HERMES_SESSION_'), '')
            e.tool.session_key_fn = lambda: CHAT
            if order == 'chat':
                assert e.tool.identity()
            else:
                assert e.tool.handle(ARM).get('armed')
    part = state.with_suffix('.part')
    part.write_text(json.dumps({'at': time.time(), 'writes': len(begun), 'sent': len(ctx.calls), 'error': rt._last_bootstrap_error,
                                'round': rt._last_tick_monotonic or 0, 'state': e.status()['state']}))
    os.replace(part, state)
    time.sleep(.02)
'''


class Process:
    def __init__(self, side, home):
        self.side, self.home = side, home
        (home / f'{side}.json').unlink(missing_ok=True)
        root = Path(heartbeat2.__file__).parent.parent
        self.log = open(home / f'{side}.log', 'ab')
        self.child = subprocess.Popen([sys.executable, '-c', CHILD, side, str(home), str(os.getpid())], stdout=self.log, stderr=self.log,
                                      env={**os.environ, 'PYTHONPATH': os.pathsep.join([str(root), str(root / 'tests')])})

    def now(self):
        try:
            return json.loads((self.home / f'{self.side}.json').read_text())
        except FileNotFoundError:
            return None

    def until(self, fits, seconds=20):
        """The first state written from here on that fits."""
        asked, end = time.time(), time.monotonic() + seconds
        while time.monotonic() < end:
            assert self.child.poll() is None, (self.home / f'{self.side}.log').read_text()
            now = self.now()
            if now and now['at'] >= asked and fits(now):
                assert not now['error'], now
                return now
            time.sleep(.02)
        pytest.fail(f'{self.side}: {self.now()}\n' + (self.home / f'{self.side}.log').read_text())

    def order(self, what):
        path = self.home / f'{self.side}.order'
        path.with_suffix('.new').write_text(what)
        os.replace(path.with_suffix('.new'), path)

    def reminds(self):
        """A reminder due now goes out."""
        sent = self.until(lambda now: True)['sent']
        self.order('remind')
        self.until(lambda now: now['sent'] == sent + 1)

    def kill(self):
        if self.child.poll() is None:
            self.child.send_signal(signal.SIGKILL)
        self.child.wait()
        self.log.close()


@pytest.fixture
def run(tmp_path):
    started = []

    def begin(side):
        started.append(Process(side, tmp_path))  # Kept before the wait, so a start that fails is cleaned up too.
        started[-1].until(lambda now: now['round'])
        return started[-1]
    yield begin
    for process in started:
        process.kill()


def quiet(app, seconds=1.0):
    """The app's scheduler makes rounds but takes no write lock."""
    before = app.until(lambda now: True)
    time.sleep(seconds)
    after = app.until(lambda now: now['round'] > before['round'])
    after = app.until(lambda now: now['round'] > after['round'])
    assert after['writes'] == before['writes'] and after['state'] == 'alive', (before, after)


@pytest.mark.parametrize('order', [('gateway', 'app'), ('app', 'gateway')])
def test_either_may_start_first(run, order):
    both = {side: run(side) for side in order}
    quiet(both['app'])
    both['gateway'].reminds()
    quiet(both['app'])


def test_the_app_outlives_a_killed_gateway_and_the_next_gateway_works(run):
    gateway, app = run('gateway'), run('app')
    gateway.reminds()
    gateway.kill()
    quiet(app)
    run('gateway').reminds()
    quiet(app)


def test_the_gateway_outlives_a_killed_app_and_the_next_app_idles_again(run):
    app, gateway = run('app'), run('gateway')
    app.kill()
    gateway.reminds()
    quiet(run('app'))
    gateway.reminds()


@pytest.mark.parametrize('what', ['chat', 'reminder'])
def test_a_chat_or_a_reminder_in_the_app_ends_the_idling_at_once(run, what):
    run('gateway')
    app = run('app')
    quiet(app)
    before = app.until(lambda now: True)['writes']
    app.order(what)
    app.until(lambda now: now['writes'] >= before + 20, seconds=5)  # two full rounds; the order itself writes only a few times
