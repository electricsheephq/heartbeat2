"""Model-only bridge context and tool operations."""
import re

from .grants import private_chat
from .own_time_file import read_note_file, stat_workspace_path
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


def hook_context_limit():
    try:
        try: from agent.hook_output_spill import get_spill_config  # Hermes v0.23.6+
        except ImportError: from tools.hook_output_spill import get_spill_config
        config = hermes_call('config')(get_spill_config)()
        return config['max_chars'] if config['enabled'] else None
    except Exception:
        return 10_000


def bridge_context(engine, *, session_key, first_span=None):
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
    if shelf:
        lines.append('Shelf (newest first):\n' + '\n'.join('- ' + title for title in shelf))
    cards = store.postcards_text(session_key=session_key)
    if cards:
        lines.append(f'Pending tucked cards ({len(cards)}):')
        lines.extend('- ' + card['text'] for card in cards)
    context = '\n'.join(lines)
    if not context:
        return None
    limit = hook_context_limit()
    if limit is not None and len(context) > limit:
        return None
    if thread and (shelve or recent >= 3):
        store.bridge_record_questions(thread['id'], shelve=shelve, still=recent >= 3)
    return {'context': context}


def _import_postcards(engine, args, session_key):
    path, split = args.get('path'), args.get('split')
    state = args.get('state', 'archived')
    if (not isinstance(path, str) or not path.strip() or split not in ('rule', 'heading', 'paragraph')
            or state not in ('archived', 'tucked')):
        return {'error': 'invalid_import'}
    text, reason = hermes_call('postcard_import')(read_note_file)(path, engine.ctx._manager, limit=64 * 1024)
    if text is None:
        return {'error': 'import_file', 'detail': reason}
    cards, current = [], []
    for line in text.splitlines():
        heading = split == 'heading' and line.startswith('## ')
        separator = (split == 'rule' and line == '---') or (split == 'paragraph' and not line.strip())
        if heading or separator:
            cards.append('\n'.join(current).strip())
            current = []
        if not separator:
            current.append(line)
    cards.append('\n'.join(current).strip())
    cards = [card for card in cards if card]
    if not cards:
        return {'error': 'import_file', 'detail': 'file contains no cards'}
    if too_long := [i for i, card in enumerate(cards, 1) if len(card) > 1000]:
        return {'error': 'import_card_length', 'cards': too_long}
    if len(cards) > 200:
        return {'error': 'import_card_count'}
    return engine.store.postcard_insert(session_key, cards, state=state, source='import')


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
    if op == 'tuck':
        text = args.get('text')
        if not isinstance(text, str) or not text.strip() or len(text) > 1000:
            return {'error': 'invalid_postcard_text'}
        return store.postcard_insert(session.session_key, [text], state='tucked', source='own_time')
    if op == 'withdraw':
        card_id = args.get('id')
        if not isinstance(card_id, str) or not re.fullmatch(r'pc_[0-9a-f]{8}', card_id):
            return {'error': 'postcard_id_required'}
        if not store.postcard_withdraw(card_id):
            return {'error': 'unknown_postcard'}
        return {'ok': True, 'id': card_id, 'state': 'withdrawn'}
    if op == 'import':
        return _import_postcards(engine, args, session.session_key)
    if op == 'list':
        before = args.get('before')
        if before is not None and (not isinstance(before, str) or not re.fullmatch(r'pc_[0-9a-f]{8}', before)):
            return {'error': 'postcard_id_required'}
        return {'ok': True, 'threads': store.bridge_threads_text(),
                'tucked': store.postcards_text(session_key=session.session_key),
                'postcards': store.postcards_text(archive=True, before=before)}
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
