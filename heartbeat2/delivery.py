"""Reconcile gateway wake replies against Hermes' read-only delivery ledger."""
from contextlib import closing
from functools import lru_cache
import importlib
import json
from pathlib import Path
import sqlite3

from .policy import MESSAGING_PLATFORMS
from . import fallback
from .store import STILL_ASKED_PREFIX

UNDELIVERED = 'undelivered:'
OBLIGATION = 'delivery_obligation:'
WINDOW_S = 60  # Hermes records a reply right after the turn ends.
# Hermes resends these itself once the connection or the rate limit recovers, so they aren't a refusal.
WAITING = ('send_path_degraded', 'flood_control:', 'flood control exceeded')
RELAY_DISCONNECTED = 'relay transport not connected'


def reason_for(store, occurrence):
    if not occurrence.delivered:
        return json.loads(store.get_meta(UNDELIVERED+occurrence.id) or '{}').get('reason', '')
    return ''


def _reason(state, error):
    error = (error or '').lower()
    if 'chat not found' in error or 'unknown channel' in error:
        return "the chat wasn't found"
    if any(text in error for text in ('bot was blocked', 'bot was kicked', 'bot was removed', 'bot is not a member')):
        return 'the bot is blocked or was removed'
    if state == 'abandoned':
        return 'Hermes gave up after several tries'
    return 'the platform refused it'


def _candidates(store, now, cursor):
    platforms = sorted(MESSAGING_PLATFORMS)
    with store.thread_lock:
        return store.connection.execute(f"""
            SELECT o.rowid, o.wake_id, o.dedupe_key, w.session_key, o.ended_at, o.delivered
            FROM occurrences o JOIN wakes w ON w.id=o.wake_id JOIN sessions s ON s.session_key=w.session_key
            LEFT JOIN meta checked ON checked.key=? || o.wake_id || '/' || o.dedupe_key
            WHERE o.state='done' AND o.notify=1 AND o.force_silent=0
              AND o.ended_at BETWEEN ? AND ? AND coalesce(checked.value,'') != 'settled'
              AND (o.delivered=1 OR EXISTS (SELECT 1 FROM meta m WHERE m.key=? || o.wake_id || '/' || o.dedupe_key))
              AND {store._host_filter('w.session_key')} AND s.platform IN ({','.join('?' for _ in platforms)})
            ORDER BY (o.rowid>?) DESC, o.rowid LIMIT 50
            """, (OBLIGATION, now-86400, now-300, UNDELIVERED, *platforms, cursor)).fetchall()


def _read_ledger(engine, candidates):
    try:
        try:
            from hermes_constants import get_process_hermes_home
        except ImportError:
            home = engine.ctx._manager.home_path
        else:
            home = get_process_hermes_home() or engine.ctx._manager.home_path
        uri = (Path(home) / 'state.db').absolute().as_uri() + '?mode=ro'
        with closing(sqlite3.connect(uri, uri=True, timeout=0)) as db:
            return [db.execute("""SELECT obligation_id, state, last_error FROM delivery_obligations
                WHERE session_key=? AND created_at BETWEEN ? AND ? ORDER BY created_at LIMIT 2""",
                (key, ended, ended+WINDOW_S)).fetchall() for _, _, _, key, ended, _ in candidates]
    except Exception as exc:
        engine.log.debug('Hermes delivery ledger unavailable (%s)', type(exc).__name__)
        return []


def _ambiguous(store, session, occurrence):
    start, end = occurrence.ended_at-5, occurrence.ended_at+WINDOW_S
    if session.last_human_at is not None and start <= session.last_human_at <= end:
        return True
    key = session.session_key
    return store.connection.execute("""SELECT 1 FROM events
        WHERE session_key=? AND created_at BETWEEN ? AND ? AND kind='human_message'
        UNION ALL SELECT 1 FROM occurrences o JOIN wakes w ON w.id=o.wake_id
        WHERE w.session_key=? AND o.started_at BETWEEN ? AND ?
          AND (o.wake_id<>? OR o.dedupe_key<>?) LIMIT 1""",
        (key, start, end, key, start, end, occurrence.wake_id, occurrence.dedupe_key)).fetchone()


@lru_cache(maxsize=1)
def _relay_reconnect_reclaim():
    # Older Hermes leaves this error failed once its timer retries run out.
    try:
        replay = importlib.import_module('gateway.relay.obligation_replay')
        return getattr(replay, 'RELAY_NOT_CONNECTED', None) == RELAY_DISCONNECTED
    except Exception:
        return False


def _refused(state, error):
    return state == 'abandoned' or (
        state == 'failed' and not (error or '').lower().startswith(WAITING)
        and not (error == RELAY_DISCONNECTED and _relay_reconnect_reclaim())
    )


