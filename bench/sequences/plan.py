"""Random sequences of ordinary life and trouble, and the way a failing one shrinks.

A plan is plain JSON: the start time, the settings and the steps that `world.play` runs. `make(seed)` always returns
the same plan for the same seed.
"""
from datetime import datetime, timezone
import random

ZONES = ('UTC', 'Europe/Paris', 'America/New_York', 'Asia/Kolkata', 'Australia/Lord_Howe')
QUIET = ('22:00-08:00', '22:00-08:00', '', '23:30-06:15', '01:00-03:00')
CLOCK_CHANGES = ('2026-10-25', '2026-11-01', '2027-03-14', '2027-03-28', '2027-04-04')  # Europe, New York, New York, Europe, Lord Howe
TROUBLE = {'inject': 12, 'die': 8, 'kill': 4, 'restart': 4, 'reload': 2, 'second': 2, 'sleep': 3, 'jump': 3, 'lock': 2, 'provider': 3,
           'estop': 1, 'stop': 3, 'switch': 3, 'return': 2, 'bad turn': 6}
LIFE = {'write': 10, 'burst': 2, 'move': 4, 'cancel': 3, 'pause': 2, 'resume': 2, 'cmd off': 1, 'cmd pause all': 1, 'quiet': 1, 'zone': 1,
        'new': 5, 'compact': 2, 'why': 1}


def pick(rng, weights): return rng.choices(list(weights), list(weights.values()))[0]
def spread(rng, low, high): return round(low * (high / low) ** rng.random())  # as likely minutes as days


def agent_turn(rng, trouble):
    """What the agent does in one turn of a reminder. Mostly it just tells the owner."""
    turn, roll = {}, rng.random()
    if rng.random() < .3: turn['dur'] = spread(rng, 2, 900)
    if roll < .60: pass
    elif roll < .72: turn['answer'] = [{'outcome': 'progress', 'notify': False, 'next_check': spread(rng, 60, 90000)}]
    elif roll < .80: turn['first'] = [{'do': 'move', 'ref': 'self', 'in': spread(rng, 60, 90000)}]
    elif roll < .84: turn['last'] = [{'do': 'move', 'ref': 'self', 'in': spread(rng, 60, 90000)}]
    elif roll < .89: turn['answer'] = [{'outcome': rng.choice(('no_change', 'done', 'blocked')), 'notify': False}]
    elif roll < .92: turn['answer'] = [{'outcome': 'progress', 'notify': False, 'next_check': 600}, {'outcome': 'done', 'notify': True}]
    elif roll < .94: turn['answer'] = [{'outcome': 'done', 'notify': True}, {'outcome': 'progress', 'notify': False, 'next_check': 900}]
    elif roll < .95: turn['first'] = [{'do': 'cancel', 'ref': 'self'}]
    elif roll < .96: turn['answer'] = []
    elif roll < .97: turn['first'] = [{'do': 'noise', 'trigger': {'kind': 'at', 'at': f'in {spread(rng, 60, 90000)}s'}}]
    else: turn['answer'] = [{'outcome': rng.choice(('progress', 'needs_attention', 'blocked')), 'notify': True}]
    if rng.random() < .3: turn['early'] = True
    elif rng.random() < .3: turn['slow'] = True  # the model's first answer takes the whole turn
    if rng.random() < .15: turn['same'] = True
    if rng.random() < .03: turn['compact'] = 'new'
    if trouble and rng.random() < trouble / 2: turn['refused'] = True
    if trouble and rng.random() < trouble:
        turn['end'] = rng.choice(('fail', 'stop', 'photo', 'photo', 'kill', 'kill', 'reboot', 'reboot'))
        if rng.random() < .4: turn['slow'] = True
    return turn


