"""Behavior tests for the ICS event time-summarizer.

Run with: uv run pytest
"""

from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

import ics_event_time_sum as mod
from ics_event_time_sum import (
    CalendarEvent,
    load_events,
    parse_date_arg,
    week_label,
    weekly_totals,
    yearly_totals,
)

ZURICH = ZoneInfo("Europe/Zurich")
TODAY = date(2026, 12, 18)


def ics(*vevent_blocks: str) -> str:
    """Wrap full VEVENT blocks in a minimal VCALENDAR document."""
    body = "\n".join(vevent_blocks)
    return f"BEGIN:VCALENDAR\nVERSION:2.0\nPRODID:-//test//test//EN\n{body}\nEND:VCALENDAR\n"


def vevent(uid: str, *props: str, summary: str | None = None) -> str:
    lines = [f"UID:{uid}"]
    if summary is not None:
        lines.append(f"SUMMARY:{summary}")
    lines.extend(props)
    return "BEGIN:VEVENT\n" + "\n".join(lines) + "\nEND:VEVENT"


# --- Cycle 1: TZID / datetime normalization ---------------------------------


def test_tzid_winter_event_keeps_its_timezone():
    """The old parser ignored TZID and mislabeled Zurich time as UTC."""
    text = ics(
        vevent(
            "winter-1",
            "DTSTART;TZID=Europe/Zurich:20261225T090000",
            "DTEND;TZID=Europe/Zurich:20261225T113000",
            summary="[TB] Rapport",
        )
    )
    events, _ = load_events(text, None, date(2026, 12, 31))
    (event,) = events
    assert event.start == datetime(2026, 12, 25, 9, 0, tzinfo=ZURICH)
    assert event.start.utcoffset() == timedelta(hours=1)
    assert event.duration == timedelta(hours=2, minutes=30)


def test_tzid_summer_event_uses_summer_offset():
    """Mirrors a real event: 2026-07-06 13:30 Europe/Zurich (CEST = UTC+2)."""
    text = ics(
        vevent(
            "summer-1",
            "DTSTART;TZID=Europe/Zurich:20260706T133000",
            "DTEND;TZID=Europe/Zurich:20260706T144500",
            summary="[TB] Lecture projets",
        )
    )
    events, _ = load_events(text, None, date(2026, 12, 31))
    (event,) = events
    assert event.start.utcoffset() == timedelta(hours=2)
    assert event.duration == timedelta(hours=1, minutes=15)


def test_utc_event_is_aware_utc():
    text = ics(
        vevent(
            "utc-1",
            "DTSTART:20261218T080000Z",
            "DTEND:20261218T090000Z",
            summary="utc",
        )
    )
    events, _ = load_events(text, None, date(2026, 12, 31))
    (event,) = events
    assert event.start == datetime(2026, 12, 18, 8, 0, tzinfo=timezone.utc)


def test_floating_event_is_treated_as_utc():
    """Floating times (no TZID, no Z) keep the historical UTC treatment."""
    text = ics(
        vevent(
            "float-1",
            "DTSTART:20261218T080000",
            "DTEND:20261218T090000",
            summary="floating",
        )
    )
    events, _ = load_events(text, None, date(2026, 12, 31))
    (event,) = events
    assert event.start.utcoffset() == timedelta(0)


def test_all_day_event_spans_whole_days():
    """DTEND of an all-day event is exclusive (RFC 5545): Dec 21 -> Jan 11 = 21 days."""
    text = ics(
        vevent(
            "allday-1",
            "DTSTART;VALUE=DATE:20261221",
            "DTEND;VALUE=DATE:20270111",
            summary="Vacances",
        )
    )
    events, _ = load_events(text, None, date(2027, 1, 31))
    (event,) = events
    assert event.start == datetime(2026, 12, 21, 0, 0, tzinfo=timezone.utc)
    assert event.duration == timedelta(days=21)


