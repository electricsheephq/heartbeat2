"""#342: a successful command's stderr (gh 2.107's hint) is not watcher output."""
from dataclasses import replace
import json
import sys

from heartbeat2 import probes
from heartbeat2.model import Wake
from heartbeat2.policy import Policy

ARGV = ['gh', 'pr', 'view', '7', '--repo', 'o/r', '--json', 'state']
HINT = ('hint: if you need to wait for this pull request to be reviewed, merged, or closed before '
        'continuing, use this instead of polling:\n    gh event listen --resource https://github.com/o/r/pull/7\n')


def fake_gh(monkeypatch, stdout, stderr=HINT, code=0, stderr_first=False):
    script = ('import sys\n'
              + (f'sys.stderr.write({stderr!r}); sys.stderr.flush()\n' if stderr_first else '')
              + f'sys.stdout.write({stdout!r}); sys.stdout.flush()\n'
              + ('' if stderr_first else f'sys.stderr.write({stderr!r}); sys.stderr.flush()\n')
              + f'sys.exit({code})\n')
    monkeypatch.setattr(probes, 'resolve_program', lambda argv: [sys.executable, '-I', '-c', script])


def wake(state=None, **trigger):
    return Wake('agent:telegram:dm:unit', 'Watch PR', 'command',
                trigger_json={'command': ARGV, **trigger}, probe_state_json=state, next_due_at=100)


def check(w, tmp_path):
    return probes.check(w, policy=Policy(), home=tmp_path)


def test_streams_come_back_separately(tmp_path):
    rc, out, err = probes._run_command(
        [sys.executable, '-I', '-c', "import sys; print('out'); print('err', file=sys.stderr)"], tmp_path)
    assert (rc, out, err) == (0, b'out\n', b'err\n')


def test_json_watcher_ignores_the_hint(tmp_path, monkeypatch):
    assert Policy().command_allowed(ARGV)
    fake_gh(monkeypatch, json.dumps({'fire': True, 'message': 'merged', 'state': {'s': 'MERGED'}}))
    result = check(wake(fire_on='json'), tmp_path)
    assert 'error' not in result and result['fire'] and result['message'] == 'merged'


def test_change_watcher_ignores_the_hint_and_still_sees_changes(tmp_path, monkeypatch):
    fake_gh(monkeypatch, '{"state":"OPEN"}\n')
    first = check(wake(fire_on='change'), tmp_path)
    assert first['baseline'] and not first['fire']
    w = wake(first['state'], fire_on='change')
    fake_gh(monkeypatch, '{"state":"OPEN"}\n', stderr='hint: worded differently\n')
    assert not check(w, tmp_path)['fire']
    fake_gh(monkeypatch, '{"state":"MERGED"}\n')
    assert check(w, tmp_path)['fire']


def test_fingerprints_stored_before_the_fix_still_match(tmp_path, monkeypatch):
    out = '{"state":"OPEN"}\n'
    for stderr_first in (False, True):
        fake_gh(monkeypatch, out, stderr_first=stderr_first)
        merged = (HINT + out) if stderr_first else (out + HINT)
        stored = {'fingerprint': probes._hash([0, merged]), 'generation': 0}
        assert not check(wake(stored, fire_on='change'), tmp_path)['fire']
    # Stored before gh added the hint: plain stdout.
    stored = {'fingerprint': probes._hash([0, out]), 'generation': 0}
    assert not check(wake(stored, fire_on='change'), tmp_path)['fire']
    fake_gh(monkeypatch, '{"state":"MERGED"}\n')
    assert check(wake(stored, fire_on='change'), tmp_path)['fire']


def test_a_failure_keeps_stderr_in_its_message(tmp_path, monkeypatch):
    fake_gh(monkeypatch, 'partial\n', stderr='GraphQL: Could not resolve to a PullRequest\n', code=1)
    result = check(wake(fire_on='failure'), tmp_path)
    assert result['fire'] and 'partial' in result['message'] and 'Could not resolve' in result['message']
    fake_gh(monkeypatch, '{"state":"OPEN"}\n')
    assert check(wake(fire_on='success'), tmp_path)['message'] == '{"state":"OPEN"}\n'


