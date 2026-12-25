"""Weeks of an owner's repeating reminders at random: each comes once at every time it was set for, until the owner stops it.

The times are worked out here from the words the owner used; the engine is never asked. HB2_DAYS_SEEDS=1000-2000 runs more of them.
The owner also runs one by hand, or gives it another time; after a few silent runs in a row a daily one still comes every day.
The daily limit of messages is out of the way here: it holds reminders back, and the owner is told."""
from datetime import datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo
import json
import os
import random
import re
import sys

import pytest

from conftest import FakeClock, clear_gateway_turn_registry
from heartbeat2 import commands
from heartbeat2.model import Session
from heartbeat2.policy import Policy
from heartbeat2.poller import Poller
from heartbeat2.store import Store
from test_engine import GatewayCtx

KEY = 'agent:main:telegram:dm:unit'
ZONES = ['UTC', 'Asia/Bangkok', 'Europe/Berlin', 'America/New_York', 'Australia/Lord_Howe', 'Asia/Kolkata', 'America/St_Johns']
STARTS = ['2026-10-12', '2026-10-28', '2027-03-08', '2027-03-20', '2027-06-01']  # Two of them just before the clocks change.
LATE_S = 40 * 60  # Spacing, a busy chat and other reminders may hold one this long.
first, last = (int(x) for x in os.environ.get('HB2_DAYS_SEEDS', '0-12').split('-'))


