"""Play random sequences until enough reminders have run: python -m bench.sequences.run --reminders 1000 --out DIR"""
import argparse
import json
import logging
import multiprocessing
from pathlib import Path
import shutil
import tempfile
import time
import traceback

from . import plan as plans
from .promises import with_promises
from .world import play


def attempt(plan, home, on_disk=False):
    """Play one plan: (rules broken, counts, trace). In memory, every plan can use the same home."""
    if on_disk: home = tempfile.mkdtemp(dir=home)
    try:
        world = play(plan, home, on_disk=on_disk)
        return [vars(b) for b in world.oracle.broken], world.oracle.counts, world.trace
    except Exception:
        return [{'rule': 'harness', 'ref': '', 'text': traceback.format_exc()[-1500:]}], {}, []


def explain(plan, broken, root, tries, on_disk=False):
    first = next((b for b in broken if not b.get('known')), broken[0])
    want = first['rule'], first.get('known', '')
    def fails(candidate):
        again = attempt(candidate, root, on_disk)[0]
        return any((b['rule'], b.get('known', '')) == want for b in again)
    small = plans.shrink(plan, fails, first['ref'], tries)
    again, _, trace = attempt(small, root, on_disk)
    return {'seed': plan['seed'], 'broken': broken, 'shortest': small, 'broken_by_shortest': again, 'trace': trace}


def work(args):
    first, step, options = args
    logging.disable(logging.CRITICAL)
    totals, failures, sequences, end = {}, [], 0, time.time() + options['minutes'] * 60
    root = tempfile.mkdtemp(prefix='sequences-', dir=options['tmp'])
    seed, seen = first, {}
    while totals.get('reminders', 0) + totals.get('promises', 0) < options['reminders'] and time.time() < end:
        plan = plans.make(seed)
        if options['promises']: plan = with_promises(plan)
        broken, counts, _ = attempt(plan, root, options['on_disk'])
        for name, n in counts.items(): totals[name] = totals.get(name, 0) + n
        sequences += 1
        for b in broken:
            name = f"KNOWN {b['known']}" if b.get('known') else f"BROKEN {b['rule']}"
            totals[name] = totals.get(name, 0) + 1
        new = [b for b in broken if not b.get('known')]
        if broken:
            name = new[0]['rule'] if new else broken[0]['known']
            seen[name] = seen.get(name, 0) + 1
            if seen[name] <= (options['shrink'] if new else min(1, options['shrink'])): failures.append({**explain(plan, new or broken[:1], root, options['tries'], options['on_disk']), 'known': not new})
            elif new: failures.append({'seed': seed, 'broken': new, 'known': False})
        seed += step
    shutil.rmtree(root, ignore_errors=True)
    return totals, failures, sequences


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--reminders', type=int, default=1000)
    parser.add_argument('--minutes', type=float, default=1e6, help='stop after this long, whatever has run')
    parser.add_argument('--seed', type=int, default=0)
    parser.add_argument('--jobs', type=int, default=1)
    parser.add_argument('--shrink', type=int, default=2, help='failures of each rule to shrink, per job')
    parser.add_argument('--tries', type=int, default=600)
    parser.add_argument('--promises', action='store_true', help="make about half of them the agent's own, with the mute and tight daily limits")
    parser.add_argument('--on-disk', action='store_true', help='keep the database in a file instead of in memory')
    parser.add_argument('--tmp', help='where the scratch home goes')
    parser.add_argument('--out', type=Path)
    options = parser.parse_args(argv)
    share = {**vars(options), 'reminders': -(-options.reminders // options.jobs)}
    jobs = [(options.seed + n, options.jobs, share) for n in range(options.jobs)]
    began = time.time()
    if options.jobs == 1: results = [work(jobs[0])]
    else:
        with multiprocessing.get_context('spawn').Pool(options.jobs) as pool: results = pool.map(work, jobs)
    totals, failures = {}, []
    for counts, failed, _ in results:
        failures += failed
        for name, n in counts.items(): totals[name] = totals.get(name, 0) + n
    took = time.time() - began
    new = [f for f in failures if not f['known']]
    summary = {'seed': options.seed, 'sequences': sum(r[2] for r in results), 'seconds': round(took, 1),
               'reminders_per_second': round((totals.get('reminders', 0) + totals.get('promises', 0)) / took, 1), 'failing_sequences': len(new), 'counts': dict(sorted(totals.items()))}
    if options.out:
        options.out.mkdir(parents=True, exist_ok=True)
        (options.out / 'summary.json').write_text(json.dumps(summary, indent=1))
        for failure in failures: (options.out / f'{"known" if failure["known"] else "seed"}-{failure["seed"]}.json').write_text(json.dumps(failure, indent=1))
    print(json.dumps(summary, indent=1))
    return 1 if new else 0


if __name__ == '__main__': raise SystemExit(main())