def test_output_limit_counts_both_streams(tmp_path, monkeypatch):
    monkeypatch.setattr(probes, 'MAX_BODY', 64)
    fake_gh(monkeypatch, 'x' * 40, stderr='y' * 40)
    assert check(wake(fire_on='success'), tmp_path).get('error') == 'ValueError'


def test_deadline_holds_while_only_stderr_is_open(tmp_path, monkeypatch):
    monkeypatch.setattr(probes, 'COMMAND_DEADLINE_S', 0.5)
    script = ("import os,sys,time; sys.stdout.close(); os.close(1); "
              "sys.stderr.write('working'); sys.stderr.flush(); time.sleep(5)")
    monkeypatch.setattr(probes, 'resolve_program', lambda argv: [sys.executable, '-I', '-c', script])
    assert check(wake(fire_on='success'), tmp_path).get('error') == 'TimeoutExpired'


def test_new_state_sees_output_move_from_stdout_to_stderr(tmp_path, monkeypatch):
    fake_gh(monkeypatch, 'ready\nwarning\n', stderr='')
    first = check(wake(fire_on='change'), tmp_path)
    assert first['baseline'] and first['state']['stdout_only']
    fake_gh(monkeypatch, 'ready\n', stderr='warning\n')
    assert check(wake(first['state'], fire_on='change'), tmp_path)['fire']


def test_only_change_state_carries_the_mark_and_json_keeps_its_capacity(tmp_path, monkeypatch):
    for mode in ('success', 'failure'):
        fake_gh(monkeypatch, 'ok\n', code=0 if mode == 'success' else 1)
        assert 'stdout_only' not in check(wake(fire_on=mode), tmp_path)['state']
    # A json state exactly at the 16 KB limit, measured the way the cap is checked, still fires.
    def out(n):
        return json.dumps({'fire': True, 'message': 'ready', 'state': 'x' * n})
    fake_gh(monkeypatch, out(0))
    base = len(json.dumps(check(wake(fire_on='json'), tmp_path)['state']).encode())
    fake_gh(monkeypatch, out(probes.MAX_STATE - base))
    result = check(wake(fire_on='json'), tmp_path)
    assert 'error' not in result and result['fire']
    assert len(json.dumps(result['state']).encode()) == probes.MAX_STATE


def test_output_limit_preserves_value_error_when_killpg_raises_permission_error(tmp_path, monkeypatch):
    """On macOS, killpg() can raise PermissionError on a just-exited process group (#370)."""
    monkeypatch.setattr(probes, 'MAX_BODY', 64)
    fake_gh(monkeypatch, 'x' * 40, stderr='y' * 40)

    def raise_eperm(pgid, sig):
        raise PermissionError(1, 'Operation not permitted')

    monkeypatch.setattr(probes.os, 'killpg', raise_eperm)
    assert check(wake(fire_on='success'), tmp_path).get('error') == 'ValueError'


def test_kill_group_bounds_wait_when_fallback_kill_raises_permission_error(monkeypatch):
    """When both killpg and proc.kill raise PermissionError, wait is bounded."""
    import subprocess
    from heartbeat2 import probes

    wait_timeouts = []

    class FakeProc:
        pid = 12345

        def poll(self):
            return None

        def kill(self):
            raise PermissionError("Operation not permitted")

        def wait(self, timeout=None):
            wait_timeouts.append(timeout)
            raise subprocess.TimeoutExpired(cmd="fake", timeout=timeout)

    def raise_eperm(_pid, _sig):
        raise PermissionError("Operation not permitted")

    monkeypatch.setattr(probes.os, "killpg", raise_eperm)
    probes._kill_group(FakeProc())
    assert wait_timeouts == [0.5]
