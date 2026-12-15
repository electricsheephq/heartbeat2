"""Owner-authorized alternate delivery for a refused gateway wake reply."""
from decimal import Decimal
import hashlib
import json
import re
from types import SimpleNamespace

from .grants import dm_only_refuses, grant_scope, observed_thread, owner_policy, thread_unknown
from .model import Session
from .policy import MESSAGING_PLATFORMS, is_direct_chat
from .store import hermes_call

REPLY_COPY = 'reply_copy:'
PENDING = 'fallback_pending:'
ROUTE = 'fallback:'
HINT = 'To receive refused wake replies elsewhere, use /pulse fallback here in that chat.'
COPY_SECONDS = 86400
CUT = '\n[The rest of this reply was cut.]'


def _read(store, key, default='{}'):
    return json.loads(store.get_meta(key) or default)


def _save(store, key, value):
    if value:
        store.set_meta(key, json.dumps(value))
    else:
        store.connection.execute('DELETE FROM meta WHERE key=?', (key,))


def _message_order(mid, *, slack=False):
    if re.fullmatch(r'[0-9]+(?:\.[0-9]+)?' if slack else r'[0-9]+', mid):
        return Decimal(mid)
    return None


def _seen(store, key, mid, floor=0, *, slack=False):
    order = _message_order(mid, slack=slack)
    if order is not None:
        if order <= max(floor, Decimal(store.get_meta(key) or '0')):
            return True
        store.set_meta(key, mid)
    else:
        stamp = key + ':' + hashlib.sha256(mid.encode()).hexdigest()
        if store.get_meta(stamp):
            return True
        store.set_meta(stamp, '1')
    return False


def _clear(store, platform, config):
    _save(store, PENDING + config['session_key'], None)
    _save(store, ROUTE + platform, None)
    store.connection.execute(
        "DELETE FROM meta WHERE key GLOB 'reply_copy:*' AND json_extract(value,'$.platform')=?", (platform,))


def revoke(store, platform, scope, in_revoked_scope):
    config = _read(store, ROUTE + platform)
    if config.get('scope') == scope:
        _clear(store, platform, config)
    elif config:
        key = PENDING + config['session_key']
        items = _read(store, key, '[]')
        for item in items[:]:
            source = _queued_source(item, store.get_wake(item['wake']))
            if source and in_revoked_scope(source):
                _remove(store, key, items, items.index(item))


def _transport(source):
    return getattr(getattr(source, '_identity', None), 'transport_profile', getattr(source, 'profile', None))


def _direct(platform, chat_type, chat_id, thread):
    # Hermes routes a Telegram private topic to a thread within the same private chat.
    return is_direct_chat(platform, chat_type, chat_id) and (not thread or platform == 'telegram')


def configure(engine, action, source, scope, key, revoked_message, timestamp):
    store = engine.store
    platform = source.platform.value
    if store.backend or platform not in MESSAGING_PLATFORMS:
        return 'Fallback needs a messaging gateway chat.'
    if action == 'fallback' and not callable(getattr(engine.ctx, 'post_message', None)):
        return 'Fallback needs plugin message posting (Hermes v1.0.2 or later).'
    route_key = ROUTE + platform
    old = _read(store, route_key)
    floor_key = 'fallback_off:' + platform
    floor = _read(store, floor_key)
    slack = platform == 'slack'
    mid = source.message_id
    slack_order = _message_order(mid, slack=True) if slack else None
    if slack_order is not None and 'slack_ts' in floor:
        predates_off = slack_order <= Decimal(floor['slack_ts'])
    else:
        predates_off = timestamp is not None and timestamp < floor.get('at', timestamp)
    if predates_off or _seen(store, 'fallback_message:' + scope, mid, revoked_message, slack=slack):
        return 'This command has already been handled or predates the last revoke. Send a new /pulse command.'
    off = action == 'fallback off'
    if off and old and old['session_key'] != key:
        return 'Use /pulse fallback off here in the current fallback chat.'
    direct = _direct(platform, source.chat_type, source.chat_id, source.thread_id)
    setter, transport = source.user_id, _transport(source)
    changed = (not old or old['session_key'] != key or old['one_to_one'] != direct
               or old.get('set_by') != setter or old.get('transport') != transport)
    if old and (off or changed):
        _clear(store, platform, old)
    if off:
        if timestamp is not None:
            floor['at'] = timestamp
        if slack_order is not None:
            floor['slack_ts'] = mid
        _save(store, floor_key, floor)
        return 'Fallback: off here.'
    thread = observed_thread(platform, source.chat_type, source.thread_id)
    store.upsert_session(Session(key, platform, source.chat_type, source.chat_id, thread_id=thread))
    if scope != key:
        store.backfill_grant_threads(scope, key, thread)
    if changed:
        _save(store, route_key, dict(scope=scope, session_key=key, one_to_one=direct,
                                    set_by=setter, transport=transport, at=engine.clock.now()))
    return 'Fallback: on here. ' + ('This chat can receive wake replies.' if direct else 'This chat receives notices only.')


