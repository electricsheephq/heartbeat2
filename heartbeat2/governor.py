"""Deterministic value accounting, bounded backoff and human-turn-only cards.

The no-op digest idea follows Hermes hermes_cli/loops.py::_digest_response;
all value and pause decisions here use structured occurrence fields.
"""
from dataclasses import replace
from datetime import datetime
import json
import logging
import re
from .model import NEW_GATE_WORK, RECURRING_KINDS, PROBE_KINDS
from .policy import cap_counts, is_keep_warm, only_owner_ends, owner_recurring, runs_until_stopped
from .schedule import local_day, next_cron, next_cron_after, next_every, parse_duration, zone

VALUABLE = {'progress','done','needs_attention'}
NAG_S = 4*3600  # an owner's reminder that comes more often is a nag: settled six times in a row, it pauses and the owner is asked


def stays_unanswered(w):
    """A recurring reminder the owner set: no reply is not a no, so it neither pauses nor slows down for one (#427)."""
    return owner_recurring(w) and runs_until_stopped(w)


def value(engine,o):
    if o.delivered and (w:=engine.store.get_wake(o.wake_id)) and stays_unanswered(w): return 1  # it did its job by being said
    # Ignored deliveries retain their existing ratio/engagement semantics.
    if engine.store.get_meta('ignored:'+o.id):
        return 0
    if o.outcome in VALUABLE and o.summary.strip():
        return 1
    if o.force_silent or not o.notify:
        return 0
    if engine.store.get_meta('engaged:'+o.id):
        return int(o.delivered)
    return int(o.delivered and o.outcome in VALUABLE)


def settled_this_time(w,o):
    """The owner's reminder (medicine up to six times a day, say) was already settled this time. That is no idling, however often (#457)."""
    if o.outcome!='done' or not only_owner_ends(w): return False
    try: due=float(o.dedupe_key[2:]) if o.dedupe_key.startswith('t:') else o.created_at
    except ValueError: due=o.created_at
    return max(w.base_interval_s or 0,(w.next_due_at or 0)-(due or 0) if w.kind=='cron' else 0)>=NAG_S


def pause(engine,wake,rule):
    s=engine.store
    current=s.get_wake(wake.id)
    if current.status!='active':
        return
    if s.cas_wake(current.id,current.status,expected_version=current.version,
                  status='paused',status_reason=f'governor:{rule}'):
        if current.trigger_json.get('own_time'):
            engine.close_wake_span(current.id,'wake_inactive')
        cache_line=engine.tool.cache_result(current)
        written=rule+(' · '+cache_line if cache_line else '')
        s.set_meta('card:'+current.id,written)
        paused=s.get_wake(current.id)
        def price_card():
            # Display only: a failure keeps the unpriced card and never reaches the committed tick.
            try:
                label=engine.tool.cache_result(paused)
                with s.atomic():
                    latest=s.get_wake(paused.id)
                    # An owner turn may have shown and cleared the card meanwhile: only replace the card this pause wrote.
                    if latest.version==paused.version and latest.status=='paused' and s.get_meta('card:'+paused.id)==written:
                        s.set_meta('card:'+paused.id,rule+(' · '+label if label else ''))
            except Exception:
                logging.getLogger('heartbeat2').warning('governor card pricing failed; the card stays unpriced', exc_info=True)
        s.after_commit(price_card)
        for o in s.list_occurrences(current.id,state='started'):
            if o.outcome is None:
                s.update_occurrence(o.wake_id,o.dedupe_key,'started',attempt=o.attempt,force_silent=True)


def owner_replied(wake):
    """The owner's word to go on is the reply a wake paused as ignored was waiting for: its count starts again (#450). Without
    this, its next run would pause it before anyone could reply. The other counts stay: a good run clears those itself."""
    return {'ignored_streak':0} if wake.status=='paused' and wake.status_reason=='governor:ignored' else {}


