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
from datetime import datetime, timedelta
import re
from zoneinfo import ZoneInfo

SPACING_S = 600      # wake_spacing_minutes, 10 by default
WATCH_S = 900        # a reminder nothing holds is watched tick by tick for this long
ABOUT_S = 300        # "about ten minutes" is no promise to the second
LATE_S = 10          # two scheduler ticks: how long a reminder nothing holds may wait
SAYS_LATE = re.compile(r'\(late by | late: deliver| late, past the')  # The instructions use the bare word too.
MISSED_MORE = re.compile(r'model provider was unavailable\.\nand \d+ more')
SAYS_MOVED = re.compile(r'(\d+) reminders? from the previous conversation moved to this one')
SAYS_HELD = 'uiet hours hold it'
SAYS_BACK = re.compile(r'(?:until|comes back about) (\w{3} \d\d:\d\d)')
PUT_OFFS = 6
UNANSWERED_S = 600   # an owner's reminder whose turn ended without an answer, or was cut off by a restart before one, comes back
UNANSWERED = 3       # that often

STEERED = "changed for the owner while another reminder's turn ran, it is no longer the owner's, so a turn cut off or without an answer ends it"


LOCKED = 'the database was locked when a turn began or ended, so the chat seemed busy for up to five hours'
INTERRUPTED = 'a message of the owner interrupted its turn up to a minute before /new, and HeartBeat takes that for a turn that /new stopped'
RELOADED = 'the plugin was loaded again in a running turn while a second Hermes process ran, so the chat seemed busy until that one was gone'
NEW_LOCKED = 'the database was locked when /new came, so HeartBeat did not know that the turn had ended with the old conversation'
NEW_LATER = 'Hermes asked whether to carry out /new, and before the answer the conversation changed, or the plugin was loaded again and another chat was asked too, so HeartBeat did not know whose /new it was'
TWO = 'a turn was cut off by a crash while a second Hermes process ran, so the chat seemed busy until that one was gone'


@dataclass
class Due:
    at: float
    reached: bool = False
    freed: float | None = None  # since when nothing holds it, on a clock nobody can set; in seconds, as idle ticks are skipped
    waited_s: float = 0.0  # how long that was when HeartBeat sent it; from then on its own turn keeps the chat busy
    said: int = 0
    closed: str = ''       # said, silent, unanswered, cut off
    cut: str = ''          # what cut its turn off: crash, restart, stop, new, fail, limit (of the provider)
    boots: bool = False    # its time counts from the next start of Hermes
    unheard: bool = False  # the database was locked when the turn that was cut off began or ended
    paused: float | None = None  # the owner paused it until then, in the turn that was cut off
    fresh: bool = False    # no tick has run since a crash cut its turn off, though another process is still there
    muted: object = None      # its turn that answered, and whose reply never went out
    unknowable: bool = False  # the process died between the message and its record
    retry: bool = False       # HeartBeat brings it back by itself after a turn that did nothing; nobody chose this time ...
    soft: bool = False        # ... and it may come sooner: the process died as the turn started, or the owner paused it meanwhile
    unstarted: bool = False   # the database was locked when its turn began
    unwritten: bool = False   # the database was locked when the message went out
    deaf: str = ''            # why the chat stayed busy to HeartBeat after its last turn had ended
    turned: bool = False      # the clock was set back after its time had come, or to before the last wake
    refused: float | None = None
    unclear: bool = False     # another turn came within the minute, and HeartBeat says it can't tell then
    older: bool = False       # the same, but it came before: the clock was set back to that very minute
    looked: bool = False      # HeartBeat ran at some time between six minutes and a day after the refusal, by the wall clock
    old_quiet: bool = False   # quiet hours held it when the settings changed them
    unput: bool = False       # the agent put it off to this time, the owner paused it in the same turn, and that turn was cut off
    new_lost: str = ''        # why HeartBeat did not know that /new had thrown its reply away
    leapt: bool = False       # the clock was set hours ahead while its turn ran
    turn: object = None       # the reminder's own turn that chose this time
    dropped: bool = False     # Hermes dropped its prompt with the old conversation; ten minutes later it comes again
    interrupted: float | None = None  # when a message of the owner ended its turn; Hermes names a /stop, but not that
    mistaken: bool = False    # and /new came within a minute
    could: float | None = None  # and since when it could have, whatever turns came in between
    put_off: bool = False     # the agent chose it by putting the reminder off
    passed_on: bool = False   # what its turn held was given to a later turn that could tell the owner


