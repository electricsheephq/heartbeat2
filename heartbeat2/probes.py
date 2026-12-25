"""Bounded deterministic observers. No model calls; errors never become changes.

Fingerprint gating follows the idea in Hermes cron/monitor.py. The argv guard
is deliberately conservative, but is not a sandbox for configured executables.
"""
import http.client
import contextvars
import ipaddress
import socket
import threading
import hashlib
import json
import os
import re
import stat as stat_module
from pathlib import Path
import shlex
import subprocess
import selectors
import signal
import sys
import time
import urllib.parse
import urllib.request

MAX_BODY = 256 * 1024
MAX_STATE = 16 * 1024
FILE_CHECK_BUDGET = 4 * 1024 * 1024
URL_DEADLINE_S = 10.0
COMMAND_DEADLINE_S = 30.0
REGEX_DEADLINE_S = 5.0
# The child ends itself a little later than that: nobody else would, if this process is killed meanwhile. The default action
# of the alarm works inside the C code of `re` too. Windows has no alarm.
_MATCHER = '''import json,re,signal,sys
if hasattr(signal,'alarm'): signal.signal(signal.SIGALRM,signal.SIG_DFL); signal.alarm(int(sys.argv[1]))
pattern,texts=json.load(sys.stdin)
expression=re.compile(pattern)
json.dump([i for i,text in enumerate(texts) if expression.search(text)],sys.stdout)
'''
# Reject output, code/config/helper execution, browser launches and common writes.
UNSAFE_OPTIONS = frozenset({
    '--output', '--output-file', '--output-directory', '--exec', '--exec-path',
    '--upload-pack', '--receive-pack', '--config', '--config-env', '--web',
    '--ext-diff', '--textconv', '--open-files-in-pager', '--paginate', '--pager',
    '--editor', '--command', '--shell', '--eval', '--execute', '--write',
    '--write-out', '--append', '--delete', '--remove', '--force', '--apply',
    '--request', '--data', '--data-raw', '--data-binary', '--form', '--upload-file',
    '--jq', '--template',
})
UNSAFE_VERBS = frozenset({'sh','bash','zsh','fish','python','python3','node','ruby',
    'perl','eval','exec','rm','mv','cp','touch','tee','sudo','chmod','chown',
    'checkout','switch','commit','push','reset','clean','restore','merge','rebase',
    'cherry-pick','revert','fetch','pull','clone','init','add','apply','config',
    'edit','create','close','delete','rerun','cancel','workflow'})


# As a command's program, this stands for the Python running Hermes, resolved at each check. A stored watcher then
# survives Hermes moving to a new bundled Python (#108). An allowlist entry has to name a script after it.
PYTHON_TOKEN = '{python}'


def resolve_program(argv):
    if argv[0] != PYTHON_TOKEN: return argv
    if not sys.executable: raise ValueError('the Python running Hermes is unknown')
    return [sys.executable, *argv[1:]]


def _allowlist_entry(entry):
    prefix = shlex.split(entry.strip())
    # `{python}` must be followed by its script. With nothing after it, or an option such as -I or -X next, the entry
    # would admit any script appended to it, so it allows nothing.
    if prefix[:1] == [PYTHON_TOKEN] and (len(prefix) < 2 or prefix[1].startswith('-')): return []
    return prefix


# A name the owner passes to a command (#108 item 3). Names that change how the program runs, rather than what it reads,
# are refused.
ENV_NAME = re.compile(r'[A-Z][A-Z0-9_]{0,63}')
RESERVED_ENV = frozenset({'PATH', 'HOME', 'USER', 'LOGNAME', 'SHELL', 'LANG', 'TMPDIR', 'IFS', 'ENV', 'BASH_ENV'})
RESERVED_ENV_PREFIXES = ('LD_', 'DYLD_', 'PYTHON', 'HERMES_', 'LC_')