def _settle(engine, candidate, obligation, now):
    store = engine.store
    _, wid, dedupe, key, ended, delivered = candidate
    obligation_id, state, error = obligation
    if not delivered and state != 'delivered':
        return
    with store.atomic():
        o, session = store.get_occurrence(wid, dedupe), store.get_session(key)
        if (not o or not session or session.platform not in MESSAGING_PLATFORMS
                or o.ended_at != ended or o.delivered != delivered or o.state != 'done'):
            return
        checked = store.get_meta(OBLIGATION+o.id)
        if (checked == 'settled' or (checked and checked != obligation_id)
                or _ambiguous(store, session, o)):
            return
        # Intake increments only when the owner hasn't written since the wake started.
        silent = o.started_at is not None and (session.last_human_at is None or session.last_human_at <= o.started_at)
        if state == 'delivered':
            if not delivered:
                if silent and json.loads(store.get_meta(UNDELIVERED+o.id) or '{}').get('uncounted'):
                    store.cas_session(key, {'unanswered_count': session.unanswered_count},
                                      unanswered_count=session.unanswered_count+1)
                store.connection.execute(
                    "UPDATE occurrences SET delivered=1 WHERE wake_id=? AND dedupe_key=? AND state='done' AND delivered=0",
                    (wid, dedupe))
                store.connection.execute('DELETE FROM meta WHERE key=?', (UNDELIVERED+o.id,))
            store.set_meta(OBLIGATION+o.id, 'settled')
            fallback.original_delivered(store, session.platform, o.id)
        # A refused attempt can retain its hold history without re-entering the held-report queue.
        elif delivered and store.connection.execute(
                """UPDATE occurrences SET delivered=0, held_reason=CASE
                    WHEN held_reason GLOB 'message_held:*' THEN 'attempted:' || substr(held_reason,14) ELSE held_reason END
                    WHERE wake_id=? AND dedupe_key=? AND state='done' AND delivered=1""",
                (wid, dedupe)).rowcount:
            store.set_meta(OBLIGATION+o.id, obligation_id)
            if store.get_meta(STILL_ASKED_PREFIX+o.id): store.set_meta('still_wanted:'+wid, '')  # the question never arrived
            uncounted = bool(silent and session.unanswered_count)
            receipt = {'at': now, 'reason': _reason(state, error), 'uncounted': uncounted}
            wake = store.get_wake(wid)
            target = fallback.queue_refusal(engine, session, wake, o, now)
            if target:
                receipt['fallback'] = target.session_key
                config = json.loads(store.get_meta(fallback.ROUTE + target.platform))
                receipt.update(fallback_at=config['at'], fallback_set_by=config.get('set_by'))
            store.set_meta(UNDELIVERED+o.id, json.dumps(receipt))
            if uncounted:
                store.cas_session(key, {'unanswered_count': session.unanswered_count},
                                  unanswered_count=session.unanswered_count-1)


def fallback_wait(store, occurrence, receipt=None):
    if receipt is None:
        receipt = json.loads(store.get_meta(UNDELIVERED + occurrence.id) or '{}')
    if (key := receipt.get('fallback')) and fallback.is_pending(store, key, occurrence.id):
        return (" The reply waits for the owner's next message in the fallback chat."
                " Urgent wakes and wakes the owner asked for wait too, for now.")
    return ''


def fallback_reason(engine, session, wake):
    """Resolve the fallback's why pointer without exposing the source's wake details."""
    store = engine.store
    config = json.loads(store.get_meta(fallback.ROUTE + session.platform) or '{}')
    if config.get('session_key') != session.session_key:
        return ''
    config, target = fallback.authorized_target(engine, session.platform, clear_revoked=False)
    if target is None or target.session_key != session.session_key:
        return ''
    for o in reversed(store.list_occurrences(wake.id, state='done')):
        receipt = json.loads(store.get_meta(UNDELIVERED + o.id) or '{}')
        if (receipt.get('fallback') == session.session_key and receipt.get('fallback_at') == config['at']
                and receipt.get('fallback_set_by') == config.get('set_by')):
            return (f"{wake.id}: The original chat could not receive this wake ({receipt['reason']})."
                    + fallback_wait(store, o, receipt))
    return ''


def reconcile(engine):
    store, mono = engine.store, engine.clock.monotonic()
    fallback.settle_posts(store)
    if store.backend or mono < engine._next_delivery_check:
        return
    engine._next_delivery_check = mono + 60
    now = engine.clock.now()
    fallback.expire(store, now)
    candidates = _candidates(store, now, engine._delivery_cursor)
    if not candidates:
        return
    engine._delivery_cursor = candidates[-1][0]
    for candidate, rows in zip(candidates, _read_ledger(engine, candidates)):
        if len(rows) != 1:
            continue
        _, state, error = rows[0]
        if state == 'delivered' or _refused(state, error):
            with store.fallback_lock:
                _settle(engine, candidate, rows[0], now)
