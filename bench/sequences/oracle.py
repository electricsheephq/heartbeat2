"""What the owner may expect of a reminder, written from the README and the usage skill.

This file must never import heartbeat2 or read its database: it knows what was asked, what the tool and /pulse
answered, what Hermes did and what reached the chat. The five rules it holds the engine to:

1. Not lost      A reminder ends said, silently answered, cancelled or still scheduled; or it is parked where /pulse shows it.
2. Not twice     At most one message for each due time. A move or a put-off makes a new due time.
3. Not late      It starts within two scheduler ticks after the last thing that rightly held it, or it says it is late.
4. Stopped       After a cancel, /pulse off, /new or the reply it was waiting for, it never speaks.
5. No wedge      When all trouble is over and the owner writes, whatever is still due runs or is visibly parked.

And what the skill and the changelog promise: a reminder is put off six times at most; an owner's reminder whose turn a
restart cut off comes back if the turn had done nothing yet, three times at most, and otherwise the owner's agent is told.
"""
from dataclasses import dataclass, field
from datetime import datetime
import re
from zoneinfo import ZoneInfo

SPACING_S = 600      # wake_spacing_minutes, 10 by default
WATCH_S = 900        # a reminder nothing holds is watched tick by tick for this long
LATE_S = 10          # two scheduler ticks: how long a reminder nothing holds may wait
SAYS_LATE = re.compile(r'\(late by | late: deliver| late, past the')  # The instructions use the bare word too.
MISSED_MORE = re.compile(r'model provider was unavailable\.\nand \d+ more')
SAYS_BACK = re.compile(r'(?:until|comes back about) (\w{3} \d\d:\d\d)')
PUT_OFFS = 6
UNANSWERED_S = 600   # an owner's reminder whose turn ended without an answer, or was cut off by a restart before one, comes back
UNANSWERED = 3       # that often

ADOPTED = "set with /pulse add and moved for the owner, it is no longer the owner's, so a turn without an answer ends it"


@dataclass
class Due:
    at: float
    reached: bool = False
    freed: float | None = None  # since when nothing holds it, on a clock nobody can set; in seconds, as idle ticks are skipped
    waited_s: float = 0.0  # how long that was when HeartBeat sent it; from then on its own turn keeps the chat busy
    said: int = 0
    closed: str = ''       # said, silent, unanswered, cut off
    cut: str = ''          # what cut its turn off: crash, restart, stop, fail, limit (of the provider)
    boots: bool = False    # its time counts from the next start of Hermes
    unknowable: bool = False  # the process died between the message and its record
    retry: bool = False       # HeartBeat brings it back by itself after a turn that did nothing; nobody chose this time ...
    soft: bool = False        # ... and it may come sooner: the process died as the turn started, or the owner paused it meanwhile
    unstarted: bool = False   # the database was locked when its turn began
    unwritten: bool = False   # the database was locked when the message went out
    refused: float | None = None
    unclear: bool = False     # another turn came within the minute, and HeartBeat says it can't tell then
    old_quiet: bool = False   # quiet hours held it when the settings changed them
    leapt: bool = False       # the clock was set hours ahead while its turn ran
    turn: object = None       # the reminder's own turn that chose this time


@dataclass
class Reminder:
    ref: str
    wid: str
    chat: object
    armed_at: float
    dues: list
    on_reply: bool = False
    stopped: str = ''      # cancel, reply, off, new
    stopped_at: float = 0.0
    had_answer: object = None  # its turn that had answered when the reply came
    spares: object = None  # the one turn that may still speak: the one that cancelled it
    was_off: bool = False
    paused: bool = False
    pause_end: float | None = None
    expires: float | None = None
    put_offs: int = 0
    unanswered: int = 0
    added: bool = False      # set with /pulse add ...
    adopted: bool = False    # ... and then moved by the agent because the owner asked
    owners: bool = True    # until the agent changes it in a turn of its own
    told: list = field(default_factory=list)     # when it spoke, and the summary the agent gave
    scripts: list = field(default_factory=list)  # what the agent will do in each of its turns

    @property
    def due(self): return self.dues[-1]


@dataclass(frozen=True)
class Broken:
    rule: str
    ref: str
    text: str
    known: str = ''


def in_window(now, window, zone, strict=False):
    """Whether local time is inside HH:MM-HH:MM. Around a clock change either reading of the hour counts, unless strict."""
    if not window: return False
    start, end = window.split('-')
    def inside(stamp, shift=0):
        local = datetime.fromtimestamp(stamp, ZoneInfo(zone))
        clock = f'{(local.hour + shift) % 24:02}:{local.minute:02}'
        return start <= clock < end if start < end else clock >= start or clock < end
    if strict or inside(now): return inside(now)
    offsets = {datetime.fromtimestamp(now + d, ZoneInfo(zone)).utcoffset() for d in (-7200, 0, 7200)}
    return len(offsets) > 1 and (inside(now, 1) or inside(now, -1))