def command_env_rules(text):
    """The owner's `<allowlist entry> = NAME[, NAME...]` rules, `;`-separated, as {entry argv prefix: names}."""
    rules = {}
    for part in (text or '').split(';'):
        if not part.strip(): continue
        entry, sep, names = part.rpartition('=')
        prefix = tuple(shlex.split(entry.strip())) if sep else ()
        listed = [name.strip() for name in names.split(',')]
        if not prefix or any(not ENV_NAME.fullmatch(name) or name in RESERVED_ENV or name.startswith(RESERVED_ENV_PREFIXES) for name in listed):
            raise ValueError('each rule is "<allowed command> = NAME[, NAME...]" with upper-case names that do not change how the program runs')
        # A relative path resolves in the watcher's cwd, which the agent chooses, so another file could get the secret.
        program = prefix[1] if prefix[0] == PYTHON_TOKEN and len(prefix) > 1 else prefix[0]
        if not os.path.isabs(program) and ('/' in program or program.startswith('~') or prefix[0] == PYTHON_TOKEN):
            raise ValueError('a rule names its program as a bare command name or an absolute path, and a {python} script by absolute path')
        rules[prefix] = listed
    return rules


def command_env_names(argv, allowlist, rules_text):
    """Names the owner passes to argv: those of the longest allowlist entry that admits it."""
    if not (rules_text or '').strip(): return []
    admitting = []
    for entry in allowlist.split(','):
        try: prefix = _allowlist_entry(entry)
        except ValueError: continue  # a malformed entry admits nothing, as in command_allowed
        if prefix and argv[:len(prefix)] == prefix: admitting.append(prefix)
    if not admitting: return []
    return command_env_rules(rules_text).get(tuple(max(admitting, key=len)), [])


def command_allowed(argv, allowlist):
    if not isinstance(argv, list) or not argv or not isinstance(allowlist, str):
        return False
    for token in argv:
        if not isinstance(token, str) or not token or '\0' in token:
            return False
        if any(c in token for c in '><|;&`$\n\r'):
            return False
        option=token.split('=',1)[0]
        if token in UNSAFE_VERBS or (option.startswith('--') and any(flag.startswith(option) for flag in UNSAFE_OPTIONS)):
            return False
        if token in {'-w','-p'} or (os.path.basename(argv[0])=='gh' and token.startswith('-') and not token.startswith('--') and any(c in token[1:] for c in 'wpqt')): return False
        if argv[:2]==['git','ls-remote'] and token.startswith('-u'):
            return False
        if token.startswith(('-o', '-c', '-P')) and not token.startswith('--'):
            return False
    try:
        return any(argv[:len(prefix)] == prefix for entry in allowlist.split(',')
                   if (prefix := _allowlist_entry(entry)))
    except ValueError:
        return False


def validate_url(url):
    if not isinstance(url, str) or any(c.isspace() for c in url):
        raise ValueError('invalid URL')
    try:
        parsed = urllib.parse.urlsplit(url)
        parsed.port  # validate malformed/out-of-range ports before I/O
    except ValueError: raise ValueError('invalid URL') from None
    if parsed.scheme not in {'http', 'https'} or not parsed.hostname:
        raise ValueError('URL requires http or https and a host')
    if parsed.username is not None or parsed.password is not None:
        raise ValueError('URL credentials are refused')
    return url


def _url_safety():
    try:
        from importlib import import_module
        safety = import_module('tools.url_safety')
        # Private helper verified at the supported Hermes pins; fail closed.
        if not all(callable(getattr(safety, name)) for name in
                   ('is_safe_url', 'is_always_blocked_url', '_resolved_ip_block_reason')):
            raise ImportError('URL safety helper unavailable')
        return safety
    except Exception as exc:
        raise ValueError('URL watchers need Hermes url_safety') from exc


