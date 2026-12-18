# calendar-scraper

`ics_event_time_sum.py` — filter events from an `.ics` calendar export by summary
text and sum their duration (weekly / yearly totals, CHF equivalent).

## Setup

Uses [uv](https://docs.astral.sh/uv/):

```sh
uv sync
```

## Usage

```sh
# Sum all past "[TB]" events up to today, at 55 CHF/h
uv run ics_event_time_sum.py --file ./src/calendar.ics --contains "[TB]" --hourly-rate 55

# Only the last year
uv run ics_event_time_sum.py --file ./src/calendar.ics --contains "[TB]" --since 1y

# Include upcoming events too
uv run ics_event_time_sum.py --file ./src/calendar.ics --contains "[TB]" --until 2027-01-31
```

### Flags

| Flag | Description |
| --- | --- |
| `--file` | Path to the `.ics` file (required). |
| `--contains` | Case-insensitive text matched against the event summary (required). |
| `--hourly-rate` | Hourly rate in CHF for the money lines (default: 40). |
| `--since` | Only keep events on/after this date. `YYYY-MM-DD` or a period: `30d`, `2w`, `1y`. Default: all past events. |
| `--until` | Only keep events on/before this date, same formats. Default: **today** — future events are excluded. |
| `--list` | Print the matched events (chronological) after the totals. Hidden by default. |
| `--exclude-all-day` | Don't count all-day events (`VALUE=DATE`). Counted by default. |

## Semantics

- **Recurrences are expanded** (RRULE, EXDATE, RDATE, RECURRENCE-ID overrides)
  via `recurring-ical-events`, so Apple/CalendarServer exports that store only
  masters + moved occurrences are counted correctly. Unbounded RRULEs are
  stopped at the filter window.
- **Timezones are honored**: `TZID=Europe/Zurich` events keep their real offset
  (the old parser mislabeled them as UTC). Floating times (no TZID, no `Z`)
  are treated as UTC; all-day events span whole days (exclusive DTEND).
- **Weeks and years are ISO**: labels like `2026-W53` and yearly totals use
  `isocalendar()`, so Dec 28 2026 – Jan 3 2027 count toward 2026.
- Events without an end, zero-length events and `STATUS:CANCELLED` ones are skipped.

## Tests

```sh
uv run pytest
```