def _runner(engine):
    injector = getattr(engine.ctx._manager, '_gateway_message_injector', None)
    return injector[0] if injector else None


def _origin(engine, session):
    runner = _runner(engine)
    sessions = getattr(runner, 'session_store', None)
    entry = sessions.lookup_by_session_key(session.session_key) if sessions is not None else None
    source = runner._restored_source(entry) if entry is not None else None
    if source and (source.platform.value, source.chat_type, source.chat_id) == (
            session.platform, session.chat_type, session.chat_id):
        if thread_unknown(session.thread_id) or (source.thread_id or '') == (session.thread_id or ''):
            return source
    return None


def _same_sender(config, origin):
    return bool(origin and config.get('set_by') and origin.user_id == config['set_by'])


def capture(engine, session, occurrence, text, now):
    store = engine.store
    if not text.strip() or store.backend or session.platform not in MESSAGING_PLATFORMS:
        return
    config = _read(store, ROUTE + session.platform)
    if config.get('one_to_one') and is_direct_chat(session.platform, session.chat_type, session.chat_id):
        origin = _origin(engine, session)
        if _same_sender(config, origin) and not origin.thread_id:
            _save(store, REPLY_COPY + occurrence.id, dict(text=text, at=now, platform=session.platform,
                                                        set_by=config['set_by']))


def forget(store, occurrence_id):
    key = REPLY_COPY + occurrence_id
    if store.get_meta(key) is not None:
        _save(store, key, None)


def expire(store, now):
    with store.atomic():
        store.connection.execute(
            "DELETE FROM meta WHERE key GLOB 'reply_copy:*' AND json_extract(value,'$.at')<=?", (now - COPY_SECONDS,))
        store.connection.execute("""DELETE FROM meta WHERE key GLOB 'fallback_hint:*'
            AND NOT EXISTS (SELECT 1 FROM sessions WHERE session_key=substr(meta.key,15))""")


def _target(store, policy, config, platform):
    target = store.get_session(config['session_key']) if config else None
    if target and target.platform == platform:
        if target.chat_type == 'dm' and config['scope'] == target.session_key:
            return target
        scope = grant_scope(target)
        if scope and scope == config['scope'] and not dm_only_refuses(store, policy, target, require_grant=True):
            return target
    return None


def _policy_config(gateway, transport):
    config = getattr(gateway, 'config', None)
    if getattr(config, 'multiplex_profiles', False):
        primary = getattr(gateway, '_primary_profile_name', None) or 'default'
        if transport and transport != primary:
            return (getattr(gateway, '_profile_configs', None) or {}).get(transport)
    return config


def authorized_target(engine, platform, *, gateway=None, source=None, clear_revoked=True):
    """Recheck the setter against the receiving bot's live policy before posting or looking up a refusal."""
    store = engine.store
    config = _read(store, ROUTE + platform)
    target = _target(store, engine.policy, config, platform)
    if not target:
        return config, None
    try:
        if source is None:
            from gateway.config import Platform
            gateway = _runner(engine)
            transport = config.get('transport')
            homes = getattr(gateway, '_served_profile_homes', None) or {}
            source = SimpleNamespace(platform=Platform(platform), chat_type=target.chat_type,
                                     profile=transport, _authorization_profile_home=homes.get(transport))
        transport = _transport(source)
        policy_config = _policy_config(gateway, transport)
        if policy_config is None or transport != config.get('transport'):
            return config, None
        policy = owner_policy(gateway, source)
        # A profile can leave the cache while Hermes resolves its policy and return a denial.
        if _policy_config(gateway, transport) is not policy_config:
            return config, None
        if config.get('set_by') and policy.enabled and policy.is_admin(config['set_by']):
            return config, target
    except Exception:
        return config, None  # Temporarily unavailable policy cannot authorize a send.
    if clear_revoked:
        with store.atomic():
            _clear(store, platform, config)
    return config, None


def _notice(origin, wake):
    name = getattr(origin, 'chat_name', None) or 'another chat'
    chat = ' '.join(name.split())[:100] or 'another chat'
    title = ' '.join((wake.title or 'Wake').split())[:100] or 'Wake'
    return f"A wake from {chat} couldn't be delivered there: {title}. /pulse why {wake.id}"


def hint(store, session, wake_id=None):
    key = 'fallback_hint:' + session.session_key
    if not store.get_meta(key):
        return ''
    surface = 'status' if wake_id is None else 'why'
    with store.atomic():
        first = store.get_meta(key)
        record = json.loads(first) if first and first.startswith('{') else {'wake': first, 'shown': []}
        if record['wake'] and surface not in record['shown'] and (wake_id is None or record['wake'] == wake_id):
            record['shown'].append(surface)
            _save(store, key, record)
            return HINT
    return ''