def classify_url(url, allow_private=False, *, resolve=False):
    validate_url(url)
    safety = _url_safety()
    host = urllib.parse.urlsplit(url).hostname.lower().rstrip('.')
    if host in getattr(safety, '_BLOCKED_HOSTNAMES', ()):
        raise ValueError('URL targets cloud metadata')
    try: ip = ipaddress.ip_address(host)
    except ValueError: ip = ipaddress.ip_address('127.0.0.1') if host == 'localhost' else None
    if ip is not None:
        reason = safety._resolved_ip_block_reason(ip, allow_private)
        if reason: raise ValueError('URL targets ' + reason)
    if resolve:
        if safety.is_always_blocked_url(url): raise ValueError('URL targets cloud metadata')
        if not allow_private and not safety.is_safe_url(url):
            raise ValueError('URL targets private/internal address')
    return url


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    def __init__(self, allow_private=False):
        self.allow_private = allow_private

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        classify_url(newurl, self.allow_private, resolve=True)
        if hasattr(self, 'deadline'):
            remaining = self.deadline - time.monotonic()
            if remaining <= 0: raise TimeoutError('URL probe exceeded 10 s total')
            req.timeout = remaining
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _get_url(url, allow_private=False):
    """One wall deadline, including DNS, TLS, headers and chunk framing.

    urllib's per-read timeout cannot bound a peer that keeps dripping bytes.
    The daemon owns all I/O; the caller joins only until the total deadline and
    shuts down connected sockets. A delayed DNS result cannot keep tick waiting.
    """
    validate_url(url)
    deadline=time.monotonic()+URL_DEADLINE_S
    expired=threading.Event(); sockets=[]; guard=threading.Lock(); result=[]

    def shutdown(sock):
        try: sock.shutdown(socket.SHUT_RDWR)
        except OSError: pass
        try: sock.close()
        except OSError: pass

    def connection(base):
        class Connection(base):
            def connect(self):
                if expired.is_set(): raise TimeoutError('URL deadline')
                def vetted_connection(address, timeout, source_address=None):
                    safety = _url_safety()
                    host, port = address
                    answers = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
                    ips = [answer[4][0] for answer in answers]
                    for ip in ips:
                        reason = safety._resolved_ip_block_reason(ipaddress.ip_address(ip), allow_private)
                        if reason: raise ValueError('URL targets ' + reason)
                    if not ips: raise ValueError('URL DNS returned no addresses')
                    for ip in ips:
                        remaining = deadline-time.monotonic()
                        if expired.is_set() or remaining <= 0: raise TimeoutError('URL deadline')
                        try:
                            return socket.create_connection((ip, port), min(timeout, remaining), source_address)
                        except OSError as exc:
                            error = exc
                    raise error
                # HTTPSConnection keeps self.host for certificate validation/SNI.
                self._create_connection = vetted_connection
                super().connect()
                with guard:
                    if expired.is_set():
                        shutdown(self.sock); raise TimeoutError('URL deadline')
                    sockets.append(self.sock)
        return Connection

    class HTTP(urllib.request.HTTPHandler):
        def http_open(self,req): return self.do_open(connection(http.client.HTTPConnection),req)
    class HTTPS(urllib.request.HTTPSHandler):
        def https_open(self,req): return self.do_open(connection(http.client.HTTPSConnection),req,context=self._context)

    def request():
        try:
            classify_url(url, allow_private, resolve=True)
            redirect=_SafeRedirect(allow_private); redirect.deadline=deadline
            opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),redirect,HTTP(),HTTPS())
            req=urllib.request.Request(url,method='GET')
            with opener.open(req,timeout=max(.001,deadline-time.monotonic())) as response:
                body=bytearray()
                while len(body)<=MAX_BODY:
                    remaining=deadline-time.monotonic()
                    if expired.is_set() or remaining<=0: raise TimeoutError('URL deadline')
                    sock=getattr(getattr(getattr(response,'fp',None),'raw',None),'_sock',None)
                    if sock is not None: sock.settimeout(remaining)
                    chunk=response.read1(min(65536,MAX_BODY+1-len(body)))
                    if not chunk: break
                    body.extend(chunk)
                    if len(body)>MAX_BODY: raise ValueError('URL body exceeds 256 KB')
                result.append((True,bytes(body)))
        except Exception as exc:
            result.append((False,exc))
        finally:
            with guard:
                for sock in sockets: shutdown(sock)

    worker=threading.Thread(target=contextvars.copy_context().run,args=(request,),name='pulse-url',daemon=True)
    worker.start(); worker.join(max(0,deadline-time.monotonic()))
    if worker.is_alive() or time.monotonic()>=deadline:
        expired.set()
        with guard:
            for sock in sockets: shutdown(sock)
        raise TimeoutError('URL probe exceeded 10 s total')
    ok,value=result[0]
    if not ok: raise value
    return value


def _hash(value):
    if not isinstance(value, bytes):
        value = json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()
    return hashlib.sha256(value).hexdigest()


def _state(wake):
    return wake.probe_state_json if isinstance(wake.probe_state_json, dict) else {}


def _result(wake, state, fire, message):
    state = dict(state)
    state['generation'] = int(_state(wake).get('generation', 0)) + int(fire)
    return {'fire':fire, 'message':message[:2000] if fire else '', 'state':state,
            'identity':_hash([wake.id, state])}


