#!/usr/bin/env python3
"""
Filter events from an .ics calendar file by summary text and sum duration.
"""

# python3 ics_event_time_sum.py --file ./src/calendar.ics --contains "work"
# python3 ics_event_time_sum.py --file ./src/calendar.ics --contains "work" --hourly-rate 55

from __future__ import annotations

import argparse
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable


@dataclass
class CalendarEvent:
    summary: str
    start: datetime
    end: datetime

    @property
    def duration(self) -> timedelta:
        return self.end - self.start


def unfold_ics_lines(text: str) -> list[str]:
    """
    Unfold folded iCalendar lines.
    Continuation lines start with a space or tab.
    """
    unfolded: list[str] = []
    for raw_line in text.splitlines():
        if not unfolded:
            unfolded.append(raw_line)
            continue
        if raw_line.startswith((" ", "\t")):
            unfolded[-1] += raw_line[1:]
        else:
            unfolded.append(raw_line)
    return unfolded


def parse_dt(value: str) -> datetime:
    # Date-only value: YYYYMMDD (treated as midnight UTC).
    if len(value) == 8 and value.isdigit():
        dt = datetime.strptime(value, "%Y%m%d")
        return dt.replace(tzinfo=timezone.utc)

    # UTC datetime: YYYYMMDDTHHMMSSZ
    if value.endswith("Z"):
        dt = datetime.strptime(value, "%Y%m%dT%H%M%SZ")
        return dt.replace(tzinfo=timezone.utc)

    # Floating/local datetime without timezone.
    if "T" in value and len(value) == 15:
        dt = datetime.strptime(value, "%Y%m%dT%H%M%S")
        return dt.replace(tzinfo=timezone.utc)

    raise ValueError(f"Unsupported datetime format in .ics: {value}")


def parse_events(lines: Iterable[str]) -> list[CalendarEvent]:
    events: list[CalendarEvent] = []
    in_event = False
    current: dict[str, str] = {}

    for line in lines:
        if line == "BEGIN:VEVENT":
            in_event = True
            current = {}
            continue
        if line == "END:VEVENT":
            in_event = False
            summary = current.get("SUMMARY", "(no summary)")
            start_raw = current.get("DTSTART")
            end_raw = current.get("DTEND")

            if start_raw and end_raw:
                try:
                    start = parse_dt(start_raw)
                    end = parse_dt(end_raw)
                    if end >= start:
                        events.append(CalendarEvent(summary=summary, start=start, end=end))
                except ValueError:
                    # Skip unsupported date formats for now.
                    pass
            current = {}
            continue

        if not in_event or ":" not in line:
            continue

        key_with_params, value = line.split(":", 1)
        key = key_with_params.split(";", 1)[0].upper()
        if key in {"SUMMARY", "DTSTART", "DTEND"}:
            current[key] = value.strip()

    return events


def format_timedelta(delta: timedelta) -> str:
    seconds = int(delta.total_seconds())
    hours, rem = divmod(seconds, 3600)
    minutes, secs = divmod(rem, 60)
    return f"{hours}h {minutes}m {secs}s"


def format_chf_subline(delta: timedelta, hourly_chf: float) -> str:
    amount = delta.total_seconds() / 3600.0 * hourly_chf
    return f"↳ {amount:.2f} CHF (@ {hourly_chf:g} CHF/h)"


def week_label(dt: datetime) -> str:
    year, week, _ = dt.isocalendar()
    return f"{year}-W{week:02d}"


def iso_week_start(year: int, week: int) -> date:
    return date.fromisocalendar(year, week, 1)


def main() -> None:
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
    args = parser.parse_args()

    ics_path = Path(args.file)
    if not ics_path.exists():
        raise SystemExit(f"File not found: {ics_path}")

    text = ics_path.read_text(encoding="utf-8")
    events = parse_events(unfold_ics_lines(text))

    needle = args.contains.lower()
    matches = [e for e in events if needle in e.summary.lower()]
    weekly_totals: dict[str, timedelta] = defaultdict(timedelta)
    yearly_totals: dict[int, timedelta] = defaultdict(timedelta)
    for event in matches:
        weekly_totals[week_label(event.start)] += event.duration
        yearly_totals[event.start.year] += event.duration

    print(f"File: {ics_path}")
    print(f"Total events parsed: {len(events)}")
    print(f"Filter: SUMMARY contains '{args.contains}'")
    print(f"Matched events: {len(matches)}")
    for event in matches:
        print(
            f"- {event.summary} | {event.start.isoformat()} -> {event.end.isoformat()} "
            f"({format_timedelta(event.duration)})"
        )

    print("Weekly totals:")
    for label in sorted(weekly_totals):
        print(f"- {label}: {format_timedelta(weekly_totals[label])}")

    # Computes the average matched time per week since 2026-W04
    start_week_date = iso_week_start(2026, 4)
    matched_on_or_after_start = [e for e in matches if e.start.date() >= start_week_date]
    if matched_on_or_after_start:
        latest_week = max((e.start.isocalendar() for e in matched_on_or_after_start), key=lambda x: (x[0], x[1]))
        end_week_date = iso_week_start(latest_week[0], latest_week[1])
        weeks_in_range = ((end_week_date - start_week_date).days // 7) + 1
        total_since_week_4 = sum((e.duration for e in matched_on_or_after_start), timedelta())
        average_since_week_4 = total_since_week_4 / weeks_in_range
        print(
            f"Average per week since 2026-W04: {format_timedelta(average_since_week_4)} "
            f"({weeks_in_range} weeks)"
        )
    else:
        print("Average per week since 2026-W04: 0h 0m 0s (no matching events in range)")

    total_matched = sum((e.duration for e in matches), timedelta())
    print(f"Total time (all matched events): {format_timedelta(total_matched)}")
    print(format_chf_subline(total_matched, args.hourly_rate))

    print("Totals by year:")
    for year in sorted(yearly_totals):
        y_total = yearly_totals[year]
        print(f"- {year}: {format_timedelta(y_total)}")
        print(format_chf_subline(y_total, args.hourly_rate))


if __name__ == "__main__":
    main()
