"""Session-bound pulse tool. No setting writes or destination arguments."""
from dataclasses import asdict, replace
from datetime import datetime
from pathlib import Path
import json
import hashlib
import logging
import re

from .model import Wake, Session, TIME_KINDS, RECURRING_KINDS, PROBE_KINDS, EVENT_KINDS, FINISHED_WAKE_STATUSES
from .policy import BACKEND_SCHEDULE_ONLY, LOCAL_SURFACES, platform_refusal, session_platform, owner_class, is_owner, holds_messages, cap_counts, is_keep_warm, is_promise, agreed_watcher, asked_in_chat, only_owner_ends, runs_until_stopped, goes_first, nearly_full, one_shot
from .schedule import PAUSE_SKIP_CAP, parse_at, parse_duration, next_every, next_cron, skipped_fires, zone, names_a_clock_time
from . import governor, serving
from .grants import armed_thread, dm_only_refuses, event_route_refuses, observed_thread, TELEGRAM_GROUP_TYPES, TOOL_HINT


def obj(properties):
    return {'type': 'object', 'properties': properties, 'additionalProperties': False}


STR = {'type': 'string'}
BOOL = {'type': 'boolean'}
GATE_EVENTS = frozenset({'kanban_completed','kanban_blocked','kanban_worker_exited','reaction','message_edited'})

PARAMETERS = obj({
    'action': {'type': 'string', 'enum': ['create', 'list', 'desk', 'update', 'pause', 'resume', 'cancel', 'respond', 'off', 'span', 'bridge']},
    'op': {'type': 'string', 'enum': ['set', 'shelve', 'switch', 'done', 'list', 'tuck', 'withdraw', 'import']},
    'pointer': STR, 'stopped_at': STR,
    'text': STR, 'path': STR, 'split': STR, 'state': STR, 'before': STR,
    'minutes': {'type': 'integer', 'minimum': 1}, 'turns': {'type': 'integer', 'minimum': 1},
    'id': STR, 'title': STR, 'note': STR, 'reason': STR, 'pause_for': STR,
    'trigger': obj({**{k: STR for k in ('kind','at','every','cron','after','path','pattern','url','check_every','deadline','cwd','task_id','board','message_id','refire_after')},
                    'fire_on': {'type':'string','enum':['change','success','failure','json']},
                    'pid': {'type':'integer'}, 'command': {'type':'array','items':STR},
                    'emojis': {'type':'array','items':STR}}),
    'until': obj({'expires':STR, 'max_fires':{'type':'integer'}, 'owner_replies':BOOL}),
    'pacing': obj({'min':STR,'max':STR}), 'babysit':BOOL, 'urgent':BOOL, 'owner_asked':BOOL,
    'role': {'type':'boolean', 'description':'Standing responsibility; recurring creates only, fixed after creation.'},
    'handoff_to': {'type':'string', 'description':'Role id in this chat that takes over when this role ends a turn with progress or done and a summary; empty string clears.'},
    'budget': obj({'turns_per_day': {'type':'integer', 'description':'Daily role turns, capped by settings.'}}),
    'outcome': {'type':'string','enum':['no_change','progress','done','blocked','needs_attention']},
    'notify':BOOL, 'summary':STR, 'next_check':STR, 'scratch':STR,
})
PARAMETERS['required'] = ['action']
# Fields only respond reads; any other action refuses them (#265, #267). Any key counts, null included.
RESPOND_ONLY = ('scratch', 'next_check', 'outcome', 'notify', 'summary')
RESPOND_ONLY_HINTS = {'scratch': 'to change standing instructions, update note',
                      'next_check': 'to change when it runs, update trigger',
                      'outcome': 'to end a wake, cancel it',
                      'notify': 'outside a wake turn, tell the owner in your reply',
                      'summary': 'outside a wake turn, tell the owner in your reply'}
DESCRIPTION = ('Reminders and follow-ups in this chat, once or repeating ("remind me at 7", "every morning at 7", "every Friday at 5", "tell me when it is done"), and your own time here. '
               'They come back into this conversation with its context; a repeating one the owner asks for runs until they stop it. Use create to arm a wake/watcher (note and trigger.kind required), or a role '
               '(role=true on every/cron/self) for a standing responsibility you own: no expiry, a turns-per-day budget, a desk view; list to inspect; desk to read your desk now (your roles, what is due, held messages, turns, messages and cost left today); '
               'update to change instructions or trigger; pause to suspend (pause_for: "12h" resumes it on its own); resume to restart a paused wake, or a running wake a session switch or /new orphaned while this conversation stayed live (id=orphaned for all; the owner resumes the rest); '
               'cancel to end it; off to stop checks for this chat. For a one-time reminder give trigger.at the clock time the owner named or that follows from their words (an hour before a 6:30 train), or their span ("in 26h"); only if they leave the time to you ("early tomorrow"), pick one outside quiet hours. A JSON command or supported event watcher can set handoff_to '
               'to feed a same-chat role without a turn of its own. Use span with optional minutes and turns during own time '
               'or an owner turn to open a bounded series of own-time turns. In an owner-marked private chat during own time, '
               'use bridge with op=set (title, stopped_at, optional pointer), shelve, switch or done (id), '
               'tuck (text), withdraw (id), list (optional before), or import (path, split, optional state). '
               'During a wake turn, use respond to set '
               'outcome and notify, optionally scratch/next_check; outcome=progress with notify=false and a summary is real work, never counted as idle. On a one-time wake, notify=false with next_check puts it off: the same wake comes back then; on a repeating reminder of the owner next_check is ignored. Bounds and clamps are reported. Never type silence markers. '
               'Results include a `cache` line; pick intervals the line marks warm. '
               'Results include a receipt line; tell the owner what it says, not a promise of your own. '
               'If a result is proposed (armed=false and its receipt names a /pulse ok command), nothing is set yet: say so first and ask the owner to send that command; never call it set, done or scheduled. '
               'When a create is refused, tell the owner why and what can be done; never arm a stand-in or relay wake '
               'that re-arms later to get around a limit. '
               'For a one-time "at" wake, an "every" or "cron" reminder or a watcher the owner asks for in their current message, set owner_asked=true: '
               "a one-time reminder then fires like the owner's own (not muted, not capped), and a recurring one runs until they stop it: "
               "tell them so in one line. A watcher's alerts are not held by the "
               "unanswered mute, but daily caps still apply. Set it too when the owner asks you to move, pause or resume a reminder of theirs, to change its text, or to give it an end (for a repeating one, until.expires \"none\" or until.max_fires 0 takes it away again): "
               "without it, changing, resuming or ending one makes it yours. Never set it for your own ideas, follow-ups or changes.")
SCHEMA = {'name':'pulse','description':DESCRIPTION,'parameters':PARAMETERS}
# A wake orphaned at a session boundary can come back (orphaned within ORPHAN_RESUME_DAYS); a one-shot that came due
# meanwhile fires once, late, up to ORPHAN_LATE_LIMIT_S late. Other orphans stay ended.
ORPHAN_RESUME_REASONS = frozenset({'session_switched', 'session_reset'})
ORPHAN_RESUME_DAYS = 7
ORPHAN_LATE_LIMIT_S = 24 * 3600
SESSION_OFF = 'HeartBeat is off in this chat, so nothing was set or changed. Only the owner can turn it on again: tell them to send /pulse on, then ask again.'
NOT_IN_FLIGHT = {'error':'not_in_flight','detail':'respond is only for answering a wake turn; in an ordinary conversation, just reply to the owner (use create/update/cancel to manage wakes).'}


def owner_joined(w, flight, session_id):
    """The owner's message reached the turn of a one-time reminder of theirs: "tomorrow at 2" there is as much their word as in a turn of
    theirs (#480). A reaction, a command or a message that still waits is not."""
    return flight is not None and flight.owner_replied and flight.session_id == session_id and flight.wake_id == w.id and owner_class(w)


def off_loses(engine, key):
    """What turning this chat off costs (#485): a one-time wake that is due while it is off is cancelled and doesn't come later; the others skip."""
    now, once = engine.clock.now(), [w for w in engine.store.list_wakes(key, status='active') if one_shot(w) and not w.trigger_json.get('builtin')]
    if not once: return ''
    waiting = sum(w.next_due_at is not None and w.next_due_at <= now or bool(engine.store.list_occurrences(w.id, state='pending')) for w in once)
    return (f"{len(once)} one-time {'item is' if len(once) == 1 else 'items are'} set here; one that comes due while it is off is lost"
            + (f", and {waiting} waiting now {'is' if waiting == 1 else 'are'} lost at once" if waiting else '') + '. ')


def takes_away(expires):
    return isinstance(expires, str) and expires.strip().lower() == 'none'


def names_end(until):
    return 'expires' in until and not takes_away(until['expires'])


def runs_left(w):
    n = max(0, w.max_fires-w.fires)
    return f"{n} more run{'' if n == 1 else 's'}"


def current_session_key():
    try:
        from tools.approval_context import get_current_session_key
        return get_current_session_key()
    except Exception:
        return 'default'


def session_env(name):
    try:
        from gateway.session_context import get_session_env
        return get_session_env(name, '')
    except Exception:
        return ''


class Infeasible(ValueError):
    pass


def pause_skip_notice(engine, wake, start, until):
    try:
        tz = engine.policy.resolved_timezone()
        count, first = skipped_fires(wake, start, until, timezone=tz)
        if not count:
            return None
        local = datetime.fromtimestamp(first, tz).strftime('%a %d %b %H:%M')
    except Exception:
        return None
    skips = {'fires': count, 'first': local}
    # A plain `every` wake's later fires carry the poller's random jitter, so near the pause's ends the count can be off by one.
    approx = wake.kind == 'every' and not wake.trigger_json.get('at')
    if count == PAUSE_SKIP_CAP:
        skips['at_least'] = True
        return skips, f'This pause skips at least {count} scheduled fires (first at {local}).'
    if approx:
        skips['approx'] = True
        return skips, f'This pause skips about {count} scheduled {"fire" if count == 1 else "fires"} (first at {local}).'
    if count == 1:
        return skips, f'This pause skips 1 scheduled fire at {local}.'
    return skips, f'This pause skips {count} scheduled fires (first at {local}).'


