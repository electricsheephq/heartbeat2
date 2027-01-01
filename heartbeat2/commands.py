"""Compact /pulse controls; gateway-bound session is the only authority."""
from contextlib import nullcontext
from copy import copy
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
import re

from .model import Wake, Session, Occurrence, TIME_KINDS, RECURRING_KINDS, EVENT_KINDS, PROBE_KINDS, FINISHED_WAKE_STATUSES, RUN_KEY_PREFIX, RUN_PAYLOAD, AWAITING_OWNER, span_next_due
from . import delivery, fallback, governor
from . import cache
from .grants import (GROUP_ALONE, UNGRANTED, FALLBACK_ACTIONS, PRIVATE_ACTIONS, PRIVATE_BEST_EFFORT, PRIVATE_CLOSED, PRIVATE_GROUP_CONFIRM, PRIVATE_GROUP_UNSUPPORTED, PRIVATE_LOCAL_UNSUPPORTED, TELEGRAM_GROUP_TYPES,
                     armed_thread, authorize, dm_only_refuses, event_route_refuses, grant_scope, groups_keep_senders_apart,
                     observed_thread, private_status, requested_action, thread_unknown)
from .policy import BACKEND_SCHEDULE_ONLY, runs_until_stopped, INJECTION_CONFIG, LOCAL_SURFACES, MESSAGING_PLATFORMS, deliverable_platform, platform_refusal, session_platform, owner_class, owner_requested, agreed_watcher, asked_in_chat, cap_counts, is_keep_warm, is_owner, is_watcher, sleeps, nearly_full, only_owner_ends, owner_recurring
from .schedule import parse_duration, quiet_end, local_day, local_neighbours, next_cron, next_every, _DURATION, zone
from .tool import session_env, Infeasible, filter_text, OTHER_BACKEND_WINDOW, backend_reinject_note, pause_skip_notice, ORPHAN_RESUME_REASONS

DURATIONS = _DURATION.pattern+r'(?:\s*(?:,\s*)?(?:and\s*)?'+_DURATION.pattern+r')*'  # one way to split whitespace: linear
LIST_RECENT_FINISHED = 10
FINISHED_STATUSES = FINISHED_WAKE_STATUSES
QUIET_ALL_DAY = float('inf')
NAMED_LATE_S = 3600  # a reminder this late is no longer at the time its owner named
AWAITING_OWNER_TEXT = 'waiting for your next message in this chat'
HELP = ('/pulse status | desk | list [all] | ledger [7d] | why <id> | add in 2h <note> | '
        'add every 1d at 09:00 <note> | add when silent 24h <note> | '
        'role every 1d [at 09:00] <charter> | role self <charter> | budget <id> <n>/day | '
        'run <id> (queue now, usual checks) | test <id> (preview, nothing sent) | '
        'pause|resume|cancel <id|all> [for 3d] | resume orphaned | off|on | warm on|off (keep this chat\'s cache warm) | owntime on|off | span [end] | '
        'quiet <22:00-07:30|off|default|for 3h> | timezone default | ok|keep|slow|stop|watch <id>')


def messages_count(delivered, in_flight, cap):
    """Messages sent today against the cap. A running wake turn holds a slot until it ends; show it as in progress, not sent."""
    sent = max(0, delivered - in_flight)
    return f'{sent}/{cap}' + (f' (+{in_flight} in progress)' if in_flight else '')


def quiet_until(engine, session_key, *, urgent=False, now=None, timed=True):
    if urgent and engine.policy.quiet_hours_urgent: return None
    now = engine.clock.now() if now is None else now
    override = json.loads(engine.store.get_meta('quiet:'+session_key) or '{}')
    until = override['until'] if timed and override.get('until', 0) > now else None
    at = until if until is not None else now
    extra = override.get('ranges', ())
    if not extra:
        end = (quiet_end(at, override['range'], engine.policy.resolved_timezone()) if 'range' in override
               else engine.policy.quiet_until(urgent=urgent, now=at))
        return end if end is not None else until
    ranges = tuple(filter(None, (override.get('range', engine.policy.quiet_hours), *extra)))
    if not ranges: return until
    tz = engine.policy.resolved_timezone()
    if len(ranges) == 1:
        end = quiet_end(at, ranges[0], tz)
        return end if end is not None else until
    # Each window ends once per local day. Allow extra passes for a clock change at a day boundary.
    for _ in range(3 * len(ranges)):
        end = None
        for window in ranges:
            release = quiet_end(at, window, tz)
            if release is not None and (end is None or release > end):
                end = release
        if end is None: return at if at > now else None
        at = end
    return QUIET_ALL_DAY


def asked_in_quiet_hours(engine, w, due, now):
    """Whether this is a one-time reminder the owner asked for during these quiet hours, for a time before they end: it can only
    have meant now, so they don't hold it (#418). One still waiting in a later night's quiet hours is held like any other."""
    if w.kind != 'at' or not owner_class(w): return False
    hours_end = lambda at: quiet_until(engine, w.session_key, now=at, timed=False)
    asked = hours_end(w.created_at or engine.clock.now())  # A wake that isn't stored yet is asked for now.
    return asked is not None and asked == hours_end(due) == hours_end(now)


def named_times(engine, w, due):
    """The times the owner named for a repeating wake, seven from `due` on. Empty when `due` isn't one of them: it has no time of
    day ("every 1d" wanders through the day), the agent put it off, or it was queued by hand."""
    tz, trigger = engine.policy.resolved_timezone(), w.trigger_json
    if w.kind == 'cron':
        own, after = local_neighbours(w, due, tz) is None, lambda t: next_cron(trigger['cron'], now=t, timezone=tz)
    else:
        after = lambda t: next_every(t, w.base_interval_s, anchor=trigger['at'], timezone=tz, since=due)
        own = bool(w.kind == 'every' and trigger.get('at') and w.base_interval_s) and due in (after(due - 1), after(due - w.base_interval_s))
    times = [due] if own else []
    while own and len(times) < 7: times.append(after(times[-1]))  # Four hours apart, a day has six times at most.
    return times


def at_named_time(engine, w, due, now):
    """Whether this is a reminder the owner set or asked for that comes now, at a time they named: quiet hours don't hold it. A repeating one
    would never come otherwise (#475). One that comes more often than every four hours still pauses at night, and
    any that is over an hour late (HeartBeat was down, say) no longer comes at the time they named."""
    if w.kind == 'at':
        # "Thursday at 6": they knew it was in the night. A second try or a put-off comes too, in the same quiet hours (#487).
        named, hours_end = w.trigger_json.get('named_at'), lambda at: quiet_until(engine, w.session_key, now=at, timed=False)
        if named is None or not owner_class(w) or now - due > NAMED_LATE_S: return False
        return due == named or hours_end(named) is not None and hours_end(named) == hours_end(due)
    if w.kind not in RECURRING_KINDS or not (is_owner(w) or owner_recurring(w)) or now - due > NAMED_LATE_S: return False
    if not named_times(engine, w, due): return False
    if w.kind == 'every': return w.base_interval_s >= governor.NAG_S
    # A cron's gaps, counted on a clock that is never changed: an hour that repeats or is missing once a year doesn't count.
    at, times = datetime.fromtimestamp(due, engine.policy.resolved_timezone()).replace(tzinfo=timezone.utc).timestamp() - 86400, []
    while len(times) < 8:
        at = next_cron(w.trigger_json['cron'], now=at, timezone='UTC'); times.append(at)
    return all(b - a >= governor.NAG_S for a, b in zip(times, times[1:]))


def comes_in_quiet_hours(engine, w, due):
    """The first of a reminder's named times that quiet hours cover and that comes anyway, or None."""
    if not at_named_time(engine, w, due, due): return None
    times = [due] if w.kind == 'at' else named_times(engine, w, due)
    return next((t for t in times if quiet_until(engine, w.session_key, urgent=w.urgent, now=t, timed=False) is not None
                 and wake_quiet_until(engine, w, t, now=t) is None), None)


def night_reminders(engine, key):
    """The end of the answer to `/pulse quiet 22:00-08:00`: the owner's reminders that these hours don't hold."""
    chat = engine.store.get_session(key)
    if chat is None or not chat.enabled: return ''
    def at_night(w):
        due = w.next_due_at  # Asked for in these quiet hours, or urgent: neither needs a named time.
        if quiet_until(engine, key, now=due, timed=False) is not None and wake_quiet_until(engine, w, due, now=due) is None: return due
        return comes_in_quiet_hours(engine, w, due)
    came = sorted(((t, w) for w in engine.store.list_wakes(key) if w.status == 'active' and w.kind in TIME_KINDS and w.next_due_at is not None
                   and (owner_class(w) or only_owner_ends(w)) and (t := at_night(w)) is not None), key=lambda x: x[0])
    if not came: return ''
    when = lambda t, w: f'{datetime.fromtimestamp(t, engine.policy.resolved_timezone()):{"%a %d %b %H:%M" if w.kind == "at" else "%H:%M"}}'
    names = ', '.join(f'"{_clip(_oneline(w.title or w.note), 40)}" ({when(t, w)})' for t, w in came[:3])
    return f' Still coming then: {names}' + (f' and {len(came) - 3} more (/pulse list)' if len(came) > 3 else '') + '.'


def still_arrives(engine, w, now):
    """Whether this reminder of the owner's is due in the quiet hours that run now, and they don't hold it."""
    due, hours_end = w.next_due_at, lambda at: quiet_until(engine, w.session_key, now=at, timed=False)
    if due is None or wake_quiet_until(engine, w, due, now=due) is not None: return False
    return asked_in_quiet_hours(engine, w, due, now) or hours_end(due) == hours_end(now) is not None and at_named_time(engine, w, due, due)


def wake_quiet_until(engine, w, due, *, now=None):
    """quiet_until for one wake that is due at `due`. A `/pulse quiet for 3h` holds even a reminder that quiet hours don't,
    until its own end: nothing stored says whether it was sent before or after the reminder was asked for."""
    now = engine.clock.now() if now is None else now
    release = quiet_until(engine, w.session_key, urgent=w.urgent, now=now)
    if release is None or not (asked_in_quiet_hours(engine, w, due, now) or at_named_time(engine, w, due, now)): return release
    until = json.loads(engine.store.get_meta('quiet:'+w.session_key) or '{}').get('until', 0)
    if until <= now: return None
    # A one-time reminder that is over an hour late when the hold ends waits for the quiet hours after it as well.
    return until if w.kind != 'at' or asked_in_quiet_hours(engine, w, due, until) or at_named_time(engine, w, due, until) else release


