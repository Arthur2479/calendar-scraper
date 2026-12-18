#!/usr/bin/env python3
"""
Filter events from an .ics calendar file by summary text and sum duration.

Recurrences (RRULE/EXDATE/RDATE/overrides) are expanded, TZID-aware, and
optionally restricted to a date window via --since/--until.

Usage:
    uv run ics_event_time_sum.py --file ./src/calendar.ics --contains "[TB]"
    uv run ics_event_time_sum.py --file ./src/calendar.ics --contains "[TB]" --hourly-rate 55
    uv run ics_event_time_sum.py --file ./src/calendar.ics --contains "[TB]" --since 1y
"""

from __future__ import annotations

import argparse
import re
import sys
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Iterable

from icalendar import Calendar
import recurring_ical_events

# Recurring events are expanded over a window slightly wider than [since, until]
# so timezone offsets and multi-day events cannot fall outside the expansion.
EXPANSION_BUFFER_DAYS = 2


@dataclass
class CalendarEvent:
    summary: str
    start: datetime
    end: datetime
    all_day: bool = False

    @property
    def duration(self) -> timedelta:
        return self.end - self.start


def _normalize_datetime(value) -> datetime | None:
    """Convert an icalendar DTSTART/DTEND value to a tz-aware datetime.

    date-only (VALUE=DATE) becomes midnight UTC; floating times (no TZID,
    no Z) are treated as UTC; tz-aware values are kept as-is.
    """
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day, tzinfo=timezone.utc)
    return None


def load_events(
    ics_text: str, since: date | None, until: date
) -> tuple[list[CalendarEvent], int]:
    """Parse an .ics document into normalized, tz-aware events.

    Recurring events are expanded into individual occurrences, honoring
    RRULE, EXDATE, RDATE and RECURRENCE-ID overrides. Returns
    (events, raw_vevent_count). Events whose start date falls outside
    [since, until] (both inclusive; since=None means unbounded) are
    excluded, as are CANCELLED ones.
    """
    cal = Calendar.from_ical(ics_text)
    vevents = list(cal.walk("VEVENT"))
    if not vevents:
        return [], 0

    window_end = datetime.combine(
        until + timedelta(days=EXPANSION_BUFFER_DAYS), time.min, tzinfo=timezone.utc
    )
    if since is not None:
        window_start = datetime.combine(
            since - timedelta(days=EXPANSION_BUFFER_DAYS), time.min, tzinfo=timezone.utc
        )
    else:
        starts = []
        for comp in vevents:
            dtstart = comp.get("DTSTART")
            if dtstart is None:
                continue
            normalized = _normalize_datetime(dtstart.dt)
            if normalized is not None:
                starts.append(normalized)
        if not starts:
            return [], len(vevents)
        window_start = min(starts) - timedelta(days=EXPANSION_BUFFER_DAYS)

    events: list[CalendarEvent] = []
    expanded = recurring_ical_events.of(cal).between(window_start, window_end)
    for comp in expanded:
        if str(comp.get("STATUS") or "").upper() == "CANCELLED":
            continue
        dtstart = comp.get("DTSTART")
        dtend = comp.get("DTEND")
        if dtstart is None or dtend is None:
            continue
        # Date-only DTSTART (VALUE=DATE) means an all-day event; a datetime
        # is a subclass of date, so both checks are needed.
        all_day = isinstance(dtstart.dt, date) and not isinstance(dtstart.dt, datetime)
        start = _normalize_datetime(dtstart.dt)
        end = _normalize_datetime(dtend.dt)
        # end <= start: skips malformed events (the expansion synthesizes
        # DTEND == DTSTART when no DTEND is present) and zero-length ones.
        if start is None or end is None or end <= start:
            continue
        if since is not None and start.date() < since:
            continue
        if start.date() > until:
            continue
        summary = comp.get("SUMMARY") or "(no summary)"
        events.append(
            CalendarEvent(summary=str(summary), start=start, end=end, all_day=all_day)
        )
    return events, len(vevents)


_RELATIVE_PERIOD_RE = re.compile(r"^(\d+)([dwy])$")
_UNIT_DAYS = {"d": 1, "w": 7}


def parse_date_arg(value: str, today: date) -> date:
    """Parse a --since/--until argument.

    Accepts an ISO date ('YYYY-MM-DD') or a relative period ('30d', '2w',
    '1y') resolved against *today*. Raises ValueError on anything else.
    """
    value = value.strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return date.fromisoformat(value)
    match = _RELATIVE_PERIOD_RE.fullmatch(value)
    if match:
        amount, unit = int(match.group(1)), match.group(2)
        if amount < 1:
            raise ValueError(f"Invalid period: {value!r} (amount must be >= 1)")
        if unit == "y":
            try:
                return today.replace(year=today.year - amount)
            except ValueError:
                # e.g. one year before Feb 29 -> Feb 28
                return today.replace(year=today.year - amount, day=28)
        return today - timedelta(days=amount * _UNIT_DAYS[unit])
    raise ValueError(
        f"Invalid date: {value!r} (use YYYY-MM-DD or a period like 30d, 2w, 1y)"
    )