def queue_refusal(engine, source, wake, occurrence, now):
    store = engine.store
    config = _read(store, ROUTE + source.platform)
    target = _target(store, engine.policy, config, source.platform)
    origin = _origin(engine, source) if target else None
    same_sender = _same_sender(config, origin)
    thread = origin.thread_id if origin else source.thread_id
    if (not target or target.session_key == source.session_key or target.chat_id == source.chat_id and (
            (target.thread_id or '') == (thread or '') or not origin and thread_unknown(thread))
            or source.chat_type == 'dm' and not same_sender
            or dm_only_refuses(store, engine.policy, source)):
        stamp = 'fallback_hint:' + source.session_key
        if not store.get_meta(stamp):
            store.set_meta(stamp, wake.id)
        forget(store, occurrence.id)
        return None
    if not config['one_to_one'] or not same_sender or thread or source.chat_type != 'dm':
        forget(store, occurrence.id)
    key = PENDING + target.session_key
    items = _read(store, key, '[]')
    items.append(dict(occ=occurrence.id, wake=wake.id, notice=_notice(origin, wake), next=0, at=now,
                      source=dict(platform=source.platform, chat_type=source.chat_type, chat_id=source.chat_id,
                                  thread_id=source.thread_id)))
    if len(items) > 5:
        dropped = items.pop(0)
        forget(store, dropped['occ'])
        older = dropped.get('overflow') if not dropped['next'] else None
        _carry_overflow(store, items, dict(count=1 + (older['count'] if older else 0), wake=dropped['wake']))
    _save(store, key, items)
    return target


def original_delivered(store, platform, occurrence_id):
    forget(store, occurrence_id)
    config = _read(store, ROUTE + platform)
    if config:
        key = PENDING + config['session_key']
        items = _read(store, key, '[]')
        for index, item in enumerate(items):
            if item['occ'] == occurrence_id:
                _remove(store, key, items, index)
                break


def _queued_source(item, wake):
    # Older queue items have only the wake's armed route.
    return Session('', **item['source']) if 'source' in item else wake


def _carry_overflow(store, items, overflow):
    # Adding a prefix to an item already posting would change its part boundaries.
    for item in items:
        if not item['next'] and item['occ'] not in store.fallback_posts:
            if 'overflow' in item:
                item['overflow']['count'] += overflow['count']
            else:
                item['overflow'] = overflow
            break


def _remove(store, key, items, index):
    item = items.pop(index)
    forget(store, item['occ'])
    if 'overflow' in item and not item['next']:
        _carry_overflow(store, items[index:], item['overflow'])
    _save(store, key, items)


def is_pending(store, key, occurrence_id):
    return any(item['occ'] == occurrence_id for item in _read(store, PENDING + key, '[]'))


def _body(engine, config, target, item):
    if config['one_to_one'] and _direct(target.platform, target.chat_type, target.chat_id, target.thread_id):
        copy = _read(engine.store, REPLY_COPY + item['occ'])
        if copy.get('set_by') == config['set_by'] and engine.clock.now() < copy['at'] + COPY_SECONDS:
            return copy['text']
    return ''


def observe_owner(store, key, platform, event, gateway):
    """Match the next model hook to an actual, authorized owner message."""
    if store.backend or platform not in MESSAGING_PLATFORMS or not key or not store.get_meta(PENDING + key):
        return None
    source = event.source
    mid = getattr(event, 'message_id', None)
    sender = getattr(event, 'user_id', None)
    if sender is None:
        sender = getattr(source, 'user_id', None)
    if (not mid or not sender or gateway is None or getattr(source, 'internal', False)
            or getattr(getattr(event, 'raw_message', None), 'sender_chat', None) is not None):
        return None
    return str(mid), str(sender), store.clock.now(), gateway, source


def _parts(text, platform, prefix=''):
    # Telegram's MarkdownV2 escaping and UTF-16 encoding each cost at most two units per character.
    limit = 2000 if platform in {'discord', 'telegram'} else 3000
    if len(prefix) + len(text) <= limit:
        return [prefix + text]
    parts = []
    for _ in range(8):
        end = limit - 6 - (len(prefix) if not parts else 0)
        if end >= len(text):
            parts.append(text)
            break
        if len(parts) == 7:
            end -= len(CUT)
            parts.append(text[:end] + CUT)
            break
        start = max(0, end - 500)
        split = text.rfind('\n', start, end)
        if split == -1:
            split = text.rfind(' ', start, end)
        end = split + 1 if split != -1 else end
        parts.append(text[:end])
        text = text[end:]
    numbered = [f'({i}/{len(parts)}) {part}' for i, part in enumerate(parts, 1)]
    numbered[0] = prefix + numbered[0]
    return numbered