def quiet_window(store, policy, key, now):
    """The quiet-hours range that applies in this chat and where it comes from, as quiet_until applies it (#173).

    A chat range or off override wins over the profile's range; a `quiet for` override holds messages until its end
    and leaves the range as it is. Returns (range, source, until): range '' means quiet hours are off."""
    override = json.loads(store.get_meta('quiet:'+key) or '{}')
    until = override['until'] if override.get('until', 0) > now else None
    if 'range' in override:
        return ', '.join((override['range'], *override.get('ranges', ()))), 'chat override', until
    source = policy.quiet_hours_source() if hasattr(policy, 'quiet_hours_source') else 'settings'
    if override.get('ranges'):
        return ', '.join(filter(None, (policy.quiet_hours, *override['ranges']))), source + ' + chat override', until
    return policy.quiet_hours, source, until


# Reasons that read better spelled out in /pulse list and status (#230).
STATUS_REASON_TEXT = {'missed': 'missed: too late after HeartBeat or the gateway was down'}

def _activation(engine, session, wake):
    if not session.enabled: raise ValueError('this chat is off; use /pulse on')
    if engine.store.backend:
        if not engine.eligible():
            from .tool import APP_BACKEND_REFUSAL
            raise ValueError(APP_BACKEND_REFUSAL)
        if is_keep_warm(wake) or wake.trigger_json.get('own_time'):
            raise ValueError('backend_schedule_only\n'+BACKEND_SCHEDULE_ONLY)
    active_count, global_active_count = cap_counts(engine.store, session.session_key, exclude_id=wake.id, for_owner=True)
    gate = engine.policy.creation_gate(session_key=session.session_key, platform=session.platform,
        chat_type=session.chat_type, allow_gateway_injection=engine.injection_allowed(),
        creator='user', kind=wake.kind,
        active_count=active_count, global_active_count=global_active_count, backend=engine.store.backend,
        store=engine.store, session=session)
    if not gate.allowed: raise ValueError(gate.reason + ('\n'+gate.detail if gate.detail else ''))
    if event_route_refuses(wake.kind, session): raise ValueError('This watcher needs an unthreaded shared Telegram session.')


def _reschedule(engine,wake,late_due=None):
    return engine.tool.reschedule(wake,late_due=late_due)


def resume_timed(engine):
    """Only command or agent_timed pauses with an explicit timer may auto-resume."""
    for wake in engine.store.list_wakes(status='paused'):
        until = float(engine.store.get_meta('resume_after:'+wake.id) or 0)
        if not until or until > engine.clock.now() or wake.status_reason not in {'command','agent_timed'}: continue
        session = engine.store.get_session(wake.session_key)
        if session is None: continue
        try:
            _activation(engine, session, wake)
            candidate = _reschedule(engine,wake).wake
        except Infeasible:
            if engine.store.cas_wake(wake.id,'paused',expected_version=wake.version,status='expired',status_reason='expired'):
                engine.cancel_occurrences(wake.id,'expired')
                engine.store.set_meta('resume_after:'+wake.id,'')
                engine.notice(wake.session_key,f'A paused wake ({wake.id}) could not resume before it expires, so it ended.')
            continue
        except (ValueError, TypeError, KeyError):
            continue
        if engine.store.cas_wake(wake.id, 'paused', expected_version=wake.version,
            status='active', status_reason='', **{name:getattr(candidate,name) for name in
                ('next_due_at','deadline_at','base_interval_s','eff_interval_s','pacing_min_s','pacing_max_s','expires_at','max_fires','trigger_json')}):
            engine.store.set_meta('resume_after:'+wake.id, '')


def _oneline(text):
    return ' '.join(text.split())


def _clip(text, limit):
    """Shorten text at the last word break (any whitespace) within limit and mark the cut with "…".
    A single word longer than the limit is cut inside the word."""
    if len(text) <= limit: return text
    head = text[:limit-1]
    brk = re.search(r'\s\S*$', head)
    cut = head[:brk.start()] if brk and brk.start() > 0 else head
    return cut.rstrip(' \t\r\n.,;:·') + '…'


def _time(engine, epoch, *, compact=False):
    if epoch is None: return 'none'
    tz = engine.policy.resolved_timezone()
    fmt = ('%H:%M' if local_day(epoch,tz)==local_day(engine.clock.now(),tz) else '%a %H:%M') if compact else '%Y-%m-%d %H:%M %Z'
    return datetime.fromtimestamp(epoch,tz).strftime(fmt)


def _span_line(engine, span, occurrences):
    start, end = (_time(engine, t, compact=True) for t in (span.opened_at, span.ends_at))
    starts = ', '.join(_time(engine, o.started_at, compact=True) for o in occurrences if o.started_at is not None)
    return (f'Span: {start}–{end} · {engine.store.span_turns_used(occurrences)}/{span.turns_max} turns'
            f' · Started: {starts or "none"}')


def _span_command(engine, key, rest):
    store = engine.store
    spans = store.span_list(key)
    current = next((span for span in spans if span.closed_at is None), None)
    if rest == 'end':
        if current is None: return 'No open own-time span.'
        store.span_close(current, 'owner_ended')
        engine.signal()
        return 'Own-time span ended.'
    if rest: raise ValueError('span expects no arguments or end')
    lines = []
    if current is None:
        lines.append('No open own-time span.')
    else:
        occurrences = store.span_occurrences(current.id)
        lines.append(_span_line(engine, current, occurrences))
        latest = occurrences[-1] if occurrences else None
        due = max(engine.clock.now(), span_next_due(current, occurrences))
        if latest and latest.state in {'claimed','started'}:
            next_turn = 'in flight'
        elif latest and latest.state == 'pending' and engine.clock.now() < current.ends_at:
            next_turn = 'queued' + (f' ({latest.error})' if latest.error else '')
        elif store.span_turns_used(occurrences) >= current.turns_max or due >= current.ends_at:
            next_turn = 'none'
        else:
            next_turn = _time(engine, due, compact=True)
        lines.append(f'Next: {next_turn}')
    last_closed = max((span for span in spans if span.closed_at is not None),
                      key=lambda span: span.closed_at, default=None)
    lines.append(f'Today: {engine.span_count_today(key)}/{engine.policy.own_time_spans_per_day} spans')
    lines.append(f'Last close: {last_closed.close_reason if last_closed else "none"}')
    return '\n'.join(lines)


def _paused(engine, wake, *, compact=False):
    # Only a governor pause takes keep; explicit command/agent timers may auto-resume.
    if wake.status_reason.startswith('governor:'): return 'paused · resumes on keep/resume'
    until = float(engine.store.get_meta('resume_after:'+wake.id) or 0) if wake.status_reason in {'command','agent_timed'} else 0
    return f'paused · resumes {_time(engine, until, compact=compact)} or on resume' if until else 'paused · resumes on resume'


def _role_today(engine, wake):
    """(turns today, daily budget) for a role; the poller rests a role once today reaches its budget."""
    return engine.store.dispatches_today(wake.id, engine.policy.resolved_timezone()), engine.policy.role_budget(wake)


def _resting(engine, wake, today_budget=None):
    """True for an active role that has used today's budget: it takes no turn until tomorrow, whatever next_due_at says.
    Pass the (today, budget) pair already read for this render so the header and the row agree across midnight."""
    if not wake.role or wake.status != 'active': return False
    today, budget = today_budget or _role_today(engine, wake)
    return today >= budget


def _sleeping(engine, wake):
    """True for an active wake the gate holds because the chat is asleep (#62): it takes no turn until the owner writes.
    A report-back still runs for results of watchers the owner asked for, as the gate allows."""
    if wake.status != 'active' or not sleeps(wake): return False
    if not engine.policy.asleep(engine.store.get_session(wake.session_key), engine.clock.now()): return False
    from .desk import agreed_reports
    return not (wake.trigger_json.get('report_back') and agreed_reports(engine.store, wake.session_key))


def _item(engine, wake, today_budget=None):
    today_budget = (today_budget or _role_today(engine, wake)) if wake.role else None
    if wake.status in FINISHED_STATUSES: due = ''
    elif wake.status == 'paused': due = _paused(engine, wake)
    elif today_budget and wake.status == 'active' and today_budget[0] >= today_budget[1]: due = 'resting until tomorrow'
    elif (runs_until_stopped(wake) and wake.status == 'active' and (wake.max_fires is not None and wake.fires >= wake.max_fires
            or None not in (wake.expires_at,wake.next_due_at) and wake.next_due_at >= wake.expires_at)): due = 'no further run'
    else: due = 'next '+_time(engine,wake.next_due_at or wake.deadline_at)
    role = f' · today {today_budget[0]}/{today_budget[1]}' if today_budget else ''
    if is_keep_warm(wake) and wake.status == 'active' and wake.next_due_at is None: due = 'no ping due now: ' + _no_ping_reason(engine, wake)
    kind = 'keep-warm' if is_keep_warm(wake) else wake.kind
    if wake.kind == 'cron' and (days := _cron_days(wake.trigger_json.get('cron', ''))): kind += f' ({days})'
    held = app_closed_hold(engine, wake)
    if not engine.store.backend and wake.chat_type!='dm' and wake.platform in MESSAGING_PLATFORMS:
        chat=engine.store.get_session(wake.session_key)
        if any(engine.awaiting_owner(o,chat) for o in engine.store.list_occurrences(wake.id,state='pending')):
            held='held: '+AWAITING_OWNER_TEXT
    if not held and _sleeping(engine, wake): held = 'asleep until you write'
    if note := backend_reinject_note(engine.store, wake):
        held = ' · '.join(filter(None, (held, note)))
    return f'{wake.id} {wake.status} · {_oneline(wake.title) or _clip(_oneline(wake.note),60)} · ' + ('role · ' if wake.role else '') + kind + filter_text(wake, limit=24) + (f' · {due}' if due else '') + _ends(engine,wake) + role + _asked(engine,wake) + (f' · {STATUS_REASON_TEXT.get(wake.status_reason, wake.status_reason)}' if wake.status_reason else '') + (' · '+held if held else '')


def _ends(engine, wake):
    """The end somebody chose for a repeating reminder of the owner's (#514); without one it runs until they stop it."""
    if not runs_until_stopped(wake) or wake.status in FINISHED_STATUSES: return ''
    from .tool import runs_left
    end = ''
    if wake.expires_at is not None:
        at = datetime.fromtimestamp(wake.expires_at, engine.policy.resolved_timezone())  # Midnight belongs to the day before: "until Friday".
        end = f' · ends after {at-timedelta(days=1):%Y-%m-%d}' if (at.hour,at.minute) == (0,0) else f' · ends {_time(engine,wake.expires_at)}'
    return end + (f' · {runs_left(wake)}' if wake.max_fires is not None and wake.fires < wake.max_fires else '')