def filter_text(w, limit=None):
    """Filter clause for a watcher; `limit` shortens each value inside the word (list rows), None keeps it whole."""
    t=w.trigger_json
    def v(value):
        value=str(value)
        return value if limit is None or len(value)<=limit else value[:limit-1]+'…'
    text=''
    if w.kind in {'kanban_completed','kanban_blocked','kanban_worker_exited'}:
        if 'task_id' in t: text+=f' for task {v(t["task_id"])}'
        if 'board' in t: text+=f' on board {v(t["board"])}'
    if w.kind in {'reaction','message_edited'}:
        if 'message_id' in t: text+=f' on message {v(t["message_id"])}'
        if t.get('emojis'): text+=' for '+v(' '.join(t['emojis']))
    return text


APP_BACKEND_REFUSAL = ("Wakes can't run in this Desktop chat yet: it's served by the Desktop app's own backend (hermes serve), "
                       "where HeartBeat's scheduler doesn't run and Hermes gives plugins no session platform (heartbeat2#233). "
                       "Arm the wake from a messaging chat on this profile.")
APP_BACKEND_RECEIPT = ('Fires while the app has this chat open; if it is closed when due, '
                       'it fires once when the chat is open again.')
OTHER_BACKEND_WINDOW = ('Another Hermes app window on this profile delivers wakes right now; '
                        'this wake waits until that one closes.')


def backend_reinject_note(store, wake):
    if not store.backend: return ''
    notes = []
    for o in store.list_occurrences(wake.id):
        if o.state in {'pending', 'claimed'} and (count := store.backend_reinject_state(o.id).get('count')):
            notes.append(f're-sent {count}× (app window not ready)')
    return ' · '.join(notes)


def backend_delivery_note(store, wake):
    if not store.backend: return ''
    from .notifier import ACCEPTED_HOLD_TEXT
    resend = backend_reinject_note(store, wake)
    if wake.status == 'active' and any(o.error == 'app_closed' and store.get_meta('held_since:'+o.id)
            for o in store.list_occurrences(wake.id, state='claimed')):
        return ' · '.join(filter(None, (ACCEPTED_HOLD_TEXT, resend)))
    return resend


def unknown_parameter(names):
    return {'error':'unknown_parameter', 'detail':('Not accepted here: '+', '.join(sorted(map(str,names))))[:200]+'. Leave unused fields out.'}


def refusal_detail(detail, platform):
    """#233: in the Desktop app's own chat backend (hermes serve) Hermes gives plugin tools no platform and no surface, only the
    session's source, and HeartBeat's scheduler only runs in a messaging gateway, so a wake armed there would never fire. The
    refusal stays, but it says why."""
    if detail or platform not in ('', 'local'): return detail
    try:
        source = session_env('HERMES_SESSION_SOURCE')
    except Exception:
        source = ''
    return APP_BACKEND_REFUSAL if source in LOCAL_SURFACES else detail


