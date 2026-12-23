"""Telegram slash-command provenance and per-destination grant policy."""
import asyncio
from contextvars import ContextVar
from copy import copy
from dataclasses import dataclass
import re
import uuid
import weakref

from .model import Wake, Session

TELEGRAM_GROUP_TYPES = frozenset({'group', 'forum', 'supergroup'})
GROUP_ALONE = 'alone'  # The owner said nobody else is in this group.
UNGRANTED = 'HeartBeat is off in this chat. The owner can allow it here with /pulse allow here.'
TOOL_HINT = 'Ask the owner to type /pulse allow here in this chat.'
GROUP_ONLY = 'Use this in the group or topic you want to allow.'
PRIVATE_CHAT_ONLY = 'Private marking works in a Telegram group or topic, or in a messaging DM.'
OWNER_ONLY = 'Only the owner can allow HeartBeat here.'
NOT_CHECKED = "I couldn't check who sent this, so nothing changed. If I'm in the middle of a reply, send it again once I'm done."
ADMIN_LIST_HINT = OWNER_ONLY + " In Hermes, add the owner's Telegram id to group_allow_admin_from."
UNKNOWN_THREAD = 'none-observed'
PRIVATE_ACTIONS = {'private', 'private alone', 'private off'}
FALLBACK_ACTIONS = {'fallback', 'fallback off'}
DM_ACTIONS = PRIVATE_ACTIONS | FALLBACK_ACTIONS
PRIVATE_GROUP_UNSUPPORTED = 'Private marking in a group or topic needs Hermes v1.0.2 or later.'
PRIVATE_CLOSED = ('HeartBeat 2.0: private mode was turned off in this chat, because someone other than the owner wrote here or '
                  'the sender could not be checked. The owner can turn it on again with /pulse private here alone, if nobody else is in the group.')
PRIVATE_BEST_EFFORT = ('HeartBeat turns private mode off if it sees someone else write here, but it doesn\'t see every message, '
                       'so don\'t rely on that.')
PRIVATE_GROUP_CONFIRM = ('Nothing changed. In a group or topic, anyone in the group may see what the agent says about its private thread '
                         'and postcards, and HeartBeat can\'t see who reads it. If you are the only other person in this group, '
                         'send /pulse private here alone. ' + PRIVATE_BEST_EFFORT)
PRIVATE_LOCAL_UNSUPPORTED = ("private_local_unsupported: Local app chats can't be marked private yet: "
                             "Hermes doesn't tell plugins who sent a local command (#319)")
_COMMAND = re.compile(r'^/pulse(?:@([a-z0-9_]+))?\s+(?:(allow|revoke|(?:private|fallback)(?:\s+off)?)\s+here|(private)\s+here\s+alone)\s*$', re.I)
_invocation = ContextVar('heartbeat2_grant_invocation', default=None)


def grant_scope(route):
    """Make a grant key suffix from a normalized Hermes source or stored route."""
    platform = getattr(route.platform, 'value', route.platform)
    if platform != 'telegram' or route.chat_type not in TELEGRAM_GROUP_TYPES or not route.chat_id:
        return None
    thread = route.thread_id
    if (thread is None and isinstance(route, (Session, Wake))) or thread == UNKNOWN_THREAD:
        return None
    return f'telegram:{route.chat_id}:{thread or "-"}'


def thread_unknown(thread_id):
    return thread_id in (None, UNKNOWN_THREAD)


def dm_only_refuses(store, policy, session, *, require_grant=False):
    if not (policy.dm_only or require_grant) or session.chat_type == 'dm':
        return False
    scope = grant_scope(session)
    return store is None or scope is None or store.get_meta('grant:' + scope) is None


def armed_thread(session):
    return UNKNOWN_THREAD if session.thread_id is None else session.thread_id


def observed_thread(platform, chat_type, thread):
    if thread:
        return str(thread)
    if platform == 'telegram' and chat_type in TELEGRAM_GROUP_TYPES:
        return ''
    return None


def destination_changed(policy, wake, session):
    """Compare known destinations when the session needs a grant to deliver."""
    if not policy.dm_only or session.chat_type == 'dm':
        return False
    if thread_unknown(wake.thread_id) or thread_unknown(session.thread_id):
        return False
    return (wake.platform, wake.chat_id, wake.thread_id) != (session.platform, session.chat_id, session.thread_id)


def event_route_refuses(kind, session):
    """Chat-only edit/reaction payloads can serve only a shared unthreaded group."""
    if kind not in {'message_edited', 'reaction'} or session.platform != 'telegram':
        return False
    if session.chat_type not in TELEGRAM_GROUP_TYPES:
        return False
    return session.thread_id != '' or not session.session_key.endswith(f':telegram:group:{session.chat_id}')


