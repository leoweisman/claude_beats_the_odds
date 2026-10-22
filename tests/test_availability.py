"""Tests for the availability-report schedule in the Self-Improving data pack."""

from datetime import datetime, timezone

from src.self_improving.availability import report_schedule

NOON_SAT = datetime(2026, 10, 24, 16, 0, tzinfo=timezone.utc)        # Sat Oct 24, 12:00 PM ET
TUESDAY_11PM = datetime(2026, 10, 21, 3, 0, tzinfo=timezone.utc)     # Tue Oct 20, 11:00 PM ET
THURSDAY_9PM = datetime(2026, 10, 23, 1, 0, tzinfo=timezone.utc)     # Thu Oct 22, 9:00 PM ET


def test_big_ten_on_tuesday_night():
    text = report_schedule("Big Ten", True, NOON_SAT, TUESDAY_11PM)
    assert "due Wed Oct 21 8:00 PM ET, Thu Oct 22 8:00 PM ET, Fri Oct 23 8:00 PM ET" in text
    assert "final report by Sat Oct 24 10:00 AM ET, 120 min before kickoff" in text
    assert "no report for this game is out yet; the first is due Wed Oct 21 8:00 PM ET" in text


def test_sec_at_the_thursday_follow_up():
    text = report_schedule("SEC", True, NOON_SAT, THURSDAY_9PM)
    assert "2 of 4 reports should be out; the next is due Fri Oct 23 8:00 PM ET" in text
    assert "10:30 AM ET, 90 min before kickoff" in text


def test_pac_12_deadline_is_mountain_time_and_big_12_has_no_set_time():
    assert "Wed Oct 21 10:00 PM ET" in report_schedule("Pac-12", True, NOON_SAT, TUESDAY_11PM)
    assert "Wed Oct 21 evening (no set time)" in report_schedule("Big 12", True, NOON_SAT, TUESDAY_11PM)
    mw = report_schedule("Mountain West", True, NOON_SAT, TUESDAY_11PM)
    assert "due Thu Oct 22 evening (no set time), and a final report by Sat Oct 24 9:00 AM ET" in mw


def test_non_conference_and_unknown_policies():
    assert report_schedule("SEC", False, NOON_SAT, TUESDAY_11PM).startswith("Non-conference game: no conference")
    assert "no league-wide availability report policy" in report_schedule("Sun Belt", True, NOON_SAT, TUESDAY_11PM)
