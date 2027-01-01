"""SQLite persistence primitives for the engine, not a scheduler.

Claim/refund CAS follows the idea in Hermes hermes_cli/heartbeat.py:216–246.
All writes serialize through BEGIN IMMEDIATE; methods compose inside atomic().
Use a Store per worker or share one Store (its connection is protected by a lock).
No operation starts threads, reads a Hermes profile, or calls a network service.
"""
from contextlib import contextmanager
from dataclasses import fields, replace, asdict
from datetime import datetime, timedelta
from functools import wraps
import hashlib
import json
import logging
import os
from pathlib import Path
import secrets
import sqlite3
import sys
import threading
import time
from types import SimpleNamespace
from typing import Any

from .clock import Clock
from .grants import UNKNOWN_THREAD, grant_scope, thread_unknown
from .model import (Wake, Occurrence, Session, Span, KINDS, WAKE_STATUSES, FINISHED_WAKE_STATUSES, GATE_INPUT_PREFIX,
                    RUN_KEY_PREFIX, TERMINAL_OCCURRENCE_STATES, span_id_from_key)
from .schedule import local_day
from .serving import backend_epoch_alive, gateway_turn_state

SCHEMA_VERSION = 1
# Notifier v1 supplies a send callback with no end-to-end timeout.
BACKEND_NOTICE_RESERVATION_S = 3600
HELD_REPORT_OUTCOMES = frozenset({'progress', 'done', 'needs_attention', 'blocked'})
OWN_TIME_SCHEDULE_STATUSES = frozenset({'active', 'proposed', 'paused'})
SPAN_IN_FLIGHT = frozenset({'claimed', 'started'})
SPAN_FLOOR_PREFIX = 'span_floor:'
# The characters str.strip() removes, so SQL trim() agrees with Python on what a blank summary is.
_WHITESPACE = ''.join(chr(c) for c in range(0x3001) if chr(c).isspace())
CACHE_FIELDS = {'cache_read_tokens','cache_write_tokens','warm_wakes','cold_wakes','cost_microusd','unpriced_calls'}
LEDGER_FIELDS = frozenset({"fires", "gated_skips", "governor_skips", "model_turns",
    "noops", "valuable", "delivered", "engaged", "ignored", "tokens_in", "tokens_out", "errors", "provider_deferrals", "checks", "no_verdict"} | CACHE_FIELDS)
_JSON_FIELDS = {"trigger_json", "probe_state_json", "payload_json"}
_BOOL_FIELDS = {"babysit", "urgent", "cancel_on_reply", "notify", "force_silent",
                "enabled", "first_notice_sent", "agent_edited", "owner_requested", "role"}