def make(seed):
    rng = random.Random(seed)
    zone = rng.choice(ZONES)
    if rng.random() < .2: day = datetime.fromisoformat(rng.choice(CLOCK_CHANGES)).replace(tzinfo=timezone.utc).timestamp() - 43200
    else: day = 1790000000 + rng.randrange(200) * 86400
    chats = rng.choice((1, 1, 1, 2))
    own_tools = rng.random() < .1
    days = rng.choice((.2, 1, 1, 3))
    troubles = rng.choices((0, 1, 2, rng.randint(3, 10)), (35, 25, 15, 25))[0]
    kinds = [pick(rng, TROUBLE) for _ in range(troubles)]
    bad = .3 if 'bad turn' in kinds else 0
    events, dues = [], []

    def at(t, name, **args): events.append((t, len(events), [name, args]))

    names = [f'r{n}' for n in range(rng.randint(3, 10) * chats)]
    cluster = rng.random() < .3
    for name in names:
        chat, t = f'c{rng.randrange(chats)}', rng.random() ** 2 * days * 43200
        if cluster and dues: wait = max(60, dues[-1][0] - t + rng.randint(-60, 60))
        else: wait = spread(rng, 60, days * 86400)
        turns = [agent_turn(rng, bad) for _ in range(rng.choice((1, 1, 2, 4)))]
        if rng.random() < .04: turns = [{'answer': [{'outcome': 'progress', 'notify': False, 'next_check': spread(rng, 300, 7200)}]} for _ in range(8)]
        dues.append((t + wait, name, chat))
        if rng.random() < .2: at(t, 'add', ref=name, s=round(wait), chat=chat, turns=turns)
        else:
            ask = {'do': 'arm', 'ref': name, 'in': round(wait), 'turns': turns}
            if rng.random() < .1: ask['on_reply'] = True
            if rng.random() < .1: ask['max_fires'] = rng.choice((1, 2))
            at(t, 'write', chat=chat, asks=[ask])

    def near(spare=.35):
        """A moment that matters: around some reminder's due time, or any time at all."""
        due, name, chat = rng.choice(dues)
        t = rng.random() * days * 86400 if rng.random() < spare else due + rng.choice((-1, 1, 1)) * spread(rng, 1, 1200)
        return max(1, t), name, chat

    def as_it_starts():
        """Just when a reminder has gone to Hermes, and Hermes is slow to begin with it."""
        due, name, chat = rng.choice(dues)
        slow = spread(rng, 5, 3000)
        at(max(1, due - 600), 'inject', mode='late', s=slow)
        return max(1, due + spread(rng, 1, slow)), chat

    def goes_on(t, chat):
        """The owner opened that conversation to talk in it."""
        for _ in range(rng.choice((0, 0, 1, 3, 10))): t += spread(rng, 20, 900); at(t, 'write', chat=chat, dur=spread(rng, 5, 300))

    for _ in range(rng.randint(0, 12)):
        t, name, chat = near(); what = pick(rng, LIFE); dur = spread(rng, 5, 900)
        if what in ('write', 'burst'):
            for n in range(3 if what == 'burst' else 1): at(t + n * 4, 'write', chat=chat, dur=dur, steer=rng.random() < .4)
        elif what in ('move', 'cancel', 'pause', 'resume'):
            if what == 'move' or rng.random() < .4:
                ask = {'do': what, 'ref': name, **({'in': spread(rng, 60, 90000)} if what == 'move' else {'for': spread(rng, 60, 90000)} if what == 'pause' and rng.random() < .7 else {})}
                at(t, 'write', chat=chat, asks=[ask], dur=dur, steer=rng.random() < .3)
            else: at(t, 'cmd', chat=chat, ref=name, text=f'{what} $' + (f' for {spread(rng, 60, 90000)}s' if what == 'pause' and rng.random() < .7 else ''))
            if what == 'pause' and rng.random() < .7: at(t + spread(rng, 60, 90000), 'cmd', chat=chat, ref=name, text='resume $')
        elif what == 'cmd off': at(t, 'cmd', chat=chat, text='off'); at(t + spread(rng, 60, 90000), 'cmd', chat=chat, text='on')
        elif what == 'cmd pause all': at(t, 'cmd', chat=chat, text='pause all'); at(t + spread(rng, 60, 90000), 'cmd', chat=chat, text='resume all')
        elif what == 'quiet': at(t, 'cmd', chat=chat, text='quiet ' + rng.choice(('off', 'default', 'for 3600s', '13:00-14:30', '21:00-09:00')))
        elif what == 'zone': at(t, 'setting', **({'zone': rng.choice(ZONES)} if rng.random() < .6 else {'quiet': rng.choice(QUIET)}))
        elif what == 'why': at(t, 'cmd', chat=chat, text='status')
        else:
            if what == 'new':
                roll = rng.random()
                if roll < .3: t, chat = as_it_starts()
                elif roll < .5: due, _, chat = rng.choice(dues); t = max(1, due + spread(rng, 1, 30))  # Its turn runs.
                if rng.random() < .2: at(max(1, t - spread(rng, 1, 60)), 'stop', chat=chat)
                more = {**({'hang': spread(rng, 2, 120)} if rng.random() < .2 else {}), **({'begun': 'old'} if rng.random() < .4 else {})}
                if 'begun' in more and rng.random() < .5: more['compact'] = rng.choice(('before', 'after'))
                if rng.random() < .3:  # Typed, and confirmed later; meanwhile perhaps one in another chat that nobody confirms.
                    asked, more['confirms'] = max(1, t - spread(rng, 2, 290)), True
                    at(asked, 'ask_new', chat=chat)
                    if chats > 1 and rng.random() < .7: at(rng.uniform(asked, t), 'ask_new', chat=f'c{1 - int(chat[1:])}')
                at(t, 'new', chat=chat, **more)
                goes_on(t, chat)
                if rng.random() < .2: at(t + spread(rng, 1, 1200), 'new', chat=chat)
                if rng.random() < .1: at(t + spread(rng, 60, 90000), 'return', chat=chat)
            else: at(t, what, chat=chat)
    if rng.random() < .3:
        for _ in range(rng.randint(1, 3)):
            trigger = rng.choice(({'kind': 'every', 'every': '1h'}, {'kind': 'self'}, {'kind': 'subagent_done'}))
            at(rng.random() * 3600, 'write', chat=f'c{rng.randrange(chats)}', asks=[{'do': 'noise', 'trigger': trigger, 'more': {'role': True} if trigger['kind'] == 'self' else {}}])

    for what in kinds:
        t, name, chat = near(.15)
        gone = {'down': spread(rng, 3, 30000), 'queue': rng.choice(('kept', 'lost'))}
        if what == 'inject':
            mode = rng.choice(('refuse', 'raise', 'lose', 'late', 'late', 'late', 'twice', 'twice', 'die'))
            for _ in range(1 if rng.random() < .6 else 2): at(max(1, t - 600), 'inject', mode=mode, s=spread(rng, 5, 5000))  # A slow Hermes is often slow twice.
        elif what == 'die': at(t, 'die', commits=spread(rng, 1, 60), keep=rng.random() < .5, **gone)
        elif what in ('kill', 'restart'): at(t, what, **gone)
        elif what == 'reload': at(t, what)
        elif what == 'second': at(t, what, s=spread(rng, 10, 90000))
        elif what == 'sleep': at(t, what, s=spread(rng, 60, 90000), counts=rng.random() < .3)
        elif what == 'jump': at(t, what, s=rng.choice((-1, 1)) * spread(rng, 5, 90000))
        elif what in ('lock', 'estop'): at(t, what, s=spread(rng, 5, 600))
        elif what == 'provider': at(t, what, s=spread(rng, 60, 30000), kind=rng.choice(('rate_limit', 'quota', 'overloaded')))
        elif what in ('stop', 'switch', 'return'):
            if what == 'return' and rng.random() < .5: t, chat = as_it_starts()
            at(t, what, chat=chat)
            if what == 'return': goes_on(t, chat)

    steps, now = [], 0
    for t, _, step in sorted(events, key=lambda e: e[:2]):
        if t - now >= 1: steps.append(['wait', {'s': round(t - now)}]); now = t
        steps.append(step)
    return {'seed': seed, 'start': day + rng.randrange(86400), 'zone': zone, 'quiet': rng.choice(QUIET), 'chats': chats, 'own_tools': own_tools, 'steps': steps}


