"""One machine around the real engine: its clocks, its database file and its Hermes processes.

Everything here can break on request: a process dies at a chosen commit, the database is locked, a clock steps.
"""
from dataclasses import fields
import json
import sqlite3
import sys
import uuid

from heartbeat2 import poller, store


class Died(BaseException):
    """The process is gone. A BaseException, so that no handler in the engine survives its own death."""


class Clock:
    """Wall and monotonic time move together until a step or a sleep pulls them apart."""

    def __init__(self, wall):
        self.passed, self.offset, self.lag = 0.0, wall, 0.0

    def now(self): return self.passed + self.offset
    def monotonic(self): return self.passed - self.lag + 1000.0


class Disk:
    """What one process sees of the database file."""

    def __init__(self, world):
        self.world, self.dead, self.commits_left, self.keep_last = world, False, None, True
        self.connections = []

    def die_at(self, commits, keep):
        """Die at the nth commit from now: just after it (keep), or just before, which loses it."""
        self.commits_left, self.keep_last = commits, keep

    def dying(self):
        if self.commits_left is None: return False
        self.commits_left -= 1
        if self.commits_left > 0: return False
        self.commits_left, self.dead = None, True
        return True


PATIENCE_S = 5  # the busy_timeout of heartbeat2.store: a call waits this long for a lock before it fails


class Connection(sqlite3.Connection):
    disk = None

    def execute(self, sql, *args):
        disk = self.disk
        if sql == 'PRAGMA journal_mode=WAL' and disk is not None and not disk.world.on_disk: sql = "SELECT 'wal'"  # Memory has no log to choose.
        if disk is None or not (disk.dead or disk.commits_left is not None or disk.world.locked): return super().execute(sql, *args)
        if disk.dead: raise Died
        writes = sql.startswith(('INSERT', 'UPDATE', 'DELETE'))
        if disk.world.locked_out and (writes or sql.startswith('BEGIN IMMEDIATE')) and not self.in_transaction:
            busy = sqlite3.OperationalError('database is locked')
            busy.sqlite_errorcode = sqlite3.SQLITE_BUSY
            raise busy
        if not writes or self.in_transaction: return super().execute(sql, *args)
        if not disk.dying(): return super().execute(sql, *args)
        if disk.keep_last: super().execute(sql, *args)
        raise Died

    def commit(self):
        disk = self.disk
        if disk is not None and self.in_transaction:
            if disk.dead: raise Died
            if disk.dying():
                if disk.keep_last: super().commit()
                else: super().rollback()
                raise Died
        super().commit()


class Sqlite:
    """Stands in for the sqlite3 module inside heartbeat2.store: its connections can break, and share one database in memory.

    A simulated crash kills the process, never the machine, so the file adds nothing but time; `on_disk` uses it anyway.
    """

    def __init__(self, world):
        self.world, self.anchor = world, None
        self.uri = f'file:{uuid.uuid4().hex}?mode=memory&cache=shared'

    def __getattr__(self, name): return getattr(sqlite3, name)

    def connect(self, path, **kwargs):
        if self.world.on_disk: connection = sqlite3.connect(path, factory=Connection, **kwargs)
        else:
            if self.anchor is None: self.anchor = sqlite3.connect(self.uri, uri=True)  # Keeps it alive between processes.
            connection = sqlite3.connect(self.uri, uri=True, factory=Connection, **kwargs)
        connection.disk = self.world.opening
        connection.disk.connections.append(connection)
        connection.execute('PRAGMA synchronous=OFF')
        return connection

    def close(self):
        if self.anchor is not None: self.anchor.close()


LAYOUTS = {}


def read_row(cls, row, slow=store._record):
    """store._record with the layout worked out once: decoding rows is most of what an idle tick costs."""
    if row is None: return None
    names = tuple(row.keys())
    layout = LAYOUTS.get((cls, names))
    if layout is None:
        known = {f.name for f in fields(cls)}
        if known - set(names): return slow(cls, row)
        as_bool = store._BOOL_FIELDS | ({'delivered'} if cls is store.Occurrence else set())
        layout = LAYOUTS[cls, names] = ([(n, name) for n, name in enumerate(names) if name in known],
                                        [name for name in names if name in known & store._JSON_FIELDS], [name for name in names if name in known & as_bool])
    values = tuple(row)
    data = {name: values[n] for n, name in layout[0]}
    for name in layout[1]:
        text = data[name]
        data[name] = None if text is None or text == 'null' else {} if text == '{}' else [] if text == '[]' else json.loads(text)
    for name in layout[2]: data[name] = bool(data[name])
    record = object.__new__(cls)
    record.__dict__.update(data)
    return record


class Process:
    """The state a Python process keeps outside the database; a new one starts without it."""
    KEYS = ('_heartbeat2_gateway_turn_state_v1', '_heartbeat2_process_nonce', '_heartbeat2_held_locks')
    current = None

    def __init__(self, world):
        self.disk = Disk(world)
        self.shelf = {'_heartbeat2_gateway_turn_state_v1': {}, '_heartbeat2_process_nonce': uuid.uuid4().hex, '_heartbeat2_held_locks': set()}
        self.local, self.created = set(), set()
        self.engine, self.alive, self.ticked = None, True, False

    def enter(self):
        if Process.current is self: return self
        Process.current = self
        vars(sys).update(self.shelf)
        poller.LOCAL_EPOCHS, poller.CREATED_EPOCHS = self.local, self.created
        return self

    def kill(self):
        """What the operating system does: open transactions and the poller's file lock go, nothing is written."""
        self.alive, self.disk.dead = False, True
        engine = self.engine
        if engine is None: return
        if engine._lock_file is not None: engine._lock_file.close()
        for connection in self.disk.connections:  # More than one if it died while the plugin was loaded again.
            try: sqlite3.Connection.rollback(connection)
            except sqlite3.ProgrammingError: continue  # Closed before.
            sqlite3.Connection.close(connection)

    @staticmethod
    def leave_all():
        Process.current = None
        for key in Process.KEYS: vars(sys).pop(key, None)
        poller.LOCAL_EPOCHS, poller.CREATED_EPOCHS = set(), set()


class Installed:
    """Puts the breakable database and the quick row reader into heartbeat2.store while a world runs."""

    def __init__(self, world): self.sqlite = Sqlite(world)

    def __enter__(self):
        self.old = store.sqlite3, store._record
        store.sqlite3, store._record = self.sqlite, read_row

    def __exit__(self, *exc):
        store.sqlite3, store._record = self.old
        self.sqlite.close()