def first_cron(engine,wake,minimum):
    """The next cron time from now on. The minimum gap of the owner's reminder holds between two of its own times, as in `time_due`: setting,
    resuming or running it shortly before one never drops that one (#481). The agent's own wakes keep the gap from now."""
    now,expr,tz=engine.clock.now(),wake.trigger_json['cron'],engine.policy.resolved_timezone()
    if not only_owner_ends(wake) or not minimum: return next_cron(expr,now=now,timezone=tz,minimum_interval_s=minimum or 0)
    last=None
    for o in engine.store.list_occurrences(wake.id):
        if o.state=='skipped' or not o.dedupe_key.startswith('t:'): continue
        try: last=max(last or 0,float(o.dedupe_key[2:]))
        except ValueError: last=now  # an unknown time counts as just now
    return next_cron(expr,now=now if last is None else max(now,last+minimum-.000001),timezone=tz)


def begin_again(engine,wake):
    """The same word answers its earlier messages: none counts as ignored later, nor against its share of useful runs."""
    s=engine.store
    s.set_meta('ratio_since:'+wake.id,str(engine.clock.now()))
    for o in s.list_occurrences(wake.id,state='done'):
        if o.delivered and not s.get_meta('ignored:'+o.id): s.set_meta('engaged:'+o.id,'1')


LIMIT_SETTINGS={'daily_message_cap':('max_messages_per_day','messages'),'daily_model_cap':('max_model_wakes_per_day','turns'),
                'daily_cost_cap':('daily_cost_limit_usd','dollars for turns the agent started')}


def reminder_name(wake):
    from .wake_text import escape_text
    return f'"{escape_text(" ".join((wake.title or wake.note).split())[:80])}" ({wake.id})'


def paused_reminder(wake):
    """What the agent hears when a reminder the owner set paused because nobody replied: it asks, and a yes brings it back (#427).
    After the other automatic pauses the card offers more, such as a watcher instead."""
    return (f"The owner's reminder {reminder_name(wake)} is paused: nobody replied to its last messages. Ask them in one short line "
            'whether to keep it going; if they say yes, resume it with pulse and owner_asked=true.')


def limit_skipped(engine,wake,reason):
    """Keep that a daily limit dropped a run of a recurring reminder the owner set, until they hear of it."""
    if reason not in LIMIT_SETTINGS or not owner_recurring(wake): return
    s=engine.store
    row=json.loads(s.get_meta('limit_skip:'+wake.id) or '{}')
    setting,what=LIMIT_SETTINGS[reason]
    row.update(since=row.get('since') or engine.clock.now(),runs=row.get('runs',0)+1,
               limit=f'{getattr(engine.policy,setting)} {what} ({setting})')
    s.set_meta('limit_skip:'+wake.id,json.dumps(row))


def limit_notice(engine,wake):
    """The line about runs a daily limit dropped, once a day for each reminder; '' when there is none to tell now."""
    s,tz=engine.store,engine.policy.resolved_timezone()
    row=json.loads(s.get_meta('limit_skip:'+wake.id) or '{}')
    today=local_day(engine.clock.now(),tz)
    if not row.get('runs') or row.get('told')==today or wake.status!='active': return ''
    s.set_meta('limit_skip:'+wake.id,json.dumps({'told':today}))
    n,since=row['runs'],datetime.fromtimestamp(row['since'],zone(tz))
    return (f"{n} run{'s' if n>1 else ''} of the owner's reminder {reminder_name(wake)} {'were' if n>1 else 'was'} skipped since "
            f"{since:%a %d %b %H:%M}: the daily limit of {row['limit']} was used up. Tell the owner in one short line.")