def _bounded_search(pattern, texts):
    """One batch, one isolated interpreter, one deadline outside the gateway GIL."""
    deadline=time.monotonic()+REGEX_DEADLINE_S
    proc=subprocess.Popen([sys.executable,'-I','-c',_MATCHER,str(int(REGEX_DEADLINE_S)+2)],stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,start_new_session=True)
    try:
        body=json.dumps([pattern,texts],ensure_ascii=True).encode('utf-8')
        stdout,_=proc.communicate(body,timeout=max(.001,deadline-time.monotonic()))
        if proc.returncode: raise ValueError('pattern matching failed')
        return json.loads(stdout)
    except subprocess.TimeoutExpired:
        _kill_group(proc)
        proc.communicate()
        raise TimeoutError('pattern matching exceeded deadline') from None
    except BaseException:
        _kill_group(proc)
        raise
    finally:
        for stream in (proc.stdin,proc.stdout):
            if stream: stream.close()


def file_path(raw, home):
    path = Path(raw).expanduser()
    if not path.is_absolute():
        if home is None: raise ValueError('relative file path requires profile home')
        path = Path(home) / path
    return path


def check_file_read(path):
    try:
        from agent.file_safety import get_read_block_error
        error = get_read_block_error(str(path))
    except Exception as exc:
        raise ValueError('File watchers need Hermes file_safety') from exc
    if error is not None: raise ValueError(error)


def _file(wake, home):
    trigger, old = wake.trigger_json, _state(wake)
    path = file_path(trigger['path'], home)
    check_file_read(path)
    try:
        before = os.stat(path)
        if not stat_module.S_ISREG(before.st_mode):
            raise ValueError('file probe requires a regular file')
        # Windows Python has no O_NONBLOCK, and without O_BINARY it reads in text mode (offsets drift from st_size).
        fd = os.open(path, os.O_RDONLY | getattr(os, 'O_NONBLOCK', 0) | getattr(os, 'O_BINARY', 0))
    except FileNotFoundError:
        return _result(wake, {'absent':True, 'fingerprint':_hash('absent'), 'offset':0, 'size':0}, False, '')
    with os.fdopen(fd, 'rb') as source:
        stat = os.fstat(source.fileno())
        if (stat.st_dev, stat.st_ino) != (before.st_dev, before.st_ino):
            raise ValueError('file changed between stat and open')
        if not stat_module.S_ISREG(stat.st_mode):
            raise ValueError('file probe requires a regular file')
        rotated = bool(old) and (old.get('inode') != stat.st_ino or old.get('device') != stat.st_dev or stat.st_size < old.get('size', 0))
        if rotated:
            # Maintainer condition: re-check Hermes read blocks after rotation.
            check_file_read(path)
        state = {'fingerprint':_hash([stat.st_mtime_ns, stat.st_size, stat.st_ino, stat.st_dev]),
                 'inode':stat.st_ino, 'device':stat.st_dev, 'size':stat.st_size, 'offset':stat.st_size}
        pattern = trigger.get('pattern')
        if not pattern:
            return _result(wake, state, bool(old and old.get('fingerprint') != state['fingerprint']), 'file changed')
        if not old: return _result(wake, state, False, '')
        offset = int(old.get('offset', old.get('size', 0)))
        skipping = bool(old.get('skip_to_newline'))
        skipped = int(old.get('skipped_overlong_lines', 0))
        if rotated:
            offset, skipping = 0, False
        source.seek(offset)
        cursor, consumed, buffer, lines = offset, 0, b'', []
        # Catch up within one check, with a 4 MB I/O budget and <=256 KB line buffer.
        while consumed < FILE_CHECK_BUDGET:
            chunk = source.read(min(65536, FILE_CHECK_BUDGET-consumed))
            if not chunk: break
            consumed += len(chunk); cursor += len(chunk)
            pieces = chunk.split(b'\n')
            for index, piece in enumerate(pieces):
                complete = index < len(pieces)-1
                if skipping:
                    if complete: skipping = False
                    continue
                if len(buffer) + len(piece) > MAX_BODY:
                    skipped += 1; buffer = b''; skipping = not complete
                    continue
                buffer += piece
                if complete:
                    line = buffer.decode('utf-8', errors='replace')
                    lines.append(line)
                    buffer = b''
        # Partial normal lines are revisited; overlong lines always advance.
        state.update(offset=cursor-len(buffer), skip_to_newline=skipping,
                     skipped_overlong_lines=skipped)
        matches=_bounded_search(pattern,lines) if lines else []
        messages=[]; message_size=0
        for index in matches:
            if message_size>=2000: break
            messages.append(lines[index][:2000-message_size]); message_size+=len(messages[-1])+1
        return _result(wake, state, bool(matches), '\n'.join(messages))