def _asked(engine, wake):
    """That the owner asked for this in chat, and for a recurring reminder in which message (#467)."""
    if owner_requested(wake) or agreed_watcher(wake): return ' · you asked'
    if not asked_in_chat(wake): return ''
    try: at, mid = json.loads(engine.store.get_meta('asked_by:'+wake.id) or 'null')
    except (ValueError, TypeError): return ' · you asked'
    when = datetime.fromtimestamp(at, engine.policy.resolved_timezone()).strftime('%a %d %b %H:%M')
    return f' · you asked {when}' + (f' (message {mid})' if mid else '')


def app_closed_hold(engine, wake):
    if wake.platform not in LOCAL_SURFACES or wake.status != 'active' or is_keep_warm(wake): return ''
    since = [float(stamp) for o in engine.store.list_occurrences(wake.id, state='pending')
             if o.error == 'app_closed' and (stamp := engine.store.get_meta('held_since:'+o.id))]
    if engine.store.backend:
        from .notifier import ACCEPTED_HOLD_TEXT
        accepted = [float(stamp) for o in engine.store.list_occurrences(wake.id, state='claimed')
                    if o.error == 'app_closed' and (stamp := engine.store.get_meta('held_since:'+o.id))]
        if accepted:
            return 'held since '+_time(engine,min(accepted))+' · '+ACCEPTED_HOLD_TEXT
    return 'held: app window is closed · since '+_time(engine,min(since)) if since else ''


def _gate_details(engine,wake):
    s=engine.store
    if target:=engine.gate_target(wake):
        # A gate has no occurrences of its own, so its latest check is the only place a failed probe shows.
        check=json.loads(s.get_meta('gate_check:'+wake.id) or '{}')
        line=(f'\nGate for role {target} · last check {_time(engine,check.get("at"))}, '
              f'{check.get("result","not checked")}, {check.get("count",0)} items')
        return line+(f' · held: {check["held"]}' if check.get('held') else '')
    if not wake.role: return ''
    gates=[gate for gate in s.list_wakes(wake.session_key) if gate.status not in FINISHED_STATUSES
           and engine.gate_target(gate)==wake.id]
    if not gates: return ''
    inbox=json.loads(s.get_meta('handoff_in:'+wake.id) or '[]')
    lines=[]
    for gate in gates:
        check=json.loads(s.get_meta('gate_check:'+gate.id) or '{}')
        handed=json.loads(s.get_meta('gate_handed:'+gate.id) or '{}')
        new=sum(item['items_new'] for item in inbox if item.get('gate') and item['from']==gate.id)
        next_refire=(handed['at']+parse_duration(gate.trigger_json.get('refire_after','4h'))
                     if handed.get('items') and check.get('count') else None)
        lines.append(f'Gate {gate.id}: last check {_time(engine,check.get("at"))}, '
                     f'{check.get("result","not checked")}, {check.get("count",0)} items · '
                     f'{new} new items since last turn · next re-fire {_time(engine,next_refire)}')
        if wake.status=='paused':
            lines[-1]+=f' · held: {check.get("held") or wake.status_reason or "paused"}'
            if check.get('new'): lines[-1]+=f' · {check["new"]} new waiting'
    return '\n'+'\n'.join(lines)


def _occurrences(engine, wake):
    reasons={'held_unanswered':'held: waiting for your reply', 'held_daily_cap':'held: waiting for daily capacity', 'held_for_reminders':"held: the day's last turns or messages are kept for your repeating reminders", 'held_paused':'held: wake paused',
        'app_closed':'held: app window is closed', 'held_asleep':'held: chat asleep until you write',
        AWAITING_OWNER:'held: '+AWAITING_OWNER_TEXT,
        'asleep':'dropped: chat asleep (no message from you for '+str(engine.policy.sleep_after_days)+'+ days)',
        'unanswered':'dropped: unanswered mute', 'daily_model_cap':f'dropped: daily model cap ({engine.policy.max_model_wakes_per_day})', 'kept_for_reminders':"left out: the day's last turns or messages are kept for your repeating reminders",
        'daily_message_cap':f'dropped: daily message cap ({engine.policy.max_messages_per_day})', 'expired_held':'expired while held'}
    def held_clause(o):
        held = o.held_reason
        if not held or held == o.error: return ''
        if held in {'held_unanswered','held_daily_cap','held_for_reminders','held_paused','held_asleep',AWAITING_OWNER}:
            return ' · was '+reasons[held]
        if held.startswith(('message_held:', 'reported:', 'attempted:')):
            code = held.split(':', 1)[1]
            label = {'quiet_hours':'quiet hours', 'kept_for_reminders':"the day's last messages are kept for your repeating reminders", 'daily_message_cap':'daily message cap',
                     'unanswered':'unanswered mute'}.get(code, code.replace('_', ' '))
            return ' · message held: '+label
        return ' · was held: '+held.replace('_', ' ')
    def held_since(o):
        stamp = engine.store.get_meta('held_since:'+o.id)
        return float(stamp) if stamp else o.held_since
    def delivered_label(o):
        if o.delivered: return 'yes'
        reason = delivery.reason_for(engine.store,o)
        if not reason: return 'no'
        wait = delivery.fallback_wait(engine.store, o)
        return f'no ({reason})' + ('.' + wait if wait else '')
    return '\n'.join(f'{o.dedupe_key} · {o.state} · {reasons.get(o.error,o.error.replace("_"," ") or o.outcome or "none")} · '
        f'matched/created {_time(engine,o.matched_at) if o.matched_at is not None else _time(engine,o.created_at) if o.created_at else "before v0.1.2"} · held-since {_time(engine,held_since(o))} · delivered {delivered_label(o)}'+held_clause(o)
        for o in engine.store.list_occurrences(wake.id)[-10:])


def _ledger(engine, key, days):
    today = datetime.fromisoformat(local_day(engine.clock.now(), engine.policy.resolved_timezone())).date()
    lines = [f'Ledger {days}d: fires · checks · model wakes · messages · engaged · cache/cost · provider deferrals · no_verdict · verdict']
    for wake in engine.store.list_wakes(key):
        counts = {}
        for n in range(days):
            row = engine.store.get_ledger((today-timedelta(days=n)).isoformat(), wake.id) or {}
            for name, value in row.items():
                if isinstance(value, int): counts[name] = counts.get(name, 0)+value
        fires, skips = counts.get('fires',0), counts.get('gated_skips',0)
        valuable, turns = counts.get('valuable',0), counts.get('model_turns',0)
        verdict = 'keep-warm pings' if is_keep_warm(wake) else 'useful' if valuable else 'no value yet' if turns else 'waiting'
        lines.append(f'{wake.id} {_oneline(wake.title) or _clip(_oneline(wake.note),40)}: {fires} · {counts.get("checks",0)} · {turns} · '
                     f'{counts.get("delivered",0)} · {counts.get("engaged",0)} · '
                     f'{cache.display(counts)} · {counts.get("provider_deferrals",0)} · {counts.get("no_verdict",0)} · {verdict}')
    return '\n'.join(lines)


DAYS = ('mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun')
DAY = r'(?:mon(?:day)?|tue(?:s(?:day)?)?|wed(?:nesday)?|thu(?:rs?(?:day)?)?|fri(?:day)?|sat(?:urday)?|sun(?:day)?)s?'
EVERY_DAY = re.compile(r'every (?P<other>(?:second|other|2nd)\s+)?(?P<days>days?|weekdays?|weekends?|'+DAY+r'\s*-\s*'+DAY+'|'
                       +DAY+r'(?:(?:\s*(?:,\s*and\b|,|\band\b|&|/)\s*|\s+)'+DAY+r'\b)*)\s+(?P<note>.+)', re.I|re.DOTALL)
ANOTHER_TIME = re.compile(r'(?:and|&|or)\s+(?:at\s+)?(?:\d{1,2}:\d{2}|\d{1,2}\s*[ap]\.?m\b|'+DAY+r'\b)', re.I)


def _weekdays(text):
    """The days that `every …` names, Monday = 0; empty for every day."""
    text = text.lower().rstrip('s')
    if text == 'day': return []
    if text == 'weekday': return [0, 1, 2, 3, 4]
    if text == 'weekend': return [5, 6]
    days = [DAYS.index(x[:3].lower()) for x in re.findall(DAY, text, re.I)]
    if '-' in text: return sorted((days[0]+n)%7 for n in range((days[1]-days[0])%7+1))
    return sorted({*days})


def _cron_days(expr):
    """'Mon, Wed, Fri 07:30' for a cron with one time of day on given weekdays, else ''."""
    match = re.fullmatch(r'(\d{1,2}) (\d{1,2}) \* \* ([0-7](?:[,-][0-7])*)', expr)
    if not match: return ''
    days = {n%7 for part in match[3].split(',') for a, _, b in [part.partition('-')] for n in range(int(a), int(b or a)+1)}
    return ', '.join(DAYS[n].title() for n in range(7) if (n+1)%7 in days) + f' {int(match[2]):02d}:{int(match[1]):02d}'


