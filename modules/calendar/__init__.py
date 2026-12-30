"""Reads your calendars (one or more secret iCal links) so the bot knows what is on today and tomorrow."""
import calendar as cal, os, re
from datetime import datetime, timedelta, timezone
from urllib.error import HTTPError
from zoneinfo import ZoneInfo

from core import host
from core.helpers import cached, esc, http, now, safe

# ================================================================ calendar (secret iCal feeds)
def ics_links():
    """[(line number, link)] from the secret file: one link per line, blank lines and # comments skipped."""
    out = []
    for n, line in enumerate(open(ICS_FILE).read().splitlines(), 1):
        line = line.strip()
        if line and not line.startswith("#"):
            out.append((n, re.sub(r"^webcals?://", "https://", line, flags=re.I)))
    return out


@cached(300)
def ics_text():
    """[(line number, feed text, or None when that link could not be read)], one per link. Never logs a link."""
    out = []
    for n, url in ics_links():
        try:
            out.append((n, http(url, raw=True, timeout=20)))
        except Exception as e:
            why = f"HTTP {e.code}" if isinstance(e, HTTPError) else type(e).__name__
            print(f"calendar: the link on line {n} could not be read ({why})")
            out.append((n, None))
    return out


def calendar_down():
    """True when there are links but none of them could be read, so "nothing scheduled" would be a guess."""
    feeds = safe(ics_text, [])
    return bool(feeds) and all(text is None for _, text in feeds)


def parse_dt(line):
    head, val = line.split(":", 1)
    val = val.strip()
    if re.fullmatch(r"\d{8}", val):
        return datetime.strptime(val, "%Y%m%d").replace(tzinfo=TZ), True
    if val.endswith("Z"):
        return datetime.strptime(val[:15], "%Y%m%dT%H%M%S").replace(tzinfo=timezone.utc).astimezone(TZ), False
    m = re.search(r"TZID=([^;:]+)", head)
    zone = safe(lambda: ZoneInfo(m[1]), TZ) if m else TZ
    return datetime.strptime(val[:15], "%Y%m%dT%H%M%S").replace(tzinfo=zone).astimezone(TZ), False


DAYS = ["MO", "TU", "WE", "TH", "FR", "SA", "SU"]