class Tool:
    def __init__(self, engine, session_key_fn=current_session_key):
        self.engine, self.session_key_fn = engine, session_key_fn

    def chat_platform(self, surface=''):
        return session_platform(session_env('HERMES_SESSION_PLATFORM'), self.engine.ctx,
                                surface=surface, source=session_env('HERMES_SESSION_SOURCE'))

    def app_backend_unavailable(self, *, surface='', key=None):
        platform = session_env('HERMES_SESSION_PLATFORM')
        source = session_env('HERMES_SESSION_SOURCE')
        if session_platform(platform, self.engine.ctx, surface=surface, source=source) not in LOCAL_SURFACES:
            return False
        here = serving.state(getattr(self.engine.ctx, '_manager', None))
        store = self.engine.store
        return here == serving.NO_GATEWAY or here == serving.BACKEND and (
            not store.backend or key not in (None, '', 'default') and store.get_meta('host:' + key) != 'backend')

    def identity(self, *, surface='', key=None):
        if key is None: key = self.session_key_fn()
        if not key or key == 'default' or self.app_backend_unavailable(surface=surface):
            return None
        store = self.engine.store
        bound_platform = session_env('HERMES_SESSION_PLATFORM')
        chat_type = session_env('HERMES_SESSION_CHAT_TYPE')
        platform = bound_platform
        if store.backend or bound_platform:
            source = session_env('HERMES_SESSION_SOURCE') if store.backend else ''
            platform = session_platform(bound_platform, self.engine.ctx, surface=surface, source=source)
        with store.thread_lock:
            key = self.engine.chat_key(key,self.chat_platform(surface))
            with store.atomic():
                if store.backend and platform in LOCAL_SURFACES and self.engine.eligible():
                    if not store.stamp_backend(key): return None
                    chat_type = chat_type or 'dm'
                s = store.get_session(key)
                if s is None:
                    if store.backend and store.get_meta('host:' + key) != 'backend': return None
                    chat_id = session_env('HERMES_SESSION_CHAT_ID')
                    store.upsert_session(Session(key, platform=platform, chat_type=chat_type,
                        chat_id=chat_id, current_session_id=session_env('HERMES_SESSION_ID'),
                        thread_id=observed_thread(platform,chat_type,session_env('HERMES_SESSION_THREAD_ID')) if chat_id else None),
                        backfill_wake_threads=self.engine.policy.dm_only)
                else:
                    updates = {}
                    if bound_platform == 'local' and s.platform != platform and not (platform == 'local' and s.platform in LOCAL_SURFACES):
                        updates['platform'] = platform
                    if store.backend and platform in LOCAL_SURFACES:
                        if s.platform in ('', 'local'): updates['platform'] = platform
                        if not s.chat_type: updates['chat_type'] = chat_type
                    if updates:
                        store.cas_session(key, {'platform':s.platform, 'chat_type':s.chat_type}, **updates)
                return store.get_session(key)

    def handle(self, args, *, session_id='', **kwargs):
        result=self._handle(args,session_id=session_id,**kwargs)
        notice=self.engine.settings_notice()
        if notice: result['settings_error']=notice
        return result

    def owner_turn_evidence(self, session_id, created_in):
        # Keyed on the turn's provenance, not the live flight: a wake turn stays one after its occurrence is stopped (#144).
        e = self.engine
        # A turn Hermes started itself (a goal, heartbeat or internal turn) never counts, even when an owner message
        # queued before it marked the chat as seen (#373); open_span already applies the same exclusion.
        return (created_in == 'human_turn' and bool(session_id) and bool(turn := e.intake.turns.get(session_id))
                and e.intake.owner_turns.get(session_id) == turn and e.intake.span_agent_turns.get(session_id) != turn)

    def note_asked(self, w, session_id):
        """Which of the owner's messages a recurring reminder rests on (#467). The claim is the agent's; this lets the owner check it."""
        e = self.engine
        mid = e.intake.owner_messages.get(session_id)
        e.store.set_meta('asked_by:'+w.id, json.dumps([e.clock.now(), str(mid)[:80] if mid else None]))

    def open_span(self, args, session, session_id, flight, owner_evidence):
        e = self.engine
        intake = e.intake
        turn = intake.turns.get(session_id)
        own_time = (flight is not None and not flight.invalid and flight.session_id == session_id
                    and flight.turn_id == turn and (parent := e.store.get_wake(flight.wake_id)) is not None
                    and parent.session_key == session.session_key and parent.trigger_json.get('own_time'))
        owner_turn = owner_evidence and intake.span_agent_turns.get(session_id) != turn
        if (not turn or intake.bindings.get(session_id) != session.session_key
                or intake.span_blocked_turns.get(session_id) == turn or not (own_time or owner_turn)):
            return {'error':'not_owner_turn', 'detail':'Open a span during this chat’s own time or a confirmed owner turn.'}
        result = e.open_span(session, minutes=args.get('minutes'), turns=args.get('turns'))
        if own_time and result.get('ok'):
            result['receipt'] += ' Ending this turn with outcome=done closes the span before its first turn.'
        return result

    def _handle(self, args, *, session_id='', **kwargs):
        e = self.engine
        try:
            e.refresh()
            if not isinstance(args, dict): return {'error':'unknown_parameter'}
            if unknown := set(args) - set(PARAMETERS['properties']): return unknown_parameter(unknown)
            action = args.get('action')
            op = args.get('op') if action == 'bridge' else None
            misplaced = set() if action == 'bridge' else args.keys() & {'op', 'pointer', 'stopped_at'}
            if op != 'list': misplaced |= args.keys() & {'before'}
            if op not in ('tuck', 'withdraw', 'import'): misplaced |= args.keys() & {'text', 'path', 'split', 'state'}
            if misplaced: return unknown_parameter(misplaced)
            for name in ('minutes','turns'):
                if name in args and (action!='span' or type(args[name]) is not int or args[name]<1):
                    raise ValueError(f'{name} must be a positive integer and requires action: span')
            if 'owner_asked' in args and not isinstance(args['owner_asked'], bool):
                raise ValueError('owner_asked must be a boolean')
            if 'role' in args and not isinstance(args['role'], bool):
                raise ValueError('role must be a boolean')
            for field in ('trigger','until','pacing','budget'):
                if field in args and not isinstance(args[field],dict):
                    raise ValueError(f'invalid request: {field} must be an object')
            trigger = args.get('trigger', {})
            if (trigger.get('kind') in ('after', 'at') and set(trigger) == {'kind', 'after'}
                    and isinstance(trigger['after'], str) and trigger['after'].strip()):
                value = trigger['after'].strip()
                at = value if value.startswith('+') or value.lower().startswith('in ') else 'in ' + value
                args = {**args, 'trigger': {'kind': 'at', 'at': at}}
            respond_only = [f for f in RESPOND_ONLY if f in args]
            if respond_only and args.get('action') != 'respond':
                # These belong to a wake's own turn; every other action used to ignore them and still answer ok (#265, #267).
                # Checked before identity, so a refused request doesn't register the chat.
                hints = dict.fromkeys(RESPOND_ONLY_HINTS[f] for f in respond_only)
                raise ValueError(f"{', '.join(respond_only)} {'is' if len(respond_only) == 1 else 'are'} written with "
                                 "action: respond during the wake's own turn; " + '; '.join(hints))
            key = self.session_key_fn()
            if action == 'bridge' and self.chat_platform() in LOCAL_SURFACES:
                return {'error':'private_chat_only'}
            if action == 'span' and (e.store.backend or self.app_backend_unavailable(key=key)):
                return {'error':'backend_schedule_only', 'detail':BACKEND_SCHEDULE_ONLY}
            s = self.identity(key=key)
            if s is None:
                if args.get('action') in {'create','resume','update'} and self.app_backend_unavailable(key=key):
                    return {'error':'non_gateway', 'detail':APP_BACKEND_REFUSAL}
                return {'error':'missing_session'}
            pause_seconds = None
            if 'pause_for' in args:
                if action != 'pause' or not isinstance(args.get('id'), str) or not args['id'] or args['id'] == 'all':
                    raise ValueError('pause_for requires action: pause and a single id (not all)')
                if not isinstance(args['pause_for'], str):
                    raise ValueError('pause_for must be a duration string')
                pause_seconds = parse_duration(args['pause_for'])
                if not 60 <= pause_seconds <= e.policy.max_lifetime_days * 86400:
                    raise ValueError(f'pause_for must be between 1 minute and {e.policy.max_lifetime_days:g} days (max_lifetime_days)')
            with e.store.atomic():
                s = e.store.get_session(s.session_key)
                flight = e.intake.flight_for(session_id, s.session_key)
                created_in = 'wake_turn' if flight or e.intake.in_wake_turn(session_id, s.session_key) else 'human_turn'
                evidence = self.owner_turn_evidence(session_id, created_in)
                # A turn Hermes starts itself (goal, heartbeat), or its delegate, has no flight but is not the owner's turn (#375).
                agent_turn = created_in == 'human_turn' and e.intake.agent_turn(session_id)
                if action == 'span':
                    return self.open_span(args, s, session_id, flight, evidence)
                if action == 'bridge':
                    from .bridge import bridge_op
                    return bridge_op(e, args, s, flight, session_id)
                # The turn's own flight, even after /pulse warm off or a cancel ended its occurrence mid-turn.
                retained = flight or (e.intake.flights.get(session_id) if created_in == 'wake_turn' else None)
                linking = 'handoff_to' in args
                source = e.store.get_wake(args.get('id','')) if action=='update' else None
                role_source = source.role if source is not None else args.get('role',False)
                previous = e.store.get_meta('handoff_to:'+source.id) if source is not None and not role_source else None
                if linking or previous:
                    if action not in {'create','update'}:
                        return {'error':'handoff_role_only'}
                    trigger = args.get('trigger', source.trigger_json if source is not None else {})
                    kind = trigger.get('kind', source.kind if source is not None else '')
                    if not role_source and not (previous and linking and args['handoff_to']==''):
                        if kind not in PROBE_KINDS|EVENT_KINDS and (source is not None or action=='create'):
                            return {'error':'handoff_role_only'}
                        if kind in PROBE_KINDS|EVENT_KINDS and not (
                                kind in GATE_EVENTS or kind=='command' and trigger.get('fire_on')=='json'):
                            return {'error':'handoff_gate_kinds'}
                    if linking and retained and retained.untrusted:
                        return {'error':'untrusted_handoff'}
                    if linking and not isinstance(args['handoff_to'], str):
                        raise ValueError('handoff_to must be a string')
                if action == 'respond':
                    return self.respond(args, flight)
                if retained is not None and action not in {'list', 'desk'}:
                    parent = e.store.get_wake(retained.wake_id)
                    if parent is not None and is_keep_warm(parent):
                        return {'error':'keep_warm_turn','detail':'This turn only keeps the cache warm: change nothing and reply [SILENT].'}
                if action == 'list':
                    from .cache import no_ping_reason
                    return {'ok':True,'wakes':[{**asdict(w),'cache':self.cache_result(w),
                        **({'no_ping_reason':no_ping_reason(e.store,s,e.policy,e.clock.now())}
                           if is_keep_warm(w) and w.status=='active' and w.next_due_at is None else {}),
                        **({'delivery_note':note} if (note := backend_delivery_note(e.store,w)) else {}),
                        **({'handoff_to':target} if (target := e.store.get_meta('handoff_to:'+w.id)) else {})}
                        for w in e.store.list_wakes(s.session_key)]}
                if action == 'desk':
                    from .desk import render_desk
                    turn = (e.store.get_occurrence(flight.wake_id, flight.dedupe_key)
                            if flight is not None and not flight.invalid else None)
                    return {'ok':True,'desk':render_desk(e,s,clock=e.clock,timezone=e.policy.resolved_timezone(),
                                                         policy=e.policy,turn=turn,wake_turn=created_in=='wake_turn')}
                if action == 'off':
                    e.store.cas_session(s.session_key, {'enabled':s.enabled}, enabled=False)
                    for span in e.store.span_list(s.session_key, open_only=True):
                        e.store.span_close(span, 'session_off')
                    where = 'in this chat only' if s.chat_type in {'', 'dm', None} else "in this conversation only (in a group, other people's own reminders can still come)"
                    return {'ok':True,'enabled':False,'receipt':f'HeartBeat is off {where}: no reminder, watcher or role runs here. '
                            + (off_loses(e,s.session_key) or 'A one-time reminder that comes due meanwhile is lost. ')
                            + 'Repeating ones stay set, skip the times in between and go on once it is on again. '
                            'You cannot turn it on: that takes /pulse on, typed in this chat. Tell them this.'}
                if action == 'create':
                    if e.store.backend and not e.eligible():
                        return {'error':'non_gateway', 'detail':APP_BACKEND_REFUSAL}
                    if 'handoff_to' in args:
                        error = self.handoff_target(args['handoff_to'], s.session_key, active_only=not role_source)
                        if error: return error
                    if not s.enabled:
                        return {'error':'session_off','detail':SESSION_OFF}
                    if retained:
                        occurrence=e.store.get_occurrence(retained.wake_id,retained.dedupe_key)
                        if occurrence and occurrence.error=='grant_revoked':
                            return {'error':'dm_only','detail':TOOL_HINT}
                    if args.get('role') and args.get('babysit'):
                        return {'error':'role_not_babysit'}
                    if args.get('babysit') and agent_turn:
                        return {'error':'babysit_human_turn','detail':"Babysit needs the owner's own turn; they can ask you for it."}
                    # Every wake-turn rule holds for the whole turn, also after the owner stops its occurrence (#144).
                    parent = e.store.get_wake(retained.wake_id) if retained else None
                    child_key = e.child_key(retained) if retained else ''
                    # A turn Hermes starts itself creates under a wake turn's per-turn child limit and role-budget cap; with no
                    # parent wake there is no rearm chain (#382). The limit is the root turn's, shared by its delegates and kept
                    # across compression, which moves the turn id unchanged.
                    if agent_turn and not child_key:
                        root = e.intake.agent_turn_id(session_id)
                        child_key = f"children:agent:{root}" if root else f"children:agent:{session_id}:{e.intake.turns.get(session_id) or ''}"
                    if args.get('role') and (args.get('trigger') or {}).get('kind') not in RECURRING_KINDS:
                        return {'error':'role_needs_recurring'}
                    parent_role = bool(parent and (parent.role or parent.trigger_json.get('own_time')))
                    depth = (1 if parent_role else parent.depth+1) if parent else 0
                    children = int(e.store.get_meta(child_key) or 0) if child_key else 0
                    kind = (args.get('trigger') or {}).get('kind','')
                    requested = (args.get('owner_asked') is True and evidence and (kind == 'at' or kind in PROBE_KINDS|EVENT_KINDS
                        or kind in {'every','cron'} and not args.get('role') and not args.get('babysit') and parent is None))
                    active_count, global_active_count = cap_counts(e.store, s.session_key, for_owner=requested)
                    gate = e.policy.creation_gate(session_key=s.session_key, platform=s.platform,
                        chat_type=s.chat_type, allow_gateway_injection=e.injection_allowed(),
                        kind=kind, created_in='wake_turn' if agent_turn else created_in,
                        depth=depth, parent_role=parent_role, children_created=children,
                        untrusted_payload=bool(retained and retained.untrusted),
                        active_count=active_count, global_active_count=global_active_count, backend=e.store.backend,
                        store=e.store, session=s)
                    if not gate.allowed:
                        if gate.reason in {'max_active', 'global_max_active'}:
                            logging.getLogger('heartbeat2').warning('pulse create refused: %s session=%s',
                                gate.reason, hashlib.sha256(s.session_key.encode()).hexdigest()[:16])
                        detail = refusal_detail(gate.detail, s.platform) if gate.reason=='non_gateway' else gate.detail
                        if gate.reason=='dm_only' and s.platform=='telegram' and s.chat_type in TELEGRAM_GROUP_TYPES:
                            detail = TOOL_HINT
                        return {'error':gate.reason,'detail':detail}
                    w = Wake(s.session_key, args.get('note',''), kind,
                             platform=s.platform, chat_type=s.chat_type, chat_id=s.chat_id, thread_id=armed_thread(s),
                             armed_session_id=session_id or s.current_session_id, created_in=created_in,
                             depth=depth, parent_wake_id=parent.id if parent else None,
                             status=gate.status, owner_requested=requested, role=args.get('role',False))
                    request, budget_clamps = args, {}
                    if w.role and (retained or agent_turn):
                        cap = e.policy.role_budget(parent) if parent and parent.role else e.policy.role_turns_per_day_default
                        budget = args.get('budget',{}).get('turns_per_day',e.policy.role_turns_per_day_default)
                        if isinstance(budget,int) and not isinstance(budget,bool) and budget > cap:
                            request = {**args, 'budget':{'turns_per_day':cap}}
                            budget_clamps['budget.turns_per_day'] = (f'{budget} → {cap} (wake_turn cannot raise budget)' if retained
                                                                     else f'{budget} → {cap} (agent turn cannot raise budget)')
                    result = self.prepare(w,request)
                    result.clamped.update(budget_clamps)
                    w = e.store.create_wake(result.wake)
                    if asked_in_chat(w):
                        self.note_asked(w,session_id)
                        if w.expires_at is not None: e.store.set_meta('end_kept:'+w.id,'1')  # somebody chose it: reconcile() leaves it
                    if 'handoff_to' in args:
                        e.store.set_meta('handoff_to:'+w.id, args['handoff_to'])
                    if child_key:
                        e.store.set_meta(child_key,str(children+1))
                    item = {'ok':True,'armed':w.status=='active','wake':asdict(w),'clamped':result.clamped,'cache':self.cache_result(w),'receipt':self.receipt(w,s)}
                    if 'handoff_to' in args: item['handoff_to'] = args['handoff_to']
                    if full := nearly_full(e.store,e.policy,s.session_key,for_owner=requested):
                        item['nearly_full'] = (full+' Put related follow-ups of your own into one wake and cancel those you no longer need. '
                                               'Leave everything the owner set or asked for. Only the owner can raise the limit, in the settings.')
                    if args.get('owner_asked') is True and not requested:
                        item['owner_asked_ignored'] = 'wake_turn' if created_in == 'wake_turn' else 'not_owner_turn' if not evidence else 'not_for_this_kind'
                    return item
                if action not in {'update','pause','resume','cancel'}:
                    return {'error':'unknown_action'}
                bulk = args.get('id') == 'all' or action == 'resume' and args.get('id') == 'orphaned'
                if args.get('id') == 'all':
                    if action == 'update':
                        return {'error':'update_requires_id'}
                    wakes = [w for w in e.store.list_wakes(s.session_key) if w.status not in FINISHED_WAKE_STATUSES]
                elif bulk:
                    wakes = [w for w in e.store.list_wakes(s.session_key)
                             if w.status == 'orphaned' and w.status_reason in ORPHAN_RESUME_REASONS]
                else:
                    w = e.store.get_wake(args.get('id',''))
                    if w is None:
                        return {'error':'unknown_wake'}
                    wakes = [w]
                results = []
                for w in wakes:
                    if action == 'update' and 'role' in args:
                        return {'error':'role_is_fixed'}
                    if 'handoff_to' in args:
                        error = self.handoff_target(args['handoff_to'], s.session_key, w.id, active_only=not w.role)
                        if error: return error
                    if action == 'update' and w.trigger_json.get('builtin') and any(k in args for k in ('trigger','until','babysit','pacing')):
                        return {'error':'builtin_settings_owned','detail':'Own time is set in Settings (own_time_hours).' if w.trigger_json.get('own_time')
                                else "Keep-warm is the owner's: they turn it on and off with /pulse warm on|off." if w.trigger_json.get('keep_warm')
                                else "A report-back turn is HeartBeat's; it ends on its own." if w.trigger_json.get('report_back')
                                else 'The check-in is controlled in Settings.'}
                    # A tool call is the agent's: it resumes an orphan only when it was armed in this chat's live conversation.
                    orphan = action == 'resume' and w.status == 'orphaned'
                    if orphan and (refusal := self.orphan_refusal(w, s, owner=False)):
                        if not bulk: return refusal
                        results.append({'id':w.id, **refusal})
                        continue
                    gate = e.policy.mutation_gate(w, action=action, session_key=s.session_key,
                        created_in='agent_turn' if agent_turn else created_in, new_kind=(args.get('trigger') or {}).get('kind'),
                        babysit=args.get('babysit'), untrusted_payload=bool(retained and retained.untrusted),
                        orphan_resume=orphan)
                    if not gate.allowed:
                        if not bulk:
                            return {'error':gate.reason, **({'detail':gate.detail} if gate.detail else {})}
                        results.append({'id':w.id,'error':gate.reason, **({'detail':gate.detail} if gate.detail else {})})
                        continue
                    clamps = {}
                    owner_lowered, changed = False, set()
                    # Asked for all of them, the owner keeps what was theirs; it doesn't make the agent's own wakes theirs too.
                    asked = (args.get('owner_asked') is True and (evidence or action == 'update' and owner_joined(w,flight,session_id))
                             and (not bulk or w.owner_requested or is_owner(w)))
                    gate_changed = linking and not w.role and (previous or '') != args['handoff_to']
                    if action in {'resume','update'}:
                        if not s.enabled:
                            return {'error':'session_off','detail':SESSION_OFF}
                        if e.store.backend and not e.eligible():
                            return {'error':'non_gateway', 'detail':APP_BACKEND_REFUSAL}
                        if not e.deliverable(s.platform):
                            return {'error':'non_gateway', 'detail':refusal_detail(platform_refusal(s.platform), s.platform)}
                        if dm_only_refuses(e.store,e.policy,s):
                            detail = {'detail':TOOL_HINT} if s.platform=='telegram' and s.chat_type in TELEGRAM_GROUP_TYPES else {}
                            return {'error':'dm_only', **detail}
                        if not e.injection_allowed():
                            from .policy import INJECTION_CONFIG
                            return {'error':'injection_disabled','detail':INJECTION_CONFIG}
                        if action == 'resume':
                            if w.status != 'paused' and not orphan:
                                return {'error':'not_resumable'}
                            cap = e.policy.cap_gate(*cap_counts(e.store, s.session_key, for_owner=asked))
                            if not cap.allowed:
                                if orphan and bulk:
                                    results.append({'id':w.id,'error':cap.reason,'detail':cap.detail})
                                    continue
                                return {'error':'max_active','detail':cap.detail}
                        # An update without a trigger keeps a stored relative deadline instead of re-reading it.
                        fresh = 'trigger' in args
                        trig = args.get('trigger')
                        new_kind = trig.get('kind',w.kind) if isinstance(trig,dict) else w.kind
                        if event_route_refuses(new_kind,s):
                            return {'error':'watcher_route','detail':'This watcher needs an unthreaded shared Telegram session.'}
                        if e.store.backend and (w.kind not in TIME_KINDS or new_kind not in TIME_KINDS
                                                or is_keep_warm(w) or w.trigger_json.get('own_time')):
                            return {'error':'backend_schedule_only', 'detail':BACKEND_SCHEDULE_ONLY}
                        # The owner's grant applies before the first feasibility pass, so a requested retime gets the reminder bound.
                        base = (replace(w,owner_requested=True) if action == 'update' and w.creator == 'agent'
                                and not w.trigger_json.get('builtin') and w.parent_wake_id is None
                                and asked and new_kind == 'at' else w)
                        becomes_endless = action == 'update' and not runs_until_stopped(w) and runs_until_stopped(replace(w,kind=new_kind))
                        if becomes_endless:
                            # Only the owner's word makes another reminder of theirs one without an end (#452); else its end stays.
                            base = replace(base,expires_at=None if asked else w.expires_at or e.clock.now()+e.policy.max_lifetime_days*86400)
                        budget_clamps = {}
                        request = args
                        budget = args.get('budget',{}).get('turns_per_day')
                        if w.role and isinstance(budget,int) and not isinstance(budget,bool):
                            ceiling = e.store.owner_budget(w.id)
                            if created_in == 'wake_turn' or agent_turn:
                                limit = e.policy.role_budget(w)
                                if budget > limit:
                                    request = {**args, 'budget':{'turns_per_day':limit}}
                                    budget_clamps['budget.turns_per_day'] = (f'{budget} → {limit} (wake_turn cannot raise budget)'
                                        if created_in == 'wake_turn' else f'{budget} → {limit} (agent turn cannot raise budget)')
                            elif ceiling is not None and budget > ceiling and ceiling < e.policy.role_turns_per_day_max:
                                # A ceiling at or above the profile maximum is enforced by that maximum's own clamp and note.
                                # A budget the owner set is their limit: only their own /pulse budget command raises it.
                                request = {**args, 'budget':{'turns_per_day':ceiling}}
                                budget_clamps['budget.turns_per_day'] = (f'{budget} → {ceiling} (the owner set this budget; to raise it, '
                                                                        f'they send /pulse budget {w.id} {budget}/day)')
                            elif args.get('owner_asked') is True and evidence and budget < (ceiling or self.engine.policy.role_budget(w)):
                                # A lowering the owner asked for becomes their ceiling; it can only narrow, never widen.
                                owner_lowered = True
                        if (action == 'update' and runs_until_stopped(w) and not runs_until_stopped(replace(w,kind=new_kind))
                                and e.clock.now()-w.created_at >= e.policy.max_lifetime_days*86400):
                            # A watcher or one-time wake has a lifetime, counted from when it was created.
                            return {'error':'too_old','detail':f'This reminder is older than {e.policy.max_lifetime_days:g} days, so it can\'t become a '
                                    f'watcher, a one-time or a self-paced wake. Create a new one, then cancel {w.id}.'}
                        runs = (args.get('until') or {}).get('max_fires')
                        if (action == 'update' and runs_until_stopped(w) and new_kind in RECURRING_KINDS
                                and type(runs) is int and runs != w.max_fires and 0 < runs <= w.fires):
                            return {'error':'already_run','detail':f'max_fires counts every run since it was set, and {w.id} has run {w.fires} times. '
                                    f'For {runs} more, set max_fires to {w.fires+runs}.'}
                        late_due = self.orphan_due(w) if orphan else None
                        late_due = late_due if late_due is not None and late_due <= e.clock.now() else None
                        try:
                            result = (self.reschedule(w,late_due=late_due) if action=='resume'
                                      else self.prepare(base,request,reschedule=fresh,reparse_deadline=fresh))
                        except ValueError as exc:  # Infeasible, or a lifetime that ran out while it was orphaned
                            if not (orphan and bulk): raise
                            results.append({'id':w.id,'error':'invalid_request','detail':str(exc)})
                            continue
                        result.clamped.update(budget_clamps)
                        candidate, clamps = result.wake, result.clamped
                        until = args.get('until') if isinstance(args.get('until'),dict) else {}
                        timing = ('trigger_json','kind','next_due_at','deadline_at','base_interval_s','eff_interval_s','pacing_min_s','pacing_max_s')
                        # Urgency changes quiet-hours behaviour; title and reason are cosmetic and keep owner status.
                        edited = [*timing,'note','urgent']
                        # Lifetime fields revoke only when the agent set them, never via a policy re-clamp.
                        edited += [f for f,present in (('expires_at','expires' in until),('max_fires','max_fires' in until),
                                                        ('cancel_on_reply','owner_replies' in until),('babysit','babysit' in args)) if present]
                        same = lambda k,a,b: ({**a,'named_at':0} == {**b,'named_at':0} if k == 'trigger_json' else a == b)  # Added to an older one: no change.
                        changed = {k for k in edited if not same(k,getattr(candidate,k),getattr(w,k))}
                        if action == 'update':
                            watch_conversion = (w.status_reason == 'watch_requested'
                                and candidate.kind in PROBE_KINDS | EVENT_KINDS and changed <= set(timing)
                                and all(getattr(candidate,k) == getattr(w,k) for k in ('title','reason','urgent')))
                            # The owner asked for a new time, and only for that: their /pulse add reminder stays theirs (#364).
                            # An end or a new text they asked for doesn't take it from them either (#452, #467).
                            own = ({*timing,'note'} | ({'expires_at','max_fires'} if runs_until_stopped(w) else set())
                                   | ({'urgent'} if asked_in_chat(w) else set()))  # agents try it against quiet hours
                            moved_for_owner = (asked and not w.role
                                and w.kind in TIME_KINDS and candidate.kind in TIME_KINDS and (w.kind == 'at') == (candidate.kind == 'at')
                                and (candidate.kind != 'self' or w.kind == 'self')
                                and changed & own and changed <= {*own,'expires_at'})
                            theirs = w.creator == 'user' or asked_in_chat(w) and candidate.kind in {'every','cron'}
                            if theirs and changed and not watch_conversion and not moved_for_owner:
                                candidate = replace(candidate,agent_edited=True)
                                result = self.prepare(candidate,{'until':until},reschedule=fresh,reparse_deadline=fresh)
                                # The raised floor also covers the occurrence already due at the owner's cadence.
                                if ('trigger' not in args and candidate.kind in RECURRING_KINDS
                                        and (result.wake.eff_interval_s or 0) > (w.eff_interval_s or 0)):
                                    due = self.prepare(result.wake,{'until':until},reparse_deadline=False).wake.next_due_at
                                    boundary = e.clock.now() + result.wake.eff_interval_s
                                    anchor = result.wake.trigger_json.get('at') if candidate.kind == 'every' else None
                                    if anchor and due < boundary:  # Stay on the anchor grid, past the raised floor.
                                        due = next_every(boundary,result.wake.eff_interval_s,anchor=anchor,
                                                         timezone=e.policy.resolved_timezone())
                                    result = replace(result,wake=replace(result.wake,next_due_at=max(due,w.next_due_at or due)))
                                candidate = result.wake
                                clamps.update(result.clamped)
                            if w.status_reason == 'watch_requested':
                                candidate = replace(candidate,status_reason='')
                        if w.creator == 'agent' and not w.trigger_json.get('builtin') and w.parent_wake_id is None:
                            # A recurring one only from something they had asked for: an idea of the agent's own doesn't become theirs later.
                            granted = (asked and (candidate.kind == 'at' or candidate.kind in PROBE_KINDS|EVENT_KINDS
                                                  or candidate.kind in {'every','cron'} and w.owner_requested and not w.role and not candidate.babysit))
                            if granted:
                                candidate = replace(candidate,owner_requested=True)
                            elif not (asked_in_chat(w) and asked_in_chat(candidate)) and (action == 'resume' or changed or gate_changed):
                                candidate = replace(candidate,owner_requested=False)
                        if action == 'resume':
                            candidate = replace(candidate,status='active',status_reason='resumed' if orphan else '',
                                                **(governor.owner_replied(w) if asked else {}))
                            if orphan:  # the agent resumes only a wake that was active (orphan_refusal)
                                candidate = replace(candidate,armed_session_id=s.current_session_id)
                        result = e.policy.clamp(candidate,cache_ttl=e.timing(candidate)['cache_ttl'])
                        candidate = result.wake
                        clamps.update(result.clamped)
                        candidate = self.feasible(candidate,explicit_expiry=names_end(until))
                        fewer = action == 'update' and runs_until_stopped(candidate) and (candidate.expires_at is None and base.expires_at is not None
                                                                                         or candidate.max_fires is None and w.max_fires is not None)
                        if fewer and not asked:  # However the change is put: only the owner's word makes a reminder of theirs go on for longer (#514).
                            return {'error':'owners_end','detail':'This reminder of the owner has an end. Take it away only when they ask for that in their current message, with owner_asked=true.'}
                    else:
                        candidate = replace(w,status='paused' if action=='pause' else 'cancelled',
                                            status_reason='agent_timed' if pause_seconds is not None else 'agent')
                    if action == 'update' and governor.stays_unanswered(w) and not governor.stays_unanswered(candidate): candidate = replace(candidate,ignored_streak=0)
                    updates = {k:v for k,v in asdict(candidate).items() if k not in {'id','session_key','created_at','updated_at','version'} and v != getattr(w,k)}
                    if (updates or gate_changed) and not e.store.cas_wake(w.id,w.status,expected_version=w.version,**updates):
                        return {'error':'concurrent_change'}
                    if asked_in_chat(candidate) and not asked_in_chat(w): self.note_asked(w,session_id)
                    if action == 'update' and (becomes_endless or 'expires' in until and runs_until_stopped(candidate)):  # reconcile() must not take this end for one an older version gave
                        e.store.set_meta('end_kept:'+w.id,'' if candidate.expires_at is None else '1')
                    if action == 'update' and fewer and candidate.expires_at is None and candidate.max_fires is None:
                        e.store.set_meta('still_wanted:'+w.id,str(e.clock.now()))  # They just said so: no need to ask for a while.
                    if action == 'update' and governor.stays_unanswered(w) and not governor.stays_unanswered(candidate):  # from now on silence counts; so far it didn't
                        e.store.set_meta('keeps_on:'+w.id,''); governor.begin_again(e,w)
                    if gate_changed:
                        e.store.set_meta('gate_handed:'+w.id,'')
                        e.store.set_meta('gate_check:'+w.id,'')
                        if e.store.get_meta('gate_events:'+w.id): e.store.set_meta('gate_events:'+w.id,'')
                        if not previous:
                            e.cancel_occurrences(w.id,'became_gate',preserve_started=True)
                    if action in {'pause','cancel'}:
                        e.cancel_occurrences(w.id,'paused' if action=='pause' else 'cancelled',preserve_started=True)
                    pause_until = None
                    if action == 'pause':
                        pause_start = e.clock.now() if pause_seconds is not None else None
                        pause_until = pause_start + pause_seconds if pause_start is not None else None
                        e.store.set_meta('resume_after:'+w.id,str(pause_until) if pause_until is not None else '')
                    elif action in {'resume','cancel'}:
                        e.store.set_meta('resume_after:'+w.id,'')
                    if action == 'resume': e.store.set_meta('card:'+w.id,'')
                    if action == 'resume' and asked and governor.owner_replied(w): governor.begin_again(e,w)
                    if orphan:
                        self.clear_orphan(w)
                        if late_due is not None: self.queue_late(w,late_due)
                    updated=e.store.get_wake(w.id)
                    if action=='update' and (w.kind!=updated.kind or w.trigger_json!=updated.trigger_json or w.next_due_at!=updated.next_due_at):
                        e.recheck_pending(w,updated)
                        if updated.kind=='at' and w.next_due_at!=updated.next_due_at:
                            for own in e.store.list_occurrences(w.id):  # The new time replaces a put-off from the same turn.
                                if own.state=='started' and own.next_check_s and e.moved(updated,own): e.store.update_occurrence(w.id,own.dedupe_key,'started',attempt=own.attempt,next_check_s=None)
                    if action=='update' and updated.kind=='at' and updates.keys() & {'note','kind','trigger_json','next_due_at'}: e.new_work(updated)
                    if asked and updates and (updated.owner_requested or is_owner(updated)):
                        # The claim is the agent's; the owner's own message shows whether it's true (#364).
                        mid = e.intake.owner_messages.get(session_id)
                        e.log.info('heartbeat2 wake %s: %s in turn %s of chat %s, %s, the agent says the owner asked (%s)', w.id, action,
                                   e.intake.turns.get(session_id), hashlib.sha256(s.session_key.encode()).hexdigest()[:16],
                                   f'turn began with message {str(mid)[:80]!r}' if mid else 'turn began without a message id', ', '.join(sorted(updates)))
                    lost = action == 'update' and goes_first(w) and not goes_first(updated)
                    w=updated
                    if 'handoff_to' in args:
                        e.store.set_meta('handoff_to:'+w.id, args['handoff_to'])
                    if action == 'update' and owner_lowered: e.store.set_owner_budget(w.id,max(1,budget))  # the number the owner asked for
                    item={'ok':True,'armed':w.status=='active','wake':asdict(w),'clamped':clamps,'cache':self.cache_result(w)}
                    if 'handoff_to' in args: item['handoff_to'] = args['handoff_to']
                    if action in {'update','resume'}: item['receipt']=self.receipt(w,s)
                    if lost:
                        claimed = args.get('owner_asked') is True
                        if claimed and not asked: item['owner_asked_ignored'] = 'wake_turn' if created_in == 'wake_turn' else 'not_owner_turn'
                        again = not asked and w.creator == 'agent' and (w.kind == 'at' or w.kind in PROBE_KINDS|EVENT_KINDS)
                        item['detail'] = (('This change' if asked else "This turn doesn't show that the owner asked for this change, which" if claimed else 'This change without owner_asked=true')
                                          + ' makes the wake count as yours: it can be muted or skipped. If they do want this, '
                                          + (('set it again with owner_asked=true ' + ('now.' if evidence else 'in their next turn.')) if again else
                                             f"create it anew with owner_asked=true {'now' if evidence else 'in their next turn'} and cancel {w.id}."))
                    if action == 'update' and asked and w.creator == 'agent' and w.kind in {'every','cron'} and not w.owner_requested and not w.role:
                        item.update(owner_asked_ignored='set_by_you', detail='It stays a wake of your own, with its end. If the owner wants it to '
                                    f'last until they stop it, create it anew with owner_asked=true and cancel {w.id}.')
                    if pause_until is not None and (notice := pause_skip_notice(e, w, pause_start, pause_until)):
                        item['skips'], item['receipt'] = notice
                    results.append(item)
                return results[0] if not bulk and results else {'ok':True,'results':results}
        except ValueError as exc:
            return {'error':'invalid_request','detail':str(exc)}
        except (TypeError, KeyError, OverflowError, AttributeError):
            e.log.warning('pulse tool rejected a malformed request', exc_info=True)
            return {'error':'invalid_request','detail':'invalid request: check the field types and required trigger values'}
        except Exception:
            e.log.warning('pulse tool failed', exc_info=True)
            return {'error':'engine_error'}

    def handoff_target(self, target_id, session_key, source_id=None, *, active_only=False):
        if not target_id: return None
        target = self.engine.store.get_wake(target_id)
        detail = ('The handoff target does not exist.' if target is None else
                  'The handoff target is not a role.' if not target.role else
                  'The handoff target is in another chat.' if target.session_key != session_key else
                  'A role cannot hand off to itself.' if target.id == source_id else
                  'The gate target must be active.' if active_only and target.status!='active' else
                  'The handoff target must be active or paused.' if target.status not in {'active','paused'} else '')
        return {'error':'handoff_target','detail':detail} if detail else None

    def cache_result(self,w):
        from .policy import is_watcher
        seconds = max(0,w.next_due_at-self.engine.clock.now()) if w.kind=='at' and w.next_due_at is not None else w.eff_interval_s
        return self.engine.cache_line(w,seconds=seconds,watcher=is_watcher(w) or w.kind=='owner_silent')

    def feasible(self,w,*,explicit_expiry=False,extend=False):
        """Check the final due/deadline against the bounded lifetime before storing. `extend` gives a stored wake a new
        wake's expiry when its due passed it (a resumed orphan)."""
        e,p=self.engine,self.engine.policy
        point,label=w.next_due_at,'due'
        if w.kind=='at' and point is not None and point<e.clock.now()-p.catch_up_hours*3600:
            raise Infeasible('that time has already passed')
        watcher=w.kind in PROBE_KINDS | EVENT_KINDS
        if watcher:
            point,label=(w.deadline_at,'deadline') if w.deadline_at is not None else (w.next_due_at if w.kind in PROBE_KINDS else e.clock.now(),'due')
        elif w.kind=='owner_silent':
            if w.trigger_json.get('builtin'): return w
            last=getattr(e.store.get_session(w.session_key),'last_human_at',None) or e.clock.now()
            point=max(e.clock.now(),last+parse_duration(w.trigger_json.get('after',p.checkin_after_hours*3600)))
        elif w.kind not in TIME_KINDS: return w
        if point is None or w.expires_at is None: return w
        nominal=point
        session=e.store.get_session(w.session_key)
        if p.wake_spacing_minutes>0 and session and (last:=e.last_turn(session,goes_first(w))) is not None:
            point=max(point,last+p.wake_spacing_minutes*60)
        if w.kind in {'at','owner_silent'} or watcher:
            point=max(point,e.clock.now())
            # Message-holding watchers can still do their work during quiet hours.
            if not (watcher and holds_messages(w)):
                from .commands import QUIET_ALL_DAY, wake_quiet_until
                point=wake_quiet_until(e,w,nominal,now=point) or point
                if point == QUIET_ALL_DAY:
                    raise Infeasible(f'{label} held by quiet hours all day')
        max_life=p.max_life_s(w)
        hard_end=(w.created_at or e.clock.now())+max_life
        due_bound=p.due_bound_s(w)
        latest=(w.created_at or e.clock.now())+due_bound
        reminder=p.lifetime_setting(w)=='max_reminder_days' and not w.babysit
        # A long owner reminder's own due may equal its bound; quiet hours and spacing may then hold it into the grace.
        if not w.role and (nominal>latest if reminder else point>=latest):
            raise Infeasible(f'{label} after the maximum lifetime of {due_bound/86400:g} days ({p.lifetime_setting(w)} setting)')
        if not w.role and point>=hard_end:
            raise Infeasible(f'{label} held past the maximum lifetime of {max_life/86400:g} days by quiet hours or wake spacing')
        if point<w.expires_at: return w
        if explicit_expiry or not extend and e.store.get_wake(w.id) is not None:
            local=lambda t: datetime.fromtimestamp(t,p.resolved_timezone()).strftime('%a %d %b %H:%M')
            raise Infeasible(f'{label} after expiry: {local(point)} >= {local(w.expires_at)}; set until.expires to extend it')
        # A long owner reminder keeps the grace a short one has, so downtime at its due time doesn't drop it.
        grace=p.max_lifetime_days*86400 if p.lifetime_setting(w)=='max_reminder_days' and not w.babysit else 3600
        end=min(hard_end,point+grace)
        return replace(w,expires_at=end)

    def receipt(self,w,s):
        """One truthful line from the stored wake and current chat limits."""
        e,p=self.engine,self.engine.policy
        local=lambda t: datetime.fromtimestamp(t,p.resolved_timezone()).strftime('%a %d %b %H:%M')
        def duration(seconds):
            for unit,size in (('d',86400),('h',3600),('m',60)):
                if seconds>=size and seconds%size==0: return f'{seconds/size:g}{unit}'
            return f'{seconds:g}s'
        watcher=w.kind in PROBE_KINDS | EVENT_KINDS
        if w.status=='proposed':
            parts=[f'Not set yet: it is armed only after the owner sends /pulse ok {w.id}.']
            if watcher: parts.append(f'It would wait for {w.kind} events{filter_text(w)}.' if w.kind in EVENT_KINDS else
                                     f'It would check {w.kind} every {duration(w.trigger_json["check_every"])}.')
        elif w.status=='paused': parts=['Paused.']
        elif w.kind=='at': parts=['Already due; awaiting its wake turn.' if w.next_due_at is None else
            'Due now; it fires on the next check.' if w.next_due_at<=e.clock.now() else f'Fires once at {local(w.next_due_at)}.']
        elif w.kind in RECURRING_KINDS:
            parts=[f'Next at {local(w.next_due_at)}'+(' (cron).' if w.kind=='cron' else f', then every {duration(w.eff_interval_s)}.')]
        else:
            first=('Checks now' if w.next_due_at is None or w.next_due_at<=e.clock.now() else f'First check {local(w.next_due_at)}')
            lead=(f'{first}, then every {duration(w.trigger_json["check_every"])}' if w.kind in PROBE_KINDS else
                  f'Waits for {w.kind} events' if watcher else
                  f'Waits for {duration(parse_duration(w.trigger_json.get("after",p.checkin_after_hours*3600)))} of owner silence')
            lead+=filter_text(w)
            parts=[lead+(f'; if nothing happens by {local(w.deadline_at)}, it tells you once' if watcher and w.deadline_at is not None else '')+'.']
        if w.status not in {'proposed','paused'}:
            from .policy import owner_requested
            if owner_requested(w): parts.append('Counts as your own reminder: not muted or capped.')
            elif agreed_watcher(w): parts.append('You asked for this watcher: not muted; daily caps still apply.')
            if w.kind in TIME_KINDS or watcher or w.kind=='owner_silent' and not w.trigger_json.get('builtin'):
                from .commands import QUIET_ALL_DAY, comes_in_quiet_hours, wake_quiet_until
                due=((s.last_human_at or e.clock.now())+parse_duration(w.trigger_json.get('after',p.checkin_after_hours*3600)) if w.kind=='owner_silent' else
                     (w.next_due_at if w.next_due_at is not None else e.clock.now()) if w.kind in TIME_KINDS else
                     w.deadline_at if w.deadline_at is not None else w.next_due_at if w.kind in PROBE_KINDS and w.next_due_at is not None else e.clock.now())
                due=max(due,e.clock.now())
                skip=w.kind in RECURRING_KINDS  # Poller.gate drops a recurring tick in quiet hours before spacing
                release=wake_quiet_until(e,w,due,now=due) if skip and not holds_messages(w) else None
                if release and release!=QUIET_ALL_DAY and release>due: parts.append(f'Quiet hours skip its ticks until {local(release)}.'); due=release
                elif (named:=comes_in_quiet_hours(e,w,due)) is not None and wake_quiet_until(e,w,e.due_at(w),now=due) is None:
                    parts.append(f'{datetime.fromtimestamp(named,e.policy.resolved_timezone()):%H:%M} is in your quiet hours; it comes anyway.')
                if p.wake_spacing_minutes>0 and (last:=e.last_turn(s,goes_first(w))) is not None and not (release and skip and due==release):
                    spacing=last+p.wake_spacing_minutes*60
                    if spacing>due: parts.append(f'Wake spacing holds it until {local(spacing)}.')
                    due=max(due,spacing)
                release=wake_quiet_until(e,w,e.due_at(w),now=due)
                quiet_action='hold its messages' if holds_messages(w) else 'skip its ticks' if skip else 'hold it'
                if release==QUIET_ALL_DAY: parts.append(f'Quiet hours {quiet_action} all day.')
                elif release and release>due: parts.append(f'Quiet hours {quiet_action} until {local(release)}.')
            if p.unanswered_gate(w,s.unanswered_count):
                parts.append('Muted: messages are held; work still runs.' if holds_messages(w) else
                             'Muted: it waits for your reply.' if watcher else
                             'Muted: it runs silently; the result waits for your reply.' if is_promise(w) else
                             'Muted: it is dropped unless you reply first.')
            if p.wake_spacing_minutes>0 and (w.kind in TIME_KINDS or watcher or w.kind=='owner_silent'):
                parts.append(f'Wakes are at least {p.wake_spacing_minutes:g} min apart, so it can land a few minutes late.')
        if w.expires_at is not None:
            year=datetime.fromtimestamp(w.expires_at,p.resolved_timezone()).strftime(' %Y') if w.expires_at-e.clock.now()>300*86400 else ''
            parts.append(f'Expires {local(w.expires_at)}{year}.')
        elif runs_until_stopped(w) and w.max_fires is None: parts.append('Runs until you stop it.')
        if runs_until_stopped(w) and w.max_fires is not None: parts.append(f'Stops after {runs_left(w)}.')
        if w.cancel_on_reply: parts.append('Cancels if you reply.')
        text=' '.join(parts)
        if len(text)>240: text=text.replace('Wakes are at least ','Wakes at least ').replace(' min apart, so it can land a few minutes late.',' min apart; may land a few minutes late.')
        if len(text)>240: text=' '.join(x for x in parts if not x.startswith('Wakes are at least '))
        if len(text)>240 and watcher and holds_messages(w):
            text=text.replace('; if nothing happens by ', '; if no match by ')
        if len(text)>240 and w.status=='proposed' and watcher and len(parts)>2:
            # Before approval the filters matter most: drop the other notes first.
            text=' '.join(parts[:2])
        if len(text)>240 and w.status=='proposed' and watcher and len(parts[0])<200:
            # Keep the whole approval line and as much of the filters as fits, rather than cutting at the last sentence.
            text=(parts[0]+' '+parts[1])[:239]+'…'
        if len(text)>240:
            text=text[:239]
            boundary=text.rfind('. ')
            text=(text[:boundary+1] if boundary>=0 else text)+'…'
        if w.role: text+=f' · role: runs until you or the agent end it (/pulse cancel {w.id})'
        if e.store.backend and w.status == 'active':
            text+=' '+APP_BACKEND_RECEIPT
            if e.other_backend_delivers(): text+='\n'+OTHER_BACKEND_WINDOW
        return text

    def orphan_turn(self,w):
        """An orphaned one-shot that had already come due: its newest superseded turn (by the boundary, or a pause before it)."""
        if w.kind!='at' or w.next_due_at is not None: return None
        turns=[]
        for o in self.engine.store.list_occurrences(w.id):
            if o.dedupe_key.startswith('t:') and o.state=='superseded':
                try: turns.append((float(o.dedupe_key[2:]),o))
                except ValueError: pass
        return max(turns,key=lambda t: t[0]) if turns else None

    def orphan_due(self,w):
        """When an orphaned one-shot was due: its stored due, or the due of the turn it had queued."""
        if w.kind!='at': return None
        if w.next_due_at is not None: return w.next_due_at
        turn=self.orphan_turn(w)
        return turn[0] if turn else None

    def orphan_record(self,w):
        """(status before the boundary, when it was orphaned) as intake recorded them; ('', None) without a record.
        An earlier value is the bare status."""
        raw=self.engine.store.get_meta('orphaned_from:'+w.id) or ''
        try: record=json.loads(raw)
        except ValueError: return raw,None
        if not isinstance(record,dict): return raw,None
        at=record.get('at')
        return str(record.get('status') or ''),(float(at) if isinstance(at,(int,float)) and not isinstance(at,bool) else None)

    def orphan_refusal(self,w,session,*,owner):
        """Shared tool/command check for resuming an orphaned wake; None when it may resume."""
        now=self.engine.clock.now()
        refuse=lambda detail: {'error':'not_resumable','detail':detail}
        if w.session_key!=session.session_key:
            return {'error':'wrong_session','detail':'That wake belongs to another chat; it can only be resumed there.'}
        if w.status!='orphaned': return refuse('Only a paused wake, or one orphaned at a session boundary, can be resumed.')
        if w.status_reason not in ORPHAN_RESUME_REASONS or w.role or w.trigger_json.get('builtin'):
            return refuse(f'Only a wake orphaned by a session switch or /new can be resumed (this one ended: {w.status_reason or "orphaned"}).')
        prior,since=self.orphan_record(w)
        if now-(since if since is not None else w.updated_at or 0)>ORPHAN_RESUME_DAYS*86400:
            return refuse(f'It was orphaned more than {ORPHAN_RESUME_DAYS} days ago.')
        if not owner and prior=='paused':
            return {'error':'needs_owner','detail':f'It was paused before the session boundary; the owner can resume it with /pulse resume {w.id}.'}
        # Only a wake that was running, armed in this chat's live conversation; a proposal or an older orphan is the owner's.
        if not owner and not (prior=='active' and w.armed_session_id and w.armed_session_id==session.current_session_id):
            return refuse(f'It was armed in an earlier conversation; the owner can resume it with /pulse resume {w.id}.')
        skip=lambda reason,detail: {'error':'not_resumable','id':w.id,'skipped':reason,'detail':detail}
        turn=self.orphan_turn(w)
        if turn and (turn[1].started_at is not None or turn[1].delivered):
            return skip('started_before_boundary','Its turn had already started when its conversation ended; it stays ended.')
        if w.kind!='at' and w.expires_at is not None and w.expires_at<=now:
            return skip('expired','Its lifetime ended while it was orphaned; ask the agent to arm it again.')
        due=self.orphan_due(w)
        if due is not None and now-due>ORPHAN_LATE_LIMIT_S:
            return skip('too_late',f'It came due more than {ORPHAN_LATE_LIMIT_S//3600} h ago; it stays ended.')
        return None

    def resumed_status(self,w):
        """The status a resumed orphan returns to: a proposal stays one until /pulse ok; anything else runs."""
        prior,_=self.orphan_record(w)
        # Orphaned before the record existed: the agent's own wake may have been a proposal, so it waits for /pulse ok.
        return 'proposed' if prior=='proposed' or not prior and w.creator=='agent' else 'active'

    def clear_orphan(self,w):
        self.engine.store.connection.execute('DELETE FROM meta WHERE key=?',('orphaned_from:'+w.id,))

    def queue_late(self,w,due):
        """An orphaned one-shot that came due meanwhile fires once now; its key keeps the due, so the turn says it is late."""
        while self.engine.store.get_occurrence(w.id,f't:{due:.17g}') is not None:
            due+=.001
        self.engine.store.add_occurrence(w.id,f't:{due:.17g}')

    def reschedule(self,w,*,late_due=None):
        """Shared tool/command resume: preserve stored one-shot due, fresh key."""
        if late_due is not None:
            # Already due: no next time; the lifetime is re-checked from now, as for a new wake, and queue_late fires it.
            w=self.feasible(replace(w,next_due_at=self.engine.clock.now()),extend=True)
            result=self.prepare(w,{},reschedule=False,reparse_deadline=False)
            return replace(result,wake=replace(result.wake,next_due_at=None))
        if w.kind=='at': w=replace(w,next_due_at=max(w.next_due_at or self.engine.clock.now(),self.engine.clock.now()))
        result=self.prepare(w,{},reschedule=w.kind!='at',reparse_deadline=False)
        if w.kind=='at':
            due=max(w.next_due_at or self.engine.clock.now(),self.engine.clock.now())
            while self.engine.store.get_occurrence(w.id,f't:{due:.17g}') is not None:
                due+=.001
            result=replace(result,wake=replace(result.wake,next_due_at=due))
        return replace(result,wake=self.feasible(result.wake))

    def prepare(self,w,args,*,reschedule=True,reparse_deadline=True):
        e=self.engine
        updates={k:args[k] for k in ('title','note','reason','babysit','urgent') if k in args}
        if 'budget' in args:
            budget = args['budget']
            if set(budget) != {'turns_per_day'} or not w.role:
                raise ValueError('budget.turns_per_day applies to roles')
            if isinstance(budget['turns_per_day'],bool) or not isinstance(budget['turns_per_day'],int):
                raise ValueError('budget.turns_per_day must be an integer')
            updates['budget_turns_per_day'] = budget['turns_per_day']
        trigger=dict(args.get('trigger',w.trigger_json))
        if 'trigger' in args: trigger.pop('named_at',None)  # Set below; the agent may send back what it read.
        if 'trigger' in args and 'event' in trigger:
            raise ValueError('trigger.event is not supported; choose the event with trigger.kind (for example kanban_completed)')
        if 'trigger' in args and set(trigger) - set(PARAMETERS['properties']['trigger']['properties']):
            raise ValueError('unknown trigger parameter')
        if w.trigger_json.get('builtin'):
            trigger['builtin'] = True
        kind=trigger.get('kind',w.kind)
        if w.platform=='telegram' and kind in {'message_edited','reaction'}:
            session=e.store.get_session(w.session_key)
            if session and event_route_refuses(kind,session):
                raise ValueError('This watcher needs an unthreaded shared Telegram session.')
        if any(k in trigger for k in ('task_id','board')):
            if kind not in {'kanban_completed','kanban_blocked','kanban_worker_exited'}:
                raise ValueError('task_id and board apply to kanban triggers')
            if any(not isinstance(trigger[k],str) or not trigger[k].strip() for k in ('task_id','board') if k in trigger):
                raise ValueError('task_id and board must be non-empty strings')
        if 'message_id' in trigger:
            if kind not in {'reaction','message_edited'}:
                raise ValueError('message_id applies to reaction triggers or message_edited triggers')
            if not isinstance(trigger['message_id'],str) or not trigger['message_id'].strip():
                raise ValueError('message_id must be a non-empty string')
        if 'deadline' in args.get('trigger',{}) and kind not in PROBE_KINDS | EVENT_KINDS:
            raise ValueError('deadline works only for watchers (file, process, url, command and event kinds)')
        if kind in {'file','url'} and 'pattern' in trigger:
            pattern=trigger['pattern']
            if not isinstance(pattern,str) or len(pattern)>512: raise ValueError('pattern exceeds 512 characters')
            try: re.compile(pattern)
            except re.error: raise ValueError('invalid pattern') from None
        updates.update(kind=kind,trigger_json=trigger)
        if kind!=w.kind or any(trigger.get(k)!=w.trigger_json.get(k) for k in ('path','url','command','pattern','pid','cwd','fire_on')):
            updates['probe_state_json']=None
        if 'after' in trigger: parse_duration(trigger['after'])
        if kind in {'every','self'}:
            every=trigger.get('every')
            if isinstance(every,str) and ' at ' in every:
                every,trigger['at']=every.split(' at ',1)
                trigger['every']=every
            if every is not None:
                duration=parse_duration(every)
                if 'trigger' in args or w.base_interval_s is None:
                    updates.update(base_interval_s=duration,eff_interval_s=duration)
            elif kind=='every' and w.base_interval_s is None:
                raise ValueError('every requires a duration')
        elif kind=='cron' and (w.kind,w.trigger_json.get('cron'))!=(kind,trigger.get('cron')):
            # Other clock times start afresh: the interval of an old `every 7d` would let a daily cron come once a week.
            updates.update(base_interval_s=None,eff_interval_s=None)
        pacing=args.get('pacing',{})
        for key,attr in (('min','pacing_min_s'),('max','pacing_max_s')):
            if key in pacing:
                updates[attr]=parse_duration(pacing[key])
        until=args.get('until',{})
        if names_end(until): updates['expires_at']=parse_at(until['expires'],now=e.clock.now(),timezone=e.policy.resolved_timezone())
        # "none" takes a repeating wake's end away again (#514); what isn't the owner's gets the usual one back from the policy.
        elif 'expires' in until and kind in RECURRING_KINDS: updates['expires_at']=None
        if 'max_fires' in until: updates['max_fires']=None if until['max_fires']==0 and until['max_fires'] is not False else until['max_fires']
        if 'owner_replies' in until: updates['cancel_on_reply']=until['owner_replies']
        if 'deadline' in trigger and reparse_deadline:
            updates['deadline_at']=parse_at(trigger['deadline'],now=e.clock.now(),timezone=e.policy.resolved_timezone())
        if kind=='command':
            mode=trigger.get('fire_on','change')
            if mode not in ('change','success','failure','json'):
                raise ValueError(f"invalid fire_on '{mode}': use failure (alert when the command exits nonzero), success, change, or json")
            argv=trigger.get('command')
            if not e.policy.source_command:
                raise ValueError('command watchers are turned off in this profile\'s settings')
            if not isinstance(argv,list) or not all(isinstance(x,str) for x in argv) or not e.policy.command_allowed(argv):
                # Tell the agent what would work: cwd instead of `git -C <repo>`, and the allowed commands. Only each
                # entry's program and first word are shown, so an argument configured later in an entry never reaches the model.
                hint=('; drop git -C and set the cwd field to the repository'
                      if isinstance(argv,list) and argv and argv[0]=='git' and '-C' in argv else '')
                allowed=', '.join(dict.fromkeys(' '.join(entry.split()[:2]) for entry in e.policy.probe_commands.split(',') if entry.strip()))
                raise ValueError('command probe is not allowlisted'+hint+(f' (allowed: {allowed[:300]})' if allowed else ''))
            raw=trigger.get('cwd')
            if raw is not None and not isinstance(raw,str): raise ValueError('command cwd must be a directory')
            home=e.ctx._manager.home_path
            try: cwd=Path(raw or home).expanduser()
            except RuntimeError: raise ValueError('command cwd must be a directory') from None  # ~unknown-user
            if not cwd.is_absolute(): cwd=Path(home)/cwd
            if not cwd.is_dir(): raise ValueError('command cwd must be a directory')
        if 'refire_after' in trigger and (kind!='command' or trigger.get('fire_on')!='json'
                or not 3600 <= parse_duration(trigger['refire_after']) <= 86400):
            raise ValueError('refire_after applies to JSON commands and must be between 1h and 24h')
        if kind=='url':
            from .probes import classify_url
            classify_url(trigger.get('url'), e.policy.url_allow_private)
        if kind=='file':
            from .probes import file_path, check_file_read
            from .registration import home_scope
            home=e.ctx._manager.home_path
            with home_scope(home):
                path=file_path(trigger.get('path'), home)
                check_file_read(path)
                if path.exists() and not path.is_file(): raise ValueError('file probe requires a regular file')
        if kind=='process':
            try:
                import psutil  # Hermes-provided, only this kind needs it.
            except Exception as exc:
                raise ValueError('process wakes require Hermes-provided psutil') from exc
            pid=trigger.get('pid')
            if isinstance(pid,bool) or not isinstance(pid,int) or pid<=0:
                raise ValueError('process requires a positive pid')
            if w.kind!='process' or w.trigger_json.get('pid')!=pid or not w.probe_state_json:
                try:
                    created=psutil.Process(pid).create_time()
                except (psutil.NoSuchProcess,psutil.ZombieProcess):
                    created=None
                updates['probe_state_json']={'create_time':created}
        if not updates.get('note',w.note): raise ValueError('note is required')
        candidate=replace(w,**updates)
        result=e.policy.clamp(candidate,cache_ttl=e.timing(candidate)['cache_ttl'])
        w=result.wake
        if reschedule:
            now,tz=e.clock.now(),e.policy.resolved_timezone()
            if kind=='at':
                if 'at' not in trigger: raise ValueError('at requires a time, for example {"kind": "at", "at": "in 20m"}')
                due=parse_at(trigger['at'],now=now,timezone=tz)
                w=replace(w,trigger_json={k:v for k,v in w.trigger_json.items() if k!='named_at'}
                          | ({'named_at':due} if names_a_clock_time(trigger['at']) else {}))  # Quiet hours don't hold the owner's own then (#487).
            elif kind in {'every','self'}:
                due=next_every(now,w.eff_interval_s,anchor=trigger.get('at') if kind=='every' else None,timezone=tz,
                               since=None if 'trigger' in args or w.status=='proposed' else w.next_due_at,**e.timing(w))
            elif kind=='cron':
                due=governor.first_cron(e,w,w.eff_interval_s)
            elif kind in PROBE_KINDS: due=now
            else: due=None
            w=replace(w,next_due_at=due)
        feasible=self.feasible(w,explicit_expiry=names_end(until))
        if feasible.expires_at!=w.expires_at:
            result.clamped['expires']=f'{feasible.expires_at} (covers the first due time)'
        return replace(result,wake=feasible)

    def respond(self,args,flight):
        e=self.engine
        if flight is None or flight.invalid:
            return dict(NOT_IN_FLIGHT)
        o=e.store.get_occurrence(flight.wake_id,flight.dedupe_key)
        if o is None or o.state!='started' or o.attempt!=flight.attempt:
            return dict(NOT_IN_FLIGHT)
        outcome=args.get('outcome')
        if outcome not in {'no_change','progress','done','blocked','needs_attention'} or not isinstance(args.get('notify'),bool):
            raise ValueError('respond needs outcome and boolean notify')
        summary=args.get('summary','')
        if not isinstance(summary,str) or len(summary)>280: raise ValueError('summary exceeds 280 characters')
        changes={'outcome':outcome,'notify':args['notify'],'summary':summary}
        w=e.store.get_wake(o.wake_id)
        if o.outcome is None and w.status in {'paused','cancelled'} and w.status_reason not in {'agent','agent_timed'}:
            changes['force_silent']=True
        clamps={}
        if w.kind=='at': changes['next_check_s']=None  # A second respond replaces the first, a put-off included.
        scratch=args.get('scratch')
        if scratch is not None:
            if not isinstance(scratch,str): raise ValueError('scratch must be text')
            if len(scratch)>4000: clamps['scratch']='length → 4000'
            scratch=scratch[:4000]
        if 'next_check' in args:
            w=e.store.get_wake(o.wake_id)
            if w.kind == 'at':
                again,note=e.later(w,o,args)
                if note: clamps['next_check']=note
                changes['next_check_s']=again
            elif w.kind not in RECURRING_KINDS:
                clamps['next_check']='next_check ignored: not recurring'
            elif w.kind == 'cron':
                # The governor schedules cron from its expression; accepting a pace here would be a silent no-op.
                clamps['next_check']='next_check ignored: a cron wake follows its schedule; update the trigger to change it'
            elif w.kind == 'every' and only_owner_ends(w):
                # A next check would skip runs the owner counts on, without their knowing (#473).
                clamps['next_check']=("next_check ignored: the owner set how often this comes, and next_check can't change it. For one more "
                                      'reminder sooner, arm a one-time wake. To skip the next one of a daily reminder, the owner can send '
                                      f'/pulse pause {w.id} for 1d, or ask you in their next message')
            else:
                requested=parse_duration(args['next_check'])
                bounded=max(requested,w.pacing_min_s or e.policy.interval_floor(w))
                if w.pacing_max_s is not None: bounded=min(bounded,w.pacing_max_s)
                from .cache import interval
                bounded=interval(w,bounded,e.timing(w)['cache_ttl'],e.timing(w)['minimum_s'])
                changes['next_check_s']=bounded
                if requested!=bounded: clamps['next_check']=f'{requested} → {bounded} (pacing)'
                if w.kind=='every' and requested<(w.base_interval_s or 0):
                    # The governor never runs an `every` wake sooner than its own interval (#407).
                    clamps['next_check']='next_check ignored: this wake runs at its own interval or later; update the trigger to change it'
        if not e.store.update_occurrence(o.wake_id,o.dedupe_key,'started',attempt=o.attempt,**changes):
            return dict(NOT_IN_FLIGHT)
        if scratch is not None: flight.scratch=scratch
        result={'ok':True,'clamped':clamps}
        o=e.store.get_occurrence(o.wake_id,o.dedupe_key)
        if not o.force_silent and not flight.owner_replied and (said:=e.said_already(w,o)):
            result['not_sent']=(f"Your reply won't be sent: this summary is the same as at {datetime.fromtimestamp(said.ended_at,zone(e.policy.resolved_timezone())):%a %H:%M}, "
                                'and the owner got that message. If they should hear it again, respond again with a summary that says what is new, or which time this is.')
            if w.platform in LOCAL_SURFACES: result['not_sent']+=' Otherwise reply with exactly [SILENT]: this app window shows anything you write.'
        if w.kind=='at' and changes['next_check_s']:
            due,quiet=e.comes_back(w,changes['next_check_s'])
            e.store.set_meta('back_at:'+o.id,str(due))  # What the agent is told is what happens, however long the turn still runs.
            back=f"{datetime.fromtimestamp(due,zone(e.policy.resolved_timezone())):%a %H:%M}"
            result['later']=(f'Put off, but quiet hours hold it until {back}. If that is too late, respond again with notify=true and say it now.' if quiet else
                             f'Put off: this same wake comes back about {back}. Nothing is sent now.')
            if w.status=='paused': result['later']='Put off, but this wake is paused: it comes back only once it is resumed. Nothing is sent now.'
            if w.cancel_on_reply: result['later']+=' It is cancelled if the owner writes first, as it was set up.'
        elif w.kind=='at' and not e.moved(w,o) and 'next_check' not in args and not args['notify'] and args['outcome']!='done' and owner_class(w):
            result['ends']=('This ends the reminder: it does not come back and the owner has not been told. '
                            'Respond again with '+('next_check to put it off, or ' if e.put_offs_left(w) else '')+'notify=true to say it now.')
        elif (outcome=='done' and only_owner_ends(w) and w.status=='active' and w.next_due_at is not None
                and (w.max_fires is None or w.fires<w.max_fires) and (w.expires_at is None or w.next_due_at<w.expires_at)):
            result['stays']=("Done for this time. It is the owner's repeating reminder, so this doesn't end it. "
                             f'Only the owner ends it: with /pulse stop {w.id}, or by asking you in a message of their own.')
        if (is_promise(w) and args['notify'] and o.held_reason.startswith('message_held:')
                and (outcome=='no_change' or not summary.strip())):
            result['held']=('Messages are held, and this answer keeps nothing for the owner. '
                            'Respond again with a plain-sentence summary and an outcome other than no_change.')
        return result