def _add(engine, session, text, *, role=False):
    start = None  # the weekday the first one falls on (#486)
    clock = re.fullmatch(r'(\d{1,2}):(\d{2})(?:\s*([ap])\.?m\b\.?)?\s+(.+)', text, re.I|re.DOTALL)
    match = re.fullmatch(r'in (?P<duration>'+DURATIONS+r')\s+(?P<note>.+)', text, re.I|re.DOTALL)
    if role and text.startswith('self '):
        trigger, note = {'kind':'self'}, text[5:].strip()
    elif clock:
        hour = int(clock[1])
        if not clock[3] and re.match(r'[ap]\.?m\b', clock[4], re.I): raise ValueError('add a note after the time')
        if clock[3]:
            if not 1 <= hour <= 12: raise ValueError('use 1:30pm or 13:30, not both')
            hour = hour%12+(12 if clock[3].lower()=='p' else 0)
        trigger, note = {'kind':'at','at':f'{hour:02d}:{clock[2]}'}, clock[4]
    elif match:
        trigger, note = {'kind':'at','at':'in '+match['duration']}, match['note']
    else:
        named = EVERY_DAY.fullmatch(text)
        match = named or re.fullmatch(r'every (?P<duration>'+DURATIONS+r'|\S+)\s+(?P<note>.+)', text, re.I|re.DOTALL)
        if match:
            trigger, note = {'kind':'every','every':'1d' if named else match['duration']}, match['note']
            if re.match(r'at\s+\d',note):
                anchor=re.fullmatch(r'at\s+(\d{1,2})(?::(\d{2}))?(?:\s*([ap])\.?m\b\.?)?\s+(.+)',note,re.I|re.DOTALL)
                if not anchor or anchor[2] is None and anchor[3] is None:
                    raise ValueError('use at H:MM, 9am or 9:00pm followed by a note')
                hour,minute=int(anchor[1]),int(anchor[2] or 0)
                if minute>59 or (not anchor[3] and hour>23) or (anchor[3] and not 1<=hour<=12):
                    raise ValueError('invalid clock anchor')
                if anchor[3]: hour=hour%12+(12 if anchor[3].lower()=='p' else 0)
                trigger['at']=f'{hour:02d}:{minute:02d}'
                note=anchor[4]
                if ANOTHER_TIME.match(note): raise ValueError('a reminder takes one time of day: add another one for the second time')
            elif re.match(r'on\s+'+DAY+r'\b',note,re.I): raise ValueError('name the day first: every Friday at 9:00 <note>, or every second Friday at 9:00 <note>')
            if named:
                if 'at' not in trigger: raise ValueError(f'put the time right after the day: every {_oneline(named["days"])} at 18:00 <note>')
                days = _weekdays(named['days'])
                if named['other'] and not days: trigger['every'] = '2d'
                elif named['other'] and len(days) != 1: raise ValueError('every second takes one weekday: every second Friday at 18:00 <note>')
                if len(days) == 1: start, trigger['every'] = days[0], '14d' if named['other'] else '7d'
                elif days and len(days) < 7:
                    trigger = {'kind':'cron','cron':f'{minute} {hour} * * '+('1-5' if days == [0,1,2,3,4] else ','.join(str((d+1)%7) for d in days))}
        else:
            match = re.fullmatch(r'when silent (?P<duration>'+DURATIONS+r'|\S+)\s+(?P<note>.+)', text, re.I|re.DOTALL)
            if not match: raise ValueError('use add in 2h <note>, add 16:30 <note>, every 1d at 09:00 <note>, every Monday at 18:00 <note>, or when silent 24h <note>')
            parse_duration(match['duration'])
            trigger, note = {'kind':'owner_silent','after':match['duration']}, match['note']
    if role and trigger['kind'] not in {'every','cron','self'}:
        raise ValueError('role_needs_recurring')
    with engine.store.atomic():
        session=engine.store.get_session(session.session_key)
        if dm_only_refuses(engine.store,engine.policy,session): return _off_hint(session)
        wake = Wake(session.session_key, note, trigger['kind'], creator='user', created_in='command', role=role,
            platform=session.platform, chat_type=session.chat_type, chat_id=session.chat_id, thread_id=armed_thread(session),
            armed_session_id=session.current_session_id, title=_clip(note,80))
        _activation(engine,session,wake)
        result = engine.tool.prepare(wake, {'trigger':trigger})
        if start is not None:
            tz = engine.policy.resolved_timezone()
            due = next_every(engine.clock.now(),86400,anchor=trigger['at'],timezone=tz)  # The next such time of day, then on to the weekday.
            while datetime.fromtimestamp(due,zone(tz)).weekday() != start: due = next_every(due,86400,anchor=trigger['at'],timezone=tz,since=due)
            result = replace(result,wake=engine.tool.feasible(replace(result.wake,next_due_at=due)))
        created = engine.store.create_wake(result.wake)
    # Its days are at least one day apart: the least gap a cron gets by default says nothing here.
    full = nearly_full(engine.store,engine.policy,session.session_key,for_owner=True)
    return (_item(engine, created)+('' if created.kind == 'cron' else _clamps(result.clamped))+'\n'+engine.tool.cache_result(created)+'\n'+engine.tool.receipt(created,session)
            +(f'\n{full} /pulse list shows the ones in this chat; you can raise the limit in the settings.' if full else ''))


def _clamps(clamped):
    return ''.join(f'\nClamped {key}: {value}' for key,value in clamped.items())


class _DryRun(Exception):
    pass


def _test(engine,w,session,cache_line,wake_cache=''):
    if target:=engine.gate_target(w):
        return f'Gate {w.id} hands off to role {target} without a turn. Use /pulse why {w.id} for the link.'
    # Preview what dispatch would send next: a waiting occurrence (its payload and any retry backoff), else a plain
    # scheduled fire. Dispatch claims first, so the turn carries the next attempt and the dispatch cache line.
    waiting=[x for x in engine.store.list_occurrences(w.id) if x.state=='pending']
    key=('s:'+session.episode_id if w.kind=='owner_silent' and session is not None and session.episode_id else
         f't:{engine.clock.now():.17g}')
    candidates=[replace(x,attempt=(x.attempt or 0)+1) for x in waiting] or [Occurrence(w.id,key,attempt=1)]
    try:
        with engine.store.atomic():
            # When HeartBeat is off or paused for the whole profile, tick() refuses before gate() and the claim barrier after it: nothing is sent.
            off=(('plugin_off',True,None) if not engine.policy.enabled else ('paused_all',True,None) if engine.paused() else None)
            # Dispatch walks waiting occurrences in order and sends the first that passes; if none passes, the first one's reason applies.
            # A capped shared-route wake can enter a hold at the claim barrier. Other capped wakes are dropped.
            unacknowledged=lambda c:engine.ack_timeout_reason(c,session)=='ack_timeout'
            dies=lambda c:bool(waiting) and unacknowledged(c)
            def preview_gate(wake,c,queued=True):
                verdict=engine.gate(wake,c,session)
                if queued and not verdict[0] and engine.ack_timeout_reason(c,session)==AWAITING_OWNER:
                    return AWAITING_OWNER,True,None
                return verdict
            # Each drop counts as an error, and enough in a row pause the wake before its next turn is sent; the
            # report-back is never paused (governor.error).
            pauses=lambda x,drops:bool(drops) and x.error_streak+drops>=engine.policy.error_pause_after and not x.trigger_json.get('report_back')
            verdicts=[off or preview_gate(w,c,bool(waiting)) for c in candidates]
            passing=[n for n,v in enumerate(verdicts) if not v[0]]
            pick=next((n for n in passing if not dies(candidates[n])),passing[0] if passing else 0)
            o,(reason,defer,until)=candidates[pick],verdicts[pick]
            # Once paused, a watcher's waiting match, or a turn already held, is held; any other one is skipped (Poller.gate).
            dropped=sum(dies(candidates[n]) for n in passing if n<pick)
            if not reason and dies(o):
                reason,defer,until='ack_timeout',False,None
            elif not reason and pauses(w,dropped):
                reason,defer,until='drop_pauses',is_watcher(w) or o.held_since is not None,None
            ahead=''
            # After an evaluation error a tick leaves the wake alone until its retry time (Poller.evaluate).
            backoff_until=lambda x:float(engine.store.get_meta('eval_not_before:'+x.id) or 0)
            if not off and engine.clock.now()<backoff_until(w):  # Before any gate: a tick doesn't reach this wake at all.
                reason,defer,until='eval_backoff',True,backoff_until(w)
            if not reason:
                # The tick walks every waiting occurrence in order: an earlier one in this chat that passes takes the turn first.
                # One accepted three times without an acknowledgement is dropped instead, and once another wake's drops pause
                # it, its later turns are held or skipped: neither takes the turn (#167).
                def passes(other,x):
                    try: return engine.clock.now()>=backoff_until(other) and not preview_gate(other,x)[0]
                    except Exception: return False  # A tick isolates a broken wake (Poller.evaluate); so does the preview.
                drops={}
                for x in engine.store.list_occurrences(state='pending'):
                    if x.wake_id==w.id and (not waiting or x.dedupe_key==o.dedupe_key): break
                    other=engine.store.get_wake(x.wake_id)
                    if x.wake_id==w.id or other is None or other.session_key!=w.session_key: continue
                    if pauses(other,drops.get(other.id,0)) or not passes(other,x): continue
                    if unacknowledged(x):
                        drops[other.id]=drops.get(other.id,0)+1
                        continue
                    reason,defer,until,ahead='in_flight',True,None,x.wake_id
                    break
            retry=None
            if reason in {'not_before','app_closed'}:
                # The stored time is either a failed delivery's retry or an earlier hold's end (for example quiet hours).
                until=float(engine.store.get_meta('not_before:'+o.id) or 0) or None
                retry=o.error=='inject_failed' or int(engine.store.get_meta('inject_failures:'+o.id) or 0)>0
            message_held=engine.message_hold_reason(w,session,o)
            text=engine.render_occurrence(w,replace(o,force_silent=bool(message_held)),session,
                                         held_by=reason if reason and defer and not off else (o.error if waiting else ''),
                                         message_held=message_held,cache_line=wake_cache,held_reports='')
            raise _DryRun
    except _DryRun: pass
    reasons={'quiet_hours':'quiet hours','kept_for_reminders':"the day's last turns or messages are kept for your repeating reminders",'busy':'chat is busy','daily_model_cap':'daily model cap',
        'daily_message_cap':'daily message cap','role_budget':'daily role budget','daily_cost_cap':'daily cost cap',
        'session_off':'this chat is off','session_paused':'this chat is paused','injection_disabled':'gateway injection is disabled',
        'wake_inactive':'wake is not active','held_paused':'wake is paused','wake_spacing':'wake spacing',
        'in_flight':'another wake is running','provider_unavailable':'provider unavailable','dm_only':'DMs only',
        'plugin_off':'HeartBeat 2.0 is off in settings','paused_all':'HeartBeat 2.0 is paused',
        'not_before':'waiting to retry a failed delivery' if retry else 'waiting out an earlier hold',
        'app_closed':'the app window is closed', 'held_daily_cap':'waiting for daily capacity', 'held_for_reminders':"the day's last turns or messages are kept for your repeating reminders", 'held_asleep':'chat asleep until you write',
        AWAITING_OWNER:AWAITING_OWNER_TEXT,
        'checkin_not_due':'the owner has not been quiet long enough','ack_timeout':'not acknowledged after three attempts',
        'eval_backoff':'retrying after an error','drop_pauses':'an earlier unacknowledged turn pauses the wake first'}
    if ahead: reasons['in_flight']=f'another wake ({ahead}) takes the turn first'
    if reason=='quiet_hours' and until is None and quiet_until(engine,session.session_key,urgent=w.urgent)==QUIET_ALL_DAY:
        reasons['quiet_hours']='quiet hours all day'

    # A watcher with nothing waiting runs only when what it watches changes; its probe isn't run here.
    label='Would run on a match now: ' if w.kind in PROBE_KINDS|EVENT_KINDS and not waiting else 'Would run now: '
    if w.kind == 'owner_silent' and not w.trigger_json.get('builtin') and not waiting:
        label = 'Would run once the owner has been quiet long enough: '
    verdict=label+('no — '+reasons.get(reason,reason)+
        (' until '+_time(engine,until) if until is not None else '')+
        (' (held; it would wait)' if defer else ' (it would be dropped)' if reason=='ack_timeout' else ' (it would be skipped)') if reason else 'yes')
    next_fire=(_time(engine,w.next_due_at) if w.kind in TIME_KINDS else f'on {w.kind} events' if w.kind in EVENT_KINDS else
               'every '+cache.minutes(float(w.trigger_json["check_every"])) if w.kind in PROBE_KINDS else 'on owner silence')
    return '\n'.join([f'Test {w.id} (dry run: nothing sent, no model call)',verdict,'Next: '+next_fire,
                      *([cache_line] if cache_line else []),'Wake text:',_clip(text,1500)])