def owner_answer(engine,wake,answer):
    """User /pulse card-answer seam; ordinary tool resume never resets history."""
    s,p=engine.store,engine.policy
    with s.atomic():
        w=s.get_wake(wake.id)
        if w.status!='paused' or not w.status_reason.startswith('governor:'):
            return {'error':'not_governor_paused'}
        if answer not in {'keep','slow'}: return {'error':'unknown_answer'}
        if answer=='slow' and w.kind not in RECURRING_KINDS|PROBE_KINDS:
            return {'error':'slow applies to recurring wakes and watchers'}
        updates={'status':'active','status_reason':'',**owner_replied(w)}
        interval=w.eff_interval_s or w.base_interval_s or p.interval_floor(w)
        if answer=='keep':
            updates.update(noop_streak=0,ignored_streak=0,error_streak=0)
            interval=max(w.base_interval_s or p.interval_floor(w),p.interval_floor(w))
        else:
            interval*=2
            if w.pacing_max_s is not None: interval=min(interval,w.pacing_max_s)
            from .cache import interval as snap
            interval=snap(w,interval,engine.timing(w)['cache_ttl'],engine.timing(w)['minimum_s'])
            updates['base_interval_s']=max(w.base_interval_s or p.interval_floor(w),interval)
        if w.kind in RECURRING_KINDS:
            updates['eff_interval_s']=interval
            updates['next_due_at']=(first_cron(engine,w,interval)
                if w.kind=='cron' else next_every(engine.clock.now(),interval,anchor=w.trigger_json.get('at') if w.kind=='every' else None,timezone=p.resolved_timezone(),since=w.next_due_at,**engine.timing(w)))
        if answer=='slow' and w.kind in PROBE_KINDS:
            interval=max(p.probe_floor_seconds,parse_duration(w.trigger_json.get('check_every',p.probe_floor_seconds)))
            interval=max(interval,min(interval*2,p.noop_max_backoff_hours*3600,w.pacing_max_s or float('inf')))
            updates.update(trigger_json={**w.trigger_json,'check_every':interval},next_due_at=engine.clock.now()+interval)
        candidate=engine.tool.feasible(replace(w,**updates))
        updates['expires_at']=candidate.expires_at
        if not s.cas_wake(w.id,'paused',expected_version=w.version,**updates): return {'error':'concurrent_change'}
        if answer=='keep' or owner_replied(w): begin_again(engine,w)
        s.set_meta('card:'+w.id,'')
        engine.signal()
        return {'ok':True,'cadence_s':interval,'cache':engine.cache_line(w,seconds=interval)} if answer=='slow' else {'ok':True}


def last_time(s,w):
    """The newest scheduled time this wake came for. Its turn may have started much later, and a run by hand is none."""
    times=[float(o.dedupe_key[2:]) for o in s.list_occurrences(w.id) if o.state!='skipped' and re.fullmatch(r't:[0-9.]+',o.dedupe_key)]
    return max(times,default=w.last_fired_at or float('inf'))