def test_event_without_end_is_skipped():
    text = ics(
        vevent(
            "noend-1",
            "DTSTART:20261218T080000Z",
            summary="no end",
        )
    )
    events, _ = load_events(text, None, date(2026, 12, 31))
    assert events == []


def test_events_outside_window_are_excluded():
    text = ics(
        vevent("a", "DTSTART:20261210T080000Z", "DTEND:20261210T090000Z", summary="before"),
        vevent("b", "DTSTART:20261220T080000Z", "DTEND:20261220T090000Z", summary="inside"),
    )
    events, _ = load_events(text, date(2026, 12, 15), date(2026, 12, 31))
    assert [e.summary for e in events] == ["inside"]


def test_raw_vevent_count_is_reported():
    text = ics(
        vevent("a", "DTSTART:20261210T080000Z", "DTEND:20261210T090000Z", summary="one"),
        vevent("b", "DTSTART:20261211T080000Z", "DTEND:20261211T090000Z", summary="two"),
    )
    _, raw_count = load_events(text, None, date(2026, 12, 31))
    assert raw_count == 2


# --- Cycle 2: recurrence expansion -------------------------------------------


def test_weekly_rrule_expands_honoring_exdate_and_override():
    """Mirrors the real '[TB] Rapport' series: weekly master with an EXDATE on
    its first occurrence, plus a moved-occurrence override via RECURRENCE-ID."""
    text = ics(
        vevent(
            "r-1",
            "DTSTART;TZID=Europe/Zurich:20261211T140000",
            "DTEND;TZID=Europe/Zurich:20261211T163000",
            "RRULE:FREQ=WEEKLY;UNTIL=20270122T130000Z",
            "EXDATE;TZID=Europe/Zurich:20261211T140000",
            summary="[TB] Rapport",
        ),
        vevent(
            "r-1",
            "RECURRENCE-ID;TZID=Europe/Zurich:20261225T140000",
            "DTSTART;TZID=Europe/Zurich:20261225T090000",
            "DTEND;TZID=Europe/Zurich:20261225T113000",
            summary="[TB] Rapport moved",
        ),
    )
    events, _ = load_events(text, date(2026, 12, 1), date(2027, 1, 31))
    by_date = {e.start.date(): e for e in events}
    # Dec 11 is EXDATEd; occurrences run Dec 18 .. Jan 22 (UNTIL is inclusive).
    assert set(by_date) == {
        date(2026, 12, 18),
        date(2026, 12, 25),
        date(2027, 1, 1),
        date(2027, 1, 8),
        date(2027, 1, 15),
        date(2027, 1, 22),
    }
    assert by_date[date(2026, 12, 18)].start == datetime(2026, 12, 18, 14, 0, tzinfo=ZURICH)
    assert by_date[date(2026, 12, 18)].summary == "[TB] Rapport"
    # The override replaces the Dec 25 occurrence: moved time and new summary.
    dec25 = by_date[date(2026, 12, 25)]
    assert dec25.start == datetime(2026, 12, 25, 9, 0, tzinfo=ZURICH)
    assert dec25.end == datetime(2026, 12, 25, 11, 30, tzinfo=ZURICH)
    assert dec25.summary == "[TB] Rapport moved"


def test_unbounded_rrule_stops_at_window():
    """A RRULE without UNTIL/COUNT must not expand forever."""
    text = ics(
        vevent(
            "open-1",
            "DTSTART;TZID=Europe/Zurich:20261201T100000",
            "DTEND;TZID=Europe/Zurich:20261201T110000",
            "RRULE:FREQ=WEEKLY",
            summary="open ended",
        )
    )
    events, _ = load_events(text, date(2026, 12, 1), date(2026, 12, 31))
    assert len(events) == 5
    assert sorted(e.start.date() for e in events) == [
        date(2026, 12, 1),
        date(2026, 12, 8),
        date(2026, 12, 15),
        date(2026, 12, 22),
        date(2026, 12, 29),
    ]