def local_private_command():
    return (session_env('HERMES_SESSION_PLATFORM') in LOCAL_SURFACES | {'local'}
            or session_env('HERMES_SESSION_SOURCE') in LOCAL_SURFACES)


def _private_command(store, scope, action, mid, revoked, group):
    if mid is not None:
        latest = int(store.get_meta('private_message:' + scope) or 0)
        if mid <= max(latest, revoked.get('message_id', 0)):
            return 'This command has already been handled or predates the last revoke. Send a new /pulse command.'
        store.set_meta('private_message:' + scope, str(mid))
    on = action != 'private off'
    store.set_meta('private_chat:' + scope, (GROUP_ALONE if group else '1') if on else '0')
    store.after_commit(lambda: store.private_closing.discard(scope))
    store.set_meta('private_closed:' + scope, '')
    for session in store.list_sessions():  # A waiting "was turned off" line is out of date now.
        waiting = json.loads(store.get_meta('notice:' + session.session_key) or '[]') if grant_scope(session) == scope else []
        if PRIVATE_CLOSED in waiting:
            store.set_meta('notice:' + session.session_key, json.dumps([line for line in waiting if line != PRIVATE_CLOSED]))
    if action == 'private off': return 'Private: off here.'
    return ("HeartBeat can't see who reads this chat. Your agent's private thread and postcards will come into "
            "its own-time turns and your conversations here. Anyone who can read this chat may see what the agent says about them. "
            "Keep this to chats where you are the only other person." + (' ' + PRIVATE_BEST_EFFORT if group else ''))


def _grant_command(runtime, action, proof, source):
    if action in PRIVATE_ACTIONS and local_private_command(): return PRIVATE_LOCAL_UNSUPPORTED
    if action in FALLBACK_ACTIONS and local_private_command(): return 'Fallback is unavailable in local app chats.'
    refusal, admitted = authorize(action, proof, source, session_env)
    if admitted is None: return refusal
    source, mid = admitted
    group = source.chat_type != 'dm'
    if group and action in {'private', 'private alone'}:
        if not groups_keep_senders_apart(): return PRIVATE_GROUP_UNSUPPORTED
        if action == 'private': return PRIVATE_GROUP_CONFIRM
    scope = session_env('HERMES_SESSION_KEY') if source.chat_type == 'dm' else grant_scope(source)
    if not scope or scope == 'default': return 'Error: /pulse needs the invoking gateway session.'
    engine = runtime.get_engine()
    if action not in PRIVATE_ACTIONS: engine.refresh()
    store = engine.store
    key, revoked = 'grant:' + scope, 'grant_revoked:' + scope
    with (store.fallback_lock if action in FALLBACK_ACTIONS | {'revoke'} else nullcontext()), store.atomic():
        existing = store.get_meta(key)
        receipt = json.loads(store.get_meta(revoked) or '{}') if mid is not None else {}
        if action in FALLBACK_ACTIONS:
            session_key = session_env('HERMES_SESSION_KEY')
            if not session_key or session_key == 'default': return 'Error: /pulse needs the invoking gateway session.'
            if action == 'fallback' and group and existing is None: return UNGRANTED
            return fallback.configure(engine, action, source, scope, session_key, receipt.get('message_id', 0),
                                      proof.timestamp)
        if action in PRIVATE_ACTIONS: return _private_command(store, scope, action, mid, receipt, group)
        if mid <= receipt.get('message_id', 0):
            return 'This command predates the last revoke. Send a new /pulse command.'
        if action == 'allow':
            if existing is not None: return 'HeartBeat is already allowed here.'
            grant = {'at': engine.clock.now(), 'by': 'group_admin'}
            if source.chat_name: grant['title'] = source.chat_name
            if source.chat_topic: grant['topic'] = source.chat_topic
            store.set_meta(key, json.dumps(grant))
            session_key = engine.chat_key(session_env('HERMES_SESSION_KEY'), engine.tool.chat_platform())
            thread_id = observed_thread(source.platform.value, source.chat_type, source.thread_id)
            store.backfill_grant_threads(scope, session_key, thread_id)
        else:
            store.set_meta(revoked, json.dumps({'at': engine.clock.now(), 'message_id': mid}))
            store.set_meta('private_chat:' + scope, '0')
            store.set_meta('private_closed:' + scope, '')
            store.after_commit(lambda: store.private_closing.discard(scope))
            store.connection.execute('DELETE FROM meta WHERE key=?', (key,))
            def in_revoked_scope(route):
                return (grant_scope(route) == scope or
                        (route.platform == 'telegram' and route.chat_type in TELEGRAM_GROUP_TYPES
                         and route.chat_id == source.chat_id and thread_unknown(route.thread_id)))

            fallback.revoke(store, source.platform.value, scope, in_revoked_scope)
            sessions = {s.session_key for s in store.list_sessions() if in_revoked_scope(s)}
            pending = claimed = 0
            for session_key in sessions:
                store.set_meta('own_time_on:' + session_key, '')
                store.set_meta('own_time_off:' + session_key, '')
                for span in store.span_list(session_key, open_only=True):
                    pending += store.span_close(span, 'revoked')
            for wake in store.list_wakes():
                if not in_revoked_scope(wake): continue
                if wake.trigger_json.get('own_time'):
                    pending += engine.close_wake_span(wake.id, 'revoked')
                builtin = wake.trigger_json.get('own_time') or is_keep_warm(wake)
                if builtin and wake.status in {'active','proposed','paused'}:
                    store.cas_wake(wake.id,wake.status,expected_version=wake.version,
                                   status='cancelled',status_reason='chat_off')
                if is_keep_warm(wake):
                    store.set_meta('keep_warm_blocked:'+wake.id, '')
                counts = engine.cancel_occurrences(wake.id, 'grant_revoked', preserve_started=True)
                pending += counts['pending']
                claimed += counts['claimed']
    engine.signal()
    if action == 'revoke':
        status = 'HeartBeat is already off in this chat.' if existing is None else 'HeartBeat grant revoked here.'
        return (f'{status} Cancelled {pending} pending occurrences and fenced {claimed} queued turns. '
                f'Cleared own time and keep-warm opt-ins for {len(sessions)} sessions. An already-started reply may finish.')
    return ('HeartBeat is now on in this chat (only here). People here can arm wakes and watchers through the agent. '
            'Hermes limits /pulse commands, including turning on own time and paid keep-warm, to group admins unless '
            'the operator allows pulse for users. HeartBeat treats them as the owner here.\n'
            "In a group without topics, /pulse off stops only the sender's own items with the default per-person sessions. "
            "The owner's /pulse revoke here stops the whole chat.\n"
            'If Telegram rejects this topic when a wake is sent, Hermes may post it in the main chat.'
            + ('' if engine.injection_allowed() else '\nWakes stay off until gateway injection is turned on.'))