def apply(engine,wake,*,next_check=None,not_after=None,fire=None):
    s,p=engine.store,engine.policy
    w=s.get_wake(wake.id)
    if w.status!='active': return
    k=max(0,w.noop_streak-(p.noop_slowdown_after-1))
    if fire is not None and fire.outcome=='done' and only_owner_ends(w): k=0  # it may pause, with a card, but never skips a time silently
    updates={}
    if w.kind in RECURRING_KINDS:
        floor=max(p.interval_floor(w),w.pacing_min_s or 0)
        ceiling=max(min(p.noop_max_backoff_hours*3600,w.pacing_max_s or float('inf')),w.base_interval_s or 0)
        # Saturate the exponent before computing it; arbitrary stale streaks
        # cannot overflow the scheduling math.
        backoff=min(ceiling,(w.base_interval_s or floor)*p.noop_backoff_factor**min(k,32))
        backoff=max(floor,backoff)
        ttl=engine.timing(w)['cache_ttl']
        edge=ttl-max(30,.05*ttl) if ttl else None
        if edge is not None and floor<=edge and (w.base_interval_s or floor)<=edge: backoff=min(backoff,edge)
        eff=backoff
        if w.kind=='self' and next_check is not None:
            eff=max(next_check,backoff) if k else max(next_check,floor)
            eff=min(eff,w.pacing_max_s or float('inf'))
        elif next_check is not None and w.kind!='cron':
            eff=min(max(next_check,backoff),w.pacing_max_s or float('inf'))
        from .cache import interval
        eff=interval(w,eff,ttl,floor)
        updates['eff_interval_s']=eff
        stale=[]
        try:
            scheduled=float(fire.dedupe_key[2:]) if fire is not None and fire.dedupe_key.startswith('t:') else None
        except ValueError:
            scheduled=None
        if w.kind=='cron':
            expr=w.trigger_json['cron']
            now=engine.clock.now()
            tz=p.resolved_timezone()
            anchor=fire
            if scheduled is not None:
                # While this turn ran, the poller may have queued a newer tick of this wake and set next_due from it.
                # Measure from the newest queued tick, as the poller did, so a turn end never moves next_due earlier.
                for queued in s.list_occurrences(w.id):
                    if queued.state not in {'pending','claimed','started'} or not queued.dedupe_key.startswith('t:'): continue
                    try:
                        at=float(queued.dedupe_key[2:])
                    except ValueError:
                        continue
                    if at>scheduled: scheduled,anchor=at,queued

            def next_due(minimum):
                if scheduled is None:
                    return first_cron(engine,w,minimum)
                # The poller took up this tick at created_at; time_due measured from the same moment, so a turn that
                # started late (chat spacing, a busy chat, a hold) doesn't push the next tick back.
                picked_up=anchor.created_at or scheduled
                return next_cron_after(expr,scheduled=scheduled,started=picked_up,now=now,timezone=tz,
                                       minimum_interval_s=minimum)

            due=next_due(w.base_interval_s or 0)
            skips=p.noop_backoff_factor**min(k,16)-1
            kept,added=set(),0
            # A bounded number of cron times is materialised; a larger backoff
            # jumps the cron search boundary rather than burning a long loop.
            if skips>256:
                due=next_due(eff)
            else:
                for _ in range(skips):
                    after=next_cron(w.trigger_json['cron'],now=due,timezone=p.resolved_timezone(),minimum_interval_s=w.base_interval_s or 0)
                    # As for `every`: idling never makes an owner's reminder come less than once a day, or drops one that comes that seldom.
                    if only_owner_ends(w) and after-(scheduled if scheduled is not None else now)>ceiling: break
                    key=f't:{due:.17g}'
                    kept.add(key)
                    if s.add_occurrence(w.id,key,state='skipped'):
                        s.connection.execute("UPDATE occurrences SET error='governor' WHERE wake_id=? AND dedupe_key=? AND state='skipped'",(w.id,key))
                        added+=1
                    due=after
            # A re-apply (an owner engaging) recomputes the backoff: governor skips of future
            # cron times it no longer makes are removed, or the first of them would swallow the time it now fires at (#161).
            now=engine.clock.now()
            stale=[o.dedupe_key for o in s.list_occurrences(w.id,state='skipped')
                   if o.error=='governor' and o.dedupe_key.startswith('t:') and o.dedupe_key not in kept and float(o.dedupe_key[2:])>now]
            for key in stale:
                s.connection.execute("DELETE FROM occurrences WHERE wake_id=? AND dedupe_key=? AND state='skipped' AND error='governor'",(w.id,key))
            if added: engine.ledger(w,governor_skips=added)
            # A cron time the wake was already due at stays: an owner reply only ever brings a wake sooner.
            if not_after is not None and not kept: due=min(due,not_after)
            updates['next_due_at']=due
        else:
            now,at=engine.clock.now(),w.trigger_json.get('at') if w.kind=='every' else None
            days=bool(at) and eff%86400==0
            plan=lambda now,since:next_every(now,eff,anchor=at,timezone=p.resolved_timezone(),
                jitter_unit=0 if w.trigger_json.get('at') else engine.jitter(),since=since,**engine.timing(w))
            if at and eff==w.eff_interval_s and (w.next_due_at or 0)>now:
                due=w.next_due_at  # on the wake's schedule already, also a new one given while this turn ran or waited, or a run by hand
            else:
                # Another interval (a next check, a backoff) counts from the day this turn was due, or was run by hand; hours count on from its schedule.
                due=plan(now,scheduled if scheduled is not None else None if days and fire is not None else w.next_due_at)
                if days and fire is not None and scheduled is None and local_day(due,p.resolved_timezone())==local_day(now,p.resolved_timezone()):
                    due=plan(due,due)
            updates['next_due_at']=due
            if not_after is not None: updates['next_due_at']=min(updates['next_due_at'],not_after)
        # After a move west its local time can lie ahead again on the day it already came (#443): then the time already set stands.
        use=s.zone_in_use()
        if (use.get('before') and (w.kind=='cron' or w.trigger_json.get('at')) and eff>=(w.eff_interval_s or 0) and not stale
                and w.next_due_at is not None and use['at']>=last_time(s,w)):
            updates['next_due_at']=max(updates['next_due_at'],w.next_due_at)
    if updates:
        s.cas_wake(w.id,w.status,expected_version=w.version,**updates)
        w=s.get_wake(w.id)
    check(engine,w,ignore_idle=fire is not None and new_gate_work(s,fire))


