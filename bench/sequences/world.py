"""Hermes, an owner and an agent around the real engine, driven by a list of steps.

A step is [name, {arguments}], plain JSON. Steps name reminders by reference, and a step whose reminder does not
exist does nothing, so any part of a sequence is a sequence too: that is what lets a failure shrink.
"""
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
import json
import math
import sqlite3
import sys

from heartbeat2 import commands, tool
from heartbeat2.intake import ORIGIN, marker, VOID_TURN
from heartbeat2.model import Session
from heartbeat2.policy import Policy
from heartbeat2.poller import Poller
from heartbeat2.store import Store
from bench.sim.gateway import Context, e_runtime
from .host import Clock, Died, Installed, PATIENCE_S, Process
from .oracle import LOCKED, Oracle, RELOADED, TWO
from .promises import Promises

TICK_S = 5
DAY_S = 86400
SAY = {'outcome': 'done', 'notify': True}
ENV = {}
# Hermes v1.0.2's delivery ledger, as tests/test_undelivered_297.py has it.
LEDGER = """CREATE TABLE IF NOT EXISTS delivery_obligations (obligation_id TEXT PRIMARY KEY, session_key TEXT NOT NULL, platform TEXT NOT NULL,
 chat_id TEXT NOT NULL, thread_id TEXT, content TEXT NOT NULL, state TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL,
 updated_at REAL NOT NULL, owner_pid INTEGER, owner_started_at INTEGER, last_error TEXT, adapter_profile TEXT)"""


def session_env(name): return ENV.get(name, '')


class Chat:
    def __init__(self, name):
        self.name, self.key, self.sid = name, f'agent:telegram:dm:{name}', f'sid-{name}'
        self.turn, self.queue, self.told, self.log = None, [], [], []
        self.off, self.quiet, self.wakes, self.hermes_until = False, ('default', ''), [], 0.0  # wakes: when each one began, by the wall clock
        self.claimed = 0.0   # until then, ten quiet minutes, HeartBeat takes a wake whose start it never saw for still on its way
        self.moving = set()  # the wakes that go along to the new conversation, until it is told
        self.lost = self.left = False  # Hermes lost a prompt; the chat went to another conversation, and HeartBeat has not seen it yet
        self.unreported = False  # the last change of conversation was a /resume or a reset nobody told HeartBeat of
        self.asked = -1e9    # when Hermes asked whether to carry out /new
        self.last_heard = -1e9  # when a message of theirs last reached the dispatch hook, in seconds passed
        self.wrote = -1e9    # when the owner last wrote, by the wall clock
        self.news = True     # a message has arrived since the owner's last turn began; notices come once for all that wait together
        self.gone, self.too_early = {}, False  # when the chat left each conversation, by the wall clock; it is back in one, and the clock shows a time before that
        self.hushed = False  # HeartBeat was off here meanwhile: the new conversation may hear of the moves later, or never
        self.home = self.sid # the conversation HeartBeat knows this chat to be in
        self.visited = False # a reminder's turn has run elsewhere since, and only that reminder went along
        self.past = [f'before-{name}']  # earlier conversations
        self.stirs = []      # (when by the wall clock, the wake or '') for every message of the owner and every wake
        self.untold = False  # a turn's start hook had taken the waiting notices when the process died in it
        self.stuck = 0.0     # until then HeartBeat takes a wake whose end it never saw for still running
        self.new_locked = self.unmatched = False  # the last /new came while the database was locked; or it was confirmed later, and no longer fits the one that was asked for
        self.asked_in, self.forgot = '', False  # the conversation Hermes asked it in; and whether the plugin was loaded again since
        self.deaf = None  # (the process that ran its last turn, why HeartBeat does not know that this turn has ended)

    @property
    def busy(self): return self.turn is not None or bool(self.queue)


class Turn:
    def __init__(self, n, chat, process, script, *, reminder=None, promise=None, wake=False):
        self.id, self.chat, self.process, self.script = f'turn-{n}', chat, process, script
        self.reminder, self.promise, self.wake, self.due, self.void = reminder, promise, wake, None, False
        self.handed, self.passes_on = [], False  # the held results of the agent's own promises that this turn was given
        self.sid = chat.sid  # it keeps its conversation, whatever the chat moves on to
        self.answer, self.trying, self.put_off, self.summary, self.ends, self.folded = None, None, None, '', 0.0, False
        self.began, self.ended, self.since = 0.0, float('inf'), 0.0  # wall time, and seconds passed
        self.paused = False   # its own reminder was paused in it
        self.stale = False   # /new came before its end: Hermes throws its reply away
        self.broken_off = 0.0  # when /new did that
        self.heard = False  # and HeartBeat could record it
        self.named = False  # Hermes said that /stop ended it
        self.outran = self.slow = self.known = False  # known: its start hook has come back
        self.starved = False  # the model provider had failed when it began
        self.reloaded = False  # the plugin was loaded again while it ran
        self.waiting = False  # for the first answer of the model
        self.worked = False   # it may have begun its work
        self.denied = False   # the chat refused its reply
        self.unseen = self.unheard = False  # the database was locked when it began, or when its reply went out