def handle(raw_args, runtime, *, proof=None, source=None):
    action = requested_action(raw_args)
    if action: return _grant_command(runtime, action, proof, source)
    key = session_env('HERMES_SESSION_KEY')
    if not key or key == 'default': return 'Error: /pulse needs the invoking gateway session.'
    gateway_view = None
    try:
        action, _, rest = (raw_args or 'status').strip().partition(' ')
        rest = rest.strip()
        engine = runtime.get_engine()
        arms = action in {'add','role','run','resume','ok','keep','slow'} or action in {'warm','owntime'} and rest=='on'
        if arms and engine.tool.app_backend_unavailable():
            from .tool import APP_BACKEND_REFUSAL
            return APP_BACKEND_REFUSAL
        engine.refresh()  # Never inside a transaction: refresh takes the policy lock before the store lock.
        key = engine.chat_key(key,engine.tool.chat_platform())
        if engine.store.backend:
            session = engine.tool.identity(key=key)
            if session is None and arms and engine.tool.app_backend_unavailable(key=key):
                from .tool import APP_BACKEND_REFUSAL
                return APP_BACKEND_REFUSAL
            if session is None and not arms and engine.store.get_meta('host:'+key) != 'backend':
                from .store import Store
                gateway_view = Store(engine.store.path, engine.clock, backend=False)
                session = gateway_view.get_session(key)
                if session is not None and session.platform in LOCAL_SURFACES:
                    # Reuse the command handlers with a scoped view, without switching the live engine.
                    engine = copy(engine)
                    engine.store = gateway_view
                    engine.tool = copy(engine.tool)
                    engine.tool.engine = engine
                else:
                    return 'Error: /pulse needs a known app session.'
            elif session is None or not engine.deliverable(session.platform):
                return 'Error: /pulse needs a known app session.'
            key = session.session_key
        if not engine.store.backend and gateway_view is None:
            with engine.store.atomic():
                session=engine.store.get_session(key)
                bound={name:session_env('HERMES_SESSION_'+name.upper()) for name in ('platform','chat_type','chat_id')}
                if bound['platform']: bound['platform']=session_platform(bound['platform'],engine.ctx)
                if bound['platform'] and bound['chat_id']:
                    bound['thread_id']=observed_thread(bound['platform'],bound['chat_type'],session_env('HERMES_SESSION_THREAD_ID'))
                # Hermes commands bind platform=local outside the model turn's surface scope. Only a known
                # app surface in this same chat is a valid fallback; local itself never establishes delivery.
                if bound['platform']=='local':
                    if session and session.platform in LOCAL_SURFACES:
                        bound['platform']=session.platform
                    elif session is None:
                        return 'Send a message in this chat first, then try /pulse again.'
                    elif action not in {'run','test'} and platform_refusal(session.platform):
                        return platform_refusal(session.platform)  # a CLI chat gets the CLI's own refusal
                app_off=action=='off' and session is not None and session.platform in LOCAL_SURFACES
                if action not in {'run','test'} and not app_off and bound['platform'] and not deliverable_platform(bound['platform']):
                    return platform_refusal(bound['platform']) or 'Error: /pulse needs a known messaging-gateway or app session.'
                if action not in {'run','test'} and deliverable_platform(bound['platform']):
                    engine.store.upsert_session(Session(key,**bound,current_session_id=session_env('HERMES_SESSION_ID')),
                                                backfill_wake_threads=engine.policy.dm_only)
                    session=engine.store.get_session(key)
                    if session is not None:
                        engine.store.cas_session(key,{'platform':session.platform,'chat_type':session.chat_type,'chat_id':session.chat_id},
                                                 backfill_wake_threads=engine.policy.dm_only,**bound)
                        session=engine.store.get_session(key)
                if session is None and bound['platform']=='telegram' and bound['chat_type'] in TELEGRAM_GROUP_TYPES:
                    if dm_only_refuses(engine.store,engine.policy,Session(key,**bound)): return UNGRANTED
                if session is None or not (app_off or deliverable_platform(session.platform)):
                    return platform_refusal(session.platform if session else bound['platform']) or 'Error: /pulse needs a known messaging-gateway or app session.'
        if dm_only_refuses(engine.store, engine.policy, session): return _off_hint(session)
        preview=engine.store.get_wake(rest) if action=='test' else None
        cache_line=engine.tool.cache_result(preview) if preview and preview.session_key==key else ''
        wake_cache=engine.cache_line(preview) if preview and preview.session_key==key else ''
        if action in {'add','role'}: return _add(engine,session,rest,role=action=='role')
        if action == 'warm' and rest in {'','on','off'}: return _warm(engine,key,rest)
        if action == 'owntime' and rest in {'','on','off'}: return _owntime(engine,key,rest)
        if action == 'timezone': return _timezone_default(runtime,session,rest)
        with engine.store.atomic():
            session=engine.store.get_session(key)
            if dm_only_refuses(engine.store, engine.policy, session): return _off_hint(session)
            if action == 'span': return _span_command(engine,key,rest)
            if action in {'run','test'}:
                if not re.fullmatch(r'\S+',rest) or rest=='all': raise ValueError(action+' expects one item id')
                wake=engine.store.get_wake(rest)
                if wake is None or wake.session_key!=key: return 'Error: unknown item in this chat.'
                if wake.status in FINISHED_STATUSES: raise ValueError('it has finished')
                if action=='test': return _test(engine,wake,session,cache_line,wake_cache)
                if wake.status=='proposed': raise ValueError(f'approve it first with /pulse ok {wake.id}')
                if wake.status=='paused': raise ValueError(f'resume it first with /pulse resume {wake.id}')
                if wake.kind=='at': raise ValueError(f'a one-time reminder fires once at its time; preview it with /pulse test {wake.id}')
                if wake.kind in PROBE_KINDS|EVENT_KINDS:
                    raise ValueError(f'a watcher fires when what it watches changes; preview it with /pulse test {wake.id}')
                if wake.kind=='owner_silent' or wake.trigger_json.get('builtin'):
                    raise ValueError(f'this one fires on its own when its time comes; preview it with /pulse test {wake.id}')
                occurrences=engine.store.list_occurrences(wake.id)
                if any(o.state in {'claimed','started'} for o in occurrences): return f'{wake.id} is running now.'
                if any(o.state=='pending' for o in occurrences): return f'Already queued: {wake.id} runs on the next check.'
                now=engine.clock.now()
                engine.store.add_occurrence(wake.id,f'{RUN_KEY_PREFIX}{now:.17g}',payload=[dict(RUN_PAYLOAD)])
                engine.signal()
                return f'Queued {wake.id}: it runs on the next check, under the usual checks (busy chat, quiet hours, daily caps).'
            if action == 'desk' and not rest:
                from .desk import render_desk
                return render_desk(engine,session,clock=engine.clock,timezone=engine.policy.resolved_timezone(),policy=engine.policy)
            if action == 'status' and not rest:
                status = engine.status()
                q = quiet_until(engine,key)
                state='on all day' if q==QUIET_ALL_DAY else 'on until '+_time(engine,q) if q else 'off now'
                # The range and where it comes from are always shown, so the default is known before it first holds a wake (#173).
                window,source,until=quiet_window(engine.store,engine.policy,key,engine.clock.now())
                if source=='chat override':
                    quiet_label=(window+' (chat override), '+state if window else 'off for this chat (override)'+(', '+state if until is not None else ''))
                else:
                    quiet_label=(f'{window} ({source}), ' if window else 'off in settings, ')+state
                    if until is not None: quiet_label+=' (chat override)'
                zone_name,zone_source=engine.policy.timezone_source()
                if zone_source=='another plugin': zone_source='set by another plugin; /pulse timezone default takes it back'
                used,profile_used=cap_counts(engine.store,key)
                daily = engine.daily(key)
                counts={}
                warm={}
                for wake in engine.store.list_wakes(key):
                    row=engine.store.get_ledger(local_day(engine.clock.now(),engine.policy.resolved_timezone()),wake.id) or {}
                    for name,value in row.items():
                        # Keep-warm spend is shown on its own line, never mixed into wake turns (#163).
                        if isinstance(value,int):
                            target=warm if is_keep_warm(wake) else counts
                            target[name]=target.get(name,0)+value
                active = [w for w in engine.store.list_wakes(key) if w.status in {'active','proposed','paused'}]
                role_today = {w.id: _role_today(engine,w) for w in active if w.role}  # read once: header and rows agree
                silent = min(engine.store.silent_promise_turns_today(key,engine.policy.resolved_timezone()),daily['model_turns'])
                silent = f' ({silent} silent follow-up{"s" if silent!=1 else ""})' if silent else ''
                next_due = min((x for w in active if w.status=='active' and not is_keep_warm(w) and not _resting(engine,w,role_today.get(w.id)) and not _sleeping(engine,w)
                                for x in (w.next_due_at,w.deadline_at) if x is not None),default=None)
                lines = [f'HeartBeat 2.0: {"on" if session.enabled and engine.policy.enabled else "off"} · poller {status["state"]}'
                         + (f' ({status["reason"]})' if status.get('reason') else ''),
                         f'allow_gateway_injection: {str(engine.injection_allowed()).lower()}',
                         f'Local time: {_time(engine,engine.clock.now())} · zone {zone_name} ({zone_source}) · quiet: {quiet_label}',
                         f'Today: fires {counts.get("fires",0)} · checks {counts.get("checks",0)} · model wakes {daily["model_turns"]}/{engine.policy.max_model_wakes_per_day}{silent} · messages {messages_count(daily["delivered"],engine.store.messages_in_flight(key),engine.policy.max_messages_per_day)} · engaged {counts.get("engaged",0)} · {cache.display(counts)}',
                         f'Active items: {sum(w.status=="active" for w in active)} · next due: {_time(engine,next_due)}',
                         # What the create limits count: active and proposed items, not the check-in, own time or keep-warm (#171).
                         f'Limits: {used} of {engine.policy.max_active} items in this chat, {profile_used} of {engine.policy.max_active_profile} in this profile '
                         "(check-in, own time and keep-warm don't count; the owner can raise max_active / max_active_profile in settings)"]
                finished = engine.store.list_occurrences(session_key=key,state='done')
                latest = max((o for o in reversed(finished) if o.ended_at is not None),key=lambda o:o.ended_at,default=None)
                if latest and (reason := delivery.reason_for(engine.store,latest)):
                    lines.append(f'Last message not delivered: {reason}.')
                if hint := fallback.hint(engine.store, session): lines.append(hint)
                if engine.policy.asleep(session,engine.clock.now()):
                    lines.append(f'Asleep: no message from you for {engine.policy.sleep_after_days}+ days, so your agent\'s own wakes, roles '
                                 'and own time are not running and its watchers hold their results; all resume when you write '
                                 '(any message, not a /pulse command).')
                if engine.policy.timezone_pin_notice(): lines.append(engine.policy.timezone_pin_notice())
                if line := private_status(engine.store, session): lines.append(line)
                from .registration import version_skew
                if skew := version_skew(): lines.append(skew)
                bridge_id=getattr(runtime,'voice_bridge_id',engine.policy.voice_bridge)
                if bridge_id:
                    from .voice_bridge import voice_bridge_for
                    lines.append(f'voice bridge: {bridge_id} ({"connected" if voice_bridge_for(engine) else "not connected"})')
                from .notifier import notifier_line
                notice=notifier_line(engine,key)
                if notice: lines.append(notice)
                held=sum(o.held_since is not None or bool(engine.store.get_meta('held_since:'+o.id))
                         for o in engine.store.list_occurrences(session_key=key,state='pending'))
                kw=engine.store.get_wake(keep_warm_id(key))
                if kw is not None and kw.status in {'active','paused'}: lines.append(_keep_warm_line(engine,session,kw,warm))
                from .desk import cost_line
                cost=cost_line(engine.store,key,engine.policy.resolved_timezone(),engine.policy)
                if cost: lines.append(cost)
                if engine.policy.own_time_hours or engine.store.get_meta('own_time_off:'+key)=='1' or engine.store.get_meta('own_time_on:'+key)=='1':
                    lines.append('Own time: '+own_time_label(engine,key))
                    span = next(iter(engine.store.span_list(key, open_only=True)), None)
                    if span is not None:
                        used = engine.store.span_turns_used(engine.store.span_occurrences(span.id))
                        lines[-1] += f' · span open until {_time(engine,span.ends_at,compact=True)} ({used}/{span.turns_max} turns)'
                from .own_time_file import NOTE_FILE_STATUS, note_file_digest
                reason,_,digest=(engine.store.get_meta(NOTE_FILE_STATUS) or '').partition('\n')
                note_file=engine.policy.own_time_note_file
                if reason and note_file and digest==note_file_digest(note_file):
                    lines.append(f'Own time note file: {reason}; using the inline note or default.')
                if held: lines.append(f'Held items: {held}')
                if engine.store.backend and held and engine.other_backend_delivers():
                    lines.append(OTHER_BACKEND_WINDOW)
                if engine.settings_notice(): lines.append(engine.settings_notice())
                if cache.ttl_for_session(engine.store,session)==(300,'hermes'):
                    lines.append('your Claude cache lasts 5 min, so every wake is cold; set `prompt_caching: {cache_ttl: auto}` (1h for chat) in config.yaml')
                health=json.loads(engine.store.get_meta('provider_health') or '{}')
                if health:
                    lines.append(f'Provider gate: provider_unavailable ({health["class"]}) · next recovery attempt: {_time(engine,health["until"])}; one-time reminders you asked for and urgent wakes (not roles) still get one try each; any successful model call clears it.')
                if status.get('state')=='stalled': lines.append('Stalled since '+_time(engine,status.get('since')))
                if not engine.injection_allowed(): lines.append(INJECTION_CONFIG)
                if session.chat_type=='dm' and session.platform not in LOCAL_SURFACES:
                    grants = engine.store.grant_count()
                    if grants: lines.append(f'Telegram group grants: {grants}')
                gated={target for w in active if (target:=engine.gate_target(w))}
                lines.extend(_item(engine,w,role_today.get(w.id))+(' · gated role' if w.role and w.id in gated else '')
                             for w in active)
                lines.extend(f'{w.id}: keep / slow / stop / watch' for w in active if w.status_reason.startswith('governor:') and not is_keep_warm(w))
                return '\n'.join(lines)
            if action == 'list' and rest in {'','all'}:
                wakes = engine.store.list_wakes(key)
                # list_wakes is ordered by created_at, so the default keeps the newest finished items; creation time never changes.
                recent = {w.id for w in [w for w in wakes if w.status in FINISHED_STATUSES][-LIST_RECENT_FINISHED:]}
                visible = wakes if rest=='all' else [w for w in wakes if w.status not in FINISHED_STATUSES or w.id in recent]
                lines = [_item(engine,w) for w in visible]
                hidden = len(wakes)-len(visible)
                if hidden: lines.append(f'{hidden} older finished item{"s" if hidden!=1 else ""} hidden; /pulse list all')
                return '\n'.join(lines) or 'No wakes or watchers in this chat.'
            if action == 'ledger':
                if not re.fullmatch(r'\d+d',rest or '7d'): raise ValueError('ledger expects 7d')
                days = int((rest or '7d')[:-1])
                if not 1 <= days <= engine.policy.ledger_days: raise ValueError('ledger range exceeds retained days')
                return _ledger(engine,key,days)
            if action == 'budget':
                match = re.fullmatch(r'(\S+)\s+(\d+)/day',rest)
                if not match: raise ValueError('budget expects <id> <n>/day')
                wake = engine.store.get_wake(match[1])
                if wake is None or wake.session_key != key: raise ValueError('unknown item in this chat')
                if not wake.role: raise ValueError('budget applies to roles')
                budget = max(1,min(int(match[2]),engine.policy.role_turns_per_day_max))
                with engine.store.atomic():
                    if not engine.store.cas_wake(wake.id,wake.status,expected_version=wake.version,budget_turns_per_day=budget):
                        raise ValueError('concurrent item change')
                    # Record the owner's own number: a temporarily lower profile maximum must not shrink their ceiling.
                    engine.store.set_owner_budget(wake.id,max(1,int(match[2])))
                return _item(engine,engine.store.get_wake(wake.id))
            if action in {'off','on'} and not rest:
                if not engine.store.cas_session(key, {'enabled':session.enabled}, enabled=action=='on'):
                    raise ValueError('concurrent session change')
                if action=='off':
                    engine.store.set_meta('moved_notice:'+key,'')  # They know how to stop them (#417).
                    for span in engine.store.span_list(key, open_only=True):
                        engine.store.span_close(span, 'session_off')
                engine.signal()
                from .tool import off_loses
                if action=='on': return 'HeartBeat 2.0 on for this chat.'
                return f'HeartBeat 2.0 off for this chat. {off_loses(engine,key)}Repeating ones stay set and go on after /pulse on.'
            if action == 'quiet':
                ends = {str(quiet_until(engine,key)),str(json.loads(engine.store.get_meta('quiet:'+key) or '{}').get('until'))}
                if rest=='default':
                    engine.store.connection.execute('DELETE FROM meta WHERE key=?',('quiet:'+key,))
                    override=None
                elif rest.startswith('for '):
                    # The chat's own range, or its "off", applies again when the time is over.
                    kept = json.loads(engine.store.get_meta('quiet:'+key) or '{}')
                    override = {**{k: kept[k] for k in ('range','ranges') if k in kept},
                                'until':engine.clock.now()+parse_duration(rest[4:])}
                elif rest == 'off': override = {'range':''}
                else:
                    quiet_end(engine.clock.now(),rest,engine.policy.resolved_timezone())
                    if not rest: raise ValueError('quiet expects a range, off, default, or for 3h')
                    override = {'range':rest}
                if override is not None: engine.store.set_meta('quiet:'+key,json.dumps(override))
                for occurrence in engine.store.list_occurrences(session_key=key,state='pending'):
                    if occurrence.error=='quiet_hours' or engine.store.get_meta('not_before:'+occurrence.id) in ends:  # Something else may hold it by now.
                        engine.store.set_meta('not_before:'+occurrence.id,'')
                engine.signal()
                if rest=='default': return 'Quiet hours follow your settings again: '+(engine.policy.quiet_hours or 'none')+'.'*bool(note:=night_reminders(engine,key))+note
                if rest.startswith('for '):
                    end = quiet_until(engine,key)
                    follow = f' Then your quiet hours follow, until {_time(engine,end,compact=True)}.' if override['until'] < end < override['until']+86400 else ''
                    near = override['until'] < engine.clock.now()+6*86400  # A weekday alone names the day only this far ahead.
                    return f"Quiet for this chat: {rest}, until {_time(engine,override['until'],compact=near)}.{follow}"
                return f'Quiet for this chat: {rest}.'+night_reminders(engine,key)
            if action not in {'why','pause','resume','cancel','ok','keep','slow','stop','watch'}:
                raise ValueError(HELP)
            match = re.fullmatch(r'(\S+)(?: for (\S+))?',rest)
            if not match and action == 'pause' and not rest.startswith('all '):
                match = re.fullmatch(r'(\S+) (\S+)',rest)
            if not match: raise ValueError('expected an item id or all')
            wid, duration = match.groups()
            if duration and action != 'pause': raise ValueError('for is supported only with pause')
            seconds = parse_duration(duration) if duration else None
            if wid == 'all' and action in {'pause','resume','cancel'}:
                wakes = [w for w in engine.store.list_wakes(key) if w.status not in FINISHED_STATUSES]
            elif wid == 'orphaned' and action == 'resume':
                # Wakes a session boundary orphaned; one that can't come back is listed as skipped, with why.
                wakes = [w for w in engine.store.list_wakes(key) if w.status == 'orphaned' and w.status_reason in ORPHAN_RESUME_REASONS]
            else:
                wake = engine.store.get_wake(wid)
                if wake is None or wake.session_key != key:
                    if action == 'why' and wake and (reason := delivery.fallback_reason(engine, session, wake)):
                        return reason
                    return 'Error: unknown item in this chat.'
                wakes = [wake]
            lines = []
            for wake in wakes:
                if action == 'why':
                    reason=wake.reason or ('you asked (via /pulse add)' if wake.creator=='user' else 'you asked in chat' if _asked(engine,wake) else 'the named task')
                    filters=filter_text(wake)
                    output=f'{_item(engine,wake)}\nWhy: {reason}\nNote: {wake.note}\nStatus reason: {wake.status_reason or "none"}\n'+(f'Filters: {filters.strip()}\n' if filters else '')+f'Fires {wake.fires}, no-ops {wake.noop_streak}, ignored {wake.ignored_streak}, errors {wake.error_streak}\n'+_occurrences(engine,wake)
                    if wake.trigger_json.get('own_time'):
                        spans = engine.store.span_list(key, wake_id=wake.id)
                        span = next((span for span in spans if span.closed_at is None), spans[0] if spans else None)
                        if span is not None: output += '\n'+_span_line(engine,span,engine.store.span_occurrences(span.id))
                    if hint := fallback.hint(engine.store, session, wake.id): output += '\n' + hint
                    return output+_gate_details(engine,wake)
                try:
                    with engine.store.atomic():
                        lines.append(_transition(engine,session,wake,action,seconds))
                except (ValueError,TypeError,KeyError) as exc:
                    if wid not in {'all','orphaned'}: raise
                    lines.append(f'{wake.id}: skipped ({exc})')
            engine.signal()
            return '\n'.join(lines) or 'No matching items in this chat.'
    except (ValueError, TypeError, KeyError, OverflowError) as exc:
        return 'Error: '+str(exc)
    except Exception:
        return 'Error: HeartBeat 2.0 is unavailable.'
    finally:
        if gateway_view is not None: gateway_view.close()