_TRANSITIONS = {
    "pending": { "skipped", "missed", "dead", "orphaned", "superseded"},
    "claimed": {"pending", "started", "dead", "interrupted", "orphaned", "superseded"},
    "started": {"pending", "done", "interrupted", "orphaned", "superseded"},
}
_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS wakes (
 id TEXT PRIMARY KEY, session_key TEXT NOT NULL, platform TEXT NOT NULL,
 chat_type TEXT NOT NULL, chat_id TEXT NOT NULL, armed_session_id TEXT NOT NULL,
 creator TEXT NOT NULL CHECK(creator IN ('user','agent')),
 created_in TEXT NOT NULL CHECK(created_in IN ('human_turn','wake_turn','command')),
 parent_wake_id TEXT, depth INTEGER NOT NULL, title TEXT NOT NULL CHECK(length(title)<=80),
 note TEXT NOT NULL CHECK(length(note)<=2000), reason TEXT NOT NULL CHECK(length(reason)<=280),
 scratch TEXT NOT NULL CHECK(length(scratch)<=4000), kind TEXT NOT NULL,
 trigger_json TEXT NOT NULL, probe_state_json TEXT, deadline_at REAL,
 base_interval_s REAL, eff_interval_s REAL, pacing_min_s REAL, pacing_max_s REAL,
 babysit INTEGER NOT NULL, urgent INTEGER NOT NULL, cancel_on_reply INTEGER NOT NULL,
 max_fires INTEGER, expires_at REAL, status TEXT NOT NULL,
 status_reason TEXT NOT NULL, next_due_at REAL, last_fired_at REAL,
 fires INTEGER NOT NULL, model_turns INTEGER NOT NULL, gated_skips INTEGER NOT NULL,
 noop_streak INTEGER NOT NULL, ignored_streak INTEGER NOT NULL, error_streak INTEGER NOT NULL,
 delivered INTEGER NOT NULL, engaged INTEGER NOT NULL, tokens_in INTEGER NOT NULL,
 tokens_out INTEGER NOT NULL, created_at REAL NOT NULL, updated_at REAL NOT NULL,
 owner_requested INTEGER NOT NULL DEFAULT 0, version INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS wakes_session_status ON wakes(session_key,status);
CREATE INDEX IF NOT EXISTS wakes_due ON wakes(status,next_due_at);
CREATE TABLE IF NOT EXISTS occurrences (
 wake_id TEXT NOT NULL REFERENCES wakes(id), dedupe_key TEXT NOT NULL,
 state TEXT NOT NULL, attempt INTEGER NOT NULL, epoch TEXT, pid INTEGER,
 claimed_at REAL, started_at REAL, ended_at REAL,
 payload_json TEXT NOT NULL CHECK(length(CAST(payload_json AS BLOB))<=8192),
 outcome TEXT, notify INTEGER NOT NULL, summary TEXT NOT NULL, summary_hash TEXT NOT NULL,
 next_check_s REAL, force_silent INTEGER NOT NULL, delivered INTEGER NOT NULL,
 tokens_in INTEGER NOT NULL, tokens_out INTEGER NOT NULL, error TEXT NOT NULL,
 PRIMARY KEY(wake_id,dedupe_key));
CREATE INDEX IF NOT EXISTS occurrences_state ON occurrences(state,claimed_at);
CREATE INDEX IF NOT EXISTS occurrences_span_key ON occurrences(dedupe_key) WHERE dedupe_key GLOB 'span:*';
CREATE TABLE IF NOT EXISTS spans (
 id TEXT PRIMARY KEY, session_key TEXT NOT NULL, wake_id TEXT NOT NULL REFERENCES wakes(id),
 opened_at REAL NOT NULL, ends_at REAL NOT NULL, turns_max INTEGER NOT NULL, gap_s INTEGER NOT NULL,
 thread_id TEXT, closed_at REAL, close_reason TEXT);
CREATE UNIQUE INDEX IF NOT EXISTS spans_open ON spans(session_key) WHERE closed_at IS NULL;
CREATE INDEX IF NOT EXISTS spans_history ON spans(session_key,opened_at);
CREATE TABLE IF NOT EXISTS bridge_threads (
 id TEXT PRIMARY KEY, title TEXT NOT NULL CHECK(length(title)<=80),
 pointer TEXT CHECK(length(pointer)<=300), stopped_at TEXT NOT NULL CHECK(length(stopped_at)<=2000),
 state TEXT NOT NULL CHECK(state IN ('active','shelved','done')),
 created_at REAL NOT NULL, updated_at REAL NOT NULL, last_touched_at REAL NOT NULL,
 untouched_turns INTEGER NOT NULL DEFAULT 0, asked_shelve_at REAL, asked_still_at REAL);
CREATE UNIQUE INDEX IF NOT EXISTS bridge_one_active ON bridge_threads(state) WHERE state='active';
CREATE TABLE IF NOT EXISTS postcards (
 id TEXT PRIMARY KEY, session_key TEXT NOT NULL, text TEXT NOT NULL CHECK(length(text)<=1000),
 text_sha256 TEXT NOT NULL, state TEXT NOT NULL CHECK(state IN ('tucked','shown','archived','withdrawn')),
 thread_id TEXT, source TEXT NOT NULL CHECK(source IN ('own_time','import')),
 created_at REAL NOT NULL, shown_at REAL, shown_turn TEXT, archived_at REAL,
 reserved_by TEXT, reserved_at REAL);
CREATE UNIQUE INDEX IF NOT EXISTS postcards_chat_text ON postcards(session_key,text_sha256);
CREATE INDEX IF NOT EXISTS postcards_state_created ON postcards(state,created_at);
CREATE TABLE IF NOT EXISTS events (
 seq INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, session_key TEXT,
 chat_id TEXT, payload_json TEXT NOT NULL CHECK(length(CAST(payload_json AS BLOB))<=4096),
 dedupe_key TEXT NOT NULL UNIQUE, created_at REAL NOT NULL, consumed_at REAL);
CREATE INDEX IF NOT EXISTS events_pending ON events(consumed_at,seq);
CREATE TABLE IF NOT EXISTS sessions (
 session_key TEXT PRIMARY KEY, platform TEXT NOT NULL, chat_type TEXT NOT NULL,
 chat_id TEXT NOT NULL, current_session_id TEXT NOT NULL, last_human_at REAL,
 last_activity_at REAL, episode_id TEXT NOT NULL, unanswered_count INTEGER NOT NULL,
 busy_since REAL, enabled INTEGER NOT NULL, paused_until REAL,
 first_notice_sent INTEGER NOT NULL, last_wake_turn_at REAL, limits_fingerprint TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS sessions_chat ON sessions(platform,chat_id);
CREATE TABLE IF NOT EXISTS ledger (
 day TEXT NOT NULL, wake_id TEXT NOT NULL REFERENCES wakes(id),
 fires INTEGER NOT NULL DEFAULT 0, gated_skips INTEGER NOT NULL DEFAULT 0,
 governor_skips INTEGER NOT NULL DEFAULT 0, model_turns INTEGER NOT NULL DEFAULT 0,
 noops INTEGER NOT NULL DEFAULT 0, valuable INTEGER NOT NULL DEFAULT 0,
 delivered INTEGER NOT NULL DEFAULT 0, engaged INTEGER NOT NULL DEFAULT 0,
 ignored INTEGER NOT NULL DEFAULT 0, tokens_in INTEGER NOT NULL DEFAULT 0,
 tokens_out INTEGER NOT NULL DEFAULT 0, errors INTEGER NOT NULL DEFAULT 0,
 PRIMARY KEY(day,wake_id));
"""


def _json(value: Any, limit: int | None = None) -> str:
    text = json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    if limit is not None and len(text.encode("utf-8")) > limit:
        raise ValueError("payload exceeds byte limit")
    return text


def _encode(key: str, value: Any) -> Any:
    return _json(value) if key in _JSON_FIELDS else int(value) if isinstance(value, bool) else value


def _record(cls, row):
    if row is None:
        return None
    names = {f.name for f in fields(cls)}
    data = {k: v for k, v in dict(row).items() if k in names}
    for name in _JSON_FIELDS & data.keys():
        data[name] = json.loads(data[name]) if data[name] is not None else None
    for name in _BOOL_FIELDS & data.keys():
        data[name] = bool(data[name])
    if cls is Occurrence:
        data["delivered"] = bool(data["delivered"])
    return cls(**data)


def _updates(cls, updates, forbidden=()):
    names = {f.name for f in fields(cls)}
    for key in updates:
        if key in forbidden:
            raise ValueError(f"immutable field: {key}")
        if key not in names:
            raise ValueError(f"unknown field: {key}")


def _validate_wake(wake: Wake):
    if not wake.id or not wake.session_key or not wake.note:
        raise ValueError("wake needs id, session_key and note")
    if wake.kind not in KINDS or wake.status not in WAKE_STATUSES:
        raise ValueError("invalid kind or status")
    if wake.creator not in {"user", "agent"} or wake.created_in not in {"human_turn", "wake_turn", "command"}:
        raise ValueError("invalid wake provenance")
    for name, limit in (("title", 80), ("note", 2000), ("reason", 280), ("scratch", 4000)):
        if not isinstance(getattr(wake, name), str) or len(getattr(wake, name)) > limit:
            raise ValueError(f"{name} exceeds length limit")
    _json(wake.probe_state_json, 16384)


def _write_caller():
    # Up to three frames outside this module, outermost first ('Poller.tick:596>Poller.evaluate:534'): names and
    # line numbers only, never data, and no spaces, so log readers can take the label as one token.
    chain = []
    frame = sys._getframe(1)
    while frame is not None and len(chain) < 3:
        if frame.f_globals.get('__name__') not in (__name__, 'contextlib'):
            code = frame.f_code
            chain.append(f"{getattr(code, 'co_qualname', code.co_name)}:{frame.f_lineno}")
        frame = frame.f_back
    return '>'.join(reversed(chain)) or '<unknown>'


_write_depth = threading.local()  # Outermost atomic() transactions open on this thread.


def in_write():
    """Whether this thread is inside a write transaction (an outermost atomic() and anything nested in it)."""
    return getattr(_write_depth, 'n', 0) > 0


def hermes_call(name):
    """Time a HeartBeat-to-Hermes call. One that starts inside a write and runs past the slow-write threshold logs
    'heartbeat2 slow hermes <name> <s>s': a fixed name, never data. The call's own result or exception is untouched.
    Every timed call inside a write, slow or not, also adds to that write's Hermes time, which its slow-write line shows."""
    def wrap(fn):
        if isinstance(getattr(fn, '_hermes_call', None), str): return fn  # Already timed: never log one call twice.
        @wraps(fn)
        def timed(*args, **kwargs):
            if not in_write(): return fn(*args, **kwargs)
            started = time.monotonic()
            # Only the outermost timed span adds to the write's Hermes time, so a nested one is never counted twice.
            outermost = not getattr(_write_depth, 'timing', 0)
            _write_depth.timing = getattr(_write_depth, 'timing', 0) + 1
            try:
                return fn(*args, **kwargs)
            finally:
                _write_depth.timing -= 1
                try:
                    took = time.monotonic() - started
                    if outermost:
                        spent = _write_depth.spent
                        spent[name] = spent.get(name, 0.0) + took
                    if took > Store.slow_write_threshold_s:
                        logging.getLogger('heartbeat2').info('heartbeat2 slow hermes %s %.3fs', name, took)
                except Exception:
                    pass
        timed._hermes_call = name
        return timed
    return wrap


# Meta keys of the form '<prefix><occurrence id>' that gc removes with their occurrence (#54). Each is read only while its row
# exists, except spend:, which a replayed turn's usage falls back from to the wake's class (gc already removed it before #54).
# Keys that guard owner input against replay (human:, nonhuman:), and keys per wake, session or day, are never pruned here.
# Nor is children:<occurrence id>:<attempt>: a recovered turn can stay bound to an old occurrence after gc removes its row,
# and its child limit must still hold. It grows by one per wake a wake turn arms, not per occurrence.
BACKEND_REINJECT_PREFIX = 'backend_reinject:'
NOTICES_MAX = 30  # Notices that wait for one chat; the oldest go first.
PROMPT_DIGEST_PREFIX = 'prompt_digest:'
FAILURE_NOTICE_PREFIX = 'failure_notice:'
HEADS_UP_PREFIX = 'headsup:'
FIRST_ACCEPTED_PREFIX = 'first_accepted_at:'
STILL_ASKED_PREFIX = 'still_asked:'  # what this turn was told to add to the owner's reminder: 'still_wanted' (#452) or 'keeps_on' (#427)
LONG_WAIT_PREFIX = 'long_wait:'  # the claimed_at a poll kept waiting past ACK_TIMEOUT_S, then 'used'
OWNER_HOLDS_PREFIX = 'owner_holds:'
OCCURRENCE_META_PREFIXES = ('accepted:', 'back_at:', 'engaged:', 'governed:', 'handoff_shown:', GATE_INPUT_PREFIX, HEADS_UP_PREFIX, 'held_since:', 'ignored:', 'inject_failures:',
                            'hermes_tools:', 'model_refunded:', 'not_before:', 'provider_error:', 'provider_error_at:', 'provider_trial:',
                            'recovered:', 'report_shown:', 'spend:', 'worked:',
                            'stop_hint_offered:', 'supersede_on_refund:', BACKEND_REINJECT_PREFIX, PROMPT_DIGEST_PREFIX, FAILURE_NOTICE_PREFIX,
                            FIRST_ACCEPTED_PREFIX, OWNER_HOLDS_PREFIX, LONG_WAIT_PREFIX, STILL_ASKED_PREFIX,
                            'delivery_obligation:', 'undelivered:', 'reply_copy:')
POLLER_META = frozenset({'epoch', 'poller_pid', 'poller_started_at', 'last_tick_at', 'last_tick_monotonic',
                         'probing_since', 'probing_epoch', 'probing_until', 'idle_until', 'last_gc_at', 'last_error',
                         'outages', 'off_since', 'provider_health', 'provider_recovered_at', 'stop_hint_shown', 'zone_in_use'})


def prompt_digest(text, attempt):
    """Identifies the exact prompt a gateway wake injected, without storing it. Hermes trims the ends of a message."""
    return f'{attempt}:' + hashlib.sha256(text.strip().encode(errors='surrogatepass')).hexdigest()


def is_held_report(o):
    """An answer for the owner that a limit held back, and that no turn has passed on yet."""
    return (o.held_reason.startswith('message_held:') and o.notify and not o.delivered and bool(o.summary.strip())
            and o.outcome in HELD_REPORT_OUTCOMES)


def read_wake_status(path, ids, *, timeout=.5):
    """Rows for Runtime.wake_status, one per wake and open occurrence. A connection of its own that can only read: a write
    under way doesn't hold it up, and a locked database raises after `timeout` seconds."""
    connection = sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True, timeout=timeout)
    try:
        connection.row_factory = sqlite3.Row
        held = sorted(HELD_REPORT_OUTCOMES)
        return connection.execute(
            f"""SELECT w.*, s.enabled, s.paused_until, o.state, o.error, o.dedupe_key,
            EXISTS (SELECT 1 FROM meta host WHERE host.key='host:' || w.session_key AND host.value='backend') AS backend,
            EXISTS (SELECT 1 FROM occurrences d WHERE d.wake_id=w.id AND d.state='done' AND d.held_reason LIKE 'message_held:%' AND d.notify=1
                    AND d.delivered=0 AND d.outcome IN ({','.join('?' for _ in held)}) AND trim(d.summary, ?)<>'') AS untold,
            (SELECT d.outcome FROM occurrences d WHERE d.wake_id=w.id AND d.state='done' ORDER BY d.rowid DESC LIMIT 1) AS last_outcome,
            (SELECT CASE WHEN d.state='superseded' AND w.kind='at' AND w.status='paused' THEN d.dedupe_key END
             FROM occurrences d WHERE d.wake_id=w.id ORDER BY d.rowid DESC LIMIT 1) AS paused_key,
            (SELECT d.error FROM occurrences d WHERE d.wake_id=w.id ORDER BY d.rowid DESC LIMIT 1) AS last_error
            FROM wakes w LEFT JOIN sessions s ON s.session_key=w.session_key
            LEFT JOIN occurrences o ON o.wake_id=w.id AND o.state IN ('pending','claimed','started')
            WHERE w.id IN ({','.join('?' for _ in ids)}) ORDER BY o.rowid""", [*held, _WHITESPACE, *ids]).fetchall()
    finally:
        connection.close()


class Store:
    slow_write_threshold_s = 1.0

    def __init__(self, path: str | Path, clock: Clock, *, backend=False):
        self.path, self.clock = Path(path), clock
        self.backend = backend
        if backend:
            self._lock = threading.RLock()
            self.turn_state = None
        else:
            self._lock, self.turn_state = gateway_turn_state(self.path)
        # Group scopes whose private mark must not count, even if turning it off failed. Survives a plugin reload.
        self.private_closing = set() if backend else vars(self.turn_state).setdefault('private_closing', set())
        fallback_state = {} if backend else vars(self.turn_state).setdefault('fallback_state', {})
        self.fallback_lock = fallback_state.setdefault('lock', threading.Lock())
        self.fallback_posts = fallback_state.setdefault('posts', {})
        self.fallback_post_slots = fallback_state.setdefault('post_slots', {})
        self._savepoint = 0
        self.notify_reservation = None
        self._after_commit = []
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(str(self.path), timeout=5, isolation_level=None,
                                          check_same_thread=False)
        self.connection.row_factory = sqlite3.Row
        try:
            self.connection.execute("PRAGMA busy_timeout=5000")
            self.connection.execute("PRAGMA foreign_keys=ON")
            # journal_mode can return SQLITE_BUSY without honouring busy_timeout.
            # Use real elapsed time here: an injected/frozen test clock cannot
            # bound contention on an operating-system resource.
            deadline = time.monotonic() + 5.0
            while True:
                try:
                    mode = self.connection.execute("PRAGMA journal_mode=WAL").fetchone()[0]
                    break
                except sqlite3.OperationalError as exc:
                    if not any(word in str(exc).lower() for word in ("locked", "busy")) or time.monotonic() >= deadline:
                        raise
                    time.sleep(0.01)
            if str(mode).lower() != "wal":
                raise sqlite3.OperationalError(f"could not enable WAL (got {mode})")
            with self.atomic():
                self.connection.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
                current = self.get_meta("schema_version")
                if current is not None and int(current) != SCHEMA_VERSION:
                    raise ValueError(f"unsupported schema version: {current}")
                for statement in _SCHEMA.split(";"):
                    if statement.strip():
                        self.connection.execute(statement)
                columns={row[1] for row in self.connection.execute("PRAGMA table_info(ledger)")}
                if "provider_deferrals" not in columns:
                    self.connection.execute("ALTER TABLE ledger ADD COLUMN provider_deferrals INTEGER NOT NULL DEFAULT 0")
                additions = {'wakes': {'checks':'INTEGER NOT NULL DEFAULT 0', 'no_verdict':'INTEGER NOT NULL DEFAULT 0',
                                      'agent_edited':'INTEGER NOT NULL DEFAULT 0', 'owner_requested':'INTEGER NOT NULL DEFAULT 0',
                                      'role':'INTEGER NOT NULL DEFAULT 0', 'budget_turns_per_day':'INTEGER','thread_id':'TEXT'},
                    'ledger': {'checks':'INTEGER NOT NULL DEFAULT 0', 'no_verdict':'INTEGER NOT NULL DEFAULT 0'},
                    'occurrences': {'created_at':'REAL NOT NULL DEFAULT 0', 'matched_at':'REAL', 'held_since':'REAL',
                        'held_reason':"TEXT NOT NULL DEFAULT ''", 'held_matches':'INTEGER NOT NULL DEFAULT 0', 'api_calls':'INTEGER NOT NULL DEFAULT 0'}}
                for table in ('wakes','occurrences','ledger'):
                    additions[table].update({k:'INTEGER NOT NULL DEFAULT 0' for k in CACHE_FIELDS})
                additions['sessions'] = {'busy_epoch':'TEXT','thread_id':'TEXT','last_cache_touch_at':'REAL','last_route':"TEXT NOT NULL DEFAULT ''",
                    'last_prompt_tokens':'INTEGER NOT NULL DEFAULT 0','last_cache_hit_ratio':'REAL NOT NULL DEFAULT 0','last_cache_api_mode':"TEXT NOT NULL DEFAULT ''"}
                for table, new_columns in additions.items():
                    existing = {row[1] for row in self.connection.execute(f'PRAGMA table_info({table})')}
                    for name, definition in new_columns.items():
                        if name not in existing:
                            self.connection.execute(f'ALTER TABLE {table} ADD COLUMN {name} {definition}')
                            if table=='occurrences' and name=='api_calls':
                                self.connection.execute('UPDATE occurrences SET api_calls=1 WHERE tokens_in>0 OR tokens_out>0')
                if self.get_meta('held_reports_from') is None:
                    # Results held before 0.3.7 were never promised back: the report-back starts at the upgrade,
                    # so an old backlog can't flood the owner's next replies.
                    self.connection.execute("UPDATE occurrences SET held_reason = 'reported:' || substr(held_reason, 14) "
                                            "WHERE state='done' AND held_reason LIKE 'message_held:%'")
                    self.set_meta('held_reports_from', '0.3.7')
                self.set_meta("schema_version", str(SCHEMA_VERSION))
        except BaseException:
            self.connection.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def close(self):
        with self._lock:
            self.connection.close()

    @property
    def who(self):
        """For log lines: two pollers can share this database, the gateway's and an app backend's."""
        return f"{'app' if self.backend else 'gateway'} pid={os.getpid()}"

    @property
    def thread_lock(self):
        """The in-process lock atomic() holds, for in-memory state that must never wait on SQLite."""
        return self._lock

    @contextmanager
    def atomic(self):
        """Compose table writes atomically; nested calls use rollback savepoints."""
        callbacks = []
        acquired_at = hold_s = None
        try:
            with self._lock:
                nested = self.connection.in_transaction
                checkpoint = len(self._after_commit)
                self._savepoint += 1
                name = f"pulse_{self._savepoint}"
                if not nested:
                    begin_at = time.monotonic()
                self.connection.execute(f"SAVEPOINT {name}" if nested else "BEGIN IMMEDIATE")
                if not nested:
                    acquired_at = time.monotonic()
                    _write_depth.n = getattr(_write_depth, 'n', 0) + 1
                    if _write_depth.n == 1:
                        _write_depth.spent = {}  # Hermes seconds by name, summed for this write.
                try:
                    yield self
                except BaseException:
                    del self._after_commit[checkpoint:]
                    if nested:
                        self.connection.execute(f"ROLLBACK TO {name}")
                        self.connection.execute(f"RELEASE {name}")
                    else:
                        self.connection.rollback()
                        hold_s = time.monotonic() - acquired_at
                    raise
                else:
                    if nested:
                        self.connection.execute(f"RELEASE {name}")
                    else:
                        try:
                            self.connection.commit()
                        except BaseException:
                            # A failed commit leaves nothing committed: its after-commit work must never run later.
                            del self._after_commit[checkpoint:]
                            raise
                        hold_s = time.monotonic() - acquired_at
                        callbacks, self._after_commit = self._after_commit, []
        finally:
            if acquired_at is not None:
                _write_depth.n -= 1
                try:
                    threshold = self.slow_write_threshold_s
                    wait_s = acquired_at - begin_at
                    slow_write = hold_s is not None and hold_s > threshold
                    if wait_s > threshold or slow_write:
                        caller = _write_caller()
                        log = logging.getLogger('heartbeat2')
                        if wait_s > threshold:
                            log.info('heartbeat2 write wait %s %.3fs (%s)', caller, wait_s, self.who)
                        if slow_write:
                            spent = getattr(_write_depth, 'spent', {})
                            top = sorted(spent.items(), key=lambda item: (-item[1], item[0]))[:3]
                            hermes = ''.join(f' {key}={seconds:.3f}s' for key, seconds in top)
                            log.info('heartbeat2 slow write %s %.3fs hermes=%.3fs%s (%s)', caller, hold_s,
                                     sum(spent.values()), hermes, self.who)
                except Exception:  # Timing and logging must never change what the caller sees.
                    pass
        for callback in callbacks:
            try: callback()
            except Exception:  # Display-only work after a commit must never fail the committed caller.
                logging.getLogger('heartbeat2').warning('heartbeat2 after-commit callback failed', exc_info=True)

    def after_commit(self, callback):
        with self._lock:
            if self.connection.in_transaction:
                self._after_commit.append(callback)
                return
        callback()

    def _insert_record(self, table, record):
        data = asdict(record)
        columns = ",".join(data)
        return self.connection.execute(
            f"INSERT INTO {table} ({columns}) VALUES ({','.join('?' for _ in data)})",
            [_encode(k, v) for k, v in data.items()])

    def get_meta(self, key: str) -> str | None:
        if self.backend and key in POLLER_META:
            key = 'backend:' + key
        with self._lock:
            row = self.connection.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
            return row[0] if row else None

    def set_meta(self, key: str, value: str):
        if self.backend and key in POLLER_META:
            key = 'backend:' + key
        with self.atomic():
            self.connection.execute("INSERT INTO meta(key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                                    (key, str(value)))

    def followed_zone(self) -> dict:
        """What Runtime.follow_timezone stored: the zone, the zone it replaced as each host reads it, and when."""
        try: row = json.loads(self.get_meta('followed_zone') or '{}')
        except ValueError: return {}
        return row if isinstance(row, dict) and all(isinstance(row.get(k), t) for k, t in (('zone', str), ('inherited', dict), ('at', float))) else {}

    def set_followed_zone(self, row: dict, *, instead_of: dict | None = None):
        """Store that row, or none for {}. With `instead_of`, only while that is still the stored one."""
        with self.atomic():
            if instead_of is not None and self.followed_zone() != instead_of: return
            self.connection.execute("DELETE FROM meta WHERE key='followed_zone'")
            if row: self.set_meta('followed_zone', json.dumps(row))

    def zone_in_use(self, name: str = '') -> dict:
        """The zone this host goes by, the one before it and when it changed. With `name`, that is the zone from now on."""
        try: row = json.loads(self.get_meta('zone_in_use') or '{}')
        except ValueError: row = {}
        if not (isinstance(row, dict) and all(isinstance(row.get(k), t) for k, t in (('name', str), ('before', str), ('at', float)))): row = {}
        if name and row.get('name') != name:
            row = {'name': name, 'before': row.get('name', ''), 'at': float(self.clock.now())}
            self.set_meta('zone_in_use', json.dumps(row))
        return row

    def grant_count(self):
        with self._lock:
            return self.connection.execute("SELECT COUNT(*) FROM meta WHERE key LIKE 'grant:telegram:%'").fetchone()[0]

    def backend_reinject_state(self, occurrence_id):
        if not self.backend: return {}
        value = self.get_meta(BACKEND_REINJECT_PREFIX + occurrence_id)
        if value is None: return {}
        if value.isdecimal():
            # An older store used zero to mark the first resend awaiting acceptance.
            count = int(value)
            return {'count': count, 'due': count == 0}
        state = json.loads(value)
        state.pop('accepted_seq', None)  # Obsolete evidence from a pre-probe claim.
        return state

    def remove_backend_turn_order(self):
        """Remove obsolete backend evidence during scheduler reconciliation."""
        with self.atomic():
            self.connection.execute("""DELETE FROM meta WHERE key GLOB 'backend:turn_seq:*'
                OR key GLOB 'backend:busy_turn_order:*' OR key GLOB 'backend:completed_turn_order:*'""")

    def stamp_backend(self, session_key: str) -> bool:
        with self.atomic():
            if self.get_meta('host:' + session_key) == 'backend':
                return True
            # Stamping changes which poller can see the key. Keep gateway work with its owner.
            done_wakes = sorted(FINISHED_WAKE_STATUSES)
            done_occurrences = sorted(TERMINAL_OCCURRENCE_STATES)
            wake_params = ','.join('?' for _ in done_wakes)
            occurrence_params = ','.join('?' for _ in done_occurrences)
            work = self.connection.execute(
                f"SELECT 1 FROM wakes WHERE session_key=? AND status NOT IN ({wake_params}) "
                "UNION ALL SELECT 1 FROM occurrences o JOIN wakes w ON w.id=o.wake_id "
                f"WHERE w.session_key=? AND o.state NOT IN ({occurrence_params}) LIMIT 1",
                (session_key, *done_wakes, session_key, *done_occurrences)).fetchone()
            if work:
                return False
            self.connection.execute("INSERT OR IGNORE INTO meta(key,value) VALUES (?, 'backend')",
                                    ('host:' + session_key,))
            return self.get_meta('host:' + session_key) == 'backend'

    def has_app_chats(self) -> bool:
        """Whether any chat of this profile belongs to an app backend. Everything its poller handles hangs on one."""
        with self._lock:
            return self.connection.execute("SELECT 1 FROM meta WHERE key>='host:' AND key<'host;' AND value='backend' LIMIT 1").fetchone() is not None

    def _host_filter(self, session_key):
        match = f"EXISTS (SELECT 1 FROM meta host WHERE host.key='host:' || ({session_key}) AND host.value='backend')"
        return match if self.backend else 'NOT ' + match

    def session_meta_keys(self, prefix):
        with self._lock:
            return [row[0] for row in self.connection.execute(
                f"SELECT substr(key, ?) FROM meta WHERE key LIKE ? AND {self._host_filter('substr(meta.key, ?)')}",
                (len(prefix) + 1, prefix + '%', len(prefix) + 1))]

    def mark_reported(self, items: list[tuple[str, str]]):
        with self.atomic():
            for wake_id, dedupe_key in items:
                self.connection.execute(
                    "UPDATE occurrences SET held_reason = 'reported:' || substr(held_reason, 14) "
                    "WHERE wake_id=? AND dedupe_key=? AND state='done' AND held_reason LIKE 'message_held:%'",
                    (wake_id, dedupe_key))

    def held_reports(self, session_key: str) -> list[Occurrence]:
        return sorted((o for o in self.list_occurrences(session_key=session_key, state='done')
                       if is_held_report(o) and o.ended_at is not None), key=lambda o: o.ended_at)

    def owner_budget(self, wake_id: str) -> int | None:
        """The role budget the owner set with /pulse budget: the agent may go under it, never over it unasked."""
        value = self.get_meta('owner_budget:' + wake_id)
        try:
            return int(value) if value else None
        except ValueError:
            return None

    def set_owner_budget(self, wake_id: str, budget: int):
        self.set_meta('owner_budget:' + wake_id, str(int(budget)))

    def marker_secret(self) -> str:
        secret = self.get_meta('marker_secret')
        if secret is not None: return secret
        candidate = secrets.token_hex(32)
        with self.atomic():
            self.connection.execute("INSERT OR IGNORE INTO meta(key,value) VALUES ('marker_secret',?)",
                                    (candidate,))
            return self.get_meta('marker_secret')

    def create_wake(self, wake: Wake) -> Wake:
        _validate_wake(wake)
        now = self.clock.now()
        wake = replace(wake, created_at=now, updated_at=now, version=0)
        with self.atomic():
            self._insert_record("wakes", wake)
        return wake

    def get_wake(self, wake_id: str) -> Wake | None:
        with self._lock:
            return _record(Wake, self.connection.execute(
                f"SELECT * FROM wakes WHERE id=? AND {self._host_filter('wakes.session_key')}", (wake_id,)).fetchone())

    def list_wakes(self, session_key: str | None = None, *, status: str | None = None,
                   own_time: bool = False, kinds=None, where: str = '') -> list[Wake]:
        clauses, values = [self._host_filter('wakes.session_key')], []
        if own_time:
            clauses.append("json_extract(trigger_json,'$.own_time')")
        if kinds is not None:
            values.extend(sorted(kinds))
            clauses.append(f"kind IN ({','.join('?' * len(kinds))})")
        if where: clauses.append(where)
        if session_key is not None:
            clauses.append("session_key=?")
            values.append(session_key)
        if status is not None:
            clauses.append("status=?")
            values.append(status)
        with self._lock:
            return [_record(Wake, row) for row in self.connection.execute(
                "SELECT * FROM wakes WHERE " + " AND ".join(clauses) + " ORDER BY created_at,id", values)]

    def owner_wakes(self, session_key):
        """The active wakes of this chat that the owner made or asked for."""
        from .policy import goes_first
        with self._lock:
            rows = self.connection.execute(f"SELECT * FROM wakes WHERE session_key=? AND status='active' AND (creator='user' OR owner_requested=1) "
                                           f"AND {self._host_filter('wakes.session_key')}", (session_key,)).fetchall()
        return [w for w in (_record(Wake, row) for row in rows) if goes_first(w)]

    def active_wake_counts(self, session_key, exclude_id=None, *, for_owner=False):
        """Count slots across the profile while keeping wake records private to their host. `for_owner`: what the owner adds
        doesn't have to fit beside the agent's one-time wakes that are due and wait for room."""
        from .policy import is_promise
        local, total = 0, 0
        with self._lock:
            for row in self.connection.execute(
                    """SELECT w.*, EXISTS (SELECT 1 FROM occurrences o WHERE o.wake_id=w.id AND o.state='pending') AS waits
                    FROM wakes w WHERE status IN ('active','proposed') AND id IS NOT ?""", (exclude_id,)):
                trigger = json.loads(row['trigger_json'])
                if isinstance(trigger, dict) and trigger.get('builtin'): continue
                if for_owner and row['waits'] and is_promise(_record(Wake, row)): continue
                total += 1
                local += row['session_key'] == session_key
        return local, total

    def cas_wake(self, wake_id: str, expected_status: str, *, expected_version: int | None = None,
                 **updates) -> bool:
        _updates(Wake, updates, {"id", "session_key", "created_at", "updated_at", "version"})
        with self.atomic():
            wake = self.get_wake(wake_id)
            if wake is None or wake.status != expected_status or (expected_version is not None and wake.version != expected_version):
                return False
            _validate_wake(replace(wake, **updates))
            updates["updated_at"] = self.clock.now()
            assignments = ",".join(f"{name}=?" for name in updates)
            values = [_encode(k, v) for k, v in updates.items()]
            return self.connection.execute(f"UPDATE wakes SET {assignments},version=version+1 WHERE id=? AND status=? AND version=?",
                values + [wake_id, expected_status, wake.version]).rowcount == 1

    @staticmethod
    def _payload(payload):
        if not isinstance(payload, list) or len(payload) > 20:
            raise ValueError("occurrence payload must be a list of at most 20 items")
        return _json(payload, 8192)

    def add_occurrence(self, wake_id: str, dedupe_key: str, *, payload: list | None = None,
                       state: str = "pending") -> bool:
        if state not in {"pending", "missed", "skipped"}:
            raise ValueError("invalid initial occurrence state")
        if not dedupe_key:
            raise ValueError("dedupe_key is required")
        payload = [] if payload is None else payload
        self._payload(payload)
        occurrence = Occurrence(wake_id, dedupe_key, payload_json=payload, state=state,
                                created_at=self.clock.now(), matched_at=self.clock.now() if state == 'pending' else None,
                                ended_at=self.clock.now() if state != "pending" else None)
        with self.atomic():
            # Do not mask unrelated integrity failures as a successful dedupe.
            if self.get_occurrence(wake_id, dedupe_key) is not None:
                return False
            self._insert_record("occurrences", occurrence)
            return True

    def get_occurrence(self, wake_id: str, dedupe_key: str) -> Occurrence | None:
        with self._lock:
            return _record(Occurrence, self.connection.execute(
                "SELECT o.* FROM occurrences o JOIN wakes w ON w.id=o.wake_id WHERE wake_id=? AND dedupe_key=? AND "
                + self._host_filter('w.session_key'), (wake_id, dedupe_key)).fetchone())

    def list_occurrences(self, wake_id: str | None = None, *, state: str | None = None,
                         session_key: str | None = None, unanswered_for: float | None = None) -> list[Occurrence]:
        clauses, values = [self._host_filter('w.session_key')], []
        for column, value in (("o.wake_id", wake_id), ("o.state", state), ("w.session_key", session_key)):
            if value is not None:
                clauses.append(f"{column}=?")
                values.append(value)
        if unanswered_for is not None:  # Delivered longer ago than this, and not yet counted as engaged or ignored.
            clauses.append("o.delivered AND ?-o.ended_at>? AND NOT EXISTS (SELECT 1 FROM meta WHERE value<>'' AND key IN "
                           "('engaged:'||o.wake_id||'/'||o.dedupe_key,'ignored:'||o.wake_id||'/'||o.dedupe_key))")
            values.extend((self.clock.now(), float(unanswered_for)))  # A huge setting doesn't fit SQLite's integers.
        with self._lock:
            return [_record(Occurrence, row) for row in self.connection.execute(
                "SELECT o.* FROM occurrences o JOIN wakes w ON w.id=o.wake_id WHERE " +
                " AND ".join(clauses) + " ORDER BY o.rowid", values)]

    def dispatches_today(self, wake_id, timezone):
        """Count claimed/dispatched occurrences; refunded unsent claims don't spend."""
        day = datetime.fromisoformat(local_day(self.clock.now(), timezone)).replace(tzinfo=timezone)
        with self._lock:
            return self.connection.execute(
                'SELECT count(*) FROM occurrences WHERE wake_id=? AND claimed_at>=? AND claimed_at<?',
                (wake_id, day.timestamp(), (day + timedelta(days=1)).timestamp())).fetchone()[0]

    def messages_in_flight(self, key):
        """In-flight wake turns and fallback posts that reserve a message slot."""
        return sum(1 for o in self.list_occurrences(session_key=key)
                   if o.state in {'claimed', 'started'} and not o.force_silent) + self.fallback_posts_in_flight(key)

    def fallback_posts_in_flight(self, key):
        with self._lock:
            return sum(target == key for target, _ in self.fallback_post_slots.values())

    def notice_reserved(self, key):
        reservation = self.notify_reservation
        if reservation is not None and reservation[0] == key: return True
        if not self.backend: return False
        value = self.get_meta('backend:notice_in_flight:' + key) or ''
        epoch, _, reserved_at = value.partition('|')
        try:
            return (self.clock.now() - float(reserved_at) <= BACKEND_NOTICE_RESERVATION_S
                    and backend_epoch_alive(epoch))
        except ValueError:
            return False  # Old epoch-only reservations have no usable deadline.

    def reserve_backend_notice(self, key, epoch):
        if self.backend: self.set_meta('backend:notice_in_flight:' + key, f'{epoch}|{self.clock.now()}')

    def release_backend_notice(self, key, epoch):
        if not self.backend: return
        with self._lock:
            # A finalizer outside a transaction retries without the connection lock held.
            timeout=None
            if not self.connection.in_transaction:
                timeout=self.connection.execute('PRAGMA busy_timeout').fetchone()[0]
                self.connection.execute('PRAGMA busy_timeout=0')
            try:
                self.connection.execute("DELETE FROM meta WHERE key=? AND "
                                        "(value=? OR substr(value,1,instr(value,'|')-1)=?)",
                                        ('backend:notice_in_flight:' + key, epoch, epoch))
            finally:
                if timeout is not None: self.connection.execute(f'PRAGMA busy_timeout={timeout}')

    def daily_counts(self, key, timezone):
        totals = {'model_turns': 0, 'delivered': 0}
        day = local_day(self.clock.now(), timezone)
        # Keep-warm pings are silent cache reads, not wake turns or messages (#163).
        from .policy import is_keep_warm
        mine = f"w.session_key=? AND {self._host_filter('w.session_key')}"
        with self._lock:
            # Every waiting wake asks at every tick: today's ledger and the running turns, never the chat's history.
            rows = self.connection.execute(
                f"""SELECT w.trigger_json, l.model_turns, l.delivered FROM ledger l JOIN wakes w ON w.id=l.wake_id WHERE l.day=? AND {mine}
                UNION ALL SELECT w.trigger_json, o.state='claimed', NOT o.force_silent FROM occurrences o JOIN wakes w ON w.id=o.wake_id
                WHERE o.state IN ('claimed','started') AND {mine}""", (day, key, key)).fetchall()
        for trigger, turns, delivered in rows:
            if is_keep_warm(SimpleNamespace(trigger_json=json.loads(trigger))): continue
            totals['model_turns'] += turns
            totals['delivered'] += delivered
        # A send that crosses midnight is charged on completion, so reserve its slot on the current day too.
        if self.notice_reserved(key):
            totals['delivered'] += 1
        if not self.backend:
            with self._lock:
                posts = json.loads(self.get_meta('fallback_messages:' + key) or '{}')
                totals['delivered'] += self.fallback_posts_in_flight(key)
                if posts.get('day') == day:
                    totals['delivered'] += posts['count']
        return totals

    def agents_part_today(self, key, timezone, *, promises=None):
        """The turns and messages that the agent's own work had in this chat today: all but the owner's wakes and those they asked for.
        `promises`: only its one-time wakes, or with False only the rest."""
        from .policy import goes_first, is_keep_warm, is_promise
        with self._lock:
            rows = self.connection.execute(f"SELECT w.*, l.model_turns AS turns, l.delivered AS said FROM ledger l JOIN wakes w ON w.id=l.wake_id WHERE l.day=? AND w.session_key=? "
                                           f"AND {self._host_filter('w.session_key')}", (local_day(self.clock.now(), timezone), key)).fetchall()
        rows = [row for row in rows if not (goes_first(w := _record(Wake, row)) or is_keep_warm(w)) and promises in (None, is_promise(w))]
        return sum(row['turns'] for row in rows), sum(row['said'] for row in rows)

    def silent_promise_turns_today(self, key, timezone):
        """Those of them that ran silently, because the owner couldn't be told at that moment."""
        from .policy import is_promise
        now = self.clock.now(); day = local_day(now, timezone)
        with self._lock:
            rows = self.connection.execute("SELECT w.*, o.started_at AS began FROM occurrences o JOIN wakes w ON w.id=o.wake_id WHERE w.session_key=? AND o.started_at>? "
                                           f"AND (o.held_reason LIKE 'message_held:%' OR o.held_reason LIKE 'reported:%') AND {self._host_filter('w.session_key')} "
                                           "AND NOT EXISTS (SELECT 1 FROM meta r WHERE r.key='model_refunded:'||o.wake_id||'/'||o.dedupe_key AND r.value='1')", (key, now - 90000)).fetchall()
        return sum(local_day(row['began'], timezone) == day and is_promise(_record(Wake, row)) for row in rows)

    def add_fallback_message(self, key, timezone):
        """Charge one item to the destination on its first acknowledged part."""
        stamp = 'fallback_messages:' + key
        day = local_day(self.clock.now(), timezone)
        posts = json.loads(self.get_meta(stamp) or '{}')
        count = posts['count'] if posts.get('day') == day else 0
        self.set_meta(stamp, _json({'day': day, 'count': count + 1}))

    def agent_cost_today(self, key, timezone):
        """Read durable usage-arrival totals, independent of retained history."""
        day = local_day(self.clock.now(), timezone)
        return json.loads(self.get_meta(f'agent_spend:{key}:{day}') or
                          '{"cost_microusd":0,"unpriced_calls":0}')

    def add_agent_spend(self, wake, occurrence_id, timezone, cost_microusd, unpriced_calls):
        """Called inside the usage transaction; retain the dispatch spend class."""
        from .policy import owner_class
        spend = self.get_meta('spend:' + occurrence_id)
        if spend == 'owner' or spend is None and owner_class(wake): return
        day = local_day(self.clock.now(), timezone)
        totals = self.agent_cost_today(wake.session_key, timezone)
        totals['cost_microusd'] += cost_microusd
        totals['unpriced_calls'] += unpriced_calls
        self.set_meta(f'agent_spend:{wake.session_key}:{day}', _json(totals))

    def cas_occurrence(self, wake_id: str, dedupe_key: str, expected_state: str,
                       new_state: str, *, attempt: int | None = None, **updates) -> bool:
        if new_state not in _TRANSITIONS.get(expected_state, set()):
            raise ValueError(f"invalid occurrence transition: {expected_state} → {new_state}")
        _updates(Occurrence, updates, {"wake_id", "dedupe_key", "state", "attempt"})
        if "payload_json" in updates:
            self._payload(updates["payload_json"])
        if expected_state in {"claimed", "started"} and attempt is None:
            raise ValueError("attempt is required for an in-flight transition")
        updates["state"] = new_state
        if new_state in TERMINAL_OCCURRENCE_STATES:
            updates["ended_at"] = self.clock.now()
        clauses = "wake_id=? AND dedupe_key=? AND state=?"
        values = [wake_id, dedupe_key, expected_state]
        if attempt is not None:
            clauses += " AND attempt=?"
            values.append(attempt)
        with self.atomic():
            return self.connection.execute(
                "UPDATE occurrences SET " + ",".join(f"{k}=?" for k in updates) + " WHERE " + clauses,
                [_encode(k, v) for k, v in updates.items()] + values).rowcount == 1

    def claim(self, wake_id: str, dedupe_key: str, *, epoch: str, pid: int) -> bool:
        with self.atomic():
            return self.connection.execute("""UPDATE occurrences SET state='claimed',
                attempt=attempt+1,epoch=?,pid=?,claimed_at=?,started_at=NULL,ended_at=NULL,error=''
                WHERE wake_id=? AND dedupe_key=? AND state='pending'""",
                (epoch, pid, self.clock.now(), wake_id, dedupe_key)).rowcount == 1

    def refund(self, wake_id: str, dedupe_key: str, *, attempt: int, error: str = "") -> bool:
        with self.atomic():
            state = "pending"
            if span_id := span_id_from_key(dedupe_key):
                span = self.span_get(span_id)
                if span is not None and span.closed_at is not None:
                    state, error = "superseded", "span_closed"
            elif self.span_list(wake_id=wake_id, open_only=True):
                # The regular turn might have been claimed before the span opened.
                state, error = "superseded", "span_opened"
            return self.cas_occurrence(wake_id, dedupe_key, "claimed", state, attempt=attempt,
                                       epoch=None, pid=None, claimed_at=None, error=error)

    def start(self, wake_id: str, dedupe_key: str, *, attempt: int) -> bool:
        return self.cas_occurrence(wake_id, dedupe_key, "claimed", "started", attempt=attempt,
                                   started_at=self.clock.now())

    def finish(self, wake_id: str, dedupe_key: str, *, attempt: int, **updates) -> bool:
        if "summary" in updates:
            if len(updates["summary"]) > 280:
                raise ValueError("summary exceeds length limit")
            summary = " ".join(updates["summary"].split())
            updates["summary_hash"] = hashlib.sha256(summary.encode("utf-8")).hexdigest() if summary else ""
        return self.cas_occurrence(wake_id, dedupe_key, "started", "done", attempt=attempt, **updates)

    def update_occurrence(self, wake_id: str, dedupe_key: str, expected_state: str, *,
                          attempt: int | None = None, **updates) -> bool:
        """CAS metadata without advancing state (respond, usage, force_silent).

        Totals are absolute values; compose a read/modify/write in atomic() for
        increments. The engine commits scratch/next_check only after success.
        """
        if expected_state not in {"pending", "claimed", "started"} or not updates:
            raise ValueError("metadata updates require a live occurrence")
        _updates(Occurrence, updates, {"wake_id", "dedupe_key", "state", "attempt",
                                      "epoch", "pid", "claimed_at", "started_at", "ended_at"})
        if expected_state != "pending" and attempt is None:
            raise ValueError("attempt is required for an in-flight update")
        if "payload_json" in updates:
            self._payload(updates["payload_json"])
        if "summary" in updates:
            if len(updates["summary"]) > 280:
                raise ValueError("summary exceeds length limit")
            summary = " ".join(updates["summary"].split())
            updates["summary_hash"] = hashlib.sha256(summary.encode("utf-8")).hexdigest() if summary else ""
        where = "wake_id=? AND dedupe_key=? AND state=?"
        params = [wake_id, dedupe_key, expected_state]
        if attempt is not None:
            where += " AND attempt=?"
            params.append(attempt)
        with self.atomic():
            return self.connection.execute(
                "UPDATE occurrences SET " + ",".join(f"{k}=?" for k in updates) + " WHERE " + where,
                [_encode(k, v) for k, v in updates.items()] + params).rowcount == 1

    def coalesce(self, wake_id: str, dedupe_key: str, payload: list) -> bool:
        self._payload(payload)
        with self.atomic():
            occurrence = self.get_occurrence(wake_id, dedupe_key)
            if occurrence is None or occurrence.state != "pending":
                return False
            if occurrence.held_since is not None:
                return self.update_occurrence(wake_id, dedupe_key, 'pending', payload_json=payload,
                    held_matches=occurrence.held_matches+1)
            try:
                encoded = self._payload(occurrence.payload_json + payload)
            except ValueError:
                return False
            return self.connection.execute("UPDATE occurrences SET payload_json=? WHERE wake_id=? AND dedupe_key=? AND state='pending'",
                (encoded, wake_id, dedupe_key)).rowcount == 1

    def get_session(self, session_key: str) -> Session | None:
        with self._lock:
            return _record(Session, self.connection.execute(
                f"SELECT * FROM sessions WHERE session_key=? AND {self._host_filter('sessions.session_key')}",
                (session_key,)).fetchone())

    def other_host_has_session(self, key):
        with self._lock:
            return self.connection.execute(
                f"SELECT 1 FROM sessions WHERE session_key=? AND NOT ({self._host_filter('session_key')})",
                (key,)).fetchone() is not None

    def postcards_text(self, *, session_key=None, ids=None, archive=False, before=None):
        """Only for the two model-context paths and the bridge list tool."""
        return self.postcard_select(session_key=session_key, ids=ids, archive=archive, before=before)

    def postcard_select(self, *, session_key, ids, archive, before):
        where = self._host_filter('postcards.session_key')
        order = 'created_at, rowid'
        params = ()
        if ids is not None:
            if not ids: return []
            where += ' AND id IN (' + ','.join('?' for _ in ids) + ')'
            params = ids
        elif archive:
            where += " AND state IN ('shown','archived')"
            order = 'created_at DESC, rowid DESC LIMIT 20'
            if before is not None:
                where += (" AND (created_at,rowid) < (SELECT created_at,rowid FROM postcards"
                          " WHERE id=? AND "  # A card withdrawn since the last page still marks its place.
                          + self._host_filter('postcards.session_key') + ')')
                params = (before,)
        else:
            where += " AND session_key=? AND state='tucked'"
            params = (session_key,)
        with self._lock:
            return [dict(row) for row in self.connection.execute(
                'SELECT id,text,state,created_at,shown_at,archived_at FROM postcards WHERE '
                + where + ' ORDER BY ' + order, params)]

    def postcard_insert(self, session_key, texts, *, state, source):
        """Check duplicates and the tucked cap before inserting any of the batch."""
        digests = {hashlib.sha256(text.encode()).hexdigest(): text for text in texts}
        with self.atomic():
            existing = {row['text_sha256']: row for row in self.connection.execute(
                'SELECT id,text_sha256,state FROM postcards WHERE session_key=? AND text_sha256 IN ('
                + ','.join('?' for _ in digests) + ')', (session_key, *digests))}
            pending = [(digest, text) for digest, text in digests.items() if digest not in existing]
            if source == 'own_time' and not pending:
                row = existing[next(iter(digests))]
                return {'ok': True, 'id': row['id'], 'state': row['state']}
            if state == 'tucked' and pending and self.connection.execute(
                    "SELECT COUNT(*) FROM postcards WHERE session_key=? AND state='tucked'",
                    (session_key,)).fetchone()[0] + len(pending) > 5:
                return {'error': 'tucked_cap'}
            now, thread = self.clock.now(), self.bridge_active_id()
            rows = [('pc_' + secrets.token_hex(4), session_key, text, digest, state, thread, source, now,
                     now if state == 'archived' else None) for digest, text in pending]
            self.connection.executemany(
                'INSERT INTO postcards (id,session_key,text,text_sha256,state,thread_id,source,created_at,archived_at)'
                ' VALUES (?,?,?,?,?,?,?,?,?)', rows)
            if source == 'own_time':
                return {'ok': True, 'id': rows[0][0], 'state': state}
            return {'ok': True, 'imported': len(rows), 'duplicates_skipped': len(texts) - len(rows)}

    def postcard_withdraw(self, card_id):
        with self.atomic():
            return bool(self.connection.execute(
                "UPDATE postcards SET state='withdrawn' WHERE id=? AND "
                + self._host_filter('postcards.session_key'), (card_id,)).rowcount)

    def postcard_reserve(self, session_id, turn, epoch, *, line_budget):
        """Reserve the oldest prefix that fits, including each bullet and its leading newline."""
        report_key = 'postcard_report:' + session_id
        with self.atomic():
            if self.get_meta(report_key): return []
            ids = []
            for card_id, text in self.connection.execute(
                    "SELECT id,text FROM postcards WHERE state='tucked' AND reserved_by IS NULL AND "
                    + self._host_filter('postcards.session_key') + ' ORDER BY created_at,rowid LIMIT 3'):
                if line_budget is not None:
                    line_budget -= len(text) + len('\n- ')
                    if line_budget < 0:
                        break
                ids.append(card_id)
            if ids:
                reservation = _json({'session_id': session_id, 'turn': turn, 'epoch': epoch})
                self.connection.executemany(
                    'UPDATE postcards SET reserved_by=?,reserved_at=? WHERE id=?',
                    ((reservation, self.clock.now(), card_id) for card_id in ids))
                self.set_meta(report_key, _json({'turn': turn, 'epoch': epoch, 'ids': ids}))
            return ids

    def postcard_finish(self, session_id, turn, epoch, *, shown=False):
        """Clear only this reservation. Withdrawals and earlier shown timestamps survive."""
        with self.atomic():
            key = 'postcard_report:' + session_id
            batch = json.loads(self.get_meta(key) or '{}')
            if not batch or (turn, epoch) != (batch['turn'], batch['epoch']): return
            reservation = _json({'session_id': session_id, 'turn': turn, 'epoch': epoch})
            self.connection.execute('DELETE FROM meta WHERE key=?', (key,))
            if shown:
                self.connection.executemany(
                    "UPDATE postcards SET state='shown',shown_at=?,shown_turn=?"
                    " WHERE id=? AND state IN ('tucked','archived')",
                    ((self.clock.now(), turn, card_id) for card_id in batch['ids']))
            remaining = {}
            for name, receipt in self.postcard_reports():
                for card_id in receipt['ids']:
                    remaining.setdefault(card_id, _json({'session_id': name.removeprefix('postcard_report:'),
                                                         'turn': receipt['turn'], 'epoch': receipt['epoch']}))
            for card_id in batch['ids']:
                # Already-delivered duplicates can fold while both turns are live.
                # Keep the survivor held until the other receipt also ends.
                next_owner = remaining.get(card_id)
                self.connection.execute(
                    'UPDATE postcards SET reserved_by=?,reserved_at=CASE WHEN ? IS NULL THEN NULL ELSE reserved_at END'
                    ' WHERE id=? AND reserved_by=?', (next_owner, next_owner, card_id, reservation))

    def postcard_batch(self, session_id):
        return json.loads(self.get_meta('postcard_report:' + session_id) or '{}')

    def postcard_reports(self):
        return [(name, json.loads(value)) for name, value in self.connection.execute(
            "SELECT key,value FROM meta WHERE key GLOB 'postcard_report:*' AND value<>'' ORDER BY key")]

    def postcard_follow(self, old, sid):
        batch = self.postcard_batch(old)
        if not batch: return
        identity = {'session_id': old, 'turn': batch['turn'], 'epoch': batch['epoch']}
        previous = _json(identity)
        identity['session_id'] = sid
        self.connection.execute('UPDATE postcards SET reserved_by=? WHERE reserved_by=?', (_json(identity), previous))
        self.set_meta('postcard_report:' + sid, _json(batch))
        self.connection.execute('DELETE FROM meta WHERE key=?', ('postcard_report:' + old,))

    def postcard_reservations(self):
        held = {row[0] for row in self.connection.execute(
            'SELECT id FROM postcards WHERE reserved_by IS NOT NULL AND ' + self._host_filter('postcards.session_key'))}
        return [(name.removeprefix('postcard_report:'), batch['turn'], batch['epoch'])
                for name, batch in self.postcard_reports() if held.intersection(batch['ids'])]

    def postcard_archive(self, now):
        self.connection.execute(
            "UPDATE postcards SET state='archived',archived_at=? WHERE state='tucked'"
            ' AND created_at<=? AND ' + self._host_filter('postcards.session_key'),
            (now, now - 7 * 86400))

    def postcard_fold(self, root, child):
        precedence = {'withdrawn': 0, 'archived': 1, 'tucked': 2, 'shown': 3}
        duplicates = self.connection.execute(
            'SELECT c.id AS child_id, r.id AS root_id FROM postcards c JOIN postcards r'
            ' ON c.text_sha256=r.text_sha256 WHERE c.session_key=? AND r.session_key=?',
            (child, root)).fetchall()
        remap = {}
        for pair in duplicates:
            old, keep = pair['child_id'], pair['root_id']
            columns = ('id,state,created_at,shown_at,shown_turn,archived_at,reserved_by,reserved_at')
            rows = [self.connection.execute('SELECT ' + columns + ' FROM postcards WHERE id=?', (card_id,)).fetchone()
                    for card_id in (keep, old)]
            winner = max(rows, key=lambda row: precedence[row['state']])
            held = min((row for row in rows if row['reserved_by']),
                       key=lambda row: row['reserved_at'], default=winner)
            self.connection.execute(
                'UPDATE postcards SET state=?,created_at=?,shown_at=?,shown_turn=?,archived_at=?,'
                'reserved_by=?,reserved_at=? WHERE id=?',
                (winner['state'], min(row['created_at'] for row in rows), winner['shown_at'], winner['shown_turn'],
                 winner['archived_at'], held['reserved_by'], held['reserved_at'], keep))
            self.connection.execute('DELETE FROM postcards WHERE id=?', (old,))
            remap[old] = keep
        self.connection.execute('UPDATE postcards SET session_key=? WHERE session_key=?', (root, child))
        if remap:
            for name, batch in self.postcard_reports():
                ids = list(dict.fromkeys(remap.get(card_id, card_id) for card_id in batch['ids']))
                if ids != batch['ids']:
                    self.set_meta(name, _json({**batch, 'ids': ids}))

    def span_gc(self, now):
        old = 'closed_at IS NOT NULL AND opened_at<? AND ' + self._host_filter('spans.session_key')
        cutoff = now - 30 * 86400
        self.connection.execute('DELETE FROM meta WHERE key IN (SELECT ? || id FROM spans WHERE ' + old + ')',
                                (SPAN_FLOOR_PREFIX, cutoff))
        self.connection.execute('DELETE FROM spans WHERE ' + old, (cutoff,))

    def span_list(self, session_key=None, *, wake_id=None, open_only=False, floor_pending=False):
        clauses, values = [self._host_filter('spans.session_key')], []
        for column, value in (('session_key', session_key), ('wake_id', wake_id)):
            if value is not None:
                clauses.append(f'spans.{column}=?')
                values.append(value)
        if open_only: clauses.append('closed_at IS NULL')
        if floor_pending:
            clauses.append("closed_at IS NOT NULL AND EXISTS (SELECT 1 FROM meta"
                           " WHERE key=? || spans.id)")
            values.append(SPAN_FLOOR_PREFIX)
        with self._lock:
            return [_record(Span, row) for row in self.connection.execute(
                'SELECT spans.* FROM spans WHERE ' + ' AND '.join(clauses) +
                ' ORDER BY opened_at DESC, spans.rowid DESC', values)]

    def span_get(self, span_id):
        with self._lock:
            return _record(Span, self.connection.execute(
                'SELECT * FROM spans WHERE id=? AND ' + self._host_filter('spans.session_key'),
                (span_id,)).fetchone())

    def span_record_thread(self, span_id, thread_id):
        self.connection.execute('UPDATE spans SET thread_id=? WHERE id=?', (thread_id, span_id))

    def span_thread_history(self, thread_id, since, now, current_span):
        first = self.connection.execute('SELECT min(opened_at) FROM spans').fetchone()[0]
        if first is None or first > since:
            return 0
        count, same = self.connection.execute(
            """SELECT count(*), count(CASE WHEN thread_id=? THEN 1 END) FROM spans
               WHERE closed_at BETWEEN ? AND ? AND id!=?""",
            (thread_id, since, now, current_span)).fetchone()
        return count if count == same else 0

    def bridge_active_id(self):
        row = self.connection.execute("SELECT id FROM bridge_threads WHERE state='active'").fetchone()
        return row[0] if row else None

    def bridge_threads_text(self, *, context=False):
        with self.thread_lock:
            if context:
                active = self.connection.execute("SELECT * FROM bridge_threads WHERE state='active'").fetchone()
                shelf = self.connection.execute(
                    "SELECT title FROM bridge_threads WHERE state='shelved' ORDER BY updated_at DESC, rowid DESC LIMIT 5")
                return active, [row[0] for row in shelf]
            return [dict(row) for row in self.connection.execute(
                'SELECT id,title,pointer,stopped_at,state FROM bridge_threads ORDER BY updated_at DESC,rowid DESC')]

    def bridge_set(self, title, pointer, stopped_at):
        with self.atomic():
            now = self.clock.now()
            thread_id = self.bridge_active_id()
            if thread_id is None:
                thread_id = 't_' + secrets.token_hex(4)
                self.connection.execute(
                    """INSERT INTO bridge_threads (id,title,pointer,stopped_at,state,created_at,updated_at,last_touched_at)
                       VALUES (?,?,?,?,'active',?,?,?)""",
                    (thread_id, title, pointer, stopped_at, now, now, now))
            else:
                self.connection.execute(
                    """UPDATE bridge_threads SET title=?,pointer=?,stopped_at=?,updated_at=?,last_touched_at=?,
                       untouched_turns=0,asked_shelve_at=NULL WHERE id=?""",
                    (title, pointer, stopped_at, now, now, thread_id))
            return thread_id

    def bridge_change_state(self, op, thread_id):
        with self.atomic():
            active = self.bridge_active_id()
            if op == 'shelve':
                thread_id = active
            row = self.connection.execute('SELECT state FROM bridge_threads WHERE id=?', (thread_id,)).fetchone()
            if row is None:
                return None
            state = {'shelve': 'shelved', 'switch': 'active', 'done': 'done'}[op]
            now = self.clock.now()
            if op == 'switch' and active != thread_id:
                self.connection.execute("UPDATE bridge_threads SET state='shelved',updated_at=? WHERE id=?", (now, active))
            if row[0] != state:
                self.connection.execute('UPDATE bridge_threads SET state=?,updated_at=? WHERE id=?', (state, now, thread_id))
            return thread_id, state

    def bridge_count_untouched(self, touched):
        thread_id = self.bridge_active_id()
        if thread_id and thread_id not in touched:
            self.connection.execute('UPDATE bridge_threads SET untouched_turns=untouched_turns+1 WHERE id=?', (thread_id,))

    def bridge_record_questions(self, thread_id, *, shelve, still):
        now = self.clock.now()
        self.connection.execute(
            """UPDATE bridge_threads SET asked_shelve_at=coalesce(asked_shelve_at,?),
               asked_still_at=coalesce(asked_still_at,?) WHERE id=?""",
            (now if shelve else None, now if still else None, thread_id))

    def span_occurrences(self, span_id):
        # A fold can change the next turn's wake_id while keeping signed markers for old turns valid.
        with self._lock:
            return [_record(Occurrence, row) for row in self.connection.execute(
                'SELECT o.* FROM occurrences o JOIN wakes w ON w.id=o.wake_id'
                " WHERE o.dedupe_key GLOB 'span:*' AND o.dedupe_key GLOB ? AND " + self._host_filter('w.session_key') +
                ' ORDER BY o.rowid', (f'span:{span_id}:*',))]

    def span_turns_used(self, occurrences):
        # A refunded occurrence can still replay, so starting it uses a span slot.
        return sum(o.started_at is not None for o in occurrences)

    def span_add_occurrence(self, wake_id, span_id, occurrences):
        # GC can prune older slots, and a fold can leave superseded slots on the previous wake.
        last_slot = int(occurrences[-1].dedupe_key.rsplit(':', 1)[1]) if occurrences else 0
        self.add_occurrence(wake_id, f'span:{span_id}:{last_slot+1}')

    def span_create(self, span):
        with self.atomic():
            self._insert_record('spans', span)
            self.span_supersede_regular(span.wake_id)

    def span_supersede_regular(self, wake_id):
        for occurrence in self.list_occurrences(wake_id, state='pending'):
            if not occurrence.dedupe_key.startswith(RUN_KEY_PREFIX) and not span_id_from_key(occurrence.dedupe_key):
                self.cas_occurrence(wake_id, occurrence.dedupe_key, 'pending', 'superseded',
                                    force_silent=True, error='span_opened')

    def span_clamp(self, span, *, ends_at, turns_max, gap_s):
        with self.atomic():
            self.connection.execute('UPDATE spans SET ends_at=?, turns_max=?, gap_s=? WHERE id=?',
                                    (ends_at, turns_max, gap_s, span.id))
        return replace(span, ends_at=ends_at, turns_max=turns_max, gap_s=gap_s)

    def span_schedule_floor(self, span, minimum=0):
        wake = self.get_wake(span.wake_id)
        if wake is None: return minimum
        floor = max(minimum, span.closed_at + (wake.eff_interval_s or 0))
        if wake.next_due_at is None or wake.next_due_at < floor:
            self.cas_wake(wake.id, wake.status, expected_version=wake.version, next_due_at=floor)
        return floor

    def span_close(self, span, reason):
        with self.atomic():
            closed = replace(span, closed_at=self.clock.now(), close_reason=reason)
            if not self.connection.execute(
                    'UPDATE spans SET closed_at=?, close_reason=? WHERE id=? AND closed_at IS NULL',
                    (closed.closed_at, reason, span.id)).rowcount:
                return 0
            occurrences = self.span_occurrences(span.id)
            cancelled = 0
            for o in occurrences:
                if o.state == 'pending':
                    error = 'span_ended' if reason == 'span_ended' else 'span_closed'
                    cancelled += self.cas_occurrence(o.wake_id, o.dedupe_key, 'pending', 'superseded',
                                                     force_silent=True, error=error)
            floor = self.span_schedule_floor(closed)
            if self._span_turn_in_flight(span):
                self.set_meta(SPAN_FLOOR_PREFIX + span.id, str(floor))
            return cancelled

    def _span_turn_in_flight(self, span):
        """A span turn, or the regular own-time turn that opened the span, can still move the next due time."""
        return any(o.state in SPAN_IN_FLIGHT
                   for o in (*self.span_occurrences(span.id), *self.list_occurrences(span.wake_id)))

    def span_reapply_floor(self, span):
        if self._span_turn_in_flight(span): return
        key = SPAN_FLOOR_PREFIX + span.id
        recorded = self.get_meta(key)
        if recorded is not None:
            self.span_schedule_floor(span, float(recorded))
            self.connection.execute('DELETE FROM meta WHERE key=?', (key,))

    def span_fold(self, root, child):
        open_spans = self.span_list(root, open_only=True) + self.span_list(child, open_only=True)
        if open_spans:
            survivor = min(open_spans, key=lambda span: span.opened_at)
            wake = next((w for w in self.list_wakes(root, status='active') if w.trigger_json.get('own_time')), None)
            for span in open_spans:
                if wake is None or span.id != survivor.id:
                    self.span_close(span, 'folded')
                elif span.wake_id != wake.id:
                    occurrences = self.span_occurrences(span.id)
                    replace_pending = False
                    for o in occurrences:
                        if o.state in {'pending', 'claimed'}:
                            superseded = self.cas_occurrence(o.wake_id, o.dedupe_key, o.state, 'superseded',
                                                             attempt=o.attempt, force_silent=True, error='folded_own_time')
                            if superseded and o.state == 'pending':
                                replace_pending = True
                    self.connection.execute('UPDATE spans SET wake_id=? WHERE id=?', (wake.id, span.id))
                    if replace_pending:
                        self.span_add_occurrence(wake.id, span.id, occurrences)
            if wake is not None:
                self.span_supersede_regular(wake.id)
        self.connection.execute('UPDATE spans SET session_key=? WHERE session_key=?', (root, child))

    def fold_chat(self, root, younger):
        """Move only local rows visible to this host, keeping wake/occurrence IDs."""
        from .policy import LOCAL_SURFACES
        moved = set()
        with self.atomic():
            chat = self.get_session(root)
            if chat is None or chat.platform not in LOCAL_SURFACES: return moved
            for key in younger:
                child = self.get_session(key)
                if key == root or child is None or child.platform not in LOCAL_SURFACES: continue
                latest = {field: max((value for value in (getattr(chat, field), getattr(child, field))
                                      if value is not None), default=None)
                          for field in ('paused_until', 'last_human_at', 'last_activity_at', 'last_wake_turn_at')}
                busy = child if child.busy_since is not None and (
                    chat.busy_since is None or child.busy_since > chat.busy_since) else chat
                owner = child if child.last_human_at == latest['last_human_at'] and child.episode_id else chat
                self.cas_session(root, {'enabled': chat.enabled},
                    enabled=chat.enabled and child.enabled, current_session_id=child.current_session_id or chat.current_session_id,
                    unanswered_count=max(chat.unanswered_count, child.unanswered_count),
                    episode_id=owner.episode_id,
                    first_notice_sent=chat.first_notice_sent or child.first_notice_sent,
                    busy_since=busy.busy_since, busy_epoch=busy.busy_epoch, **latest)
                self._fold_own_time(root, key)
                self.connection.execute("UPDATE wakes SET session_key=?,version=version+1 WHERE session_key=?", (root,key))
                self.span_fold(root, key)
                self.postcard_fold(root, key)
                self.connection.execute("UPDATE events SET session_key=? WHERE session_key=? AND consumed_at IS NULL", (root,key))
                self._fold_chat_meta(root,key)
                self.connection.execute("DELETE FROM sessions WHERE session_key=?", (key,))
                self.connection.execute("DELETE FROM meta WHERE key=?", ('host:'+key,))
                moved.add(key)
                chat = self.get_session(root)
        return moved

    def _fold_own_time(self, root, key):
        def scheduled(wake):
            return wake.trigger_json.get('own_time') and wake.status in OWN_TIME_SCHEDULE_STATUSES

        root_schedules = [wake for wake in self.list_wakes(root) if scheduled(wake)]
        if not root_schedules: return
        child_schedules = [wake for wake in self.list_wakes(key) if scheduled(wake)]
        if not child_schedules: return
        schedules = root_schedules + child_schedules
        # max keeps the first schedule on a tie, so the root still wins equally restrictive folds.
        survivor = max(schedules, key=lambda wake: wake.status == 'paused')
        reason = 'folded_own_time'
        for wake in schedules:
            if wake.id != survivor.id and self.cas_wake(wake.id, wake.status, expected_version=wake.version,
                                                        status='cancelled', status_reason=reason):
                for occurrence in self.list_occurrences(wake.id):
                    if occurrence.state in {'pending', 'claimed'} and not span_id_from_key(occurrence.dedupe_key):
                        self.cas_occurrence(wake.id, occurrence.dedupe_key, occurrence.state, 'superseded',
                                            attempt=occurrence.attempt, force_silent=True, error=reason)

    def _fold_chat_meta(self, root, key):
        def pair(prefix):
            return self.get_meta(prefix+root), self.get_meta(prefix+key)

        for prefix in ('human_context:', 'stop_hint_chat:', 'pending_human:key:', 'own_time_off:', 'own_time_on:',
                       'stall_pending:'):
            before, child = pair(prefix)
            if not before and child: self.set_meta(prefix+root,child)
        def when(value):
            try: return float(value)
            except (TypeError, ValueError): return float('-inf')
        # The newer stall stamps win, so the root is not told again about a stall its child was just told of (#385).
        for prefix in ('stall_notice:', 'stall_shown:'):
            before, child = pair(prefix)
            if child and (not before or when(child) > when(before)): self.set_meta(prefix+root,child)
        private_flags = pair('private_chat:')
        for flag in ('0', '1'):
            if flag in private_flags:
                self.set_meta('private_chat:'+root, flag)
                break
        if self.get_meta('own_time_off:'+root)=='1' and self.get_meta('own_time_on:'+root):
            self.set_meta('own_time_on:'+root,'')
        before, child = pair('quiet:')
        if before or child:
            a,b = (json.loads(value or '{}') for value in (before,child))
            ranges = list(dict.fromkeys(value for data in (a,b)
                           for value in (data.get('range'), *data.get('ranges', ())) if value))
            quiet = {}
            # Absence of a primary range keeps the settings range live, even with extra overrides.
            if 'range' in a and 'range' in b:
                quiet['range'] = ranges.pop(0) if ranges else ''
            if ranges:
                quiet['ranges'] = ranges
            if until := max(a.get('until', 0), b.get('until', 0)):
                quiet['until'] = until
            self.set_meta('quiet:' + root, _json(quiet))
        before, child = pair('notice:')
        if child:
            notices = list(dict.fromkeys(json.loads(before or '[]')+json.loads(child)))
            self.set_meta('notice:'+root,_json(notices[-NOTICES_MAX:]))
        before, child = pair('switched_notice:')
        if child: self.set_meta('switched_notice:'+root,str(int(before or 0)+int(child)))

        spend = 'agent_spend:'+key+':'
        for name,value in self.connection.execute(
                "SELECT key,value FROM meta WHERE key>=? AND key<? AND length(key)=?",
                (spend,spend[:-1]+';',len(spend)+10)).fetchall():
            target = 'agent_spend:'+root+':'+name[len(spend):]
            before, child = json.loads(self.get_meta(target) or '{}'), json.loads(value)
            self.set_meta(target,_json({field:before.get(field,0)+child.get(field,0)
                                        for field in ('cost_microusd','unpriced_calls')}))
            self.connection.execute("DELETE FROM meta WHERE key=?", (name,))
        prefixes = ('human_context:', 'switched_notice:', 'notice:', 'stop_hint_chat:', 'quiet:',
                    'own_time_off:', 'own_time_on:', 'stall_notice:', 'stall_pending:', 'stall_shown:', 'pending_human:key:',
                    'silent_turn:', 'notify_episode:', 'keep_warm_cold:', 'backend:notice_in_flight:', 'private_chat:')
        self.connection.executemany("DELETE FROM meta WHERE key=?", ((prefix+key,) for prefix in prefixes))
        nonhuman = 'nonhuman:'+key+':'
        self.connection.execute("""DELETE FROM meta WHERE key>=? AND key<? AND NOT EXISTS (
            SELECT 1 FROM sessions WHERE length(session_key)>? AND
            substr(meta.key,1,length(session_key)+10)='nonhuman:'||session_key||':')""",
            (nonhuman,nonhuman[:-1]+';',len(key)))

    def upsert_session(self, session: Session, *, backfill_wake_threads: bool = False) -> bool:
        """Create if absent; all updates go through cas_session."""
        data = asdict(session)
        with self.atomic():
            inserted = self.connection.execute(
                f"INSERT INTO sessions ({','.join(data)}) VALUES ({','.join('?' for _ in data)}) "
                "ON CONFLICT(session_key) DO NOTHING",
                [_encode(k, v) for k, v in data.items()]).rowcount == 1
            if inserted and backfill_wake_threads:
                self._backfill_wake_threads(session)
            return inserted

    def backfill_grant_threads(self, scope: str, session_key: str, thread_id: str):
        """Record the proven invocation thread and repair legacy wakes in the granted scope."""
        with self.atomic():
            session = self.get_session(session_key) if session_key and session_key != 'default' else None
            if session is not None and thread_unknown(session.thread_id):
                if grant_scope(replace(session, thread_id=thread_id)) == scope:
                    self.cas_session(session_key, {'thread_id': session.thread_id}, thread_id=thread_id)
            for session in self.list_sessions():
                if grant_scope(session) == scope:
                    self._backfill_wake_threads(session)

    def _backfill_wake_threads(self, session: Session):
        if grant_scope(session) is None:
            return
        # A session key already identifies its Telegram topic. Leave known armed routes intact.
        self.connection.execute(
            "UPDATE wakes SET thread_id=?,updated_at=?,version=version+1 "
            "WHERE session_key=? AND chat_id=? AND (thread_id IS NULL OR thread_id=?)",
            (session.thread_id, self.clock.now(), session.session_key, session.chat_id, UNKNOWN_THREAD))

    def cas_session(self, session_key: str, expected: dict, *, backfill_wake_threads: bool = False, **updates) -> bool:
        if not expected or not updates:
            raise ValueError("session CAS needs expected values and updates")
        _updates(Session, expected, {"session_key"})
        _updates(Session, updates, {"session_key"})
        with self.atomic():
            updated = self.connection.execute(
                "UPDATE sessions SET " + ",".join(f"{k}=?" for k in updates) +
                " WHERE session_key=? AND " + " AND ".join(f"{k} IS ?" for k in expected),
                [_encode(k, v) for k, v in updates.items()] + [session_key] +
                [_encode(k, v) for k, v in expected.items()]).rowcount == 1
            if updated and backfill_wake_threads and not thread_unknown(updates.get("thread_id")):
                # This observation may follow one that saved the thread while dm_only was off.
                session = self.get_session(session_key)
                if session is not None:
                    self._backfill_wake_threads(session)
            return updated

    def list_sessions(self, *, platforms=None, busy: bool = False) -> list[Session]:
        """Every tick calls this inside a write. Each row stepped gives up the GIL, so in a busy gateway a full
        scan holds the write lock for seconds: callers that need few chats must filter here, not in Python."""
        clauses, values = [self._host_filter('sessions.session_key')], []
        if platforms is not None:
            values.extend(sorted(platforms))
            clauses.append(f"platform IN ({','.join('?' * len(values))})")
        if busy:
            clauses.append("busy_since IS NOT NULL")
        with self._lock:
            return [_record(Session, row) for row in self.connection.execute(
                "SELECT * FROM sessions WHERE " + " AND ".join(clauses) + " ORDER BY session_key", values)]

    def add_event(self, kind: str, dedupe_key: str, payload: Any, *,
                  session_key: str | None = None, chat_id: str | None = None) -> bool:
        encoded = _json(payload, 4096)
        with self.atomic():
            return self.connection.execute("""INSERT INTO events(kind,session_key,chat_id,
                payload_json,dedupe_key,created_at) VALUES (?,?,?,?,?,?)
                ON CONFLICT(dedupe_key) DO NOTHING""",
                (kind, session_key, chat_id, encoded, dedupe_key, self.clock.now())).rowcount == 1

    def pending_events(self, *, limit: int = 100) -> list[dict]:
        with self._lock:
            result = [dict(row) for row in self.connection.execute(
                f"SELECT * FROM events WHERE consumed_at IS NULL AND {self._host_filter('events.session_key')} "
                "ORDER BY seq LIMIT ?", (limit,))]
        for row in result:
            row["payload_json"] = json.loads(row["payload_json"])
        return result

    def consume_event(self, seq: int) -> bool:
        with self.atomic():
            return self.connection.execute("UPDATE events SET consumed_at=? WHERE seq=? AND consumed_at IS NULL",
                                           (self.clock.now(), seq)).rowcount == 1

    def add_ledger(self, day: str, wake_id: str, **counts):
        if not counts or counts.keys() - LEDGER_FIELDS:
            raise ValueError("unknown or empty ledger counters")
        if any(isinstance(v, bool) or not isinstance(v, int) or v < 0 for v in counts.values()):
            raise ValueError("ledger counters must be nonnegative integers")
        with self.atomic():
            self.connection.execute(
                f"INSERT INTO ledger(day,wake_id,{','.join(counts)}) VALUES ({','.join('?' for _ in range(len(counts)+2))}) "
                "ON CONFLICT(day,wake_id) DO UPDATE SET " + ",".join(f"{k}=ledger.{k}+excluded.{k}" for k in counts),
                [day, wake_id] + list(counts.values()))

    def get_ledger(self, day: str, wake_id: str) -> dict | None:
        with self._lock:
            row = self.connection.execute("SELECT * FROM ledger WHERE day=? AND wake_id=?", (day, wake_id)).fetchone()
            return dict(row) if row else None

    def gc(self, *, ledger_days: int, timezone="UTC", keep_occurrences: int = 200):
        if ledger_days < 1 or keep_occurrences < 1:
            raise ValueError("retention limits must be positive")
        now = self.clock.now()
        ledger_cutoff = (datetime.fromisoformat(local_day(now, timezone)).date() - timedelta(days=ledger_days - 1)).isoformat()
        terminal = sorted(TERMINAL_OCCURRENCE_STATES)
        placeholders = ",".join("?" for _ in terminal)
        # Keep exactly the rows held_reports can still return (#146).
        held = sorted(HELD_REPORT_OUTCOMES)
        held_outcomes = ",".join("?" for _ in held)
        with self.atomic():
            # Live rows and recent dispatches survive history pruning.
            self.connection.execute(f"""WITH ranked AS (
                SELECT rowid AS rid,state,claimed_at,
                ROW_NUMBER() OVER (PARTITION BY wake_id,state IN ({placeholders})
                    ORDER BY ended_at DESC,rowid DESC) AS rank,
                SUM(CASE WHEN state IN ({placeholders}) THEN 0 ELSE 1 END)
                    OVER (PARTITION BY wake_id) AS live FROM occurrences)
                DELETE FROM occurrences WHERE rowid IN (SELECT rid FROM ranked
                    WHERE state IN ({placeholders}) AND rank>MAX(0,?-live)
                      AND (claimed_at IS NULL OR claimed_at<?)
                      AND rid NOT IN (SELECT rowid FROM occurrences WHERE state='done'
                          AND held_reason LIKE 'message_held:%' AND notify=1 AND delivered=0
                          AND ended_at IS NOT NULL AND outcome IN ({held_outcomes})
                          AND trim(summary, ?) <> ''))""",
                terminal * 3 + [keep_occurrences, now - 2 * 86400] + held + [_WHITESPACE])
            self.connection.execute("DELETE FROM events WHERE consumed_at IS NOT NULL AND consumed_at<?", (now - 7 * 86400,))
            self.connection.execute("DELETE FROM ledger WHERE day<?", (ledger_cutoff,))
            self.connection.execute("DELETE FROM meta WHERE key LIKE 'agent_spend:%' AND substr(key,-10)<?", (ledger_cutoff,))
            # Per-occurrence markers go with their occurrence (#54). Split '<prefix><wake_id>/<dedupe_key>' (wake ids never
            # contain '/') so the lookup uses the primary key. Prefixes match exactly: '_' is a LIKE wildcard. A key with no
            # '/' after its prefix isn't an occurrence marker and stays.
            for prefix in OCCURRENCE_META_PREFIXES:
                n = len(prefix)
                self.connection.execute(f"""DELETE FROM meta WHERE substr(key,1,{n})=? AND instr(substr(key,{n+1}),'/')>0
                    AND NOT EXISTS (SELECT 1 FROM occurrences o
                     WHERE o.wake_id=substr(meta.key,{n+1},instr(substr(meta.key,{n+1}),'/')-1)
                       AND o.dedupe_key=substr(meta.key,{n+1}+instr(substr(meta.key,{n+1}),'/')))""", (prefix,))
            self.set_meta("last_gc_at", str(now))