def check(engine,w,*,ignore_idle=False):
    """Pause a wake whose record breaks a rule. Its next time stays as it is."""
    rule=pause_rule(engine,w,ignore_idle=ignore_idle)
    if rule: pause(engine,w,rule)


def new_gate_work(store,occurrence):
    return store.get_meta('handoff_shown:'+occurrence.id)==NEW_GATE_WORK


def pause_rule(engine,w,*,ignore_idle=False):
    """The governor rule a wake's current streaks and value history break, if any."""
    # The report-back is HeartBeat's own one-shot: its silent answers already settle what it saw, and a pause card
    # would ask the owner about a wake the agent can't change (#185).
    if w.trigger_json.get('report_back'): return None
    s,p=engine.store,engine.policy
    idle_rules=not ignore_idle and not w.trigger_json.get('own_time')
    since=float(s.get_meta('ratio_since:'+w.id) or '-inf')
    history=[o for o in s.list_occurrences(w.id) if o.state=='done' and o.ended_at is not None and o.ended_at>since
             and not new_gate_work(s,o) and not (settled_this_time(w,o) and not value(engine,o))][-20:] if idle_rules else []
    return ('noop' if idle_rules and w.noop_streak>=p.noop_pause_after else
            'ignored' if w.ignored_streak>=p.ignored_pause_after and not stays_unanswered(w) else
            'error' if w.error_streak>=p.error_pause_after else
            'ratio' if len(history)>=12 and sum(value(engine,o) for o in history)/len(history)<.1 else None)


def finish(engine,wake,occurrence,*,owner_replied=False):
    """owner_replied: the owner's own message was folded into the turn, so its reply went out."""
    s=engine.store
    with s.atomic():
        if s.get_meta('governed:'+occurrence.id): return
        s.set_meta('governed:'+occurrence.id,'1')
        w=s.get_wake(wake.id)
        if is_keep_warm(w):
            # A keep-warm ping is a silent cache read, not work: no value, no idle streak, no backoff (#163).
            counts=engine.usage_counts(occurrence)
            counts['no_verdict']=0
            s.cas_wake(w.id,w.status,expected_version=w.version,error_streak=0,
                **{k:getattr(w,k)+v for k,v in counts.items()})
            engine.ledger(w,**counts)
            return
        useful=value(engine,occurrence)
        rest=w.trigger_json.get('own_time') and occurrence.outcome=='no_change'
        # "Every 30 minutes until I've called": once that is settled, more silent turns are idling, and the owner is asked.
        # A message that waits (quiet hours, the daily limit) was something to say: that is no idling.
        waits=occurrence.notify and (occurrence.held_reason or '').startswith('message_held:')
        if only_owner_ends(w) and occurrence.outcome=='done' and not occurrence.delivered and not waits: useful=0
        # Wake totals and ledger message slots count attempts, even if the gateway later refuses delivery.
        s.cas_wake(w.id,w.status,expected_version=w.version,
            noop_streak=0 if useful or settled_this_time(w,occurrence) else w.noop_streak if new_gate_work(s,occurrence) else w.noop_streak+int(not rest),
            error_streak=0,delivered=w.delivered+int(occurrence.delivered),
            **{k:getattr(w,k)+v for k,v in engine.usage_counts(occurrence).items()})
        engine.ledger(w,noops=1-useful,valuable=useful,delivered=int(occurrence.delivered),
                      **engine.usage_counts(occurrence))
        w=s.get_wake(w.id)
        if w.kind=='at' and w.status in {'active','paused'}:
            # A one-time wake given a new time during this turn comes back: moved with `update`, or put off from its own silent turn.
            # So does the owner's own one whose turn ended with no answer at all: another plugin can block `pulse`.
            # A cancelled wake stays ended.
            silent=not occurrence.delivered and not occurrence.notify and occurrence.outcome!='done'
            back=w.next_due_at if engine.moved(w,occurrence) else engine.put_off_until(w,occurrence) if occurrence.next_check_s and silent else None
            if (back is None and occurrence.outcome=='unreported' and not occurrence.delivered and not owner_replied
                    and engine.retry_unanswered(w)): return
            if back is not None:
                s.cas_wake(w.id,w.status,expected_version=w.version,next_due_at=back)
                return
        if occurrence.outcome!='unreported':
            if s.get_meta('unanswered:'+w.id): s.set_meta('unanswered:'+w.id,'')  # An answered run ends the streak.
        elif not occurrence.delivered and not owner_replied: engine.name_unanswered(w,occurrence)
        if engine.end_max_fires(w): return
        apply(engine,w,next_check=occurrence.next_check_s,fire=occurrence)
        history=[o for o in s.list_occurrences(w.id) if o.state=='done']
        babysit_done=w.babysit and (occurrence.notify or
            len(history)>=3 and all(o.outcome=='no_change' for o in history[-3:]))
        if babysit_done or w.kind=='at' or occurrence.outcome=='done' and not only_owner_ends(w):
            w=s.get_wake(w.id)
            if w.status in {'active','paused'}: s.cas_wake(w.id,w.status,status='done',status_reason='completed')
        if w.trigger_json.get('own_time'):
            for span in s.span_list(wake_id=w.id,floor_pending=True): s.span_reapply_floor(span)