def _transition(engine,session,wake,action,seconds):
    orphan = action=='resume' and wake.status=='orphaned'
    if orphan and (refusal := engine.tool.orphan_refusal(wake,session,owner=True)):
        raise ValueError(refusal['detail'])
    if wake.status in FINISHED_STATUSES and not orphan:
        raise ValueError('item is terminal')
    if is_keep_warm(wake) and action not in {'pause','cancel','stop'}:
        raise ValueError('keep-warm is turned on with /pulse warm on and off with /pulse warm off')
    if action in {'keep','slow'}:
        if wake.status!='paused' or not wake.status_reason.startswith('governor:'):
            raise ValueError('keep/slow answer a governor card; use /pulse resume')
        _activation(engine,session,wake)
        result=governor.owner_answer(engine,wake,action)
        if not result.get('ok'): raise ValueError(result.get('error','owner answer failed'))
        return _item(engine,engine.store.get_wake(wake.id)) + (f'\nNew cadence: {result["cadence_s"]:g} seconds.\n{result.get("cache","")}' if action=='slow' else '')
    if wake.status=='proposed' and action not in {'ok','cancel','stop'}:
        raise ValueError('proposed item: approve with /pulse ok or cancel')
    if action=='pause' and wake.status!='active' and not (wake.status=='paused' and wake.status_reason=='agent_timed'):
        raise ValueError('pause needs an active item')
    if action=='watch' and wake.status not in {'active','paused'}: raise ValueError('watch needs an active or paused item')
    if action=='watch' and (wake.role or wake.trigger_json.get('own_time')):
        raise ValueError('roles and own time stay recurring; use /pulse slow, /pulse budget or /pulse cancel')
    if action=='resume' and wake.status!='paused' and not orphan: raise ValueError('resume needs a paused item')
    if action=='ok' and wake.status!='proposed': raise ValueError('ok needs a proposed item')
    clamps={}
    if action in {'resume','ok'}:
        _activation(engine,session,wake)
        # A proposal orphaned before the owner approved it comes back as one: /pulse ok still arms it.
        status=engine.tool.resumed_status(wake) if orphan else 'active'
        late_due=engine.tool.orphan_due(wake) if orphan and status=='active' else None
        late_due=late_due if late_due is not None and late_due<=engine.clock.now() else None
        if status=='active':
            result=_reschedule(engine,wake,late_due)
            candidate,clamps=result.wake,result.clamped
            changes={name:getattr(candidate,name) for name in ('next_due_at','base_interval_s','eff_interval_s','pacing_min_s','pacing_max_s','expires_at','max_fires','trigger_json')}
        elif wake.kind=='at':
            # /pulse ok must still be able to arm it: a lifetime that ran out while orphaned restarts as a new wake's would.
            now=engine.clock.now()
            fresh=engine.tool.feasible(replace(wake,next_due_at=max(wake.next_due_at or now,now)),extend=True)
            changes={'expires_at':fresh.expires_at}
        else: changes={}
        changes.update(status=status,status_reason='resumed' if orphan else '',**governor.owner_replied(wake))
        if orphan: changes['armed_session_id']=session.current_session_id
    elif action in {'cancel','stop'}: changes={'status':'cancelled','status_reason':'command'}
    else: changes={'status':'paused','status_reason':'watch_requested' if action=='watch' else 'command'}
    if not engine.store.cas_wake(wake.id,wake.status,expected_version=wake.version,**changes):
        raise ValueError('concurrent item change')
    if action=='resume' and governor.owner_replied(wake): governor.begin_again(engine,wake)
    pause_start = engine.clock.now() if action == 'pause' and seconds else None
    pause_until = pause_start + seconds if pause_start is not None else None
    engine.store.set_meta('resume_after:'+wake.id,str(pause_until) if pause_until is not None else '')
    if changes['status'] in {'paused','cancelled'}: engine.cancel_occurrences(wake.id,changes['status'])
    if orphan:
        engine.tool.clear_orphan(wake)
        if late_due is not None: engine.tool.queue_late(wake,late_due)
    engine.store.set_meta('card:'+wake.id,'')
    output=_item(engine,engine.store.get_wake(wake.id))+_clamps(clamps)
    if pause_until is not None and (notice := pause_skip_notice(engine, wake, pause_start, pause_until)):
        output+='\n'+notice[1]
    if action in {'ok','resume'}: output+='\n'+engine.tool.receipt(engine.store.get_wake(wake.id),session)
    if changes['status']=='proposed': output+=f'\nIt was a proposal when its conversation ended, so it is one again: approve it with /pulse ok {wake.id}.'
    if action=='watch': output+='\nPaused. Ask your agent to turn it into a watcher (pulse update with a file, process, url or command trigger).'
    return output