class Oracle:
    def __init__(self, world, quiet, zone):
        self.world, self.quiet, self.zone = world, quiet, zone
        self.reminders, self.broken = {}, []
        self.counts = {}

    def note(self, name): self.counts[name] = self.counts.get(name, 0) + 1

    def breach(self, rule, r, text, turn=None):
        self.broken.append(Broken(rule, r.ref, text, self.known(rule, r, text, turn)))

    def known(self, rule, r, text, turn):
        """Open faults and open questions. Each exemption is as narrow as its cause; the runner counts it and keeps an example."""
        if rule == 'lost' and 'ended as interrupted:no_session_end' in text and any(d.leapt for d in r.dues): return 'the clock was set hours ahead while its turn ran, so the turn was given up'
        if rule == 'lost' and r.due.turn and r.due.at <= r.due.turn.began and text.startswith('never said'): return 'moved in its own turn, and then the clock was set back to before that turn began'
        if rule == 'lost' and r.adopted and text.startswith(('its turn was cut off', 'it ended as')): return ADOPTED
        if rule == 'lost' and r.adopted and r.unanswered and text.startswith(('never said', 'the agent never answered')): return ADOPTED
        if rule == 'lost' and 'ended as interrupted:provider_error' in text and any(MISSED_MORE.search(line) for line in r.chat.told): return 'more than five were missed while the provider was down, and the notice does not name the rest'
        if rule == 'late' and r.due.old_quiet and text.startswith('sent'): return 'the settings changed quiet hours or the time zone while they held it, and it still waited for the old end'
        if rule == 'twice' and r.due.unstarted: return 'its turn began while the database was locked, so it seemed never to have started, and was said again'
        if rule == 'twice' and any(d.unwritten for d in r.dues): return 'said while the database was locked, so nothing recorded it, and said again after a restart'
        return ''

    def refused(self, what, answer):
        """Counted by its words, without ids and numbers, so that a refusal nobody expects can be seen."""
        self.note('refused: ' + what + ' - ' + re.sub(r'w_\w+|\d+', '#', answer)[:80].strip())

    def by_wid(self, wid): return next((r for r in self.reminders.values() if r.wid == wid), None)

    # What was asked and answered
    def armed(self, ref, wid, chat, now, at, **more):
        self.reminders[ref] = Reminder(ref, wid, chat, now, [Due(at)], **more)
        self.note('reminders')

    def moved(self, r, at, turn=None):
        r.dues.append(Due(at, turn=turn))
        if turn: r.owners = False
        elif r.added: r.adopted = True
        self.note('moved')

    def put_off(self, r, at):
        r.dues.append(Due(at)); r.put_offs += 1; self.note('put off')
        if r.put_offs > PUT_OFFS: self.breach('limit', r, f'put off {r.put_offs} times')

    def stop(self, r, why, turn=None):
        if not r.stopped: r.stopped, r.stopped_at, r.spares = why, self.world.now, turn

    def owner_wrote(self, chat, now):
        self.stirred(chat, now)
        for r in self.reminders.values():
            if r.chat is chat and r.on_reply and now >= r.armed_at:
                turn = chat.turn
                if not r.stopped and turn and turn.reminder is r and turn.answer: r.had_answer = turn
                self.stop(r, 'reply')

    def stirred(self, chat, now):
        for r in self.reminders.values():
            for d in r.dues:
                if r.chat is chat and d.refused is not None and now - d.refused < 70: d.unclear = True

    def sent(self, chat, wid, now):
        self.stirred(chat, now); r = self.by_wid(wid)
        if r: r.due.waited_s = 0.0 if r.due.freed is None else self.world.clock.passed - r.due.freed
        if r and self.is_quiet(chat, now, strict=True): self.note('sent in quiet hours')

    # Time
    def is_quiet(self, chat, now, strict=False):
        kind, value = chat.quiet
        if kind == 'until' and now < value: return True
        return in_window(now, value if kind == 'range' else self.quiet, self.zone, strict)

    def quiet_changes(self, now):
        for r in self.reminders.values():
            if r.due.reached and not r.due.closed and self.is_quiet(r.chat, now): r.due.old_quiet = True

    def quiet_end(self, chat, now):
        """The minute quiet hours end, so that a tick falls right after it."""
        step = 600
        while self.is_quiet(chat, now + step) and step < 86400: step += 600
        return next(now + s for s in range(step - 600, step + 61, 60) if s == step + 60 or not self.is_quiet(chat, now + s)) // 60 * 60

    def held(self, r, now):
        """What rightly keeps this reminder from starting now, as the owner can know it."""
        c, w = r.chat, self.world
        if r.paused and r.pause_end is not None and now >= r.pause_end: r.paused, r.pause_end = False, None
        return ('down' if w.down else 'locked' if w.locked else 'stop' if w.estop else 'off' if c.off else 'paused' if r.paused else
                'busy' if c.busy else 'quiet' if self.is_quiet(c, now) else 'spacing' if c.last_wake is not None and 0 <= now - c.last_wake < SPACING_S else
                'hermes' if now < c.hermes_until else 'provider' if w.provider or w.provider_bad else
                'burst' if sum(0 <= now - t < 60 for t in w.injections) >= 5 else '')

    def ticked(self, now):
        """One scheduler tick has passed; the engine had its chance to start what is due. True: something is waiting that nothing holds."""
        waiting = False
        for r in self.reminders.values():
            d = r.due
            if d.closed or r.stopped: continue
            if r.chat.off: r.was_off = True
            if now < d.at and not d.reached: continue
            d.reached = True
            if self.held(r, now): d.freed = None
            elif d.freed is None: d.freed = self.world.clock.passed
            waiting = waiting or d.freed is not None and self.world.clock.passed - d.freed < WATCH_S
        return waiting

    # Turns
    def started(self, r, turn, text, now):
        d = turn.due = r.due
        if d.closed == 'cut off' and not turn.void: d.closed = ''
        if not turn.void and self.is_quiet(r.chat, now, strict=True): self.note('KNOWN #327: quiet hours began while it waited in the queue of Hermes')
        if d.waited_s > LATE_S and not turn.void and not SAYS_LATE.search(text):
            self.breach('late', r, f'sent {d.waited_s:.0f} s after nothing held it any more, and does not say it is late')

    def booted(self, now):
        for r in self.reminders.values():
            if r.due.boots: r.due.boots, r.due.at = False, now + UNANSWERED_S

    def ask_again(self, r, now, boots=False, soft=False):
        """A turn ended with nothing done. True: the reminder has to come back."""
        r.unanswered += 1
        if not r.owners or r.adopted or r.stopped or r.unanswered > UNANSWERED: return False
        r.dues.append(Due(now + UNANSWERED_S, boots=boots, retry=True, soft=soft)); self.note('asked again after a turn without an answer')
        return True

    def cut_off(self, r, turn, now, how):
        """Its turn ended in the middle: the process died or restarted, the owner stopped it, or the model failed."""
        d = turn.due
        if turn.void or d.closed: return
        if turn.outran: now, how = turn.began, 'restart'  # The first tick had already taken it for a turn the restart cut off.
        d.closed, d.cut = 'cut off', how
        self.note('cut off: ' + how + ('' if turn.worked else ', before the model answered'))
        if turn.put_off and not r.stopped and r.due is d: self.comes_back(r, turn)  # The tool said so, whatever the end of the turn.
        elif turn.answer and not turn.answer['notify'] and not turn.put_off: d.closed = 'silent'
        elif how in ('crash', 'restart', 'fail') and not turn.worked and r.due is d: self.ask_again(r, now, boots=how == 'crash', soft=not turn.known)

    def comes_back(self, r, turn):
        """At the time the agent was told when it put the reminder off, however long the turn or a restart took."""
        self.put_off(r, turn.put_off)

    def promised(self, r, now, seconds, text):
        """When a put-off reminder comes back. The tool names the minute, and the minute must be right."""
        if r.expires is not None: seconds = min(seconds, r.expires - now - 300)
        at, told = now + max(seconds, SPACING_S), SAYS_BACK.search(text)
        shown = lambda stamp: datetime.fromtimestamp(stamp, ZoneInfo(self.zone)).strftime('%a %H:%M')
        if 'quiet hours hold it' in text and told:
            return next((minute for minute in range(int(at // 60) * 60, int(at) + 7 * 86400, 60) if shown(minute) == told[1]), at)
        if not told or told[1] != shown(at): self.breach('late', r, f'put off by {seconds:.0f} s at {shown(now)}, and the tool says it comes back {told and told[1]}')
        return at

    def finished(self, r, turn, now, *, posted, answer):
        d = turn.due
        if turn.outran and not turn.void and not posted and not d.closed and not r.stopped:
            turn.worked = not turn.slow
            self.note('kept over a restart, and started before the first tick')
            return self.cut_off(r, turn, now, 'restart')
        if turn.folded: self.note('answered inside a turn the owner joined')
        elif posted: self.said(r, turn, now)
        elif d.refused is not None: self.note('refused by the chat')
        elif turn.void: pass
        elif answer and answer['notify'] and not (r.stopped or r.chat.off or r.was_off or self.world.estop):
            self.breach('lost', r, 'the agent answered and told the owner, but nothing reached the chat', turn)
        if turn.void or d.closed: return
        if turn.put_off and not posted and not r.stopped and r.due is d: self.comes_back(r, turn)
        elif not answer and not posted and not turn.folded and r.due is d: self.ask_again(r, now)
        if posted or answer and answer['notify']: d.closed = 'said'
        elif answer and not answer['notify']: d.closed = 'silent'
        elif not answer: d.closed = 'unanswered'

    def said(self, r, turn, now):
        d = turn.due
        if r.stopped == 'reply' and r.had_answer is turn and not r.chat.off: self.note('had answered before the reply it was to wait for')  # By design.
        elif (r.stopped or r.chat.off) and r.spares is not turn:
            self.breach('stopped', r, f'spoke after it was stopped ({r.stopped or "off"})', turn)
        elif not d.reached and not d.soft: self.breach('early', r, 'spoke before its due time')
        d.said += 1
        r.told.append((now, turn.summary))
        if d.said > 1:
            if d.unknowable: self.note('sent again after a crash between the message and its record')
            else: self.breach('twice', r, f'{d.said} messages for one due time')

    # The end
    def listed(self, now, wakes):
        """What is still ahead must be in the tool's list, by wake id, with the time that was promised."""
        for r in self.reminders.values():
            d = r.due
            if d.reached or d.closed or d.retry or r.stopped or r.paused or r.chat.off or r.was_off or d.at < now + 60: continue
            shown = wakes.get(r.wid) or {}
            if shown.get('status') in ('orphaned', 'paused', 'failed'): continue  # Parked where the owner sees it; settle judges that.
            self.note('listed with its time')
            if abs((shown.get('next_due_at') or 0) - d.at) > 90: self.breach('lost', r, f'promised for {d.at:.0f}, and the tool lists {shown.get("next_due_at")}')

    def settle(self, now, status):
        """After a calm day: `status` is what /pulse why shows."""
        for r in self.reminders.values():
            d, (shown, reason, text) = r.due, status(r)
            for old in r.dues:
                if old.refused is None or old.unclear: continue
                if 'delivered no (' not in text: self.breach('lost', r, 'the chat refused the reply, and /pulse why does not say so')
            if d.closed in ('said', 'silent'): self.note(d.closed); continue
            if r.stopped: self.note('stopped: ' + r.stopped); continue
            told = any(r.wid in line or f'of {r.ref}.' in line for line in r.chat.told)
            if d.closed == 'unanswered':
                if r.owners and not told: self.breach('lost', r, 'the agent never answered, and the owner is not told')
                else: self.note('the agent never answered' + (', and the owner is told' if told else ''))
                continue
            if d.closed == 'cut off':
                if told: self.note('cut off, and the owner is told')
                elif not r.owners: self.note("cut off; the agent had made it its own")
                elif d.cut == 'stop': self.note('the owner stopped its turn')  # Their own choice, and /pulse why shows it.
                else: self.breach('lost', r, f'its turn was cut off ({d.cut}) and ended as {reason}, and only /pulse why ID shows it')
                continue
            if shown == 'failed' and reason.startswith('interrupted:') and r.owners:  # It should have come back, or have been reported.
                if told: self.note('cut off, and the owner is told')
                else: self.breach('lost', r, f'it ended as {reason}, did not come back, and only /pulse why ID shows it')
                continue
            if d.reached or now >= d.at: self.overdue(r, shown, reason)
            elif shown == 'active': self.note('still scheduled')
            elif shown in ('paused', 'proposed') and r.paused: self.note('paused')
            else: self.overdue(r, shown, reason)

    def overdue(self, r, shown, reason):
        if shown in ('expired', 'failed', 'orphaned') or shown == 'paused' or shown == 'cancelled' and r.was_off or r.chat.off:
            self.note(f'parked: {shown} ({reason})')
        elif shown == 'active' and self.held(r, self.world.now): self.note('held when the test ended')
        elif shown == 'active': self.breach('wedge', r, f'due, nothing held it for a day, and it is still active ({r.due.closed or "never started"})')
        else: self.breach('lost', r, f'never said, and /pulse shows it as {shown}')