def command_words(action):
    return 'private here alone' if action == 'private alone' else f'{action} here'


def requested_action(args):
    proof = _invocation.get()
    if proof and proof.args == args:
        return proof.action
    words = ' '.join((args or '').lower().split())
    return next((action for action in DM_ACTIONS | {'allow', 'revoke'} if command_words(action) == words), None)


@dataclass(frozen=True)
class Invocation:
    task: weakref.ReferenceType[asyncio.Task]
    profile: object
    action: str
    args: str
    source: object
    gateway: object
    timestamp: float | None = None


def capture_invocation(profile, event, gateway):
    """The sync ingress hook runs in the task that dispatches the slash command."""
    _invocation.set(None)
    source = getattr(event, 'source', None)
    raw = getattr(event, 'raw_message', None)
    if source is None or getattr(event, 'internal', False) or not getattr(event, 'allow_gateway_control', False):
        return None
    # Defense in depth: Hermes puts the internal flag on MessageEvent, not SessionSource.
    if getattr(source, 'internal', False):
        return None
    platform = getattr(source.platform, 'value', '')
    telegram = platform == 'telegram'
    dm = source.chat_type == 'dm'
    text = getattr(raw, 'text', None) if telegram and not dm else getattr(raw, 'text', None) or event.text
    match = _COMMAND.fullmatch(text or '')
    if not match:
        return None
    suffix, action, alone = match.groups()
    action = 'private alone' if alone else ' '.join(action.lower().split())
    if dm and action in DM_ACTIONS:
        from .policy import MESSAGING_PLATFORMS
        if platform not in MESSAGING_PLATFORMS or (suffix and not telegram):
            return None
    elif not telegram or getattr(getattr(event, 'message_type', None), 'value', None) != 'command':
        return None
    try:
        task = asyncio.current_task()
    except RuntimeError:
        return None
    if task is None:
        return None
    first, *rest = command_words(action).split()
    glued = suffix and event.text.lower().split() == [f'/pulse{first}', *rest]
    if event.get_command() != 'pulse' and not glued:
        return None
    if suffix:
        receiver = gateway._intake_adapter_for(source)
        if receiver is None or receiver._current_bot_username().lower() != suffix.lower():
            return {'action': 'skip', 'reason': 'pulse_addressed_elsewhere'}
    args = command_words(action)
    if grant_scope(source) or (dm and action in DM_ACTIONS):
        # A task may process an internal event after a human event skipped
        # dispatch. Match the rewritten args as well as the bound route so that
        # a later event sharing the task and message ID cannot use its proof.
        args += ' ' + uuid.uuid4().hex
        date = getattr(event, 'timestamp', None)
        timestamp = date.timestamp() if action in FALLBACK_ACTIONS and date is not None else None
        _invocation.set(Invocation(weakref.ref(task), profile, action, args, source, gateway, timestamp))
    # This also restores the space older adapters removed with an own-bot suffix.
    return {'action': 'rewrite', 'text': f'/pulse {args}'}


def take_invocation(profile, args):
    proof = _invocation.get()
    _invocation.set(None)
    if proof and proof.task() is asyncio.current_task() and proof.profile == profile and proof.args == args:
        return proof
    return None


def authorize(action, proof, live_source, env):
    """Return a refusal or the proven source and numeric Telegram message id."""
    platform = env('HERMES_SESSION_PLATFORM')
    chat_type = env('HERMES_SESSION_CHAT_TYPE')
    dm = chat_type == 'dm' and action in DM_ACTIONS
    if not dm and (platform != 'telegram' or chat_type not in TELEGRAM_GROUP_TYPES):
        return (PRIVATE_CHAT_ONLY if action in PRIVATE_ACTIONS else GROUP_ONLY), None
    if proof is None:  # Hermes skips pre_gateway_dispatch for a command sent during the owner's own turn
        return NOT_CHECKED, None
    if proof.action != action:
        return OWNER_ONLY, None
    source = proof.source
    # Defense in depth for sources that might carry an event-level flag.
    if getattr(live_source, 'internal', False):
        return OWNER_ONLY, None
    sender = env('HERMES_SESSION_ACTOR_ID') or env('HERMES_SESSION_USER_ID')
    mid = env('HERMES_SESSION_MESSAGE_ID')
    bound = (platform, env('HERMES_SESSION_CHAT_ID'), chat_type, env('HERMES_SESSION_THREAD_ID'), sender, mid)
    for candidate in (source, live_source) if live_source is not None else (source,):
        actual = (candidate.platform.value, candidate.chat_id, candidate.chat_type,
                  candidate.thread_id or '', candidate.user_id, candidate.message_id or '')
        if actual != bound or candidate.is_bot:
            return OWNER_ONLY, None
    numeric = mid.isascii() and mid.isdecimal()
    telegram_message_id = platform == 'telegram' and numeric
    if not sender or not source.chat_id or (not dm and
            (not telegram_message_id or grant_scope(source) is None)) or (action in FALLBACK_ACTIONS and
            (not mid or platform == 'telegram' and not numeric)):
        return OWNER_ONLY, None
    policy = owner_policy(proof.gateway, source)
    if not policy.enabled:
        return (OWNER_ONLY if dm else ADMIN_LIST_HINT), None
    if not policy.is_admin(sender):
        return OWNER_ONLY, None
    return None, (source, int(mid) if telegram_message_id or numeric and action in FALLBACK_ACTIONS else None)