def keep_warm_id(session_key):
    import hashlib
    return 'warm_'+hashlib.sha256(session_key.encode()).hexdigest()[:16]


def _no_ping_reason(engine, wake):
    return cache.no_ping_reason(engine.store, engine.store.get_session(wake.session_key), engine.policy, engine.clock.now())


def _keep_warm_line(engine, session, wake, counts):
    pings = counts.get('model_turns', 0)
    spend = (f' · ~${counts.get("cost_microusd",0)/1e6:.2f}' if pings and not counts.get('unpriced_calls',0) else '')
    head = f'Keep-warm: {"on" if wake.status=="active" else "paused"} · pings today {pings}{spend}'
    if wake.status != 'active': return head + ' · /pulse warm on turns it back on'
    plan = cache.keep_warm_plan(engine.store, session, engine.policy, engine.clock.now())
    if 'due_at' in plan:
        return head + f' · next ping {_time(engine,plan["due_at"])} (cache {cache.minutes(plan["ttl"])}) · it pauses after {engine.policy.keep_warm_idle_hours}h without a message from you'
    return head + ' · no ping now: ' + plan['reason']


def own_time_label(engine, key):
    """Whether own time runs in this chat, for /pulse owntime and status (#175, #177)."""
    if engine.store.backend: return BACKEND_SCHEDULE_ONLY
    hours = engine.policy.own_time_hours
    if not hours: return 'off for this profile (own_time_hours is 0 in settings)'
    session = engine.store.get_session(key)
    if session is None: return 'off: this chat has no session yet'
    refusal = engine.own_time_refusal(session, key)
    if refusal == 'chat_off': return 'off in this chat (/pulse owntime on turns it back on)'
    if refusal == 'not_opted_in': return 'off in this group or topic until you turn it on (/pulse owntime on runs it here)'
    if refusal == 'dm_only': return 'off here: dm_only is on, so own time runs only in direct chats'
    return f'on in this chat, about every {hours:g}h (/pulse owntime off turns it off here)'


def _off_hint(session):
    if session.platform=='telegram' and session.chat_type in TELEGRAM_GROUP_TYPES: return UNGRANTED
    return 'Error: /pulse requires a DM.'


def _armed_destination(session):
    return dict(platform=session.platform, chat_type=session.chat_type, chat_id=session.chat_id,
                thread_id=armed_thread(session))


def _bind_builtin_destination(engine, wake, session):
    destination = _armed_destination(session)
    if any(getattr(wake, field) != value for field, value in destination.items()):
        if not engine.store.cas_wake(wake.id,wake.status,expected_version=wake.version,**destination):
            raise ValueError('concurrent item change')


def _owntime(engine, key, rest):
    """/pulse owntime on|off: own time in this one chat or topic (#175). Each topic of a group is its own chat.

    Direct chats have own time unless the owner turns it off; a group or topic only once the owner turns it on (#177)."""
    if engine.store.backend: return BACKEND_SCHEDULE_ONLY
    import hashlib
    with engine.store.atomic():
        chat=engine.store.get_session(key)
        if dm_only_refuses(engine.store,engine.policy,chat): return _off_hint(chat)
        if rest:
            engine.store.set_meta('own_time_off:'+key, '1' if rest == 'off' else '')
            engine.store.set_meta('own_time_on:'+key, '1' if rest == 'on' else '')
        wid = 'owntime_'+hashlib.sha256(key.encode()).hexdigest()[:16]
        if rest == 'on' and (wake := engine.store.get_wake(wid)) is not None and wake.session_key == key:
            _bind_builtin_destination(engine,wake,chat)
        if rest == 'off':
            # Off takes effect now, not at the next check: a turn queued or handed to the gateway but not yet started never
            # starts (its turn arrives stale and stays silent). A turn already running finishes. A paused wake stays paused,
            # so a governor pause survives off and on; its queued turns end here too.
            for span in engine.store.span_list(key, open_only=True):
                engine.store.span_close(span, 'own_time_off')
            if chat and chat.platform in LOCAL_SURFACES:
                wakes = [w for w in engine.store.list_wakes(key) if w.trigger_json.get('own_time')]
            else:
                wakes = [engine.store.get_wake(wid)]
            for wake in wakes:
                if wake is None: continue
                if wake.status in {'active','proposed'}:
                    if not engine.store.cas_wake(wake.id,wake.status,expected_version=wake.version,status='cancelled',status_reason='chat_off'):
                        raise ValueError('concurrent item change')
                if wake.status in {'active','proposed','paused'}:
                    engine.cancel_occurrences(wake.id,'chat_off',preserve_started=True)
        label = own_time_label(engine, key)
    if rest: engine.signal()  # The next check re-arms this chat's own time after on.
    return 'Own time: ' + label


def _timezone_default(runtime, session, rest):
    """/pulse timezone default: take back the zone another plugin set (#443). It moves its wakes in steps, so never in a transaction."""
    if rest != 'default': raise ValueError('timezone expects default')
    if session.chat_type != 'dm' and session.platform not in LOCAL_SURFACES: raise ValueError('this changes every chat of the profile: send it in a one-to-one chat')
    result = runtime.follow_timezone(None)
    if not result['ok']: raise ValueError(result['error'])
    if result['pinned']: return f'The `timezone` setting still pins {result["zone"]}. Clear it to follow Hermes.'
    return f'Reminders follow {result["zone"]} again ({result["source"]}). Moved to their local time there: {result["moved"]}.'


def _warm(engine, key, rest):
    """/pulse warm on|off: the owner's per-chat cache keep-warm (#163). Silent pings; the owner pays for them, so only they turn it on."""
    wid = keep_warm_id(key)
    with engine.store.atomic():
        session, now = engine.store.get_session(key), engine.clock.now()
        if dm_only_refuses(engine.store,engine.policy,session): return _off_hint(session)
        wake = engine.store.get_wake(wid)
        if rest == '':
            if wake is None or wake.status not in {'active','paused'}: return 'Keep-warm is off for this chat. /pulse warm on turns it on.'
            return _keep_warm_line(engine, session, wake, engine.store.get_ledger(local_day(now,engine.policy.resolved_timezone()),wid) or {})
        if rest == 'off':
            if wake is None or wake.status not in {'active','paused'}: return 'Keep-warm is already off for this chat.'
            if not engine.store.cas_wake(wid,wake.status,expected_version=wake.version,status='cancelled',status_reason='command'):
                raise ValueError('concurrent item change')
            engine.cancel_occurrences(wid,'cancelled')
            engine.store.set_meta('card:'+wid,'')
            engine.store.set_meta('keep_warm_blocked:'+wid,'')  # #234: a later /pulse warm on starts its two hours afresh
            engine.signal()
            return 'Keep-warm is off for this chat.'
        if session.platform not in MESSAGING_PLATFORMS:
            raise ValueError('Keep-warm needs a messaging chat: a closed app window makes it pointless.')
        if not session.enabled: raise ValueError('this chat is off; use /pulse on')
        gate = engine.policy.creation_gate(session_key=key, platform=session.platform, chat_type=session.chat_type,
            allow_gateway_injection=engine.injection_allowed(), creator='user', kind='self', store=engine.store, session=session)
        # Keep-warm takes no active-wake slot: only the consent and destination checks apply.
        if not gate.allowed and gate.reason not in {'max_active','global_max_active'}:
            raise ValueError(gate.reason + ('\n'+gate.detail if gate.detail else ''))
        if wake is None:
            engine.store.create_wake(Wake(key, 'Keep the prompt cache warm.', 'self', id=wid,
                armed_session_id=session.current_session_id,
                creator='user', created_in='command', title='Keep-warm', reason='You turned on keep-warm (/pulse warm on).',
                trigger_json={'builtin':True,'keep_warm':True}, **_armed_destination(session)))
        elif wake.status != 'active':
            if not engine.store.cas_wake(wid,wake.status,expected_version=wake.version,status='active',status_reason='',
                                         armed_session_id=session.current_session_id,error_streak=0,next_due_at=None,
                                         **_armed_destination(session)):
                raise ValueError('concurrent item change')
            engine.store.set_meta('card:'+wid,'')
            engine.store.set_meta('keep_warm_blocked:'+wid,'')
        else:
            _bind_builtin_destination(engine,wake,session)
        cache.clear_cold_pings(engine.store, key)  # The owner asked again: earlier cold pings don't hold it off (#228).
        plan = cache.keep_warm_plan(engine.store, session, engine.policy, now)
    engine.signal()
    lines = [f'Keep-warm is on for this chat ({wid}). While you\'re writing here, a tiny silent ping just before the prompt cache '
             f'expires keeps it warm, so your next message reads the cache instead of rewriting it. It pauses after '
             f'{engine.policy.keep_warm_idle_hours}h without a message from you and resumes when you write. /pulse warm off stops it.']
    prefix = session.last_prompt_tokens or 0
    if 'due_at' in plan:
        # Pricing may fetch metadata: outside the store transaction.
        read = cold = None
        try:
            read = cache.cost(session.last_route, prompt=prefix, read=prefix, ttl=plan['ttl'])
            cold = cache.cost(session.last_route, prompt=prefix, written=prefix, ttl=plan['ttl'])
        except Exception:
            pass
        price = f' · a ping ~${read:.2f} vs a cold start ~${cold:.2f}' if read is not None and cold is not None else ''
        lines.append(f'Cache {cache.minutes(plan["ttl"])} · context {prefix} tokens{price} · next ping {_time(engine,plan["due_at"])}')
    else:
        lines.append('No ping now: '+plan['reason']+'.')
    return '\n'.join(lines)