def nth_weekday(day, rules):
    """True when day matches one of BYDAY's month rules: MO (every Monday), 1MO (the first), -1FR (the last Friday)."""
    for x in rules.split(","):
        m = re.fullmatch(r"([+-]?\d+)?(MO|TU|WE|TH|FR|SA|SU)", x.strip())
        if not m or DAYS[day.weekday()] != m[2]:
            continue
        n = int(m[1] or 0)
        last = cal.monthrange(day.year, day.month)[1]
        if n == 0 or (n > 0 and (day.day - 1) // 7 + 1 == n) or (n < 0 and (last - day.day) // 7 + 1 == -n):
            return True
    return False


def pattern(day, s0, r):
    """Does the RRULE's pattern land on day (ignoring UNTIL, COUNT and exdates)?"""
    n, f = int(r.get("INTERVAL", 1)), r.get("FREQ")
    if f == "DAILY":
        return (day - s0).days % n == 0
    if f == "WEEKLY":
        weeks = (day - (s0 - timedelta(s0.weekday()))).days // 7
        return weeks % n == 0 and DAYS[day.weekday()] in r.get("BYDAY", DAYS[s0.weekday()]).split(",")
    if f == "MONTHLY":
        if ((day.year - s0.year) * 12 + day.month - s0.month) % n:
            return False
        return nth_weekday(day, r["BYDAY"]) if r.get("BYDAY") else s0.day == day.day
    if f == "YEARLY":
        return (s0.month, s0.day) == (day.month, day.day)
    return False


def occurs_on(day, start, all_day, end, rrule, exdates):
    if day in exdates:
        return False
    s0 = start.date()
    if not rrule:  # single event; multi-day events cover every day until DTEND
        if all_day:
            e0 = end.date() if end else s0 + timedelta(1)
            return s0 <= day < (e0 if e0 > s0 else s0 + timedelta(1))
        if not end or end - start < timedelta(hours=24):
            return day == s0  # 10:30 PM to 1:30 AM belongs to the night it starts
        return s0 <= day <= (end - timedelta(microseconds=1)).date()
    if s0 > day:
        return False
    r = dict(p.split("=", 1) for p in rrule.split(";") if "=" in p)
    if "UNTIL" in r and parse_dt("X:" + r["UNTIL"])[0].date() < day:
        return False
    if not pattern(day, s0, r):
        return False
    if "COUNT" in r:  # the day must be among the first COUNT matches (exdates still use up a turn)
        left, d = int(r["COUNT"]), s0
        while d < day:
            left -= pattern(d, s0, r)
            if left <= 0:
                return False
            d += timedelta(1)
    return True


@cached(120)
def events_for(days):
    """{date: [event]} for a tuple of dates. Event: all_day, start (datetime|None), when, title, loc."""
    unesc = lambda v: v.replace("\\,", ",").replace("\\;", ";").replace("\\n", " ").replace("\\N", " ").strip()
    blocks = []
    for feed, (_, text) in enumerate(ics_text()):
        raw = re.sub(r"\r?\n[ \t]", "", text or "")
        for b in raw.split("BEGIN:VEVENT")[1:]:
            b = b.split("END:VEVENT")[0]  # a VTIMEZONE or VTODO after it is not part of the event
            lines = [l.rstrip("\r") for l in b.split("\n")]
            blocks.append((feed, lines, lambda k, L=lines: next((l for l in L if l.startswith(k + ":") or l.startswith(k + ";")), None)))
    moved = {}
    for feed, lines, get in blocks:
        if get("RECURRENCE-ID") and get("UID"):
            moved.setdefault((feed, get("UID")), set()).add(parse_dt(get("RECURRENCE-ID"))[0].date())
    found, seen = {d: [] for d in days}, set()
    for feed, lines, get in blocks:
        dt = get("DTSTART")
        if not dt or (get("STATUS") or "").endswith("CANCELLED"):
            continue
        start, all_day = parse_dt(dt)
        end = parse_dt(get("DTEND"))[0] if get("DTEND") else None
        rrule = "" if get("RECURRENCE-ID") else re.sub(r"^RRULE:", "", get("RRULE") or "")
        ex = {parse_dt(l.split(":", 1)[0] + ":" + x)[0].date() for l in lines if l.startswith("EXDATE")
              for x in l.split(":", 1)[1].split(",")}
        if rrule:
            ex |= moved.get((feed, get("UID")), set())
        title = unesc(re.sub(r"^SUMMARY[^:]*:", "", get("SUMMARY") or "")) or "(no title)"
        loc = unesc(re.sub(r"^LOCATION[^:]*:", "", get("LOCATION") or ""))
        loc = "online" if loc.startswith("http") else loc.split(",")[0][:40]
        length = (end - start) if end and not all_day else None
        for d in days:
            if not occurs_on(d, start, all_day, end, rrule, ex):
                continue
            st = None if all_day else datetime.combine(d, start.time(), TZ)
            when = "All day" if all_day else t12_range(st, st + length if length else None)
            flight = bool(st and FLIGHT.search(title))
            if (d, when, title) in seen or (flight and (d, when, "flight") in seen):
                continue  # same event twice, or the same flight added by hand and by Gmail
            seen.add((d, when, title))
            if flight:
                seen.add((d, when, "flight"))
            found[d].append({"all_day": all_day, "start": st, "end": st + length if st and length else None,
                             "when": when, "title": title, "loc": loc})
    for d in days:
        found[d].sort(key=lambda e: (not e["all_day"], e["start"] or datetime.min.replace(tzinfo=TZ)))
    return found


def has_calendar():
    return os.path.exists(ICS_FILE) and bool(safe(ics_links, []))


def day_events(d):
    if not has_calendar():
        return []
    return safe(lambda: events_for((d,))[d], [])


def event_line(e, rich=True):
    loc = f" ({e['loc']})" if e["loc"] else ""
    return f"• {e['when']}  {esc(e['title'])}" + (f"<i>{esc(loc)}</i>" if rich else esc(loc))


def register(app):
    host.need(globals(), "FLIGHT", "ICS_FILE", "TZ", "t12_range")