def format_timedelta(delta: timedelta) -> str:
    seconds = int(delta.total_seconds())
    hours, rem = divmod(seconds, 3600)
    minutes, secs = divmod(rem, 60)
    if hours == 0:
        return f"{minutes}m {secs}s"
    return f"{hours}h {minutes}m {secs}s"


def format_chf_subline(delta: timedelta, hourly_chf: float) -> str:
    amount = delta.total_seconds() / 3600.0 * hourly_chf
    return f"↳ {amount:.2f} CHF (@ {hourly_chf:g} CHF/h)"


def week_label(dt: datetime) -> str:
    year, week, _ = dt.isocalendar()
    return f"{year}-W{week:02d}"


def weekly_totals(events: Iterable[CalendarEvent]) -> dict[str, timedelta]:
    """Sum durations per ISO week (labelled by the week of the event start)."""
    totals: dict[str, timedelta] = defaultdict(timedelta)
    for event in events:
        totals[week_label(event.start)] += event.duration
    return dict(totals)


def yearly_totals(events: Iterable[CalendarEvent]) -> dict[int, timedelta]:
    """Sum durations per ISO year (consistent with the weekly labels)."""
    totals: dict[int, timedelta] = defaultdict(timedelta)
    for event in events:
        totals[event.start.isocalendar()[0]] += event.duration
    return dict(totals)


def iso_week_start(year: int, week: int) -> date:
    return date.fromisocalendar(year, week, 1)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Filter .ics events by summary and sum durations."
    )
    parser.add_argument(
        "--file",
        required=True,
        help="Path to the .ics file (e.g. ./src/calendar.ics)",
    )
    parser.add_argument(
        "--contains",
        required=True,
        help="Case-insensitive text to match in event name (SUMMARY).",
    )
    parser.add_argument(
        "--hourly-rate",
        type=float,
        default=40.0,
        metavar="CHF",
        help="Hourly rate in CHF for money equivalents (default: 40).",
    )
    parser.add_argument(
        "--since",
        default=None,
        metavar="DATE",
        help="Only keep events on/after this date: YYYY-MM-DD or a period "
        "like 30d, 2w, 1y (default: all past events).",
    )
    parser.add_argument(
        "--until",
        default=None,
        metavar="DATE",
        help="Only keep events on/before this date: YYYY-MM-DD or a period "
        "(default: today, so future events are excluded).",
    )
    parser.add_argument(
        "--list",
        action="store_true",
        help="Print the list of matched events (chronological) after the totals.",
    )
    parser.add_argument(
        "--exclude-all-day",
        action="store_true",
        help="Do not count all-day events (VALUE=DATE). Counted by default.",
    )
    args = parser.parse_args()

    today = date.today()
    ics_path = Path(args.file)
    if not ics_path.exists():
        print(f"File not found: {ics_path}", file=sys.stderr)
        return 2
    try:
        since = parse_date_arg(args.since, today) if args.since else None
        until = parse_date_arg(args.until, today) if args.until else today
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    text = ics_path.read_text(encoding="utf-8")
    events, raw_count = load_events(text, since, until)
    if args.exclude_all_day:
        events = [e for e in events if not e.all_day]

    needle = args.contains.lower()
    matches = sorted(
        (e for e in events if needle in e.summary.lower()),
        key=lambda e: e.start,
    )

    if since is not None:
        window = f"since {since} up to {until}"
    else:
        window = f"all events up to {until}"
    print(f"File: {ics_path}")
    print(f"VEVENTs in file: {raw_count} (recurrences expanded in window)")
    print(f"Window: {window}")
    print(f"Filter: SUMMARY contains '{args.contains}'")
    print(f"Matched events: {len(matches)}")

    weekly = weekly_totals(matches)
    yearly = yearly_totals(matches)
    total = sum((e.duration for e in matches), timedelta())

    print("Weekly totals:")
    for label in sorted(weekly):
        print(f"- {label}: {format_timedelta(weekly[label])}")

    if matches:
        first_week = matches[0].start.isocalendar()[:2]
        last_week = matches[-1].start.isocalendar()[:2]
        start_date = iso_week_start(*first_week)
        end_date = iso_week_start(*last_week)
        weeks_in_range = ((end_date - start_date).days // 7) + 1
        average = total / weeks_in_range
        print(
            f"Average per week ({week_label(matches[0].start)} -> "
            f"{week_label(matches[-1].start)}, {weeks_in_range} weeks): "
            f"{format_timedelta(average)}"
        )

    print(f"Total time (all matched events): {format_timedelta(total)}")
    print(format_chf_subline(total, args.hourly_rate))

    print("Totals by year:")
    for year in sorted(yearly):
        print(f"- {year}: {format_timedelta(yearly[year])}")
        print(format_chf_subline(yearly[year], args.hourly_rate))

    if args.list:
        print("Matched events (chronological):")
        for event in matches:
            print(
                f"- {event.summary} | {event.start.isoformat()} -> {event.end.isoformat()} "
                f"({format_timedelta(event.duration)})"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