def error(engine,wake):
    s=engine.store
    with s.atomic():
        w=s.get_wake(wake.id)
        s.cas_wake(w.id,w.status,expected_version=w.version,error_streak=w.error_streak+1)
        engine.ledger(w,errors=1)
        w=s.get_wake(w.id)
        # The report-back gets no pause either (#185): a paused one is never re-armed. When its evaluation keeps failing,
        # evaluate's own backoff retries it (growing to hourly), and its reports still reach the owner's next message.
        if w.error_streak>=engine.policy.error_pause_after and not w.trigger_json.get('report_back'): pause(engine,w,'error')


def engagement(engine,o,*,next_check=None,late=False):
    """Credit an owner reply to a delivered occurrence.

    late=True is an owner message after the occurrence finished (Intake.human). Its turn already set the schedule
    with the next check the agent asked for, so the credit only undoes what the idle streaks did: a backoff in
    effect, or a pause the owner has not seen yet. Without a backoff the agent's pace stands untouched (#161)."""
    s,p=engine.store,engine.policy
    with s.atomic():
        if s.get_meta('engaged:'+o.id) or s.get_meta('ignored:'+o.id): return
        s.set_meta('engaged:'+o.id,'1')
        w=s.get_wake(o.wake_id)
        backoff=w.noop_streak>=p.noop_slowdown_after
        s.cas_wake(w.id,w.status,expected_version=w.version,engaged=w.engaged+1,noop_streak=0,ignored_streak=0)
        engine.ledger(w,engaged=1)
        if not late:
            engine.evaluate(s.get_wake(w.id),lambda:apply(engine,s.get_wake(w.id),next_check=next_check,fire=o))
        elif s.get_meta('governed:'+o.id):  # Not yet governed: finish applies the schedule with this credit counted.
            engine.evaluate(s.get_wake(w.id),lambda:_late(engine,w.id,backoff))


def gate_hold(engine,w,new):
    """Return a hold reason, lifting only an idle pause with room for this role."""
    if w.status=='active': return ''
    if not new or w.status!='paused' or w.status_reason not in {'governor:noop','governor:ratio'}:
        return w.status_reason or w.status
    if rule:=pause_rule(engine,w,ignore_idle=True): return 'governor:'+rule
    s=engine.store
    cap=engine.policy.cap_gate(*cap_counts(s,w.session_key))
    if not cap.allowed and not w.trigger_json.get('builtin'): return cap.reason
    # A lifted role starts its idle accounting afresh, as after /pulse keep, or the next ordinary turn re-pauses it.
    if not s.cas_wake(w.id,'paused',expected_version=w.version,status='active',status_reason='',noop_streak=0):
        return 'concurrent_change'
    s.set_meta('card:'+w.id,'')
    s.set_meta('ratio_since:'+w.id,str(engine.clock.now()))
    return ''