def owner_policy(gateway, source):
    from gateway.slash_access import policy_for_runner_source
    policy = policy_for_runner_source(gateway, source)
    if source.chat_type == 'dm' and not policy.enabled:
        # Preserve the source's pinned transport identity under multiplexing. Select only
        # the same platform's group policy, leaving the dispatched route untouched.
        group = copy(source)
        group.chat_type = 'group'
        policy = policy_for_runner_source(gateway, group)
    return policy


def groups_keep_senders_apart():
    """Older Hermes merges two members' messages into one turn before any plugin sees them (#330)."""
    try:
        from gateway.platforms.event import shared_sender_suffix  # noqa: F401
    except Exception:
        return False
    return True


def close_private_group(store, gateway, event):
    """Turn private mode off in a group when someone who may not mark it is seen writing there (#330).

    Best effort: Hermes drops, buffers and queues some group messages before a plugin sees them, so the owner's own
    word that nobody else is in the group is what makes it private. Any doubt counts as someone else.
    """
    source = getattr(event, 'source', None)
    # Every message a person sends has an id; a turn Hermes starts itself may have neither an id nor a sender.
    if source is None or not getattr(event, 'message_id', None) or not hasattr(source, 'thread_id'): return None
    # Telegram sends anonymous admins and channel senders as bot accounts; sender_chat tells them from real bots.
    hidden = getattr(getattr(event, 'raw_message', None), 'sender_chat', None) is not None
    if getattr(source, 'is_bot', False) and not hidden: return None
    scope = grant_scope(source)
    if scope is None: return None
    # With observed groups Hermes keeps the sender only on the event. An empty one means it merged two senders.
    sender = getattr(event, 'user_id', None)
    if sender is None: sender = getattr(source, 'user_id', None)
    try:
        from gateway.slash_access import policy_for_runner_source
        policy = policy_for_runner_source(gateway, source)
        if sender and not hidden and policy.enabled and policy.is_admin(sender): return None
    except Exception:
        pass
    store.private_closing.add(scope)  # First, so it holds even if the read or the write below fails.
    if store.get_meta('private_chat:' + scope) != GROUP_ALONE:
        store.private_closing.discard(scope)
        return None
    with store.atomic():
        store.set_meta('private_chat:' + scope, '0')
        store.set_meta('private_closed:' + scope, '1')
    store.private_closing.discard(scope)
    return scope


def private_chat(store, session):
    from .policy import MESSAGING_PLATFORMS

    if session is None or session.platform not in MESSAGING_PLATFORMS:
        return False
    scope = session.session_key
    if session.platform == 'telegram' and session.chat_type in TELEGRAM_GROUP_TYPES:
        # A mark from 0.6.0 or 0.6.1 ('1') was made without the owner's word that nobody else is in the group.
        scope = grant_scope(session)
        return bool(scope and scope not in store.private_closing and groups_keep_senders_apart()
                    and store.get_meta('private_chat:' + scope) == GROUP_ALONE)
    return bool(scope and store.get_meta('private_chat:' + scope) == '1')


def private_status(store, session):
    """The /pulse status line about private mode, or ''."""
    scope = grant_scope(session)
    if private_chat(store, session):
        return 'private: on (set by the owner)' + ('; only safe while nobody else is in this group' if scope else '')
    if scope and (scope in store.private_closing or store.get_meta('private_closed:' + scope)):
        return ('private: off (someone else wrote here, or the sender could not be checked; '
                '/pulse private here alone turns it on again, if nobody else is in the group)')
    if scope and store.get_meta('private_chat:' + scope) == '1':
        return 'private: off (marked before groups needed /pulse private here alone)'
    return ''
