"""Telegram slash-command provenance and per-destination grant policy."""
import asyncio
from contextvars import ContextVar
from dataclasses import dataclass
import re
import uuid
import weakref

from .model import Wake, Session

TELEGRAM_GROUP_TYPES = frozenset({'group', 'forum', 'supergroup'})
UNGRANTED = 'HeartBeat is off in this chat. The owner can allow it here with /pulse allow here.'
TOOL_HINT = 'Ask the owner to type /pulse allow here in this chat.'
GROUP_ONLY = 'Use this in the group or topic you want to allow.'
OWNER_ONLY = 'Only the owner can allow HeartBeat here.'
ADMIN_LIST_HINT = OWNER_ONLY + " In Hermes, add the owner's Telegram id to group_allow_admin_from."
UNKNOWN_THREAD = 'none-observed'
_COMMAND = re.compile(r'^/pulse(?:@([a-z0-9_]+))?\s+(allow|revoke)\s+here\s*$', re.I)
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


def dm_only_refuses(store, policy, session):
    if not policy.dm_only or session.chat_type == 'dm':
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


def requested_action(args):
    proof = _invocation.get()
    if proof and proof.args == args:
        return proof.action
    words = (args or '').lower().split()
    return words[0] if words in (['allow', 'here'], ['revoke', 'here']) else None


@dataclass(frozen=True)
class Invocation:
    task: weakref.ReferenceType[asyncio.Task]
    profile: object
    action: str
    args: str
    source: object
    gateway: object


def capture_invocation(profile, event, gateway):
    """The sync ingress hook runs in the task that dispatches the slash command."""
    _invocation.set(None)
    source = getattr(event, 'source', None)
    raw = getattr(event, 'raw_message', None)
    if source is None or getattr(source.platform, 'value', '') != 'telegram':
        return None
    match = _COMMAND.fullmatch(getattr(raw, 'text', None) or '')
    if not match or getattr(getattr(event, 'message_type', None), 'value', None) != 'command':
        return None
    if getattr(event, 'internal', False) or not event.allow_gateway_control:
        return None
    # Defense in depth: Hermes puts the internal flag on MessageEvent, not SessionSource.
    if getattr(source, 'internal', False):
        return None
    try:
        task = asyncio.current_task()
    except RuntimeError:
        return None
    if task is None:
        return None
    suffix, action = match.groups()
    action = action.lower()
    glued = suffix and event.text.lower().split() == [f'/pulse{action}', 'here']
    if event.get_command() != 'pulse' and not glued:
        return None
    if suffix:
        receiver = gateway._intake_adapter_for(source)
        if receiver is None or receiver._current_bot_username().lower() != suffix.lower():
            return {'action': 'skip', 'reason': 'pulse_addressed_elsewhere'}
    args = f'{action} here'
    if grant_scope(source):
        # A task may process an internal event after a human event skipped
        # dispatch. Match the rewritten args as well as the bound route so that
        # a later event sharing the task and message ID cannot use its proof.
        args += ' ' + uuid.uuid4().hex
        _invocation.set(Invocation(weakref.ref(task), profile, action, args, source, gateway))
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
    if platform != 'telegram' or chat_type not in TELEGRAM_GROUP_TYPES:
        return GROUP_ONLY, None
    if proof is None or proof.action != action:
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
                  candidate.thread_id or '', candidate.user_id, candidate.message_id)
        if actual != bound or candidate.is_bot:
            return OWNER_ONLY, None
    if not sender or not mid.isascii() or not mid.isdecimal() or grant_scope(source) is None:
        return OWNER_ONLY, None
    from gateway.slash_access import policy_for_runner_source
    policy = policy_for_runner_source(proof.gateway, source)
    if not policy.enabled:
        return ADMIN_LIST_HINT, None
    if not policy.is_admin(sender):
        return OWNER_ONLY, None
    return None, (source, int(mid))
