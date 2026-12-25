"""What the owner may expect of a wake the agent made by itself, its own promise, when a limit stands in its way.

Like the oracle of the owner's reminders it never imports heartbeat2 or reads its database: it knows what the tool and
/pulse answered, what Hermes ran and what reached the chat. The rules:

1. Not lost      It speaks; or its summary is handed to a turn that can tell the owner; or it still waits, and /pulse why says for
                 what; or the owner's next turn is told that it expired or was missed. A turn that could not speak and ended before
                 its answer, in whatever way, is told of too, once; so is one that could, if an error, a restart, a crash or
                 /new cut it off before it chose silence. Not if the reply it was to wait for came while it ran.
2. Not twice     Its work runs once for each due time, and its summary is handed over once.
3. Limits        No message of it, or of the report about it, goes out over the mute or the daily message limit, and no turn of it
                 begins over the daily turn limit or in quiet hours.
"""
from dataclasses import dataclass, field
from datetime import datetime
import random
from zoneinfo import ZoneInfo

from .oracle import Broken, MISSED_MORE, SAYS_HELD

MUTE = 2  # max_unanswered, by default
GONE = ('expired while it waited', 'and was missed')  # how the owner's next turn hears of one that will not run
CUT = ('cut off a one-time wake', "couldn't run while the model provider was unavailable")  # and of one whose silent turn ended before its answer
COUNTED = ' more one-time wake(s) of yours were cut off'  # after five of them
CUT_BY = ('fail', 'restart', 'crash', 'new', 'photo')  # What is told of a turn that could speak. A /stop was the owner's choice, and what Hermes reports as a failure of the provider is not named again: Hermes says so in the chat itself.
UNNAMED = 'A wake was not acknowledged after three attempts.'  # of one whose turn Hermes never began, but not which
HELD = 'Messages are held right now'  # what HeartBeat tells a turn that can't speak
LEFT_OUT = ('lock', 'jump', 'second', 'estop')  # Trouble with the machine itself: the owner's reminders are tried with it.
WAITS = ('held: waiting for daily capacity', 'held: chat asleep until you write', 'quiet hours', 'wake spacing', 'busy', 'in flight', 'provider unavailable',
         'not before', 'global flood', 'inject failed', 'ack timeout')


@dataclass
class Run:
    turn: object
    worked: bool = False
    posted: bool = False
    held: bool = False     # HeartBeat told it that it can't speak
    answer: dict = None    # what it answered before it was cut off
    again_at: float = 0.0  # when it had put itself off before that
    summary: str = ''      # what it kept for the owner
    end: str = ''          # ok, or what cut it off
    unsure: bool = False   # the process died as the turn ended, so nobody knows what was recorded
    handed: int = 0        # turns that were given the summary and ended well
    seen: int = 0          # turns that were given it at all
    again: int = 0         # ended turns in which the plugin was loaded again: HeartBeat no longer knows what it had given them


@dataclass
class Promise:
    ref: str
    wid: str
    chat: object
    at: float
    on_reply: bool = False
    scripts: list = field(default_factory=list)
    dues: int = 1
    runs: list = field(default_factory=list)
    stopped: str = ''
    stopped_at: float = 0.0
    thrown: bool = False   # its turn began in the old conversation after /new, and Hermes threw the reply away
    parked: bool = False   # paused, or the chat was off, at some time
    told: int = 0          # how often the owner's turn heard that it expired or was missed
    cut: int = 0           # and that its silent turn was cut off
    counted: bool = False  # or only heard how many more there were
    unnamed: int = 0       # and that some wake never began, after its time had come


def with_promises(plan):
    """The same life, but about half of what is asked for is the agent's own idea, and the limits are tight."""
    rng, steps, waited = random.Random(f'promises {plan["seed"]}'), [], 0
    for name, args in plan['steps']:
        if name in LEFT_OUT: continue
        if 'asks' in args: args = {**args, 'asks': [own_idea(ask, rng) if ask['do'] == 'arm' and rng.random() < .55 else ask for ask in args['asks']]}
        steps.append([name, args])
    return {**plan, 'steps': steps, 'limits': {'max_messages_per_day': rng.choice((0, 1, 2, 6, 6, 6)), 'max_model_wakes_per_day': rng.choice((1, 2, 4, 24, 24, 24)),
                                             'sleep_after_days': rng.choice((0, 0, 0, 1))}}