def simpler(value):
    if isinstance(value, dict):
        for key in value:
            if key not in ('ref', 'do', 'in', 's', 'mode', 'text', 'commits', 'outcome', 'notify', 'chat'): yield {k: v for k, v in value.items() if k != key}
            for v in simpler(value[key]): yield {**value, key: v}
    elif isinstance(value, list):
        for n in range(len(value)): yield value[:n] + value[n + 1:]
        for n, item in enumerate(value):
            for v in simpler(item): yield value[:n] + [v] + value[n + 1:]
    elif isinstance(value, int) and not isinstance(value, bool) and value > 1:
        for v in (60, 600, 3600, 36000, value // 2):
            if 0 < v < value: yield v


def about(steps, ref):
    """Only the steps that could matter to one reminder."""
    kept = []
    for name, args in steps:
        if args.get('ref', ref) != ref: continue
        if 'asks' in args: args = {**args, 'asks': [a for a in args['asks'] if a.get('ref', ref) == ref]}
        kept.append([name, args])
    return kept


def merged(steps):
    """Two waits in a row are one."""
    out = []
    for name, args in steps:
        if name == 'wait' and out and out[-1][0] == 'wait': out[-1] = ['wait', {'s': out[-1][1]['s'] + args['s']}]
        else: out.append([name, args])
    return out


def shrink(plan, fails, ref='', tries=700):
    """A simpler plan that still fails in the same way: cut steps, then settings, then the arguments of what is left."""
    def attempt(candidate):
        nonlocal plan, tries
        if tries <= 0 or candidate == plan: return False
        tries -= 1
        if not fails(candidate): return False
        plan = candidate
        return True
    if ref: attempt({**plan, 'steps': about(plan['steps'], ref)})
    before = None
    while plan != before and tries > 0:
        before, cut = plan, max(1, len(plan['steps']) // 2)
        while cut:
            n = 0
            while n < len(plan['steps']):
                if not attempt({**plan, 'steps': plan['steps'][:n] + plan['steps'][n + cut:]}): n += cut
            cut //= 2
        attempt({**plan, 'steps': merged(plan['steps'])})
        for key, value in (('quiet', ''), ('zone', 'UTC'), ('own_tools', False), ('chats', 1), ('start', 1791806400)): attempt({**plan, key: value})
        for n in range(len(plan['steps'])):
            again = True
            while again and tries > 0:
                name, args = plan['steps'][n]
                again = any(attempt({**plan, 'steps': plan['steps'][:n] + [[name, simple]] + plan['steps'][n + 1:]}) for simple in list(simpler(args)))
    return plan