def _late(engine,wake_id,backoff):
    s=engine.store
    w=s.get_wake(wake_id)
    # A pause on idle streaks the owner hasn't been shown yet, and that no rule supports now, is lifted: the owner
    # engaging is the answer to it. A pause already shown stays for /pulse keep|slow|stop; error pauses always stay.
    lifted=False
    if (w.status=='paused' and w.status_reason in {'governor:noop','governor:ignored','governor:ratio'}
            and s.get_meta('card:'+w.id) and pause_rule(engine,w) is None
            # The slot it freed may have been taken meanwhile: never lift a pause past the active-wake limits.
            and (w.trigger_json.get('builtin') or engine.policy.cap_gate(*cap_counts(s,w.session_key)).allowed)):
        if s.cas_wake(w.id,'paused',expected_version=w.version,status='active',status_reason=''):
            s.set_meta('card:'+w.id,'')
            backoff=lifted=True
            w=s.get_wake(w.id)
    if w.status!='active' or not backoff or w.kind not in RECURRING_KINDS: return
    done=[o for o in s.list_occurrences(w.id,state='done') if o.ended_at is not None]
    latest=max(done,key=lambda o:o.ended_at) if done else None
    now=engine.clock.now()
    # The agent's own next check, counted from now, and never later than the wake was already due: an overdue wake
    # stays due. A lifted pause's old due time is stale (paused wakes aren't scheduled), so it doesn't fire at once.
    stale=w.next_due_at is None or lifted and w.next_due_at<=now
    apply(engine,w,next_check=latest.next_check_s if latest else None,not_after=None if stale else w.next_due_at)


def settle_ignored(engine):
    s=engine.store
    with s.atomic():
        for o in s.list_occurrences(state='done',unanswered_for=engine.policy.engagement_window_hours*3600):
            if not o.delivered or o.ended_at is None or engine.clock.now()-o.ended_at<=engine.policy.engagement_window_hours*3600:
                continue
            if s.get_meta('engaged:'+o.id) or s.get_meta('ignored:'+o.id): continue
            s.set_meta('ignored:'+o.id,'1')
            w=s.get_wake(o.wake_id)
            s.cas_wake(w.id,w.status,expected_version=w.version,ignored_streak=w.ignored_streak+1)
            engine.ledger(w,ignored=1)
            # No reply says nothing about when to come next: planning again from now, hours later, moved the next time (#444).
            engine.evaluate(s.get_wake(w.id),lambda:check(engine,s.get_wake(w.id)))


def hint(engine,wake):
    if wake.noop_streak!=engine.policy.suggest_gate_after: return ''
    # Cron follows its expression (next_check is ignored there), and a role stays recurring: offer only what works.
    pace=('change its cron schedule via pulse update' if wake.kind=='cron' else
          'push next_check out' if wake.kind in RECURRING_KINDS and not (wake.kind=='every' and only_owner_ends(wake)) else '')
    if wake.trigger_json.get('builtin') and not wake.trigger_json.get('own_time'):
        return ''  # The check-in is settings-owned: none of these edits are the agent's to make.
    if wake.trigger_json.get('own_time'):
        # Own time is settings-owned: ending it or changing its rhythm is the owner's call.
        return 'Your own time keeps finding nothing: push next_check out or rest; the owner sets how often own time comes.'
    if wake.role:
        return (f'This role keeps finding nothing: {pace}, lower its budget, arm a separate watcher for what it waits on, '
                'or end it with outcome=done.')
    return f'Consider a file|process|url|command watcher via pulse update, {pace + ", " if pace else ""}or {"tell the owner how to stop it" if only_owner_ends(wake) else "cancel"}.'