def own_idea(ask, rng):
    turns = [{k: v for k, v in turn.items() if k not in ('first', 'last', 'refused', 'same')} for turn in ask.get('turns', ())]
    return {**ask, 'promise': True, 'turns': turns, **({'expires': ask['in'] + rng.choice((900, 7200, 40000, 100000))} if rng.random() < .3 else {})}


class Promises:
    def __init__(self, world):
        self.world, self.all, self.refs = world, {}, {}
        self.posts, self.turns, self.unsure = {}, {}, set()   # by chat: (when, turn) of every message; when every turn worked; what a crash hides

    def note(self, name): self.world.oracle.note('promise: ' + name)
    def breach(self, rule, p, text): self.world.oracle.broken.append(Broken(rule, p.ref, text))
    def by_wid(self, wid): return next((p for p in self.all.values() if p.wid == wid), None)
    def limit(self, name, default): return self.world.plan.get('limits', {}).get(name, default)
    def day(self, at): return datetime.fromtimestamp(at, ZoneInfo(self.world.settings['timezone'])).date()

    # What was asked and answered
    def armed(self, ask, wid, chat, at):
        self.all[ask['ref']] = Promise(ask['ref'], wid, chat, at, ask.get('on_reply', False), [dict(t) for t in ask.get('turns', ())])
        self.world.oracle.note('promises')

    def stop(self, p, why):
        if not p.stopped: p.stopped, p.stopped_at = why, self.world.now

    def command(self, chat, word, ref=None):
        """A /pulse command went through, for one of them or for the chat."""
        for p in self.all.values():
            if p.chat is not chat or ref not in (None, p.ref) or word not in ('cancel', 'pause', 'resume', 'off', 'on'): continue
            if word == 'cancel' and ref: self.stop(p, 'cancel')
            else: p.parked = True

    def put_off(self, chat, at, text):
        """When one that was put off comes back: if the tool says that quiet hours hold it, as they end."""
        oracle = self.world.oracle
        return oracle.quiet_end(chat, at) if SAYS_HELD in text and oracle.is_quiet(chat, at) else at

    def owner_wrote(self, chat):
        for p in self.all.values():
            if p.chat is chat and p.on_reply: self.stop(p, 'reply')

    # Turns
    def sent(self, chat, wid):
        p = self.by_wid(wid)
        if p and self.world.oracle.is_quiet(chat, self.world.now, strict=True): self.breach('limit', p, 'sent in quiet hours')

    def began(self, turn, text, told):
        """`text`: the prompt of a wake. `told`: what HeartBeat adds to a turn of the owner."""
        if turn.void: return
        turn.handed = [run for p in self.all.values() if p.chat is turn.chat for run in p.runs if run.summary and f'Summary of {run.turn.id}.' in (text if turn.wake else told)]
        for run in turn.handed: run.seen += 1
        for r in self.world.oracle.reminders.values():  # One the agent moved by itself is its own from then on, and is held like one.
            for d in r.dues:
                if r.chat is turn.chat and d.muted and f'({r.wid}): {d.muted.summary}' in (text if turn.wake else told): d.passed_on = turn.passes_on = True
        if turn.handed: turn.passes_on = True
        if not turn.wake:
            for p in self.all.values():
                if p.chat is not turn.chat: continue
                p.told += sum(p.wid in line and any(gone in line for gone in GONE) for line in told.splitlines())
                p.cut += sum(p.wid in line and any(cut in line for cut in CUT) for line in told.splitlines())
                p.counted = p.counted or COUNTED in told and any(self.lost(run) for run in p.runs)
                p.unnamed += self.world.now >= p.at and UNNAMED in told
        if turn.promise and turn.stale: turn.promise.thrown = True
        elif turn.promise: turn.promise.runs.append(Run(turn, held=HELD in text))

    def worked(self, turn):
        """Its first model answer: from here on it counts, against the limit too."""
        if not turn.wake or turn.void: return
        now, days = self.world.now, self.turns.setdefault(turn.chat, [])
        today = sum(self.day(at) == self.day(turn.began) for at in days)
        days.append(turn.began)
        run = self.run_of(turn)
        if run: run.worked = True
        if turn.promise and today >= self.limit('max_model_wakes_per_day', 24) and turn.chat not in self.unsure:
            self.breach('limit', turn.promise, f'turn {today + 1} of the day')

    def run_of(self, turn): return next((run for run in turn.promise.runs if run.turn is turn), None) if turn.promise else None

    def spoken(self, chat):
        """How many messages of wakes nobody has answered, and how many went out today."""
        before = self.posts.get(chat, ())
        return sum(at > chat.wrote for at, _ in before), sum(self.day(one.ended) == self.day(self.world.now) for _, one in before)

    def silent(self, chat):
        """Whether the agent's own wakes can't speak there now."""
        alone, today = self.spoken(chat)
        return alone >= MUTE or today >= self.limit('max_messages_per_day', 6)

    def no_turn_left(self, chat):
        """The day's turns are used up for the agent's own wakes: all of them, or half if they can't speak."""
        most = self.limit('max_model_wakes_per_day', 24)
        return sum(self.day(at) == self.day(self.world.now) for at in self.turns.get(chat, ())) >= (max(1, most // 2) if self.silent(chat) else most)

    def ending(self, turn, posted):
        """The reply is out, or not; HeartBeat has yet to hear that the turn ended."""
        run, p, chat = self.run_of(turn), turn.promise, turn.chat
        if posted and turn.wake and not turn.folded:
            alone, today = self.spoken(chat)
            self.posts.setdefault(chat, []).append((turn.began, turn))
            who = p or (turn.handed[0].turn.promise if turn.handed and not turn.reminder else None)
            if who and chat.wrote <= turn.began and chat not in self.unsure:
                if alone >= MUTE: self.breach('limit', who, f'message {alone + 1} that nobody answered')
                if today >= self.limit('max_messages_per_day', 6): self.breach('limit', who, f'message {today + 1} of the day')
        if run is None: return
        answer = turn.answer
        run.posted, run.end = posted, 'ok'
        if answer and answer['notify'] and not posted: run.summary = turn.summary
        if turn.put_off: p.dues += 1; p.at = turn.put_off
        if posted and p.stopped and p.stopped_at < turn.began: self.breach('stopped', p, f'spoke after it was stopped ({p.stopped})')

    def ended(self, turn, died):
        run = self.run_of(turn)
        if died:
            self.unsure.add(turn.chat)
            for one in turn.handed + ([run] if run else []): one.unsure = True
        else:
            for one in turn.handed: one.handed += 1; one.again += turn.reloaded

    def cut_off(self, turn, how):
        run = self.run_of(turn)
        if turn.starved: how = 'limit'  # The provider had failed before.
        if how == 'crash' and turn.wake: self.unsure.add(turn.chat)
        if run and not run.end:
            run.end, run.answer, run.again_at = how, turn.answer, turn.put_off or 0.0
            if run.held and turn.answer and turn.answer['notify']: run.summary = turn.summary  # It had done its work: that is kept.
            if turn.put_off: turn.promise.dues += 1; turn.promise.at = turn.put_off

    # The end
    def lost(self, run):
        """Cut off, and somebody has to be told of it."""
        if run.held: return run.end not in ('', 'ok') and not run.answer and not run.again_at
        return (run.end in CUT_BY or run.end == 'limit' and not run.turn.starved) and not run.again_at and (not run.answer or run.answer['notify'])

    def untold(self, p, text):
        last = p.runs[-1] if p.runs else None
        return bool(last and (last.summary and not last.handed or self.lost(last) and not (p.cut or p.counted))) or text.split()[1] in ('expired', 'failed') and not p.told and not p.runs

    def settle(self, why):
        """`why` is what /pulse why shows of one."""
        for p in self.all.values():
            text = why(p); shown, reason = text.split()[1], text.split('Status reason: ')[-1].split('\n')[0]
            real = [run for run in p.runs if run.worked]
            if len(real) > p.dues and any(run.turn.outran for run in real): self.note('KNOWN its prompt was still in the queue of Hermes after a crash, and its work ran again')
            elif len(real) > p.dues: self.breach('twice', p, f'its work ran {len(real)} times for {p.dues} due times')
            for run in p.runs:
                if run.summary and run.handed - run.again > 1 and not run.unsure: self.breach('twice', p, f'its summary was handed over {run.handed} times')
            last = p.runs[-1] if p.runs else None
            if last and len(p.runs) >= p.dues or last and last.end not in ('', 'ok'): self.done(p, last, shown, reason)
            elif p.stopped: self.note('stopped: ' + p.stopped)
            elif shown == 'expired' or reason == 'missed':  # Missed: Hermes was down for hours when its time came.
                if p.told == 1: self.note(f'{reason}, and the owner is told')
                elif p.chat.untold or p.parked: self.note(f'{reason}; the turn that was told of it died, or it was parked')
                else: self.breach('lost', p, f'it ended as {reason}, and the owner was told of it {p.told} times')
            elif self.world.now < p.at and shown == 'active': self.note('still scheduled')
            elif shown == 'active' and any(f'pending · {wait}' in text for wait in WAITS): self.note('still waiting: ' + next(w for w in WAITS if f'pending · {w}' in text))
            elif p.parked and shown in ('paused', 'cancelled'): self.note('parked: ' + shown)
            elif reason == 'dead:ack_timeout' and p.unnamed: self.note('KNOWN Hermes began none of its three prompts in time; the owner is told of a wake, but not of which one')
            elif any(p.wid in i['text'] for i in p.chat.queue): self.note('its turn was about to begin when the test ended')
            elif p.thrown and shown == 'done': self.note('KNOWN its turn began in the old conversation after /new; HeartBeat takes the reply that Hermes threw away for sent')
            elif reason.startswith('interrupted:') and p.chat in self.unsure: self.note('cut off (crash) as its turn began, and the owner is told' if p.cut else 'KNOWN cut off (crash) as its turn began, so nobody saw whether it could speak; not reported')
            else: self.breach('lost', p, f'its time came, it never ran, and /pulse shows it as {shown} ({reason})')

    def done(self, p, run, shown, reason):
        if self.lost(run):
            what = f'its {"silent " if run.held else ""}turn was cut off ({run.end})'
            if p.stopped == 'reply' and run.turn.began <= p.stopped_at <= run.turn.ended: self.note(f'{what}, after the reply it was to wait for')
            elif p.cut == 1: self.note(f'{what}, and the owner is told')
            elif run.end == 'limit' and any(MISSED_MORE.search(line) for line in p.chat.told): self.note('KNOWN more than five were missed while the provider was down, and the notice does not name the rest')
            elif p.counted and not p.cut: self.note(f'{what}, and the owner hears how many more there were')
            elif p.chat.untold or p.parked: self.note(f'{what}; the turn that was told of it died, or it was parked')
            else: self.breach('lost', p, f'{what}, and the owner was told of it {p.cut} times')
        elif run.end == 'stop' and not run.held: self.note('the owner stopped its turn')
        elif run.end != 'ok' and not run.held and not run.answer: self.note(f'KNOWN cut off ({run.end}) when it could speak; HeartBeat does not report it')
        elif run.end != 'ok' and not run.summary: self.note(f'cut off ({run.end}) after it had chosen silence or another time')
        elif run.posted: self.note('said')
        elif p.stopped and p.stopped_at >= run.turn.began: self.note(f'stopped while its turn ran: {p.stopped}')
        elif not run.summary: self.note('silent by its own choice, or without an answer')
        elif run.handed: self.note('worked silently, and its summary was handed over')
        elif run.turn.outran and not run.held: self.note('KNOWN its prompt was still in the queue of Hermes after a crash and began before the first tick, which took it for cut off')
        elif run.unsure: self.note('worked silently; Hermes died as its summary was kept or handed over')
        else: self.breach('lost', p, f'it worked silently, and its summary never reached a turn that could tell the owner ({shown}, {reason})')
