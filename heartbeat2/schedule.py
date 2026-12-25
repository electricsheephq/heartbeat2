"""Pure wall-clock scheduling. Callers supply now; no timers or ambient clock.

Missed ticks collapse to one, following Hermes heartbeat.py's coalescing idea.
DST boundaries use the first valid minute after a gap; quiet-end folds use the
later instant so the repeated hour cannot let a quiet wake through early.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta, tzinfo
import math
import re
from zoneinfo import ZoneInfo

from .model import Wake, agent_authored

_DURATION = re.compile(r"(\d+(?:\.\d+)?)\s*(s(?:econds?|ecs?)?|m(?:inutes?|ins?)?|h(?:ours?|rs?)?|d(?:ays?)?|w(?:eeks?|ks?)?)", re.I)
PAUSE_SKIP_CAP = 50
CRON_LATE_GRACE_S = 60


def parse_duration(value: str | float) -> float:
    error = f"invalid duration '{str(value)[:60]}': use a number and unit such as 10m, 2 hours or 1h30m"
    if isinstance(value, bool):
        raise ValueError(error)
    if isinstance(value, (int, float)):
        try: result = float(value)
        except OverflowError: raise ValueError(error) from None
    elif isinstance(value, str):
        text = re.sub(r"^(?:in\s+|\+)", "", value.strip(), flags=re.I)
        result, pos = 0.0, 0
        for match in _DURATION.finditer(text):
            gap = text[pos:match.start()]
            if (not pos and gap.strip()) or (pos and not re.fullmatch(r"\s*(?:,\s*)?(?:and\s*)?", gap, re.I)):
                raise ValueError(error)
            result += float(match[1]) * {"s": 1, "m": 60, "h": 3600,
                                        "d": 86400, "w": 604800}[match[2][0].lower()]
            pos = match.end()
        if not pos or text[pos:].strip():
            raise ValueError(error)
    else:
        raise ValueError(error)
    if not math.isfinite(result) or result <= 0:
        raise ValueError(error)
    return result


def zone(timezone: str | tzinfo) -> tzinfo:
    # Policy resolves a blank timezone before calling scheduling functions.
    return ZoneInfo(timezone) if isinstance(timezone, str) else timezone


def _hm(value: str) -> tuple[int, int]:
    if not re.fullmatch(r"\d{2}:\d{2}", value):
        raise ValueError("expected HH:MM")
    hour, minute = map(int, value.split(":"))
    if hour > 23 or minute > 59:
        raise ValueError("invalid HH:MM")
    return hour, minute


def _local_instant(naive: datetime, tz: tzinfo, *, later: bool = False) -> float:
    # Round-trip checks distinguish real local times from ZoneInfo's imaginary
    # spring-gap values. No clock reads or I/O are involved.
    for _ in range(24 * 60 + 1):
        candidates = []
        for fold in (0, 1):
            aware = naive.replace(tzinfo=tz, fold=fold)
            stamp = aware.timestamp()
            if datetime.fromtimestamp(stamp, tz).replace(tzinfo=None) == naive:
                candidates.append(stamp)
        if candidates:
            return max(candidates) if later else min(candidates)
        naive += timedelta(minutes=1)
    raise ValueError("no valid local time within one day")


def parse_at(value: str, *, now: float, timezone: str | tzinfo) -> float:
    try: return _parse_at(value, now=now, timezone=timezone)
    except (ValueError, TypeError, AttributeError, KeyError, OverflowError) as exc:
        if isinstance(exc, ValueError) and str(exc).startswith('invalid duration '): raise
        raise ValueError(f"invalid time '{str(value)[:60]}': use HH:MM, tomorrow HH:MM, in 10m, or an ISO date-time") from None


def names_a_clock_time(value: str) -> bool:
    """Whether this `at` is a time on the clock ("23:00", an ISO date-time), not a span ("in 26 hours") or a bare date."""
    return re.fullmatch(r"(?:(?:today|tomorrow)\s+|\d{4}-?\d\d-?\d\d[T ])?\d{1,2}:?\d\d(?::?00(?:\.0+)?)?\s*(?:Z|[+-]\d\d(?::?\d\d)?)?", value.strip(), re.I) is not None


def _parse_at(value: str, *, now: float, timezone: str | tzinfo) -> float:
    tz = zone(timezone)
    text = value.strip()
    if text.startswith("+") or text.lower().startswith("in "):
        return now + parse_duration(text)
    clock = re.fullmatch(r"(?:today\s+)?(\d{1,2}:\d{2})", text, re.I)
    if clock or text.lower().startswith("tomorrow "):
        hour, minute = _hm(clock[1].zfill(5) if clock else text.split(maxsplit=1)[1])
        date = datetime.fromtimestamp(now, tz).date() + timedelta(days=0 if clock else 1)
        local = datetime(date.year, date.month, date.day, hour, minute)
        if clock:  # today's first fold, its repeated fold, else tomorrow
            return next(t for t in (_local_instant(local, tz), _local_instant(local, tz, later=True),
                                    _local_instant(local + timedelta(days=1), tz)) if t > now)
    else:
        local = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if local.tzinfo is not None:
            return local.timestamp()
    return _local_instant(local, tz)


def next_every(now: float, interval_s: float, *, jitter_unit: float = 0,
               anchor: str | None = None, timezone: str | tzinfo = "UTC", cache_ttl=None, minimum_s=0,
               since: float | None = None) -> float:
    """The next time after `now`. `since` is a time of the same schedule: `every 2d at 21:05` counts its days from there,
    so a turn that comes or ends after midnight, a pause or an answer never moves it to another day (#444). Without it the wake is new
    and begins at its HH:MM."""
    interval_s = parse_duration(interval_s)
    if not math.isfinite(jitter_unit) or not -1 <= jitter_unit <= 1:
        raise ValueError("jitter_unit must be between -1 and 1")
    if anchor is None:
        if cache_ttl and interval_s <= 1.25*cache_ttl:
            edge=cache_ttl-max(30,.05*cache_ttl)
            if interval_s>edge and edge>=minimum_s: interval_s=edge
            return now+max(minimum_s,interval_s*(1-.1*abs(jitter_unit)))
        return now + interval_s * (1 + 0.1 * jitter_unit)
    hour, minute = _hm(anchor)
    tz = zone(timezone)
    local = datetime.fromtimestamp(now, tz)
    candidate = local.replace(hour=hour, minute=minute, second=0, microsecond=0,
                              tzinfo=None)
    if since is not None and interval_s % 86400 == 0:
        # The last of its days up to today.
        candidate -= timedelta(days=(local.date() - datetime.fromtimestamp(since, tz).date()).days % (interval_s / 86400))
    stamp = _local_instant(candidate, tz)
    if stamp > now:
        if since is not None and interval_s < 86400:
            # After midnight `every 8h at 22:00` goes on from yesterday's 22:00: 06:00 and 14:00 are its times too. A time that is
            # just before today's 22:00 is left out: 24 hours need not divide evenly (every 7h), and a day can have 23 or 25.
            begun = _local_instant(candidate - timedelta(days=1), tz)
            step = begun + (math.floor((now - begun) / interval_s) + 1) * interval_s
            if stamp - step >= interval_s / 2: return step
        return stamp
    # Whole-day anchors retain local wall time over DST; shorter intervals are
    # elapsed time from today's anchor. Polling later reanchors at now (§9).
    if interval_s >= 86400 and interval_s % 86400 == 0:
        return _local_instant(candidate + timedelta(days=interval_s / 86400), tz)
    return stamp + (math.floor((now - stamp) / interval_s) + 1) * interval_s


def next_cron(expression: str, *, now: float, timezone: str | tzinfo,
              minimum_interval_s: float = 0) -> float:
    try:
        from croniter import croniter
    except ImportError as exc:
        raise ValueError("cron wakes require Hermes-provided croniter") from exc
    try:
        if not math.isfinite(minimum_interval_s) or minimum_interval_s < 0:
            raise ValueError("invalid cron minimum interval")
        # Search from just before the permitted boundary, including a cron tick
        # exactly on it, without looping over thousands of skipped minute ticks.
        earliest = now if not minimum_interval_s else now + minimum_interval_s - 0.000001
        return croniter(expression, datetime.fromtimestamp(earliest, zone(timezone))).get_next(datetime).timestamp()
    except (ValueError, KeyError, OverflowError) as exc:
        raise ValueError("invalid cron expression") from exc


def next_cron_after(expr: str, *, scheduled: float, started: float, now: float,
                    timezone: str | tzinfo, minimum_interval_s: float | None) -> float:
    """The next cron tick after a fire scheduled at `scheduled` and taken up at `started`, strictly after `now`.

    The minimum interval is measured between scheduled ticks, so poll lag and turn length don't push the next tick back.
    A tick taken up late (an outage) keeps at least `minimum − CRON_LATE_GRACE_S` from that moment. A tick that comes due
    during a turn waits for it (one at most); the chat's wake spacing, counted from each turn's real start, keeps the two
    turns apart."""
    if not minimum_interval_s:
        return next_cron(expr, now=now, timezone=timezone)
    if not math.isfinite(minimum_interval_s) or minimum_interval_s < 0:
        raise ValueError("invalid cron minimum interval")
    earliest = max(scheduled + minimum_interval_s, started + minimum_interval_s - CRON_LATE_GRACE_S)
    # Include a tick exactly at earliest, while keeping the search strictly after now.
    return next_cron(expr, now=max(now, earliest - 0.000001), timezone=timezone)


def local_neighbours(wake: Wake, due: float, timezone: str | tzinfo) -> tuple[float, float] | None:
    """The wake's own local times just before and just after `due` in `timezone`, or None when `due` is one of them.

    Only cron and whole-day `every … at` wakes have local times. A stored time that is not one of them in the zone in use
    was set in another zone (#170). The check uses only the stored time, the trigger and the zone, so it needs no record
    of where a time was set, and a time already on the zone's own schedule is never moved.
    """
    tz = zone(timezone)
    trigger = wake.trigger_json if isinstance(wake.trigger_json, dict) else {}
    try:
        if wake.kind == "cron" and isinstance(trigger.get("cron"), str):
            # Within a day of a DST change, croniter's answer depends on where its search started (croniter 6.0.0, which
            # older Hermes releases pin, is an hour off there; every version moves a time in a skipped hour). Those times
            # stand as the scheduler wrote them. Further out, 6.0.0's hour-off result for a sparse cron (weekly, monthly)
            # is not one of the expression's local times, and it moves to the one it meant, firing there once.
            if len({datetime.fromtimestamp(due + offset, tz).utcoffset() for offset in (-93600, 0, 93600)}) > 1:
                return None
            # The same search the scheduler runs, so its own handling of DST gaps and repeated hours counts as on time.
            if next_cron(trigger["cron"], now=due - 1, timezone=tz) == due:
                return None
            from croniter import croniter
            before = croniter(trigger["cron"], datetime.fromtimestamp(due, tz)).get_prev(datetime).timestamp()
            return before, next_cron(trigger["cron"], now=due, timezone=tz)
        interval = wake.eff_interval_s or 0
        # Shorter or uneven strides are elapsed time from each day's anchor and follow the zone from the next anchor.
        if (wake.kind == "every" and isinstance(trigger.get("at"), str) and interval >= 86400
                and interval % 86400 == 0):
            hour, minute = _hm(trigger["at"])
            day = datetime.fromtimestamp(due, tz).date()

            def anchor(date) -> float:
                return _local_instant(datetime.combine(date, datetime.min.time()).replace(hour=hour, minute=minute), tz)

            today = anchor(day)
            if today == due:
                return None
            return (today, anchor(day + timedelta(days=1))) if today < due else (anchor(day - timedelta(days=1)), today)
    except (ImportError, ValueError, KeyError, OverflowError, TypeError):
        return None
    return None


def quiet_end(now: float, quiet_hours: str, timezone: str | tzinfo) -> float | None:
    if not quiet_hours:
        return None
    try:
        start, end = quiet_hours.split("-")
        start_hm, end_hm = _hm(start), _hm(end)
    except (ValueError, AttributeError) as exc:
        raise ValueError("quiet_hours must be HH:MM-HH:MM") from exc
    if start_hm == end_hm:
        return None
    tz = zone(timezone)
    date = datetime.fromtimestamp(now, tz).date()
    for offset in (-1, 0):
        begin_day = date + timedelta(days=offset)
        end_day = begin_day + timedelta(days=int(start_hm > end_hm))
        begin = _local_instant(datetime.combine(begin_day, datetime.min.time()).replace(
            hour=start_hm[0], minute=start_hm[1]), tz)
        finish = _local_instant(datetime.combine(end_day, datetime.min.time()).replace(
            hour=end_hm[0], minute=end_hm[1]), tz, later=True)
        if begin <= now < finish:
            return finish
    return None


def local_day(now: float, timezone: str | tzinfo) -> str:
    return datetime.fromtimestamp(now, zone(timezone)).date().isoformat()


@dataclass(frozen=True)
class DueTime:
    state: str
    dedupe_key: str
    scheduled_for: float
    next_due_at: float | None


def time_due(wake: Wake, *, now: float, catch_up_s: float,
             timezone: str | tzinfo = "UTC", jitter_unit: float = 0, cache_ttl=None, minimum_s=0) -> DueTime | None:
    due = wake.next_due_at
    if wake.status != "active" or wake.kind not in {"at", "every", "self", "cron"} or due is None or due > now:
        return None
    key = f"t:{due:.17g}"
    if wake.kind == "at":
        return DueTime("missed" if now - due > catch_up_s else "pending", key, due, None)
    if wake.kind == "cron":
        next_due = next_cron_after(wake.trigger_json["cron"], scheduled=due, started=now, now=now,
                                   timezone=timezone, minimum_interval_s=wake.eff_interval_s)
    elif wake.kind == "every" and wake.trigger_json.get("at"):
        next_due = next_every(now, wake.eff_interval_s, anchor=wake.trigger_json["at"], timezone=timezone, since=due)
    else:
        next_due = next_every(now, wake.eff_interval_s, jitter_unit=jitter_unit,
            cache_ttl=cache_ttl if agent_authored(wake) else None,minimum_s=minimum_s)
    return DueTime("pending", key, due, next_due)


def skipped_fires(wake: Wake, start: float, until: float, *, timezone: str | tzinfo,
                  cap: int = PAUSE_SKIP_CAP) -> tuple[int, float | None]:
    """Count scheduled fires in (start, until], up to cap, starting at the stored due time."""
    try:
        due = wake.next_due_at
        if wake.kind not in {"cron", "every"} or due is None or due > until:
            return 0, None
        anchor = (wake.trigger_json.get("at") or None) if wake.kind == "every" else None
        interval = wake.eff_interval_s

        def next_fire(now):
            if wake.kind == "cron":
                return next_cron(wake.trigger_json["cron"], now=now, timezone=timezone,
                                 minimum_interval_s=interval or 0)
            return next_every(now, interval, anchor=anchor, timezone=timezone, since=wake.next_due_at)

        if due <= start:
            # Like time_due, an overdue tick is coalesced and the next one is scheduled from now (here, the pause start);
            # a cron's minimum is measured from the overdue tick itself, as time_due does.
            if wake.kind == "cron":
                due = next_cron_after(wake.trigger_json["cron"], scheduled=due, started=start, now=start,
                                      timezone=timezone, minimum_interval_s=interval)
            else:
                due = next_fire(start)
        # A fire at or after expiry, or past max_fires, would never have run, so it isn't skipped either.
        limit = cap if wake.max_fires is None else min(cap, max(0, wake.max_fires - wake.fires))
        count, first = 0, None
        while (count < limit and start < due <= until
               and (wake.expires_at is None or due < wake.expires_at)):
            if first is None:
                first = due
            count += 1
            if count == limit or due == until:
                break
            following = next_fire(due)
            if not following > due:
                return 0, None
            due = following
        return count, first
    except Exception:
        return 0, None