def _process(wake):
    import psutil  # lazy: only process probes need Hermes-provided psutil
    pid = wake.trigger_json['pid']
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        raise ValueError('pid must be positive')
    old = _state(wake)
    expected = old.get('create_time', wake.trigger_json.get('create_time'))
    try:
        created = psutil.Process(pid).create_time()
    except (psutil.NoSuchProcess, psutil.ZombieProcess):
        created = None
    exited = created is None or expected is not None and created != expected
    state = {'create_time':expected if expected is not None else created,
             'exited':exited, 'fingerprint':_hash([pid, expected if expected is not None else created, exited])}
    return _result(wake, state, exited and not old.get('exited'), 'process exited (or PID was reused)')


def _url(wake, policy):
    validate_url(wake.trigger_json['url'])
    body = _get_url(wake.trigger_json['url'], allow_private=policy.url_allow_private)
    if len(body) > MAX_BODY: raise ValueError('URL body exceeds 256 KB')
    old, fingerprint = _state(wake), _hash(body)
    pattern = wake.trigger_json.get('pattern')
    changed = old.get('fingerprint') != fingerprint
    fire = changed and (bool(_bounded_search(pattern,[body.decode('utf-8',errors='replace')])) if pattern else bool(old))
    return _result(wake, {'fingerprint':fingerprint}, fire, 'URL matched pattern' if pattern else 'URL changed')


def _kill_group(proc):
    kill_failed = False
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    except PermissionError:
        # On macOS, killpg() can raise EPERM while the session leader is exiting
        # or already a zombie; fall back to killing proc directly so cleanup
        # never masks the original exception (e.g. ValueError on MAX_BODY).
        if proc.poll() is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            except PermissionError:
                kill_failed = True
    try:
        proc.wait(timeout=0.5 if kill_failed else None)
    except subprocess.TimeoutExpired:
        pass


def _command_env(secrets=()):
    allowed = {'PATH', 'HOME', 'USER', 'LOGNAME', 'LANG', 'TMPDIR', 'SSH_AUTH_SOCK',
               'XDG_CONFIG_HOME', 'GH_CONFIG_DIR', 'GH_HOST'}
    allowlisted = {key: value for key, value in os.environ.items()
                   if key in allowed or key.startswith('LC_')}
    try:
        from tools.environments.local import hermes_subprocess_env
        env = hermes_subprocess_env(inherit_credentials=False, base_env=allowlisted)
    except Exception:
        env = allowlisted
    # Only the names the owner granted this command's allowlist entry; a missing one is skipped (#108 item 3). They are
    # added after hermes_subprocess_env on purpose: it drops credential-like names, and passing one the owner named is the
    # point. They go in before the pager and no-prompt settings, which stay last.
    env.update({name: os.environ[name] for name in secrets if name in os.environ})
    env.update({'GIT_OPTIONAL_LOCKS':'0', 'GIT_PAGER':'cat',
           'GH_PAGER':'cat', 'PAGER':'cat', 'GIT_TERMINAL_PROMPT':'0',
           'GH_PROMPT_DISABLED':'1', 'GCM_INTERACTIVE':'never'})
    return env