def test_cancelled_events_are_skipped():
    text = ics(
        vevent(
            "c-1",
            "DTSTART:20261218T080000Z",
            "DTEND:20261218T090000Z",
            "STATUS:CANCELLED",
            summary="cancelled",
        ),
        vevent(
            "c-2",
            "DTSTART:20261218T100000Z",
            "DTEND:20261218T110000Z",
            summary="kept",
        ),
    )
    events, _ = load_events(text, None, date(2026, 12, 31))
    assert [e.summary for e in events] == ["kept"]


# --- Cycle 3: --since / --until date arguments --------------------------------


@pytest.mark.parametrize(
    "arg, want",
    [
        ("2026-01-01", date(2026, 1, 1)),
        ("1y", date(2025, 12, 18)),
        ("2w", date(2026, 12, 4)),
        ("30d", date(2026, 11, 18)),
    ],
)
def test_parse_date_arg_accepts_iso_dates_and_relative_periods(arg, want):
    assert parse_date_arg(arg, TODAY) == want


def test_parse_date_arg_leap_day_clamps():
    """One year before Feb 29, 2024 is Feb 28, 2023 (no Feb 29 that year)."""
    assert parse_date_arg("1y", date(2024, 2, 29)) == date(2023, 2, 28)


@pytest.mark.parametrize(
    "bad", ["", "garbage", "1x", "0d", "-5d", "2026-13-01", "2026-1-1", "1m"]
)
def test_parse_date_arg_rejects_invalid(bad):
    with pytest.raises(ValueError):
        parse_date_arg(bad, TODAY)


def test_since_and_until_bounds_are_inclusive():
    text = ics(
        vevent("b1", "DTSTART:20261217T080000Z", "DTEND:20261217T090000Z", summary="day before"),
        vevent("b2", "DTSTART:20261218T080000Z", "DTEND:20261218T090000Z", summary="since day"),
        vevent("b3", "DTSTART:20261219T080000Z", "DTEND:20261219T090000Z", summary="until day"),
        vevent("b4", "DTSTART:20261220T080000Z", "DTEND:20261220T090000Z", summary="day after"),
    )
    events, _ = load_events(text, date(2026, 12, 18), date(2026, 12, 19))
    assert [e.summary for e in events] == ["since day", "until day"]


# --- Cycle 4: aggregation (ISO weeks / ISO years) -----------------------------


def _event(day: date, hours: float, summary: str = "x") -> CalendarEvent:
    """Test helper: a tz-aware event starting at 08:00 UTC on *day*."""
    start = datetime(day.year, day.month, day.day, 8, 0, tzinfo=timezone.utc)
    return CalendarEvent(summary=summary, start=start, end=start + timedelta(hours=hours))


def test_week_label_uses_iso_weeks_across_year_boundary():
    """Dec 28 2026 - Jan 3 2027 is ISO week 2026-W53, not 2027-W01."""
    assert week_label(datetime(2026, 12, 25, 9, 0, tzinfo=ZURICH)) == "2026-W52"
    assert week_label(datetime(2026, 12, 28, 9, 0, tzinfo=ZURICH)) == "2026-W53"
    assert week_label(datetime(2027, 1, 3, 9, 0, tzinfo=ZURICH)) == "2026-W53"
    assert week_label(datetime(2027, 1, 4, 9, 0, tzinfo=ZURICH)) == "2027-W01"


def test_weekly_totals_sums_per_iso_week():
    events = [
        _event(date(2026, 12, 25), 2.5),  # Fri, 2026-W52
        _event(date(2026, 12, 29), 1.0),  # Tue, 2026-W53
        _event(date(2026, 12, 30), 0.5),  # Wed, 2026-W53
        _event(date(2027, 1, 5), 2.0),    # Tue, 2027-W01
    ]
    assert weekly_totals(events) == {
        "2026-W52": timedelta(hours=2, minutes=30),
        "2026-W53": timedelta(hours=1, minutes=30),
        "2027-W01": timedelta(hours=2),
    }