class World:
    def __init__(self, home, plan, *, on_disk=False):
        self.plan, self.home, self.on_disk = plan, Path(home), on_disk
        self.clock = Clock(plan.get('start', 1791806400.0))  # 2026-10-12 12:00 UTC
        # Most providers leave the tools to Hermes; the Codex app server runs its own.
        self.route = {'provider': 'x', 'base_url': 'https://api.example', 'api_mode': 'codex_app_server' if plan.get('own_tools') else 'chat_completions'}
        self.settings = {'quiet_hours': plan.get('quiet', ''), 'timezone': plan.get('zone', 'UTC'), **plan.get('limits', {})}
        self.oracle = Oracle(self, self.settings['quiet_hours'], self.settings['timezone'])
        self.promises = Promises(self)
        self.says_where = bool(plan.get('seed', 1) % 5)  # Hermes tells HeartBeat which conversation a chat is in
        self.chats = {f'c{n}': Chat(f'c{n}') for n in range(plan.get('chats', 1))}
        self.locked = self.estop = self.provider_bad = False
        self.provider, self.lock_end = None, 0.0
        self.injections, self.modes, self.trace = [], [], []
        self.injectors = {'main': self}
        self.process, self.second, self.boot_at, self.processes = None, None, None, []
        self.next_tick, self.gap, self.turns, self.rounds = TICK_S, TICK_S, 0, 0
        self.used_ledger = self.set_back = False
        self.after_death, self.asking, self.uncertain = {}, None, []
        self.tips, self.timers, self.inbox = {}, [], []
        self.installed = Installed(self)

    # The machine
    @property
    def now(self): return self.clock.now()
    @property
    def locked_out(self):
        """The database stays locked for longer than HeartBeat waits; a shorter lock only costs it the wait, which is not charged here."""
        return self.locked and self.lock_end - self.clock.passed > PATIENCE_S
    @property
    def down(self): return self.process is None and self.second is None
    @property
    def front(self): return self.process or self.second

    def __enter__(self):
        self.installed.__enter__()
        self.old_env = commands.session_env, tool.session_env
        commands.session_env = tool.session_env = session_env
        try:
            self.process = self.boot()
            for chat in self.chats.values():
                self.process.engine.store.upsert_session(Session(chat.key, 'telegram', 'dm', chat.name, chat.sid))
                self.do_write(chat=chat.name)
            self.run(60)
        except BaseException:
            self.__exit__(*sys.exc_info())
            raise
        return self

    def __exit__(self, *exc):
        try:
            for process in self.processes:  # One that is still there would keep its lock from the next sequence.
                if process.alive: process.enter(); process.kill()
        finally:  # Whatever went wrong here, the next sequence starts clean.
            commands.session_env, tool.session_env = self.old_env
            ENV.clear()
            Process.leave_all()
            self.installed.__exit__(*exc)
        if self.used_ledger:
            with sqlite3.connect(self.home / 'state.db') as ledger: ledger.execute('DELETE FROM delivery_obligations')
            ledger.close()

    def boot(self, process=None):
        """Start Hermes; or, in a process that is running, only the plugin again."""
        if process is None: self.processes.append(process := Process(self))
        process.enter()
        self.opening = process.disk
        context = Context(self, 'main', self.home)
        policy = Policy.from_settings(self.settings, clock=self.clock)
        process.engine = Poller(context, Store(self.home / 'plugin-data/heartbeat2/pulse.db', self.clock), policy, self.clock,
                                session_key_fn=lambda: ENV.get('HERMES_SESSION_KEY', ''), paused=lambda: self.estop, jitter=lambda: 0,
                                compression_tip=lambda sid: self.tip(sid))
        return process

    def tip(self, sid):
        while sid in self.tips: sid = self.tips[sid]
        return sid

    @contextmanager
    def inside(self, process, chat=None, sid=''):
        """Run engine code in one process, for one chat; the process may die in it."""
        process.enter()
        before = dict(ENV)
        if chat: ENV.update(HERMES_SESSION_KEY=chat.key, HERMES_SESSION_PLATFORM='telegram', HERMES_SESSION_CHAT_TYPE='dm',
                            HERMES_SESSION_CHAT_ID=chat.name, HERMES_SESSION_ID=sid or chat.sid)
        try: yield process.engine
        except Died: self.died(process)
        finally:
            ENV.clear()
            ENV.update(before)

    def died(self, process):
        if not process.alive: return  # What called into it may still be at work, and meets the same death again.
        how = self.after_death
        self.log('died', **how)
        process.kill()
        if self.asking: self.asking = self.uncertain.append(self.asking)
        if process is self.process: self.process = None
        else: self.second = None
        if self.process is None and self.boot_at is None: self.boot_at = self.clock.passed + how.get('down', 20)
        self.leave(process, how)

    def leave(self, process, how):
        """A process has gone. Hermes may keep the prompts it had accepted, or lose them."""
        for other in (self.process, self.second):
            if other: other.ticked = False  # It has yet to take over.
        if self.down: self.oracle.nobody_left()
        for chat in self.chats.values():
            if chat.turn and chat.turn.process is process:
                turn, chat.turn = chat.turn, None
                turn.ended = self.now
                if not self.down: chat.deaf = (process, TWO)
                if not turn.known and not turn.wake: chat.untold = True
                if turn.reminder: self.oracle.cut_off(turn.reminder, turn, self.now, 'crash')
                self.promises.cut_off(turn, 'crash')
            for item in list(chat.queue):
                if item['process'] is not process: continue
                if how.get('queue') == 'lost': chat.queue.remove(item)
                else: item['process'] = None

    def log(self, event, **more):
        self.trace.append({'t': round(self.clock.passed, 1), 'event': event, **more})

    # Time
    def run(self, seconds): self.run_until(self.clock.passed + seconds)

    def run_until(self, end):
        while True:
            self.rounds += 1
            if self.rounds > 2000000: raise RuntimeError('time does not move')
            chats = self.chats.values()
            times = [end, self.next_tick] + [c.turn.ends for c in chats if c.turn] + [i['ready'] for c in chats if not c.turn and not self.down for i in c.queue]
            if self.boot_at is not None: times.append(self.boot_at)
            times += [t for t, _ in self.timers]
            self.clock.passed = max(self.clock.passed, min(times))
            if self.boot_at is not None and self.clock.passed >= self.boot_at and self.locked: self.boot_at += TICK_S  # It can't open its database yet.
            elif self.boot_at is not None and self.clock.passed >= self.boot_at:
                self.boot_at, self.process, self.gap, self.next_tick = None, self.boot(), TICK_S, self.clock.passed
                self.log('boot'); self.oracle.booted(self.now)
                waiting, self.inbox = self.inbox, []
                for message in waiting: self.do_write(**message)
            for timer in [x for x in self.timers if x[0] <= self.clock.passed]: self.timers.remove(timer); timer[1](); self.soon()
            for chat in chats:
                if chat.turn and self.clock.passed >= chat.turn.ends: self.finish(chat)
                if not chat.turn and not self.down:
                    item = next((i for i in chat.queue if i['ready'] <= self.clock.passed), None)
                    if item: chat.queue.remove(item); self.begin(chat, item)
            if self.clock.passed >= self.next_tick: self.tick()
            if self.clock.passed >= end: return

    def later(self, seconds, action): self.timers.append((self.clock.passed + seconds, action))

    def tick(self):
        if self.uncertain and not self.down: self.recheck()
        before = len(self.injections)
        alive = [p for p in (self.process, self.second) if p]
        for process in alive:
            with self.inside(process) as engine:
                if self.gap > TICK_S: self.idle_ticks(engine)
                engine.tick()
                process.ticked = True
        busy = bool(alive) and self.oracle.ticked(self.now) and self.can_send() or len(self.injections) != before
        self.gap = TICK_S if busy else self.skip()
        self.next_tick = self.clock.passed + self.gap

    def can_send(self):
        """Whether HeartBeat still has a wake that is due; if not, no tick will bring one, and the time can be skipped."""
        return bool(self.front.engine.store.connection.execute(
            "SELECT EXISTS(SELECT 1 FROM occurrences WHERE state IN ('pending','claimed')) OR EXISTS(SELECT 1 FROM wakes WHERE status='active' AND next_due_at<=?)",
            (self.now,)).fetchone()[0]) if self.front else False

    def idle_ticks(self, engine):
        """The scheduler ran all through a skipped stretch: leave the marks its idle ticks would have left."""
        if self.locked: return
        engine.store.set_meta('last_tick_at', str(self.now - TICK_S))
        engine._last_tick_mono = self.clock.monotonic() - TICK_S

    def soon(self, seconds=0):
        """Something happened: tick at the normal pace again."""
        self.gap = TICK_S
        self.next_tick = min(self.next_tick, self.clock.passed + seconds)

    def skip(self):
        """Seconds until the next tick that can matter. Idle ticks are skipped; while something waits they thin out slowly."""
        if self.down: return DAY_S
        process = self.front
        if process.disk.commits_left is not None or self.locked or self.plan.get('fine'): return TICK_S
        row = process.engine.store.connection.execute(
            "SELECT (SELECT count(*) FROM occurrences WHERE state IN ('pending','claimed','started')),"
            "(SELECT min(min(coalesce(next_due_at,1e18),coalesce(expires_at,1e18),coalesce(deadline_at,1e18))) FROM wakes WHERE status='active'),"
            "(SELECT min(CAST(value AS REAL)) FROM meta WHERE key LIKE 'resume_after:%' AND value!='')").fetchone()
        points = [x for x in (row[1], row[2]) if x is not None]
        for r in self.oracle.reminders.values():
            points += [d.refused + s for d in r.dues if d.refused is not None for s in (305, 365)]  # HeartBeat looks for refused replies five minutes later.
            if not r.due.closed and not r.stopped: points += [r.due.at] + ([r.pause_end] if r.pause_end else [])
        for c in self.chats.values():
            points += [c.hermes_until] + [t + s for t in c.wakes[-3:] for s in (600, 605)]
        if row[0] and self.gap >= 60: points += [self.oracle.quiet_end(c, self.now) for c in self.chats.values() if self.oracle.is_quiet(c, self.now)]
        ahead = min((p - self.now for p in points if p > self.now), default=1e18)
        longest = min(2 * self.gap, 600) if row[0] else DAY_S / 4
        return max(1, math.ceil(min(ahead, longest) / TICK_S)) * TICK_S  # Whole ticks: it falls after the moment, not on it.

    # Hermes
    def inject(self, text, session_key):
        chat = next(c for c in self.chats.values() if c.key == session_key)
        mode = self.modes.pop(0) if self.modes else {'mode': 'ok'}
        kind = mode['mode']
        self.oracle.sent(chat, marker(text)[0], self.now)
        self.promises.sent(chat, marker(text)[0])
        self.log('inject', chat=chat.name, mode=kind, wake=marker(text)[0], occurrence=marker(text)[1])
        if kind in ('refuse', 'raise'):
            chat.hermes_until = self.now + 3600
            if kind == 'raise': raise RuntimeError('injector')
            return False
        self.injections.append(self.now); chat.wakes.append(self.now)
        r = self.oracle.by_wid(marker(text)[0])
        item = {'text': text, 'ready': self.clock.passed + mode.get('s', 0), 'process': Process.current, 'wake': True, 'due': r and r.due}
        if kind == 'lose': chat.hermes_until, chat.lost = self.now + 4260, True
        else: chat.queue.append(item)
        if kind == 'twice': chat.queue.append(dict(item))
        if kind == 'die':
            Process.current.disk.dead = True
            raise Died
        return True

    def begin(self, chat, item):
        process = item['process'] or self.front
        chat.sid = self.tip(chat.sid)  # A turn that was cut off after it compacted left the chat on the old id.
        text, reminder, promise, script = item['text'], None, None, item.get('script') or {}
        wake = item.get('wake', False)
        if wake:
            reminder, promise = self.oracle.by_wid(marker(text)[0]), self.promises.by_wid(marker(text)[0])
            if reminder or promise: script = (reminder or promise).scripts.pop(0) if (reminder or promise).scripts else {}
            else: script = {'answer': [{'outcome': 'progress', 'notify': False}]}
        self.turns += 1
        self.oracle.stirred(chat, self.now)
        moved = [] if wake else [self.still_moving(chat)]
        if not process.alive: return chat.queue.insert(0, {**item, 'process': None})  # It died in that list.
        turn = chat.turn = Turn(self.turns, chat, process, script, reminder=reminder, promise=promise, wake=wake)
        if 'sid' in item: turn.sid, turn.stale = item['sid'], True
        elif chat.left:
            chat.left = False
            if chat.lost: chat.hermes_until, chat.lost = min(chat.hermes_until, self.now + 660), False  # What was lost with the old conversation comes again in ten minutes.
        turn.due = reminder and reminder.due
        turn.outran = item['process'] is None and not process.ticked  # Hermes kept the prompt over a restart and was quicker than the scheduler.
        turn.began, turn.since, turn.ends = self.now, self.clock.passed, self.clock.passed + script.get('dur', 20)
        row = turn.row = {'role': 'user', 'content': text, **({'display_kind': 'internal_notification'} if wake else {'platform_message_id': item['mid']})}
        with self.inside(process, chat, turn.sid) as engine:
            turn.unseen = self.locked_out
            if reminder and turn.unseen: turn.due.unstarted = True
            if wake and not turn.unseen: chat.claimed = 0.0
            result = engine.intake.pre_llm_call(session_id=turn.sid, turn_id=turn.id, user_message=text, platform='telegram', conversation_history=[row])
            turn.known, context = True, (result or {}).get('context', '')
            turn.void = context == VOID_TURN
            if wake and not turn.void: chat.wakes.append(self.now)
            if not wake and context: chat.told.append(context)
            if not turn.unseen and not turn.stale:
                if wake: chat.visited = chat.visited or turn.sid != chat.home
                else: chat.home, chat.visited = turn.sid, False
            chat.too_early = any(self.tip(sid) == self.tip(turn.sid) and self.now <= at for sid, at in chat.gone.items())
            if not wake and not turn.unseen and not turn.stale: news, chat.news = chat.news, False
            if not wake and not turn.unseen and not turn.stale and not self.estop and news:
                chat.hushed = chat.hushed or chat.off
                if not chat.hushed: self.oracle.told_of_moves(chat, context, [n for n, _ in moved] + [self.still_moving(chat)[0]], moved[0][1])
                if not chat.off and 'moved to this one' in context: chat.hushed = False
                chat.moving = set()
            self.log('begin', chat=chat.name, turn=turn.id, wake=marker(text)[0] if wake else '', ref=reminder.ref if reminder else '', void=turn.void)
            if reminder: self.oracle.started(reminder, turn, text, self.now)
            self.promises.began(turn, text, context)
            if turn.passes_on and not reminder and not promise: turn.script = {}  # The agent passes on what was held.
            if self.provider:
                engine.intake.api_request_error(session_id=turn.sid, turn_id=turn.id, reason=self.provider)
                self.provider_bad, turn.starved, turn.script = True, True, {'end': 'limit'}
                return
            engine.intake.pre_api_request(session_id=turn.sid, turn_id=turn.id, conversation_history=[row], **self.route)
            turn.worked = bool(self.plan.get('own_tools'))
            if turn.void: turn.script = {}
            turn.waiting = True
            turn.slow = bool(turn.script.get('slow')) and not turn.worked
            if not turn.script.get('slow'): self.answered(engine, chat, turn)

    def answered(self, engine, chat, turn):
        """The model's first answer: from here on the turn does its work."""
        turn.waiting, turn.worked, script = False, True, turn.script
        engine.intake.post_api_request(session_id=turn.sid, turn_id=turn.id, usage={})
        self.provider_bad = False
        self.promises.worked(turn)
        if script.get('compact'): self.compact(chat)
        for ask in script.get('first', ()): self.ask(chat, turn, ask)
        if script.get('early'): self.respond(chat, turn)

    def respond(self, chat, turn):
        for answer in turn.script.get('answer', [SAY] if turn.wake else ()):
            args = {'action': 'respond', 'summary': 'Reminded the owner.' if turn.script.get('same') else f'Summary of {turn.id}.', **answer}
            turn.trying = answer
            result = turn.process.engine.tool.handle(args, session_id=turn.sid)
            turn.trying = None
            self.log('respond', turn=turn.id, **answer, ok=result.get('ok', False), later='later' in result, error=result.get('error', ''))
            if not result.get('ok'): continue
            turn.answer, turn.put_off, turn.summary = answer, None, args['summary']
            if 'later' in result and turn.reminder: turn.put_off = self.oracle.promised(turn.reminder, self.now, min(max(answer['next_check'], 300), DAY_S), result['later'])
            elif 'later' in result and turn.promise: turn.put_off = self.promises.put_off(chat, self.now + min(max(answer['next_check'], 600), DAY_S), result['later'])

    def finish(self, chat):
        turn = chat.turn
        script, reminder, turn.ended = turn.script, turn.reminder, self.now
        end = script.get('end', 'ok')
        if end in ('kill', 'reboot'):  # In the middle of the turn.
            turn.script = {}
            return self.do_kill(down=20) if end == 'kill' else self.do_restart(down=20)
        if end == 'photo':  # Hermes ends the turn for it as if the owner had stopped it, and then answers it.
            self.turns += 1
            self.oracle.owner_wrote(chat, self.now); self.log('photo', chat=chat.name, mid=f'm{self.turns}')
            self.hear(chat, f'm{self.turns}', '')
            chat.queue.insert(0, {'text': '', 'ready': self.clock.passed, 'process': None, 'mid': f'm{self.turns}', 'script': {'dur': 20}})
        with self.inside(turn.process, chat, turn.sid) as engine:
            if end == 'stop' and not turn.named and chat.last_heard > turn.since - 900:  # The stop button. Without its report, a message before it looks like the cause (#458).
                turn.named = True
                engine.intake.agent_loop_stopped(session_key=chat.key, platform='telegram', reason='', invalidation_reason='stop_command')
            if turn.waiting and end == 'ok': self.answered(engine, chat, turn)
            if not turn.void and end == 'ok' and turn.wake:
                if not script.get('early'): self.respond(chat, turn)
                for ask in script.get('last', ()): self.ask(chat, turn, ask)
            if end == 'ok':
                text = f'Reply of {turn.id}.'
                out = engine.intake.transform_llm_output(response_text=text, session_id=turn.sid, turn_id=turn.id, platform='telegram')
                posted = (text if out is None else out) != '[SILENT]'
                posted = posted and not turn.stale
                if posted and script.get('refused'): posted = self.refuse(chat, turn)
                elif posted: chat.log.append((self.now, turn.id))
                self.log('end', turn=turn.id, posted=posted, ref=reminder.ref if reminder else '')
                turn.unheard = self.locked_out
                if reminder:
                    self.oracle.finished(reminder, turn, self.now, posted=posted, answer=turn.answer)
                    turn.due.unwritten = turn.due.unwritten or posted and self.locked_out
                    turn.due.unknowable = posted  # Until the end hook has run, nobody can tell.
                self.promises.ending(turn, posted)
                engine.intake.on_session_end(session_id=turn.sid, turn_id=turn.id, completed=True, platform='telegram')
                if reminder: turn.due.unknowable = False
            else:
                self.log('end', turn=turn.id, how=end)
                if reminder: self.oracle.cut_off(reminder, turn, self.now, end)
                self.promises.cut_off(turn, end)
                why = {'fail': '', 'limit': '', 'stop': 'interrupted_by_user', 'photo': 'interrupted_by_user', 'new': 'interrupted_by_user', 'restart': 'interrupted_during_api_call(gateway_shutdown)' if turn.waiting or not script.get('early')
                       else 'interrupted_by_system(gateway_shutdown)'}[end]  # What Hermes says during a model call, and between two.
                engine.intake.on_session_end(session_id=turn.sid, turn_id=turn.id, completed=False, failed=end in ('fail', 'limit'), interrupted=end not in ('fail', 'limit'),
                                             turn_exit_reason=why, platform='telegram')
        if end == 'ok': self.promises.ended(turn, died=not turn.process.alive)
        chat.deaf = (turn.process, LOCKED) if self.locked_out else chat.deaf if turn.unseen or not turn.process.alive else None  # The end of a turn it does not know tells it nothing.
        if turn.reloaded and self.second and not chat.deaf: chat.deaf = (SimpleNamespace(alive=False), RELOADED)
        if turn.wake and self.locked_out: chat.stuck = self.clock.passed + 18600
        if reminder and chat.deaf: turn.due.deaf = chat.deaf[1]
        if turn.wake and turn.unseen or chat.claimed > turn.since: chat.claimed = self.clock.passed + 700
        if chat.turn is turn:
            chat.turn = None
            if not turn.stale and end not in ('stop', 'restart', 'new'): chat.sid = turn.sid
        self.soon()

    def refuse(self, chat, turn):
        """The platform takes the reply and refuses it; Hermes writes that down right after the turn."""
        path = self.home / 'state.db'
        with sqlite3.connect(path) as ledger:
            ledger.execute(LEDGER)
            ledger.execute('INSERT INTO delivery_obligations (obligation_id,session_key,platform,chat_id,content,state,created_at,updated_at,last_error) '
                           "VALUES (?,?,'telegram',?,'',?,?,?,'chat not found')", (turn.id, chat.key, chat.name, 'failed', self.now + 1, self.now + 1))
        ledger.close()
        self.used_ledger = turn.denied = True
        self.log('refused', turn=turn.id)
        if turn.reminder and not turn.folded: self.oracle.turned_down(turn.reminder, turn.due, self.now)
        return False

    def compact(self, chat):
        """In a turn the new id is the turn's own at first; the chat gets it when the turn has ended."""
        old = chat.turn.sid if chat.turn else chat.sid
        self.tips[old] = f'{old}+'
        if chat.turn: chat.turn.sid = self.tips[old]
        else: chat.sid = self.tips[old]

    # The agent's tool
    def ask(self, chat, turn, ask, steered=False):
        """One tool call of the agent, and what its answer promises. It says that the owner asked where the skill tells it to."""
        what, r = ask['do'], turn.reminder if ask.get('ref') == 'self' else self.oracle.reminders.get(ask.get('ref'))
        if what == 'arm':
            if ask['ref'] in self.oracle.reminders or ask['ref'] in self.promises.all: return
            args = {'action': 'create', 'title': ask['ref'], 'note': f'Remind the owner of {ask["ref"]}.', 'owner_asked': True,
                    'trigger': {'kind': 'at', 'at': f'in {ask["in"]}s'}}
            if ask.get('on_reply'): args['until'] = {'owner_replies': True}
            if ask.get('promise'): del args['owner_asked']
            if ask.get('expires'): args.setdefault('until', {})['expires'] = f'in {ask["expires"]}s'
            if ask.get('max_fires'): args.setdefault('until', {})['max_fires'] = ask['max_fires']
        elif what == 'noise':
            args = {'action': 'create', 'title': 'noise', 'note': 'Look around.', 'trigger': ask['trigger'], **ask.get('more', {})}
        elif r is None or r.chat is not chat: return
        elif what == 'move':
            args = {'action': 'update', 'id': r.wid, 'trigger': {'kind': 'at', 'at': f'in {ask["in"]}s'}, 'owner_asked': steered or not turn.wake}
        elif what == 'pause': args = {'action': 'pause', 'id': r.wid, 'owner_asked': True, **({'pause_for': f'{ask["for"]}s'} if ask.get('for') else {})}
        elif what == 'resume': args = {'action': 'resume', 'id': r.wid, 'owner_asked': True}
        else: args = {'action': what, 'id': r.wid}
        self.asking = (chat, 'its own' if ask.get('promise') else what, ask.get('ref'), r, turn if what == 'move' and turn.reminder is r else None, steered)
        result = turn.process.engine.tool.handle(args, session_id=turn.sid)
        self.asking = None
        self.log('tool', turn=turn.id, ask=ask, ok=result.get('ok', False), error=result.get('error', ''), detail=result.get('detail', ''))
        if not result.get('ok'): return self.oracle.refused(f'the tool\'s {what}', result.get('error', ''))
        if ask.get('promise'):
            if result['armed']: self.promises.armed(ask, result['wake']['id'], chat, self.now + ask['in'])
        elif what == 'arm':
            if not result['armed'] or not result['wake']['owner_requested']: return
            self.oracle.armed(ask['ref'], result['wake']['id'], chat, self.now, self.now + ask['in'], on_reply=ask.get('on_reply', False),
                              expires=result['wake']['expires_at'], scripts=[dict(s) for s in ask.get('turns', ())])
            self.oracle.receipt(self.oracle.reminders[ask['ref']], result.get('receipt', ''))
        elif what == 'move': self.oracle.moved(r, self.now + ask['in'], turn if turn.reminder is r else None, steered); turn.put_off = turn.put_off if turn.reminder is not r else None; self.oracle.receipt(r, result.get('receipt', '')); self.soon()
        elif what == 'cancel': self.oracle.stop(r, 'cancel', turn)
        elif what == 'pause': turn.paused = turn.reminder is r; r.due.soft = r.due.soft or r.due.retry; r.paused, r.pause_end = True, self.now + ask['for'] if ask.get('for') else None
        elif what == 'resume' and result['armed']:
            if r.due.paused is not None: r.due.paused = self.now
            r.paused, r.pause_end, r.due.freed = False, None, None; self.oracle.resumed(r, steered)

    # Steps
    def play(self, steps):
        for name, args in steps: getattr(self, 'do_' + name)(**args)

    def do_wait(self, s): self.run(s)

    def do_write(self, chat='c0', asks=(), dur=20, steer=False):
        """The owner writes; while the agent works, the message waits its turn or is steered into the running one."""
        if self.down: return self.inbox.append({'chat': chat, 'asks': asks, 'dur': dur})  # The platform keeps it until Hermes is back.
        chat = self.chats[chat]
        self.turns += 1
        mid, text = f'm{self.turns}', f'Message {self.turns}.'
        turn = chat.turn if steer and chat.turn and not chat.turn.void and not self.locked else None
        self.oracle.owner_wrote(chat, self.now)
        self.log('write', chat=chat.name, mid=mid, steer=bool(turn))
        if turn:
            with self.inside(turn.process, chat, turn.sid) as engine:
                origin = f'{ORIGIN}\n' + json.dumps({'platform': 'telegram', 'chat_id': chat.name, 'message_id': mid}) + f'\n{text}'
                engine.intake.pre_api_request(session_id=turn.sid, turn_id=turn.id, conversation_history=[turn.row, {'role': 'user', 'content': origin, 'api_content': 'x'}])
                turn.folded = True
                for ask in asks: self.ask(chat, turn, ask, steered=True)
            return
        self.hear(chat, mid, text)
        chat.queue.append({'text': text, 'ready': self.clock.passed, 'process': None, 'mid': mid, 'script': {'first': list(asks), 'dur': dur}})
        self.soon()

    def hear(self, chat, mid, text):
        """Hermes shows HeartBeat every message of the owner before anything else, /stop and /new too."""
        chat.news = True
        if not text.startswith('/'): chat.last_heard = self.clock.passed
        with self.inside(self.front, chat) as engine:
            source = SimpleNamespace(platform=SimpleNamespace(value='telegram'), chat_type='dm', chat_id=chat.name, message_id=mid, is_bot=False)
            gateway = SimpleNamespace(session_store=SimpleNamespace(peek_session_id=lambda key: next((c.sid for c in self.chats.values() if c.key == key), None)))
            engine.intake.pre_gateway_dispatch(event=SimpleNamespace(internal=False, source=source, message_id=mid, text=text), gateway=gateway if self.says_where else None)

    def command(self, chat, text, confirms=False):
        """/stop or /new: a message of the owner, and then the end of the turn that runs. True: it ran, and Hermes still does.
        A turn that /new broke off no longer runs for Hermes, even while it takes long to end: a later /stop finds nothing and reports nothing."""
        if not confirms:  # A tap on Hermes's question is no message.
            self.turns += 1
            self.oracle.owner_wrote(chat, self.now)
            self.hear(chat, f'm{self.turns}', text)
        turn = chat.turn if chat.turn and not chat.turn.stale else None
        if turn:
            turn.script, turn.named = {**turn.script, 'end': text[1:]}, True
            with self.inside(turn.process, chat, turn.sid) as engine:
                engine.intake.agent_loop_stopped(session_key=chat.key, platform='telegram', reason='', invalidation_reason=f'{text[1:]}_command')
        return bool(turn and chat.turn)

    def do_stop(self, chat='c0'):
        """The owner stops the turn that is running."""
        chat = self.chats[chat]
        if self.down: return
        if self.command(chat, '/stop'): chat.turn.ends = self.clock.passed; self.run(0)

    def do_cmd(self, text, chat='c0', ref=None):
        """A /pulse command. Hermes drops it while a turn runs."""
        chat, r = self.chats[chat], self.oracle.reminders.get(ref) or self.promises.all.get(ref)
        if self.down or chat.busy or ref and (r is None or r.chat is not chat): return
        word, _, rest = text.partition(' ')
        own = r if ref in self.promises.all else None
        if own: own.parked = True  # If Hermes dies on this, nobody knows how far it got.
        self.asking = (chat, word, ref, None if own else r)
        out = self.pulse(chat, text.replace('$', r.wid) if r else text)
        if self.asking is None: return self.soon()  # It died on this.
        self.asking = None
        self.log('cmd', chat=chat.name, text=text, ref=ref, out=out)
        self.soon()
        if out.startswith('Error'): return self.oracle.refused(f'/pulse {word}', out)
        now = self.now
        self.promises.command(chat, word, ref)
        if own: return
        if word in ('off', 'on'):
            chat.off = word == 'off'
            chat.hushed = chat.hushed or chat.off and bool(chat.moving)
            for x in self.of(chat): x.was_off = True
        elif word == 'quiet':
            chat.quiet = ('default', '') if rest == 'default' else ('until', now + float(rest[4:-1])) if rest.startswith('for ') else ('range', '' if rest == 'off' else rest)
        elif word == 'status': self.compare()
        else:
            for x in [r] if r else () if rest == 'orphaned' else self.of(chat):
                if word == 'resume' and x.due.paused is not None and f'{x.wid} active' in out: x.due.paused = now  # Paused in a turn that was then stopped; now they want it.
                if x.stopped or x.due.closed and not (x.due.closed == 'cut off' and f'{x.wid} cancelled' in out): continue  # They may still cancel what a lock kept from ending.
                if word == 'cancel': self.oracle.stop(x, 'cancel')
                elif word == 'pause': x.due.soft = x.due.soft or x.due.retry; x.paused, x.pause_end = True, now + float(rest.split(' for ')[1][:-1]) if ' for ' in rest else None
                elif word == 'resume' and f'{x.wid}: skipped (this chat is off' not in out: x.paused, x.pause_end, x.due.freed = False, None, None

    def do_add(self, ref, s, chat='c0', turns=()):
        """The owner sets a reminder with /pulse add."""
        chat = self.chats[chat]
        if self.down or chat.busy or ref in self.oracle.reminders or ref in self.promises.all: return
        self.asking = (chat, 'arm', ref, None)
        out = self.pulse(chat, f'add in {s}s Remind me of {ref}.')
        if self.asking is None: return self.soon()
        self.asking = None
        self.log('cmd', chat=chat.name, text='add', ref=ref, out=out)
        self.soon()
        if out.startswith('Error'): return self.oracle.refused('/pulse add', out)
        wid = next(word for word in out.replace('(', ' ').split() if word.startswith('w_'))
        self.oracle.armed(ref, wid, chat, self.now, self.now + s, scripts=[dict(x) for x in turns])
        self.oracle.receipt(self.oracle.reminders[ref], out)

    def do_inject(self, mode, s=0): self.modes.append({'mode': mode, 's': s})

    def do_kill(self, down=20, queue='kept'):
        self.after_death = {'down': down, 'queue': queue}
        if self.process: self.died(self.process); self.soon()

    def do_die(self, commits, keep=True, down=20, queue='kept'):
        """Die at a commit that is still to come."""
        self.after_death = {'down': down, 'queue': queue}
        if self.process: self.process.disk.die_at(commits, keep); self.soon()

    def do_restart(self, down=20, queue='kept'):
        """An orderly restart: running turns are interrupted first."""
        process = self.process
        if process is None: return
        self.after_death = {'down': down, 'queue': queue}
        for chat in self.chats.values():
            if chat.turn and chat.turn.process is process: chat.turn.script = {**chat.turn.script, 'end': 'restart'}; self.finish(chat)
        if self.process is not process: return
        with self.inside(process) as engine: engine.close(); engine.store.close()
        process.alive, self.process = False, None
        self.leave(process, self.after_death)
        self.boot_at = self.clock.passed + down

    def do_reload(self):
        """The plugin is loaded again inside the running process."""
        process = self.process
        if process is None or self.locked: return
        for chat in self.chats.values():
            chat.forgot = True
            if chat.turn and chat.turn.process is process: chat.turn.reloaded = True
        with self.inside(process) as engine:
            engine.close(); engine.store.close()
            self.boot(process)
        self.soon()

    def do_second(self, s):
        """An old process that has not gone yet, or one started twice."""
        if self.second or self.process is None or self.locked: return
        self.second = self.boot()
        def end():
            process, self.second = self.second, None
            if process: process.kill(); self.leave(process, {'queue': 'kept'})
        self.later(s, end)

    def do_sleep(self, s, counts=False):
        """The machine sleeps; its monotonic clock stops, or on some systems runs on."""
        self.clock.passed += s
        if not counts: self.clock.lag += s
        self.gap, self.next_tick = TICK_S, self.clock.passed
        self.run(0)

    def do_jump(self, s):
        self.clock.offset += s
        for chat in self.chats.values():
            if s < 0: chat.hermes_until = min(chat.hermes_until, self.now + 4260)
            if s >= 7200 and chat.turn and chat.turn.due: chat.turn.due.leapt = True
        if s < 0: self.set_back = True; self.oracle.turned_back()
        self.gap, self.next_tick = TICK_S, self.clock.passed
        self.run(0)

    def do_lock(self, s):
        self.locked, self.lock_end = True, max(self.lock_end, self.clock.passed + s)
        self.later(s, self.unlock); self.soon()

    def unlock(self): self.locked = self.clock.passed < self.lock_end

    def do_provider(self, s, kind='rate_limit'):
        self.provider = kind
        self.later(s, lambda: setattr(self, 'provider', None))

    def do_estop(self, s):
        self.estop = True
        self.later(s, lambda: setattr(self, 'estop', False)); self.soon()

    def do_setting(self, quiet=None, zone=None):
        self.oracle.quiet_changes(self.now)
        if quiet is not None: self.settings['quiet_hours'] = self.oracle.quiet = quiet
        if zone: self.settings['timezone'] = self.oracle.zone = zone; self.promises.unsure.update(self.chats.values())  # Its day begins at another time now.
        for process in (self.process, self.second):
            if process: process.engine.policy = Policy.from_settings(self.settings, clock=self.clock)
        self.soon()

    def do_ask_new(self, chat='c0'):
        """/new in an idle chat: Hermes asks first, and waits five minutes for the answer, which may never come."""
        chat = self.chats[chat]
        if self.down or chat.busy: return
        self.turns += 1
        self.oracle.owner_wrote(chat, self.now)
        self.hear(chat, f'm{self.turns}', '/new'); chat.asked, chat.asked_in, chat.forgot = self.clock.passed, chat.sid, False; self.log('ask new', chat=chat.name); self.soon()

    def do_new(self, chat='c0', hang=0, begun='', compact='', confirms=False):
        """/new. Hermes stops the turn that runs, drops what waits in its queue, and only then reports the new conversation.
        hang: the turn takes that long to end. begun: Hermes had already begun with the first prompt of the queue, in the
        old conversation; HeartBeat sees that turn after the reset, and before or after it the old conversation was compacted."""
        chat = self.chats[chat]
        if self.down: return
        self.oracle.leaves(chat, '/new')
        confirms, chat.asked = confirms and self.clock.passed - chat.asked <= 300, -1e9
        chat.new_locked, chat.unmatched = self.locked_out, False
        if self.command(chat, '/new', confirms):
            chat.turn.stale, chat.turn.broken_off, chat.turn.heard = True, self.now, not self.locked_out
            if hang: chat.turn.ends = self.clock.passed + hang
            else: self.finish(chat)
        if self.down: return  # It died as the turn stopped.
        first = next((i for i in chat.queue if i.get('wake')), None) if begun else None
        if any(i.get('wake') and i is not first for i in chat.queue): chat.lost = True
        if compact == 'before' and first and not chat.turn: self.compact(chat)
        old = chat.sid
        if first:
            if compact == 'after': self.tips[old] = f'{old}+'
            first['sid'], chat.lost = self.tip(old), True
        chat.unmatched = confirms and (old not in (chat.asked_in, self.tip(chat.asked_in)) or
                                       chat.forgot and not self.says_where and any(self.clock.passed - c.asked <= 300 for c in self.chats.values()))
        self.drop(chat, first)
        self.leave_for(chat, f'{chat.name}-{len(self.trace)}', reported=not self.locked_out and not self.down)
        if self.down: chat.unreported = True; return self.log('new', chat=chat.name)  # It died after the change, and never reported it.
        with self.inside(self.front, chat) as engine: engine.intake.on_session_reset(old_session_id=old, new_session_id=chat.sid)
        if not self.locked_out and not self.down: chat.home = chat.sid
        if not self.locked_out and not self.down:
            if chat.lost: chat.hermes_until = self.now + 660
            chat.lost = chat.left = False  # HeartBeat has heard of it; what Hermes loses from now on belongs to the new conversation.
        self.log('new', chat=chat.name); self.soon()

    def drop(self, chat, but=None):
        for item in chat.queue:
            if item.get('due') and item is not but: item['due'].dropped = True  # The reminder may have a new time already.
        chat.queue = [but] if but else []

    def still_moving(self, chat):
        """How many open reminders moved with the chat, and how many were set later."""
        wids = self.open(chat)
        return len(wids & chat.moving), len(wids - chat.moving)

    def open(self, chat):
        wakes = self.listed(chat)
        if wakes is None and not self.down: wakes = self.listed(chat)  # That process died of it; the other one still answers.
        return {wid for wid, w in (wakes or {}).items() if w['status'] in ('active', 'paused', 'proposed') and w['kind'] in ('at', 'every', 'cron') and not w['role'] and not wid.startswith('report_')}

    def leave_for(self, chat, sid, reported=False):
        """Reminders go along to the conversation the chat moves to."""
        chat.moving |= self.open(chat)
        chat.hushed = chat.hushed or self.locked  # The list can't say what there is to move.
        chat.past.append(chat.sid); chat.gone[chat.sid] = self.now
        chat.sid, chat.left = sid, True
        chat.unreported = not reported  # Only /new is reported to HeartBeat before the next turn.
        if self.tip(sid) == self.tip(chat.home): chat.moving, chat.left, chat.hushed = set(), False, chat.hushed or chat.visited  # Back before HeartBeat could notice.

    def do_switch(self, chat='c0'):
        """Hermes starts a new conversation by itself, and tells nobody; what waits in its queue goes along."""
        chat = self.chats[chat]
        if chat.turn or self.down: return
        self.oracle.leaves(chat, 'a new conversation')
        self.leave_for(chat, f'{chat.name}-{len(self.trace)}'); self.log('switch', chat=chat.name)

    def do_return(self, chat='c0'):
        """/resume: the owner goes back to an earlier conversation. Hermes leaves the queue behind, and does not report it."""
        chat = self.chats[chat]
        if chat.turn or self.down or not chat.past: return
        self.oracle.leaves(chat, '/resume')
        self.turns += 1
        self.oracle.owner_wrote(chat, self.now)
        self.hear(chat, f'm{self.turns}', '/resume')
        if any(i.get('wake') for i in chat.queue): chat.hermes_until, chat.lost = self.now + 4260, True
        self.drop(chat)
        if self.down: return
        self.leave_for(chat, chat.past.pop(0)); self.log('return', chat=chat.name); self.soon()

    def do_compact(self, chat='c0'):
        chat = self.chats[chat]
        if not chat.turn: self.compact(chat); self.log('compact', chat=chat.name)

    def of(self, chat): return [r for r in self.oracle.reminders.values() if r.chat is chat]

    def listed(self, chat):
        """The tool's list, by wake id; None if the process died before it could answer."""
        if self.down: return None
        with self.inside(self.front, chat) as engine:
            return {w['id']: w for w in engine.tool.handle({'action': 'list'}, session_id=chat.sid).get('wakes', ())}

    def compare(self):
        lists = [self.listed(chat) for chat in self.chats.values()]
        if None not in lists: self.oracle.listed(self.now, {wid: w for shown in lists for wid, w in shown.items()})

    def recheck(self):
        """A process died before it could answer: look up what became of the request, as the owner or the agent would."""
        for entry in list(self.uncertain):
            chat, what, ref, r, *how = entry  # how: in its own turn, or while the owner spoke
            wakes = self.listed(chat)
            if not wakes: return
            self.uncertain.remove(entry)
            self.log('recheck', what=what, ref=ref)
            if what == 'arm':
                w = next((w for w in wakes.values() if ref in (w['title'], w['note'][13:-1])), None)
                if w and ref not in self.oracle.reminders and w['status'] == 'active' and w['next_due_at']:
                    self.oracle.armed(ref, w['id'], chat, self.now, w['next_due_at'], expires=w['expires_at'], on_reply=w['cancel_on_reply'])
            for x in [r] if r else self.of(chat):
                w = wakes.get(x.wid)
                if w is None: continue
                if what == 'move' and w['next_due_at'] and abs(w['next_due_at'] - x.due.at) > 1: self.oracle.moved(x, w['next_due_at'], *how)
                if what in ('cancel', 'off') and w['status'] in ('cancelled', 'orphaned'): self.oracle.stop(x, what)
                if what in ('pause', 'resume'): x.paused = w['status'] == 'paused'
            if what in ('off', 'on'): chat.off = 'on' not in self.pulse(chat, 'status').split('·')[0]

    # The end
    def settle(self):
        """All trouble ends, the owner writes, and a calm day passes; then whatever is still ahead gets its time too."""
        self.modes, self.locked, self.lock_end, self.estop, self.provider = [], False, 0.0, False, None
        for process in (self.process, self.second):
            if process: process.disk.commits_left = None
        for r in [*self.oracle.reminders.values(), *self.promises.all.values()]: r.scripts = []
        for _, action in self.timers: action()
        self.timers = []
        self.soon(); self.run(TICK_S)  # What a process left behind just now shows in the list only after the next tick.
        if self.boot_at is not None: self.run(max(0, self.boot_at - self.clock.passed) + TICK_S)
        self.compare()
        for chat in self.chats.values(): self.do_write(chat=chat.name)
        self.run(DAY_S)
        self.compare()
        ahead = max([r.due.at - self.now for r in self.oracle.reminders.values() if not r.due.closed and not r.stopped] + [p.at - self.now for p in self.promises.all.values()], default=0)
        if 0 < ahead < 60 * DAY_S: self.run(ahead + DAY_S)
        for chat in self.chats.values(): self.do_write(chat=chat.name)  # Whatever the owner is still to be told comes with this.
        self.run(60)
        for _ in range(len(self.promises.all) // 5):  # One turn is given five held results at most.
            for chat in self.chats.values(): self.do_write(chat=chat.name); self.run(60)
        for _ in range(3):  # A held result waits for the owner's next turn, and in a chat that is off until it is on again.
            chats = {r.chat for r in self.oracle.reminders.values() if any(d.muted and not d.passed_on for d in r.dues)}
            for chat in chats:
                if chat.off: self.do_cmd('on', chat=chat.name)
                self.do_write(chat=chat.name)
            if chats: self.run(60)
        self.oracle.settle(self.now, self.shown)
        for _ in range(2):  # What ended after the owner's last turn is told in their next one; in a chat that is off, once it is on again.
            chats = {p.chat for p in self.promises.all.values() if self.promises.untold(p, self.shown(p)[2])}
            for chat in chats:
                if chat.off: self.do_cmd('on', chat=chat.name)
                self.do_write(chat=chat.name)
            if chats: self.run(60)
        self.promises.settle(lambda p: self.shown(p)[2])
        return self.oracle.broken

    def shown(self, r):
        """The status word and the reason /pulse why shows the owner."""
        text = self.pulse(r.chat, 'why ' + r.wid)
        self.log('why', ref=r.ref, text=text)
        return text.split()[1], text.split('Status reason: ')[-1].split('\n')[0], text

    def pulse(self, chat, text):
        with self.inside(self.front, chat) as engine: return commands.handle(text, e_runtime(engine))
        return 'Error: no answer'


def play(plan, home, *, on_disk=False):
    world = World(home, plan, on_disk=on_disk)
    with world:
        world.play(plan['steps'])
        world.settle()
    return world