def _run_command(argv, cwd, secrets=()):
    """Capture while reading; both pipes and the process lifetime have one deadline.

    Returns (returncode, stdout, stderr). Both streams together stay under MAX_BODY."""
    deadline = time.monotonic() + COMMAND_DEADLINE_S
    env = _command_env(secrets)
    proc = subprocess.Popen(argv, shell=False, cwd=cwd, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            env=env, start_new_session=True)
    out, err = bytearray(), bytearray()
    try:
        with selectors.DefaultSelector() as selector:
            selector.register(proc.stdout, selectors.EVENT_READ, out)
            selector.register(proc.stderr, selectors.EVENT_READ, err)
            while selector.get_map():
                remaining = deadline-time.monotonic()
                if remaining <= 0: raise subprocess.TimeoutExpired(argv, COMMAND_DEADLINE_S)
                ready = selector.select(remaining)
                if not ready: raise subprocess.TimeoutExpired(argv, COMMAND_DEADLINE_S)
                for key, _ in ready:
                    chunk = os.read(key.fileobj.fileno(), min(65536, MAX_BODY+1-len(out)-len(err)))
                    if not chunk: selector.unregister(key.fileobj); continue
                    key.data.extend(chunk)
                    if len(out)+len(err) > MAX_BODY: raise ValueError('command output exceeds 256 KB')
        remaining = deadline-time.monotonic()
        if remaining <= 0: raise subprocess.TimeoutExpired(argv, COMMAND_DEADLINE_S)
        return proc.wait(timeout=remaining), bytes(out), bytes(err)
    except BaseException:
        _kill_group(proc)
        raise
    finally:
        proc.stdout.close()
        proc.stderr.close()


def _fingerprints(old, returncode, out, err):
    """Fingerprints that count as unchanged against the stored state `old`.

    State stored before 0.6.2 (no `stdout_only` mark) may have stderr mixed in, so those forms
    match too; without them a watcher whose command printed to stderr would report one false
    change after the update, since its stored state only changes when it fires. Marked state
    matches stdout alone, so output that moves between the streams still counts as a change."""
    forms = [out] + ([out+err, err+out] if err and not old.get('stdout_only') else [])
    return {_hash([returncode, f.decode('utf-8', errors='replace')]) for f in forms}


def _command(wake, policy, home):
    trigger, old = wake.trigger_json, _state(wake)
    argv = trigger.get('command')
    if not policy.source_command or not command_allowed(argv, policy.probe_commands):
        raise ValueError('command is not allowlisted read-only argv')
    mode = trigger.get('fire_on', 'change')
    if mode not in {'change','success','failure','json'}:
        raise ValueError('invalid fire_on')
    if home is None: raise ValueError('command probe requires profile home')
    cwd = Path(trigger.get('cwd') or home).expanduser()
    if not cwd.is_absolute(): cwd = Path(home) / cwd
    secrets = command_env_names(argv, policy.probe_commands, policy.probe_command_env)
    returncode, out, err = _run_command(resolve_program(argv), cwd, secrets)
    success = returncode == 0
    if mode in {'change','json'} and not success:
        raise ValueError('command failed')
    # A successful command's stderr is advice, not output (gh 2.107 adds a hint there, #342).
    body = out if success else out+err
    state = {'fingerprint':_hash([returncode, body.decode('utf-8', errors='replace')])}
    if mode == 'change': state['stdout_only'] = True  # Only change mode compares it; json keeps its full 16 KB.
    message = body.decode('utf-8', errors='replace')[:2000]
    if mode == 'json':
        contract = json.loads(body)
        if not isinstance(contract, dict) or set(contract) != {'fire','message','state'} or not isinstance(contract['fire'], bool) or not isinstance(contract['message'], str):
            raise ValueError('expected {fire: bool, message: str, state: JSON}')
        state['value'] = contract['state']
        fire, message = contract['fire'], contract['message']
    else:
        fire = (bool(old) and old.get('fingerprint') not in _fingerprints(old, returncode, out, err) if mode == 'change' else
                success if mode == 'success' else not success)
    response = _result(wake, state, fire, message)
    if len(json.dumps(response['state'], allow_nan=False).encode()) > MAX_STATE:
        raise ValueError('command state exceeds 16 KB')
    if mode=='change' and not old:
        response['baseline']=True  # first successful check is a silent baseline
    elif not fire: response.pop('state')  # JSON/non-change state commits only on fire
    return response


def check(wake, *, policy=None, home=None):
    """U2-compatible seam; profile context is supplied by the poller adapter."""
    try:
        if wake.kind == 'file': return _file(wake, home)
        if wake.kind == 'process': return _process(wake)
        if wake.kind in {'url', 'command'}:
            if policy is None:
                from .policy import Policy
                policy = Policy()
            if wake.kind == 'url': return _url(wake, policy)
            return _command(wake, policy, home)
        raise ValueError('unknown probe kind')
    except Exception as exc:
        # Avoid returning paths, URLs, argv/output or exception text on errors.
        return {'fire':False, 'error':type(exc).__name__}