def test_yearly_totals_keyed_by_iso_year():
    """Jan 1-3, 2027 belongs to ISO year 2026 (week 2026-W53)."""
    events = [
        _event(date(2026, 12, 30), 1.0),  # ISO year 2026
        _event(date(2027, 1, 2), 2.0),    # still ISO year 2026 (W53)
        _event(date(2027, 1, 5), 3.0),    # ISO year 2027 (W01)
    ]
    assert yearly_totals(events) == {
        2026: timedelta(hours=3),
        2027: timedelta(hours=3),
    }


# --- Cycle 5: CLI wiring (filters, rate, defaults, usage) ---------------------

ICS_OK = ics(
    vevent(
        "past-1",
        "DTSTART;TZID=Europe/Zurich:20260615T090000",
        "DTEND;TZID=Europe/Zurich:20260615T100000",
        summary="[TB] past",
    ),
    vevent(
        "today-1",
        "DTSTART;TZID=Europe/Zurich:20261218T090000",
        "DTEND;TZID=Europe/Zurich:20261218T100000",
        summary="[TB] today",
    ),
    vevent(
        "future-1",
        "DTSTART;TZID=Europe/Zurich:20270601T090000",
        "DTEND;TZID=Europe/Zurich:20270601T100000",
        summary="[TB] future",
    ),
)


def _run(monkeypatch, tmp_path, capsys, extra_args, ics_text=None):
    """Run main() with argv; returns (exit_code, stdout, stderr)."""
    ics_file = tmp_path / "cal.ics"
    ics_file.write_text(
        ics_text if ics_text is not None else ICS_OK, encoding="utf-8"
    )
    monkeypatch.setattr(
        "sys.argv", ["ics_event_time_sum.py", "--file", str(ics_file), *extra_args]
    )
    rc = mod.main()
    captured = capsys.readouterr()
    return rc, captured.out, captured.err


def test_defaults_include_past_and_exclude_future(monkeypatch, tmp_path, capsys):
    """No --since/--until: everything up to today counts, so future events
    (like the Dec 25 one that used to pollute the totals) never show up."""
    rc, out, _ = _run(monkeypatch, tmp_path, capsys, ["--contains", "[TB]"])
    assert rc == 0
    assert "Matched events: 2" in out  # past + today, not future
    assert "2026-W25" in out  # the past event's week is in the totals
    assert "[TB] future" not in out
    assert "up to 2026-12-18" in out


def test_since_period_keeps_past_and_drops_future(monkeypatch, tmp_path, capsys):
    rc, out, _ = _run(
        monkeypatch, tmp_path, capsys, ["--contains", "[TB]", "--since", "1y"]
    )
    assert rc == 0
    assert "Matched events: 2" in out
    assert "2026-W25" in out
    assert "[TB] future" not in out
    assert "since 2025-12-18" in out


def test_until_can_extend_into_the_future(monkeypatch, tmp_path, capsys):
    rc, out, _ = _run(
        monkeypatch, tmp_path, capsys, ["--contains", "[TB]", "--until", "2027-12-31"]
    )
    assert rc == 0
    assert "Matched events: 3" in out
    assert "2027-W22" in out  # the future event's week is now in the totals


def test_hourly_rate_formats_total(monkeypatch, tmp_path, capsys):
    # Default window: past (1h) + today (1h) = 2h -> 110.00 CHF at 55/h.
    rc, out, _ = _run(
        monkeypatch, tmp_path, capsys, ["--contains", "[TB]", "--hourly-rate", "55"]
    )
    assert rc == 0
    assert "2h 0m 0s" in out
    assert "110.00 CHF" in out


def test_average_spans_all_weeks_in_range(monkeypatch, tmp_path, capsys):
    # Events in 2026-W25 and 2026-W51 -> 27 calendar weeks, 2h total
    # -> average 2h/27 = 4m 26s (truncated to whole seconds).
    rc, out, _ = _run(monkeypatch, tmp_path, capsys, ["--contains", "[TB]"])
    assert rc == 0
    assert "27 weeks" in out
    assert "4m 26s" in out


