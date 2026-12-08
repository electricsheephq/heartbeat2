"""Model-only bridge context and tool operations."""
import re

from .grants import private_chat
from .own_time_file import stat_workspace_path
from .policy import LOCAL_SURFACES
from .store import hermes_call

WEEK_S = 7 * 86400
_SCHEME = re.compile(r'^[a-zA-Z][a-zA-Z\d+.-]*:')


def _pointer_label(pointer, engine):
    if _SCHEME.match(pointer) or (not pointer.startswith('~') and '/' not in pointer):
        return pointer
    playbox = [path.strip() for path in engine.policy.own_time_playbox.split(',') if path.strip()]
    result, reason = hermes_call('bridge_pointer')(stat_workspace_path)(
        pointer, engine.ctx._manager, playbox=playbox)
    if result == 'missing':
        return pointer + " (missing: it isn't there now; say so and pick up from where you stopped)"
    if result == 'not_checked':
        return f'{pointer} (not checked: {reason})'
    return pointer + ' (found)'


def bridge_context(engine, *, first_span=None):
    store = engine.store
    thread, shelf = store.bridge_threads_text(context=True)
    lines = []
    if thread:
        title = thread['title']
        lines.append('Active thread: ' + title)
        if thread['pointer']:
            lines.append('Pointer: ' + _pointer_label(thread['pointer'], engine))
        lines.append('Where you stopped: ' + thread['stopped_at'])
        shelve = thread['untouched_turns'] >= 3 and thread['asked_shelve_at'] is None
        if shelve:
            lines.append(f"You haven't touched '{title}' in 3 own-time turns: shelve or switch?")
        recent = 0
        if first_span and thread['asked_still_at'] is None:
            now = engine.clock.now()
            recent = store.span_thread_history(thread['id'], now - WEEK_S, now, first_span)
        if recent >= 3:
            lines.append(f"Your last {recent} spans all went to '{title}': still this one?")
        if shelve or recent >= 3:
            store.bridge_record_questions(thread['id'], shelve=shelve, still=recent >= 3)
    if shelf:
        lines.append('Shelf (newest first):\n' + '\n'.join('- ' + title for title in shelf))
    return {'context': '\n'.join(lines)} if lines else None


def bridge_op(engine, args, session, flight, session_id):
    intake, store = engine.intake, engine.store
    if session.platform in LOCAL_SURFACES:
        return {'error': 'private_chat_only'}
    turn = intake.turns.get(session_id)
    if (not turn or flight is None or flight.invalid or flight.session_id != session_id
            or flight.turn_id != turn or intake.bindings.get(session_id) != session.session_key
            or flight.session_key != session.session_key):
        return {'error': 'own_time_only'}
    wake = store.get_wake(flight.wake_id)
    if wake is None or wake.session_key != session.session_key or not wake.trigger_json.get('own_time'):
        return {'error': 'own_time_only'}
    if not private_chat(store, session):
        return {'error': 'private_chat_only'}
    op = args.get('op')
    if op in ('tuck', 'withdraw', 'import'):
        return {'error': 'not_yet'}
    if op == 'list':
        return {'ok': True, 'threads': store.bridge_threads_text()}
    if op == 'set':
        title, pointer, stopped_at = args.get('title'), args.get('pointer'), args.get('stopped_at')
        if (not isinstance(title, str) or not title.strip() or len(title) > 80
                or pointer is not None and (not isinstance(pointer, str) or len(pointer) > 300)
                or not isinstance(stopped_at, str) or len(stopped_at) > 2000):
            return {'error': 'invalid_bridge_text', 'detail': 'Use a title (1–80), optional pointer (up to 300), and stopped_at (up to 2000).'}
        thread_id = store.bridge_set(title, pointer, stopped_at)
        # A flight can have started before this bridge code was loaded.
        vars(flight).setdefault('bridge_touches', set()).add(thread_id)
        return {'ok': True, 'id': thread_id, 'state': 'active'}
    if op in ('shelve', 'switch', 'done'):
        thread_id = args.get('id')
        if op != 'shelve' and (not isinstance(thread_id, str) or not re.fullmatch(r't_[0-9a-f]{8}', thread_id)):
            return {'error': 'bridge_thread_required'}
        result = store.bridge_change_state(op, thread_id)
        if result is None:
            return {'error': 'no_active_thread' if op == 'shelve' else 'unknown_thread'}
        thread_id, state = result
        return {'ok': True, 'id': thread_id, 'state': state}
    return {'error': 'unknown_bridge_op'}
