"""A tick reads only the chats and wakes it needs while it holds the write lock: every row it steps gives up the GIL (#424)."""
from heartbeat2.model import Session
from test_engine import engine, arm, KEY
from conftest import clock


def crowd(e, chats=30, wakes=60):
    now = e.clock.now()
    for n in range(chats): e.store.upsert_session(Session(f'agent:main:telegram:dm:{n}', 'telegram', 'dm', str(n), f'sid{n}', now, now, f'ep{n}'))
    for _ in range(wakes): e.store.cas_wake(arm(e, 'every', next_due_at=now + 9e5).id, 'active', status='cancelled')


def rows_in_a_tick(e, monkeypatch):
    """Records built during one tick, by table."""
    from heartbeat2 import store
    rows, record = {}, store._record
    monkeypatch.setattr(store, '_record', lambda cls, row: (rows.__setitem__(cls.__name__, rows.get(cls.__name__, 0) + (row is not None)), record(cls, row))[1])
    e.clock.advance(5); e.tick()
    monkeypatch.setattr(store, '_record', record)
    return rows


def test_a_tick_does_not_read_finished_wakes(engine, monkeypatch):
    engine.tick(); small = rows_in_a_tick(engine, monkeypatch)
    crowd(engine); engine.tick(); big = rows_in_a_tick(engine, monkeypatch)
    assert big.get('Wake', 0) <= small.get('Wake', 0) + 5, (small, big)


def test_the_filters_find_what_the_full_list_finds(engine):
    e, s = engine, engine.store; crowd(e, 6, 6)
    e.store.upsert_session(Session('agent:main:tui:dm:x', 'tui', 'dm', 'x', 'app', e.clock.now(), e.clock.now(), 'ep'))
    chat = s.get_session(KEY); s.cas_session(KEY, {'busy_since': chat.busy_since}, busy_since=e.clock.now())
    own = arm(e, 'every', trigger_json={'own_time': True, 'builtin': True}); arm(e, 'every', trigger_json={'own_time': False})
    assert s.list_sessions(busy=True) == [x for x in s.list_sessions() if x.busy_since is not None] != []
    for names in ({'tui', 'desktop'}, {'telegram'}, {'telegram', 'tui'}, {'signal'}, set()):
        assert s.list_sessions(platforms=names) == [x for x in s.list_sessions() if x.platform in names]
    assert [w.id for w in s.list_wakes(own_time=True)] == [own.id]