def test_invalid_date_exits_with_error(monkeypatch, tmp_path, capsys):
    rc, _, err = _run(
        monkeypatch, tmp_path, capsys, ["--contains", "[TB]", "--since", "1yago"]
    )
    assert rc == 2
    assert "Invalid date" in err


def test_missing_file_exits_with_error(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(
        "sys.argv",
        [
            "ics_event_time_sum.py",
            "--file",
            str(tmp_path / "nope.ics"),
            "--contains",
            "[TB]",
        ],
    )
    rc = mod.main()
    assert rc == 2
    assert "not found" in capsys.readouterr().err


# --- Cycle 6: --list flag (event list is opt-in) ------------------------------


def test_event_list_hidden_by_default(monkeypatch, tmp_path, capsys):
    rc, out, _ = _run(monkeypatch, tmp_path, capsys, ["--contains", "[TB]"])
    assert rc == 0
    assert "Matched events: 2" in out  # the count still shows
    assert "(chronological)" not in out
    assert "[TB] past |" not in out


def test_list_flag_shows_event_list(monkeypatch, tmp_path, capsys):
    rc, out, _ = _run(
        monkeypatch, tmp_path, capsys, ["--contains", "[TB]", "--list"]
    )
    assert rc == 0
    assert "Matched events (chronological):" in out
    assert "[TB] past |" in out
    assert "[TB] today |" in out


# --- Cycle 7: --exclude-all-day flag (off by default) --------------------------


def test_all_day_flag_set_for_date_only_events():
    text = ics(
        vevent(
            "ad-1",
            "DTSTART;VALUE=DATE:20261221",
            "DTEND;VALUE=DATE:20261222",
            summary="all-day",
        ),
        vevent(
            "td-1",
            "DTSTART:20261221T080000Z",
            "DTEND:20261221T090000Z",
            summary="timed",
        ),
    )
    events, _ = load_events(text, None, date(2026, 12, 31))
    by_summary = {e.summary: e for e in events}
    assert by_summary["all-day"].all_day is True
    assert by_summary["timed"].all_day is False


def test_all_day_recurring_occurrences_are_flagged():
    text = ics(
        vevent(
            "ad-r",
            "DTSTART;VALUE=DATE:20261201",
            "DTEND;VALUE=DATE:20261202",
            "RRULE:FREQ=DAILY;COUNT=3",
            summary="holiday",
        )
    )
    events, _ = load_events(text, None, date(2026, 12, 31))
    assert len(events) == 3
    assert all(e.all_day for e in events)


ICS_WITH_ALLDAY = ics(
    vevent(
        "ad-1",
        "DTSTART;VALUE=DATE:20261217",
        "DTEND;VALUE=DATE:20261218",
        summary="[TB] vacation",
    ),
    vevent(
        "td-1",
        "DTSTART;TZID=Europe/Zurich:20261218T090000",
        "DTEND;TZID=Europe/Zurich:20261218T100000",
        summary="[TB] work",
    ),
)


def test_all_day_events_counted_by_default(monkeypatch, tmp_path, capsys):
    rc, out, _ = _run(
        monkeypatch, tmp_path, capsys, ["--contains", "[TB]"], ics_text=ICS_WITH_ALLDAY
    )
    assert rc == 0
    assert "Matched events: 2" in out
    assert "25h 0m 0s" in out  # 24h all-day + 1h timed


def test_exclude_all_day_flag_skips_them(monkeypatch, tmp_path, capsys):
    rc, out, _ = _run(
        monkeypatch,
        tmp_path,
        capsys,
        ["--contains", "[TB]", "--exclude-all-day"],
        ics_text=ICS_WITH_ALLDAY,
    )
    assert rc == 0
    assert "Matched events: 1" in out
    assert "1h 0m 0s" in out