def _finish_post(store, key, items, occurrence_id, index, final, ok):
    item = next((item for item in items if item['occ'] == occurrence_id), None)
    with store.atomic():
        slot = store.fallback_post_slots.get(occurrence_id)
        if ok and slot is not None:
            store.add_fallback_message(*slot)
        if ok and item is not None:
            if final:
                item.pop('overflow', None)
                _remove(store, key, items, items.index(item))
            else:
                item['counted'] = True
                if index == 'overflow':  # A pre-reload standalone post may still be awaiting acknowledgment.
                    item.pop('overflow', None)
                else:
                    item['next'] = index + 1
                _save(store, key, items)
        store.fallback_post_slots.pop(occurrence_id, None)
        store.fallback_posts.pop(occurrence_id, None)


def _settle_posts(store):
    for occurrence_id, (key, index, final, handle) in list(store.fallback_posts.items()):
        if not handle.pending:
            items = _read(store, key, '[]')
            _finish_post(store, key, items, occurrence_id, index, final, handle.ok)


def settle_posts(store):
    """Commit a late Hermes acknowledgment without waiting for another owner message."""
    if not store.fallback_posts or not store.fallback_lock.acquire(blocking=False):
        return
    try:
        _settle_posts(store)
    finally:
        store.fallback_lock.release()


def _post_part(engine, key, items, item, index, post, text, *, final=False):
    store = engine.store
    occurrence_id = item['occ']
    if occurrence_id in store.fallback_posts:
        return False
    if not item.get('counted'):
        with store.thread_lock:
            if engine.daily(key)['delivered'] >= engine.policy.max_messages_per_day:
                return False
            store.fallback_post_slots[occurrence_id] = (key, engine.policy.resolved_timezone())
    try:
        handle = hermes_call('post')(post)(text)
    except Exception:
        _finish_post(store, PENDING + key, items, occurrence_id, index, final, False)
        raise
    if getattr(handle, 'pending', False):
        # A timed-out Hermes post can still complete on the gateway loop.
        store.fallback_posts[occurrence_id] = (PENDING + key, index, final, handle)
        return False
    _finish_post(store, PENDING + key, items, occurrence_id, index, final, handle.ok)
    return handle.ok


def post_pending(engine, identity, proof, row):
    from .commands import quiet_until
    from .tool import session_env

    store = engine.store
    key = identity.session_key
    mid, sender, at, gateway, source = proof
    if (str(row.get('platform_message_id', '')) != mid or row.get('role') != 'user' or row.get('display_kind')
            or session_env('HERMES_SESSION_KEY') != identity.session_key
            or session_env('HERMES_SESSION_PLATFORM') != identity.platform
            or session_env('HERMES_SESSION_CHAT_TYPE') != identity.chat_type
            or session_env('HERMES_SESSION_CHAT_ID') != identity.chat_id
            or session_env('HERMES_SESSION_THREAD_ID') != (identity.thread_id or '')
            or (session_env('HERMES_SESSION_ACTOR_ID') or session_env('HERMES_SESSION_USER_ID')) != sender):
        return
    post = getattr(engine.ctx, 'post_message', None)
    if not callable(post):
        return
    with store.fallback_lock:
        _settle_posts(store)
        config, target = authorized_target(engine, identity.platform, gateway=gateway, source=source)
        if (not target or config['set_by'] != sender or target.session_key != identity.session_key
                or not engine.session_can_receive(target)):
            return
        items = _read(store, PENDING + key, '[]')
        if not items or items[0]['at'] > at:
            return
        with store.atomic():
            if _seen(store, 'fallback_post_message:' + target.session_key, mid):
                return
        for item in items[:]:
            if item['at'] > at:
                break
            wake = store.get_wake(item['wake'])
            source_route = _queued_source(item, wake)
            if source_route is None or dm_only_refuses(store, engine.policy, source_route):
                with store.atomic():
                    _remove(store, PENDING + key, items, items.index(item))
                continue
            if quiet_until(engine, key, urgent=bool(wake and wake.urgent)) is not None:
                continue
            body = _body(engine, config, target, item)
            overflow = item.get('overflow')
            prefix = ''
            if overflow:
                # No wake pointer: the skipped items' sources may have been revoked since (#346 review).
                prefix = f"Older fallback replies skipped ({overflow['count']}).\n"
            parts = _parts(body, target.platform, prefix) if body else [("" if item['next'] else prefix) + item['notice']]
            start = item['next'] if body else 0
            for index in range(start, len(parts)):
                if not _post_part(engine, key, items, item, index, post, parts[index], final=index == len(parts) - 1):
                    return