class World:
    def __init__(self, seed, home):
        self.r = r = random.Random(seed); self.home = home
        self.zone = r.choice(ZONES); self.tz = ZoneInfo(self.zone)
        begin = datetime.fromisoformat(r.choice(STARTS)).replace(hour=r.randrange(24), minute=r.randrange(60), tzinfo=self.tz)
        self.clock = FakeClock(begin.timestamp()); self.end = self.clock.now() + r.randint(18, 45) * 86400
        self.quiet = r.choice(['22:00-08:00', '22:00-08:00', '', '23:30-06:15', '12:00-14:00'])
        self.replies = r.choice([0, .15, .6]); self.sid, self.n = 's0', 0
        self.log, self.faults, self.turns, self.cut, self.silent = [], [], {}, {}, {}; self.due, self.form, self.hand, self.how, self.paused = {}, {}, [], {}, []
        self.ctx = GatewayCtx(home); self.engine = None; self.boot()
        self.store.upsert_session(Session(KEY, 'telegram', 'dm', 'unit', self.sid, self.clock.now(), self.clock.now(), 'episode'))

    def say(self, *what): self.log.append((self.clock.now(), ' '.join([datetime.fromtimestamp(self.clock.now(), self.tz).strftime('%a %d %b %H:%M'), *map(str, what)])))

    def boot(self):
        if self.engine:  # The next process: it knows nothing of the turns the last one ran.
            self.engine.close(); self.store.close(); clear_gateway_turn_registry(); vars(sys).pop('_heartbeat2_process_nonce', None)
        self.store = Store(self.home / 'plugin-data/heartbeat2/pulse.db', self.clock)
        self.engine = Poller(self.ctx, self.store, Policy.from_settings(dict(quiet_hours=self.quiet, timezone=self.zone, max_messages_per_day=40), clock=self.clock), self.clock,
                             session_key_fn=lambda: KEY, paused=lambda: False, jitter=lambda: 0, compression_tip=lambda sid: sid)

    def owner(self, do=lambda: None):
        """A turn of the owner's own: returns what `do` returned, and checks that every cut-off reminder is named."""
        self.n += 1; mid, e = f'o{self.n}', self.engine
        source = SimpleNamespace(platform=SimpleNamespace(value='telegram'), chat_type='dm', chat_id='unit', message_id=mid, is_bot=False)
        e.intake.pre_gateway_dispatch(event=SimpleNamespace(internal=False, source=source, message_id=mid, text='hello'))
        told = (e.intake.pre_llm_call(session_id=self.sid, turn_id=mid, user_message='hello', platform='telegram') or {}).get('context', '')
        got = do(); e.intake.on_session_end(session_id=self.sid, turn_id=mid, completed=True, failed=False, interrupted=False)
        for wid, how in self.cut.items():
            if wid not in told: self.faults.append((self.clock.now(), f'{wid} was cut off ({how}) and the agent did not hear of it'))
        self.cut = {}
        stopped, self.paused = self.paused, []
        for wid in stopped:  # They heard of the pause and want it back.
            if self.store.get_wake(wid).status == 'paused': self.resume(wid)
        return got

    def resume(self, wid):
        out = self.owner(lambda: self.engine.tool.handle({'action': 'resume', 'id': wid, 'owner_asked': True}, session_id=self.sid)); assert out.get('ok'), out
        self.say('on again', wid, '|', str(out['receipt'])[:160]); self.silent[wid] = 0; self.set(wid, *self.form[wid], str(out['receipt']))

    def choose(self):
        r = self.r; clock = f'{r.randrange(24):02d}:{r.choice([0, 0, 0, 15, 30, 45]):02d}'; form = r.choice(['1d', '1d', '1d', '2d', '7d', '12h', '8h', 'weekdays', 'cron'])
        return form, clock, ({'kind': 'cron', 'cron': f'{int(clock[3:])} {int(clock[:2])} * * {"1-5" if form == "weekdays" else "*"}'} if form in {'weekdays', 'cron'}
                             else {'kind': 'every', 'every': form, 'at': clock})

    def set(self, wid, form, clock, said):
        """From now on this one comes at these times."""
        now = self.clock.now(); said = re.search(r'Next at (\w{3} \d\d? \w{3} \d\d:\d\d)', said)[1]
        self.due[wid] = [t for t in self.due.get(wid, []) if t <= now] + [t for t in self.times(form, clock, now, said) if t < self.end - LATE_S]
        self.form[wid] = form, clock

    def change(self, wid):
        form, clock, trigger = self.choose()
        out = self.owner(lambda: self.engine.tool.handle({'action': 'update', 'id': wid, 'owner_asked': True, 'trigger': trigger}, session_id=self.sid))
        assert out.get('ok'), out
        self.say('now', wid, form, clock, '|', str(out.get('receipt'))[:160]); self.set(wid, form, clock, str(out.get('receipt')))

    def by_hand(self, wid):
        said = commands.handle(f'run {wid}', SimpleNamespace(get_engine=lambda: self.engine)); assert wid in said, said
        self.say('run by hand', wid); self.hand.append((wid, self.clock.now()))
        for _ in range(8):  # It comes within some minutes.
            n = len(self.ctx.calls); self.engine.tick()
            if len(self.ctx.calls) > n: return self.answer()
            self.clock.advance(120)

    def add(self):
        """One reminder, with /pulse add or asked for in chat, and the function that says when it must come."""
        r = self.r; form, clock, trigger = self.choose()
        chat = r.random() < .5 or form in {'weekdays', 'cron'}; note = f'Reminder {self.n}'
        old = {w.id for w in self.store.list_wakes(KEY)}
        if chat:
            out = self.owner(lambda: self.engine.tool.handle({'action': 'create', 'note': note, 'owner_asked': True, 'trigger': trigger}, session_id=self.sid))
            assert out.get('ok'), out
        else:
            out = commands.handle(f'add every {form} at {clock} {note}', SimpleNamespace(get_engine=lambda: self.engine)); self.n += 1
        w, = [w for w in self.store.list_wakes(KEY) if w.id not in old]
        said = str(out.get('receipt') if chat else out)
        self.say('set', w.id, form, clock, 'in chat' if chat else 'with /pulse add', '|', said[:160])
        self.turns[w.id] = []; self.silent[w.id] = 0; self.set(w.id, form, clock, said)

    def times(self, form, clock, since, said):
        """When a reminder set like this must come, from the calendar alone. Which time it begins with is what the owner was told."""
        day, hour, minute = datetime.fromtimestamp(since, self.tz).date(), int(clock[:2]), int(clock[3:])
        step = {'12h': 12, '8h': 8}.get(form, 24); out = []
        for n in range(60):
            for h in sorted((hour + k) % 24 for k in range(0, 24, step)):
                at = datetime(day.year, day.month, day.day, h, minute, tzinfo=self.tz) + timedelta(days=n)
                if at.timestamp() > since and (form != 'weekdays' or at.weekday() < 5): out.append(at.timestamp())
        # The confirmation may be up to an hour off on the night the clocks change (#495).
        # It names a time in the hour that comes twice only once: either may be meant.
        said = datetime.strptime(f'{said} {day.year}', '%a %d %b %H:%M %Y').replace(tzinfo=self.tz); said = [said.replace(fold=n).timestamp() for n in (0, 1)]
        off = lambda n: min(abs(out[n] - x) for x in said); begin = min(range(8), key=off); assert off(begin) <= 3600
        return out[begin::{'2d': 2, '7d': 7}.get(form, 1)]

    def answer(self):
        """Hermes runs the turn that was just sent."""
        r, e, text = self.r, self.engine, self.ctx.calls[-1][0]; wid = re.search(r'⟦pulse \w+:([^/⟧]+)/', text)[1]
        self.turns.setdefault(wid, []).append(self.clock.now()); self.n += 1; turn, sid = f't{self.n}', self.sid
        e.intake.pre_llm_call(session_id=sid, turn_id=turn, user_message=text, platform='telegram'); self.clock.advance(r.randint(1, 5))
        e.intake.post_api_request(session_id=sid, turn_id=turn, usage={})
        # A few silent runs in a row may make one that comes several times a day come less often, but never one that comes daily or less.
        row = self.silent[wid]; quiet = 8 if not row else 0 if self.form[wid][0] in {'8h', '12h'} or row > 3 else 40
        how = r.choices(['told', 'done', 'stretch', 'silent', 'nothing', 'restart', 'error', '/new'], [50, 12, 8, quiet, 3, 4, 3, 4])[0]
        self.say('turn', wid, how); self.how.setdefault(wid, []).append((self.clock.now(), how)); self.silent[wid] = row + 1 if how in {'silent', 'nothing', 'restart', '/new'} else 0
        args = dict(told=dict(outcome='progress', notify=True), done=dict(outcome='done', notify=True), silent=dict(outcome='no_change', notify=False),
                    stretch=dict(outcome='progress', notify=True, next_check=r.choice(['1h', '2d', '14d']))).get(how)
        if args: assert e.tool.handle({'action': 'respond', 'summary': 'Take it.', **args}, session_id=sid).get('ok')
        if how == 'restart': self.cut[wid] = how; self.boot(); self.engine.tick(); return
        if how == '/new': self.cut[wid] = how; self.sid = f's{self.n}'; e.intake.on_session_reset(old_session_id=sid, new_session_id=self.sid); return
        if how == 'error': self.cut[wid] = how
        e.intake.transform_llm_output(response_text='Take it.', session_id=sid, turn_id=turn)
        e.intake.on_session_end(session_id=sid, turn_id=turn, completed=how != 'error', failed=how == 'error', interrupted=False)
        if how == 'nothing': self.cut.pop(wid, None)
        if e.store.get_wake(wid).status == 'paused':  # Six runs in a row without a result: it stops, and the agent hears of it with their next message.
            self.say('paused', wid); six = [x for _, x in self.how[wid] if x != 'error'][-6:]; assert len(six) == 6 and not {'told', 'done', 'stretch'} & {*six}, six
            self.cut[wid] = 'paused'; self.paused.append(wid); self.due[wid] = [t for t in self.due[wid] if t <= self.clock.now()]

    def run(self):
        r = self.r
        for _ in range(r.randint(1, 2)): self.add()
        every_hour = set(range(int(self.clock.now()) + 1700, int(self.end), 3600))
        while True:
            now = self.clock.now()
            stops = [t for t in every_hour if t > now] + [t + s for times in self.due.values() for t in times for s in (1, 60, 660, 1260, 1900) if t + s > now]
            if not stops: break
            self.clock.advance(min(stops) - now); n = len(self.ctx.calls); self.engine.tick()
            if len(self.ctx.calls) > n: self.answer()
            if r.random() < self.replies / 24: self.say('the owner writes'); self.owner()
            elif r.random() < .004: self.say('restart'); self.boot(); self.engine.tick()
            elif r.random() < .008:
                wid, now = r.choice(list(self.due)), self.clock.now()
                if wid not in self.paused and not any(-2 * 3600 < now - t < 2 * 3600 for t in [*self.due[wid], *(at for _, at in self.hand)]): r.choice([self.change, self.by_hand])(wid)
        self.owner()
        for wid, (form, clock) in self.form.items():
            came, w = self.turns[wid], self.store.get_wake(wid); due, hand = self.due[wid], [at for x, at in self.hand if x == wid]
            if w.status != 'active': self.faults.append((self.clock.now(), f'{wid} ({form} at {clock}) is {w.status}: {w.status_reason}'))
            for t in due:
                n = sum(t <= c < t + LATE_S for c in came)
                if n != 1: self.faults.append((t, f'{wid} ({form} at {clock}) came {n} times at {datetime.fromtimestamp(t, self.tz):%a %d %b %H:%M %Z}'))
            for c in came:
                if c < self.end - LATE_S and not any(t <= c < t + LATE_S for t in due + hand):
                    self.faults.append((c, f'{wid} ({form} at {clock}) came at {datetime.fromtimestamp(c, self.tz):%a %d %b %H:%M %Z}, for no time it was set for'))
        self.engine.close(); self.store.close()
        # Every few hours is counted in hours that pass, so on the day the clocks change its times move by up to one hour. A time in the hour
        # that is skipped or comes twice moves or doubles for every form (#495).
        hourly = {line.split()[5] for _, line in self.log if re.search(r' (set|now) w_\w+ (8h|12h) ', line)}
        return [(t, text) for t, text in self.faults if not (self.changes(t) and (text.split()[0] in hourly or datetime.fromtimestamp(t, self.tz).hour < 4)
                or text.split()[0] in hourly and 'came 0 times' in text and self.slowed(text.split()[0], t))]

    def slowed(self, wid, t):
        """Three runs in a row without a result: one that comes several times a day then comes less often, until a run has something to say."""
        last = [how for c, how in self.how.get(wid, []) if c < t and how != 'error'][-3:]
        return len(last) == 3 and not {'told', 'done', 'stretch'} & {*last}

    def changes(self, t):
        offset = lambda days: datetime.fromtimestamp(t + days * 86400, self.tz).utcoffset()
        return offset(-2) != offset(1)


@pytest.mark.parametrize('seed', range(first, last))
def test_a_repeating_reminder_comes_every_time_until_it_is_stopped(tmp_path, monkeypatch, seed):
    monkeypatch.setattr(commands, 'session_env', lambda name: KEY if name == 'HERMES_SESSION_KEY' else '')
    world = World(seed, tmp_path); faults = world.run()
    if not faults: return
    at, _ = faults[0]; near = [line for t, line in world.log if re.search(' (set|now) w_', line) or at - 2.5 * 86400 < t < at + 43200]
    pytest.fail(f'{world.zone}, quiet {world.quiet or "off"}\n' + '\n'.join(text for _, text in faults[:8]) + '\n---\n' + '\n'.join(near), pytrace=False)