@dataclass
class Reminder:
    ref: str
    wid: str
    chat: object
    asked: float           # when it was asked for
    dues: list
    on_reply: bool = False
    stopped: str = ''      # cancel, reply, off
    stopped_at: float = 0.0
    had_answer: object = None  # its turn that had answered when the reply came
    unheard: bool = False  # the database was locked when the reply came
    spares: object = None  # the one turn that may still speak: the one that cancelled it
    was_off: bool = False
    paused: bool = False
    pause_end: float | None = None
    expires: float | None = None
    put_offs: int = 0
    unanswered: int = 0
    adopted: str = ''        # why HeartBeat no longer takes it for the owner's, though the owner asked for the change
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


def window_end(at, window, zone):
    """When the quiet hours end that run at this time; None if none do."""
    if not in_window(at, window, zone, strict=True): return None
    hour, minute = map(int, window.split('-')[1].split(':'))
    local = datetime.fromtimestamp(at, ZoneInfo(zone))
    end = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
    return (end if end > local else end + timedelta(days=1)).timestamp()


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
        if rule == 'told' and text.endswith('some set after it began') and r.chat.unmatched: return NEW_LATER
        if rule == 'lost' and r.due.cut == 'new' and r.due.new_lost and text.startswith('its turn was cut off'): return r.due.new_lost
        if rule == 'early' and r.due.unput and text.startswith('spoke before'): return 'put off by the agent and paused by the owner in a turn that was then cut off, it comes when the pause ends'
        if rule == 'early' and text.startswith('sent in quiet hours') and self.asked_tonight_again(r): return 'the clock was set back into the quiet hours it had been asked for in, so it counted as meant for tonight'
        if rule == 'told' and text.endswith('some set after it began') and r.chat.unreported: return 'set after a /resume or a reset by Hermes that nobody reported, and announced as moved'
        if rule == 'told' and text.endswith('and it is not told') and r.chat.too_early: return 'the clock was set back to before the chat left the conversation it is in again, so HeartBeat takes the turn for a late one'
        if rule == 'told' and text.endswith('and it is not told') and r.chat.untold: return 'Hermes died just as a turn had taken the notice about it'
        if rule == 'stopped' and r.due.unheard and text.startswith('came again'): return 'the database was locked when the turn that was stopped began or ended, so HeartBeat did not know it had been stopped'
        if rule == 'stopped' and r.due.mistaken and text.startswith('came again'): return INTERRUPTED
        if rule == 'told' and text.endswith('some set after it began') and any(x.chat is r.chat and any(d.mistaken for d in x.dues) for x in self.reminders.values()): return INTERRUPTED
        if rule == 'lost' and 'ended as interrupted:no_session_end' in text and any(d.leapt for d in r.dues): return 'the clock was set hours ahead while its turn ran, so the turn was given up'
        if rule == 'lost' and r.due.turn and r.due.at <= r.due.turn.began and text.startswith('never said'): return 'moved in its own turn, and then the clock was set back to before that turn began'
        if rule == 'lost' and text.startswith('the agent answered') and turn.due.leapt: return 'the clock was set hours ahead while its turn ran, so the turn was given up'
        if rule == 'lost' and r.adopted and text.startswith('it ended as'): return r.adopted
        if rule == 'lost' and r.adopted and r.unanswered and text.startswith(('never said', 'the agent never answered')): return r.adopted
        if rule == 'lost' and text.startswith('the chat refused') and any(d.refused is not None and (d.deaf or d.unstarted) for d in r.dues): return 'the database was locked when its turn began or ended, so nothing recorded that the chat refused the reply'
        if rule == 'lost' and 'ended as interrupted:no_session_end' in text and any(d.refused is not None and d.deaf for d in r.dues[-2:]): return 'the database was locked when its turn ended, so neither the answer nor the refusal was recorded'
        if rule == 'lost' and 'ended as interrupted:no_session_end' in text and any(d.unheard for d in r.dues[-2:]): return 'the database was locked when its turn was cut off, so nothing recorded how it ended'
        if rule == 'lost' and text.startswith('the chat refused') and all(d.older for d in r.dues if d.refused is not None and not d.unclear): return 'the clock was set back to a minute with an older message or wake in it, so HeartBeat could not tell whose reply was refused'
        if rule == 'lost' and text.startswith('the chat refused') and all(not d.looked for d in r.dues if d.refused is not None and not d.unclear): return 'by the wall clock HeartBeat did not run between six minutes and a day after the refusal, and it does not look further back'
        if rule == 'lost' and r.due.cut == 'limit' and r.unanswered and text.startswith('its turn was cut off'): return 'a turn cut off before its answer brought it back while the provider was down, and the notice leaves that second try out'
        if rule == 'lost' and r.due.closed == 'cut off' and r.chat.untold: return 'Hermes died just as a turn had taken the notice about it'
        if rule == 'lost' and 'ended as interrupted:provider_error' in text and any(MISSED_MORE.search(line) for line in r.chat.told): return 'more than five were missed while the provider was down, and the notice does not name the rest'
        came = rule == 'late' and text.startswith(('sent', 'its prompt went'))
        if came and r.due.old_quiet: return 'the settings changed quiet hours or the time zone while they held it, and it still waited for the old end'
        if came and r.due.deaf: return r.due.deaf
        if came and r.due.turned: return 'the clock was set back, and what held it or the last wake counted by the old time'
        if rule == 'stopped' and r.stopped == 'reply' and r.unheard: return 'the database was locked when the reply came, so HeartBeat never saw it'
        if rule in ('early', 'stopped') and turn and (turn.unseen or turn.unheard) or rule == 'twice' and turn.void and turn.unheard: return 'the database was locked when its queued turn began or answered, so HeartBeat could not silence it'
        if rule == 'twice' and turn.due.unstarted: return 'its turn began while the database was locked, so it seemed never to have started, and was said again'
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

    def moved(self, r, at, turn=None, steered=False):
        r.dues.append(Due(at, turn=turn))
        if turn: r.owners = False
        elif steered: r.adopted = STEERED
        self.note('moved')

    def resumed(self, r, steered=False):
        if steered: r.adopted = STEERED

    def receipt(self, r, text):
        """The answer says it when quiet hours will hold the reminder, and only then."""
        at, chat = r.due.at, r.chat
        if r.paused or any(t > self.world.now for t in chat.wakes): return  # Or the clock was set back, and the last wake holds it.
        if self.tonight(r, at) and SAYS_HELD in text: self.breach('late', r, 'asked for and due in the same quiet hours, and the answer says they hold it')
        elif self.is_quiet(chat, at, strict=True) and self.is_quiet(chat, at + SPACING_S, strict=True) and not self.tonight(r, at, sure=False) and SAYS_HELD not in text and not chat.off:
            self.breach('late', r, 'due in quiet hours that hold it, and the answer does not say so')

    def put_off(self, r, at):
        r.dues.append(Due(at, put_off=True)); r.put_offs += 1; self.note('put off')
        if r.put_offs > PUT_OFFS: self.breach('limit', r, f'put off {r.put_offs} times')

    def stop(self, r, why, turn=None):
        if not r.stopped: r.stopped, r.stopped_at, r.spares = why, self.world.now, turn

    def owner_wrote(self, chat, now):
        self.stirred(chat, now); chat.wrote = now; self.world.promises.owner_wrote(chat)
        for r in self.reminders.values():
            if r.chat is chat and r.on_reply:  # Whatever the wall clock says: the owner wrote after it was set.
                turn = chat.turn
                if not r.stopped and turn and turn.reminder is r and turn.answer: r.had_answer = turn
                if not r.stopped: r.unheard = self.world.locked_out
                self.stop(r, 'reply')

    def stirred(self, chat, now, wid=''):
        chat.stirs.append((now, wid))
        for r in self.reminders.values():
            for d in r.dues:
                if r.chat is chat and d.refused is not None and now - d.refused < 70: d.unclear = True

    def sent(self, chat, wid, now):
        self.stirred(chat, now, wid); r = self.by_wid(wid)
        if r and now >= r.due.at: r.due.reached = True
        if r: r.due.waited_s = 0.0 if r.due.freed is None else self.world.clock.passed - r.due.freed
        if r and r.due.could is not None: r.due.waited_s = self.world.clock.passed - r.due.could
        if r and self.is_quiet(chat, now, strict=True):
            self.note('sent in quiet hours')
            if not self.tonight(r, now, sure=False) and not r.due.old_quiet: self.breach('early', r, 'sent in quiet hours that hold it')

    def turned_down(self, r, due, now):
        due.refused, due.unclear = now, 0 <= now - r.chat.wrote <= 5  # A message of the owner just before a very short turn ends hides whose reply it was.
        due.older = any(now < t < now + 70 and wid != r.wid for t, wid in r.chat.stirs)

    # Time
    def is_quiet(self, chat, now, strict=False):
        kind, value = chat.quiet
        if kind == 'until' and now < value: return True
        return in_window(now, value if kind == 'range' else self.quiet, self.zone, strict)

    def tonight(self, r, now, sure=True):
        """Asked for and due in the quiet hours that run now: it can only have meant tonight, so they don't hold it.
        Quiet for some hours, asked for with /pulse quiet, still holds everything."""
        kind, value = r.chat.quiet
        if kind == 'until' and now < value or sure and (not r.owners or r.adopted): return False
        window = value if kind == 'range' else self.quiet
        ends = {window_end(at, window, self.zone) for at in (r.asked, r.due.at, now)}
        return None not in ends and len(ends) == 1

    def asked_tonight_again(self, r):
        """Asked for in the quiet hours that run now, by a clock that has been set back since."""
        window = r.chat.quiet[1] if r.chat.quiet[0] == 'range' else self.quiet
        ends = {window_end(at, window, self.zone) for at in (r.asked, self.world.now)}
        return self.world.set_back and None not in ends and len(ends) == 1

    def quiet_changes(self, now):
        for r in self.reminders.values():
            if r.due.reached and not r.due.closed and (self.is_quiet(r.chat, now) or now < r.due.at): r.due.old_quiet = True  # Or the clock was set back meanwhile.

    def turned_back(self):
        for r in self.reminders.values(): r.due.turned = r.due.turned or r.due.reached and not r.due.closed

    def quiet_end(self, chat, now):
        """The minute quiet hours end, so that a tick falls right after it."""
        step = 600
        while self.is_quiet(chat, now + step) and step < 86400: step += 600
        return next(now + s for s in range(step - 600, step + 61, 60) if s == step + 60 or not self.is_quiet(chat, now + s)) // 60 * 60

    def gives_way(self, r, now):
        """The agent's own wake that can't speak, or a reminder the agent changed, lets one of the owner's go first that is due within the spacing."""
        return (not r.owners or r.adopted) and self.world.promises.silent(r.chat) and any(
            x.chat is r.chat and x.owners and not (x.adopted or x.stopped or x.paused or x.due.closed) and now >= x.due.at - SPACING_S for x in self.reminders.values())

    def held(self, r, now):
        """What rightly keeps this reminder from starting now, as the owner can know it."""
        c, w = r.chat, self.world
        if r.paused and r.pause_end is not None and now >= r.pause_end: r.paused, r.pause_end = False, None
        return ('down' if w.down else 'locked' if w.locked else 'stop' if w.estop else 'off' if c.off else 'paused' if r.paused else
                'busy' if c.busy else 'quiet' if self.is_quiet(c, now) and not self.tonight(r, now) else 'spacing' if any(0 <= now - t < SPACING_S for t in c.wakes[-3:]) else
                'gives way' if self.gives_way(r, now) else 'limit' if (not r.owners or r.adopted) and self.world.promises.no_turn_left(c) else 'hermes' if now < c.hermes_until else 'provider' if w.provider or w.provider_bad else
                'burst' if sum(0 <= now - t < 60 for t in w.injections) >= 5 else '')

    def ticked(self, now):
        """One scheduler tick has passed; the engine had its chance to start what is due. True: something is waiting that nothing holds."""
        waiting = False
        for r in self.reminders.values():
            for old in r.dues:
                if old.refused is not None and 360 <= now - old.refused <= 86400 and not self.world.locked: old.looked = True
            d = r.due
            if d.closed or r.stopped: continue
            if r.chat.off: r.was_off = True
            d.fresh = False
            if now < d.at:  # Not yet; or no longer, after the clock was set back.
                d.freed = None
                continue
            d.reached = True
            if self.held(r, now): d.freed = None
            elif d.freed is None: d.freed = self.world.clock.passed
            if d.freed is not None and r.chat.deaf and (r.chat.deaf[0].alive or self.world.second): d.deaf = r.chat.deaf[1]
            if d.freed is not None and self.world.clock.passed < max(r.chat.claimed, r.chat.stuck): d.deaf = LOCKED
            if d.freed is not None and any(t > now for t in r.chat.wakes[-3:]): d.turned = True
            if d.dropped and d.could is None and d.freed is not None and self.world.clock.passed - d.freed > LATE_S: d.could = d.freed
            waiting = waiting or d.freed is not None and self.world.clock.passed - d.freed < WATCH_S
        return waiting

    # Turns
    def started(self, r, turn, text, now):
        d = turn.due = r.due
        if d.closed == 'cut off' and d.cut == 'stop' and not turn.void and r.due is d and (d.paused is None or now < d.paused): self.breach('stopped', r, 'came again after the owner had stopped its turn', turn)
        if turn.stale: return  # Nothing it writes reaches the owner.
        if d.closed == 'cut off' and not turn.void: d.closed = ''
        if not turn.void and self.is_quiet(r.chat, now, strict=True) and not self.tonight(r, now, sure=False): self.note('KNOWN #327: quiet hours began while it waited in the queue of Hermes')
        if d.waited_s > ABOUT_S and not turn.void and d.dropped: self.breach('late', r, f'its prompt went with the old conversation, and it came {d.waited_s:.0f} s after the ten minutes that may take')
        elif d.waited_s > LATE_S and not turn.void and not SAYS_LATE.search(text):
            self.breach('late', r, f'sent {d.waited_s:.0f} s after nothing held it any more, and does not say it is late')

    def nobody_left(self):
        """The last process is gone too. What it had no time to find, the next start finds."""
        for r in self.reminders.values():
            if r.due.fresh: r.due.fresh, r.due.boots = False, True

    def booted(self, now):
        for r in self.reminders.values():
            if r.due.boots: r.due.boots, r.due.at = False, now + UNANSWERED_S

    def ask_again(self, r, now, boots=False, soft=False):
        """A turn ended with nothing done. True: the reminder has to come back."""
        r.unanswered += 1
        if not r.owners or r.adopted or r.stopped or r.unanswered > UNANSWERED: return False
        r.dues.append(Due(now + UNANSWERED_S, boots=boots, retry=True, soft=soft, deaf=LOCKED if self.world.locked_out else '')); self.note('asked again after a turn without an answer')
        return True

    def cut_off(self, r, turn, now, how):
        """Its turn ended in the middle: the process died or restarted, the owner stopped it, or the model failed."""
        d = turn.due
        if turn.void or d.closed: return
        if turn.outran and d.put_off and turn.began < d.at: return self.note('the prompt of a turn already put off came once more')  # The promised time stands.
        if turn.outran: now, how = turn.began, 'restart'  # The first tick had already taken it for a turn the restart cut off.
        if turn.broken_off and (how == 'new' or turn.heard): now, how = turn.broken_off, 'new'  # HeartBeat hears of it at once, however long the turn takes to end, or if Hermes dies first.
        d.closed, d.cut, d.unheard = 'cut off', how, self.world.locked_out or turn.unseen
        if turn.paused and r.paused: d.paused = r.pause_end or float('inf')
        if turn.stale: d.new_lost = NEW_LATER if r.chat.unmatched else NEW_LOCKED if r.chat.new_locked else ''
        if how == 'stop' and not turn.named: d.interrupted = now
        self.note('cut off: ' + how + ('' if turn.worked else ', before the model answered'))
        if turn.put_off and not r.stopped and r.due is d: self.comes_back(r, turn); r.due.unput = turn.paused  # The tool said so, whatever the end of the turn.
        elif (answer := turn.answer or turn.trying) and not answer['notify'] and not turn.put_off and not answer.get('next_check'): d.closed = 'silent'  # Also if it died on just this answer.
        elif how in ('crash', 'restart', 'fail', 'new', 'photo') and not turn.worked and r.due is d:
            unseen = how == 'crash' and self.world.down or how == 'restart' and self.world.locked_out and not self.world.second  # The next start finds it, or a process that is still there.
            if self.ask_again(r, now, boots=unseen, soft=not turn.known or d.unstarted or turn.paused): r.due.fresh = how == 'crash' and not unseen

    def comes_back(self, r, turn):
        """At the time the agent was told when it put the reminder off, however long the turn or a restart took."""
        self.put_off(r, turn.put_off)

    def promised(self, r, now, seconds, text):
        """When a put-off reminder comes back. The tool names the minute, and the minute must be right."""
        if r.expires is not None: seconds = min(seconds, r.expires - now - 300)
        at, told = now + max(seconds, SPACING_S), SAYS_BACK.search(text)
        shown = lambda stamp: datetime.fromtimestamp(stamp, ZoneInfo(self.zone)).strftime('%a %H:%M')
        if SAYS_HELD in text and told and not self.tonight(r, at):
            return next((minute for minute in range(int(at // 60) * 60, int(at) + 7 * 86400, 60) if shown(minute) == told[1]), at)
        if not told or told[1] != shown(at): self.breach('late', r, f'put off by {seconds:.0f} s at {shown(now)}, and the tool says it comes back {told and told[1]}')
        return at

    def finished(self, r, turn, now, *, posted, answer):
        d = turn.due
        if turn.stale: return self.cut_off(r, turn, now, 'new')  # /new came before its end, and Hermes threw the reply away.
        if turn.outran and not turn.void and not posted and not d.closed and not r.stopped:
            turn.worked = not turn.slow
            self.note('kept over a restart, and started before the first tick')
            return self.cut_off(r, turn, now, 'restart')
        if turn.folded: self.note('answered inside a turn the owner joined')
        elif posted: self.said(r, turn, now)
        elif d.refused is not None: self.note('refused by the chat')
        elif turn.void: pass
        elif answer and answer['notify'] and not (r.stopped or r.chat.off or r.was_off or self.world.estop):
            d.muted = turn
        if turn.void or d.closed: return
        if turn.put_off and not posted and not r.stopped and r.due is d: self.comes_back(r, turn)
        elif not answer and not posted and not turn.folded and r.due is d: self.ask_again(r, now, soft=d.unstarted)
        if posted or answer and answer['notify']: d.closed = 'said'
        elif answer and not answer['notify']: d.closed = 'silent'
        elif not answer: d.closed = 'silent' if turn.folded and turn.denied else 'unanswered'  # Hermes shows the owner that their reply failed.

    def said(self, r, turn, now):
        d = turn.due
        if r.stopped == 'reply' and r.had_answer is turn and not r.chat.off: self.note('had answered before the reply it was to wait for')  # By design.
        elif (r.stopped or r.chat.off) and r.spares is not turn:
            self.breach('stopped', r, f'spoke after it was stopped ({r.stopped or "off"})', turn)
        elif not d.reached and not d.soft: self.breach('early', r, 'spoke before its due time', turn)
        d.said += 1
        r.told.append((now, turn.summary))
        if d.said > 1:
            if d.unknowable: self.note('sent again after a crash between the message and its record')
            else: self.breach('twice', r, f'{d.said} messages for one due time', turn)

    # A new conversation
    def leaves(self, chat, how):
        """Which states the reminders are in when it begins, so that a run can show it has tried them all."""
        for r in self.reminders.values():
            if r.chat is chat and how == '/new' and r.due.interrupted is not None and self.world.now - r.due.interrupted <= 60: r.due.mistaken = True  # By the wall clock, which may have been set back.
            if r.chat is not chat or r.stopped or r.due.closed: continue
            turn, now = chat.turn, self.world.now
            state = ('runs' if turn and turn.reminder is r else 'waits in the queue' if any(r.wid in i['text'] for i in chat.queue) else 'is paused' if r.paused else
                     f'is held ({self.held(r, now)})' if now >= r.due.at and self.held(r, now) else 'was put off' if r.due.put_off else 'moved itself' if r.due.turn else 'comes again' if r.due.retry else 'waits')
            self.note(f'{how} while it {state}')

    def told_of_moves(self, chat, text, moved, fresh):
        """The owner's first turn there says once how many reminders moved. `moved`: how many did and were still open, before that turn and in it.
        `fresh`: how many were set after the chat had moved."""
        said = SAYS_MOVED.search(text)
        r = next((r for r in self.reminders.values() if r.chat is chat), None)
        if said: self.note('told how many moved')
        if r is None or int(said[1] if said else 0) in moved: return
        if not said: self.breach('told', r, f'{moved[0]} reminders moved to a new conversation, and it is not told')
        elif int(said[1]) - moved[0] <= fresh: self.breach('told', r, f'a new conversation is told that {said[1]} reminders moved, and that counts some set after it began')
        else: self.breach('told', r, f'a new conversation is told that {said[1]} reminders moved, and it was {moved[0]}')

    # The end
    def listed(self, now, wakes):
        """What is still ahead must be in the tool's list, by wake id, with the time that was promised."""
        for r in self.reminders.values():
            d = r.due
            if d.reached or d.closed or d.retry or r.stopped or r.paused or r.chat.off or r.was_off or d.at < now + 60: continue
            shown = wakes.get(r.wid) or {}
            if shown.get('status') in ('paused', 'failed'): continue  # Parked where the owner sees it; settle judges that.
            self.note('listed with its time')
            if abs((shown.get('next_due_at') or 0) - d.at) > 90: self.breach('lost', r, f'promised for {d.at:.0f}, and the tool lists {shown.get("next_due_at")}')

    def settle(self, now, status):
        """After a calm day: `status` is what /pulse why shows."""
        for r in self.reminders.values():
            d, (shown, reason, text) = r.due, status(r)
            for old in r.dues:
                if old.refused is None or old.unclear: continue
                if 'delivered no (' not in text: self.breach('lost', r, 'the chat refused the reply, and /pulse why does not say so')
            told = any(r.wid in line or f'of {r.ref}.' in line for line in r.chat.told)
            for old in r.dues:
                if old.muted and not told and not old.passed_on: self.breach('lost', r, 'the agent answered and told the owner, but nothing reached the chat', old.muted)
            if d.closed in ('said', 'silent'): self.note(d.closed); continue
            if r.stopped: self.note('stopped: ' + r.stopped); continue
            if d.closed == 'unanswered':
                if r.owners and not told: self.breach('lost', r, 'the agent never answered, and the owner is not told')
                else: self.note('the agent never answered' + (', and the owner is told' if told else ''))
                continue
            if d.closed == 'cut off':
                if told: self.note('cut off, and the owner is told')
                elif not r.owners: self.note("cut off; the agent had made it its own")
                elif shown == 'paused' and r.paused or shown == 'cancelled' and r.was_off: self.note(f'cut off, then parked: {shown} ({reason})')
                elif d.cut == 'stop': self.note('the owner stopped its turn')  # Their own choice, and /pulse why shows it.
                else: self.breach('lost', r, f'its turn was cut off ({d.cut}) and ended as {reason}, and only /pulse why ID shows it')
                continue
            if shown == 'failed' and reason.startswith('interrupted:') and r.owners:  # It should have come back, or have been reported.
                if told: self.note('cut off, and the owner is told')
                else: self.breach('lost', r, f'it ended as {reason}, did not come back, and only /pulse why ID shows it')
                continue
            if now >= d.at or d.reached and shown != 'active': self.overdue(r, shown, reason, text)
            elif shown == 'active': self.note('still scheduled')
            elif shown in ('paused', 'proposed') and r.paused: self.note('paused')
            else: self.overdue(r, shown, reason, text)

    def overdue(self, r, shown, reason, text):
        if shown in ('expired', 'failed') or shown == 'paused' or shown == 'cancelled' and r.was_off or r.chat.off:
            self.note(f'parked: {shown} ({reason})')
        elif shown == 'active' and (self.held(r, self.world.now) or r.due.freed is None): self.note('held when the test ended')  # Or until then: no tick has run since.
        elif shown == 'active' and (not r.owners or r.adopted) and '· pending · held: ' in text: self.note("the agent made it its own, and it waits at a limit")
        elif shown == 'active': self.breach('wedge', r, f'due, nothing held it for a day, and it is still active ({r.due.closed or "never started"})')
        else: self.breach('lost', r, f'never said, and /pulse shows it as {shown}')
