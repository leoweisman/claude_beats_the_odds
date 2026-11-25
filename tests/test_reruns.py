"""Tests for the Self-Improving deferral re-runs: chosen times, the default, and the schedule (no API calls)."""

from datetime import datetime, timedelta

from src.game_filter import EASTERN
from src.self_improving import reruns as rr

TUESDAY = datetime(2026, 11, 3, 23, 20, tzinfo=EASTERN)          # Week 10's Tuesday run
KICKOFF = datetime(2026, 11, 7, 15, 30, tzinfo=EASTERN)          # Saturday 3:30 PM


def et(day, hour, minute=0):
    return datetime(2026, 11, day, hour, minute, tzinfo=EASTERN)


def test_reruns_start_in_week_10_2026():
    assert not rr.uses_reruns(9, 2026) and rr.uses_reruns(10, 2026) and rr.uses_reruns(12, 2026)
    assert rr.is_rerun("rerun_20261105T2015") and not rr.is_rerun("followup") and not rr.is_rerun(None)


def test_reading_rerun_times():
    assert rr.parse_rerun_at("Thursday Nov 5, 8:15 PM ET", TUESDAY)[0] == et(5, 20, 15)
    assert rr.parse_rerun_at("**Thu 11/5 8:15 p.m.**", TUESDAY)[0] == et(5, 20, 15)
    assert rr.parse_rerun_at("2026-11-05 20:15 ET", TUESDAY)[0] == et(5, 20, 15)
    assert rr.parse_rerun_at("Wednesday 10 AM", TUESDAY)[0] == et(4, 10)         # a weekday alone: the next one
    assert rr.parse_rerun_at("Saturday Nov 7 at noon", TUESDAY)[0] == et(7, 12)
    assert rr.parse_rerun_at("Thursday 8:15", TUESDAY)[0] is None                # no AM/PM: unclear
    assert rr.parse_rerun_at("after the report", TUESDAY)[0] is None
    assert rr.parse_rerun_at("", TUESDAY)[1] == "no RERUN_AT was given"


def test_latest_time_is_90_minutes_before_kickoff_on_the_quarter_hour():
    assert rr.latest_rerun(KICKOFF) == et(7, 14, 0)
    assert rr.latest_rerun(datetime(2026, 11, 7, 19, 38, tzinfo=EASTERN)) == et(7, 18, 0)   # 6:08 -> 6:00


def test_a_usable_time_is_kept():
    when, note = rr.choose_rerun_time("Thursday Nov 5, 8:15 PM ET", TUESDAY, KICKOFF)
    assert when == et(5, 20, 15) and note == ""
    assert rr.choose_rerun_time("Wed Nov 4, 12:00 AM", TUESDAY, KICKOFF)[0] == et(4, 0)   # no earliest limit
    assert rr.choose_rerun_time("Sat Nov 7, 2:00 PM", TUESDAY, KICKOFF)[0] == et(7, 14)   # exactly the latest


def test_unusable_times_fall_back_to_thursday_9pm_with_a_note():
    for text in ("", "Thursday 8:10 PM", "Saturday Nov 7, 2:15 PM", "Tuesday Nov 3, 9:00 PM", "soon"):
        when, note = rr.choose_rerun_time(text, TUESDAY, KICKOFF)
        assert when == et(5, 21), text
        assert "default time, Thu Nov 5, 9:00 PM ET" in note, text
    assert "not on :00, :15, :30 or :45" in rr.choose_rerun_time("Thursday 8:10 PM", TUESDAY, KICKOFF)[1]
    assert "later than Sat Nov 7, 2:00 PM ET" in rr.choose_rerun_time("Sat Nov 7, 2:15 PM", TUESDAY, KICKOFF)[1]


def test_default_is_the_latest_time_for_a_thursday_night_game_and_none_when_no_time_is_left():
    thursday_game = datetime(2026, 11, 5, 19, 30, tzinfo=EASTERN)
    assert rr.fallback_time(TUESDAY, thursday_game) == et(5, 18, 0)
    assert rr.fallback_time(et(5, 18, 30), thursday_game) is None
    when, note = rr.choose_rerun_time("", et(5, 18, 30), thursday_game)
    assert when is None and "no time is left" in note


def _deferral(bet="total", game_id="g1"):
    return {"game": "Iowa Hawkeyes at Wisconsin Badgers", "game_id": game_id, "bet_type": bet,
            "reason": "Is QB Brown playing?", "waiting_for": "Big Ten report Thu 8 PM", "pick_if": "If out: Under 40.5"}


def test_schedule_claim_and_finish(tmp_path):
    d1, d2 = _deferral("total"), _deferral("spread")
    scheduled, no_time = rr.schedule_deferrals(
        [d1, d2], {"g1": KICKOFF}, {("g1", "total"): "Thursday Nov 5, 8:15 PM ET", ("g1", "spread"): ""},
        TUESDAY, 10, 2026, tmp_path)
    assert len(scheduled) == 2 and not no_time
    assert d1["rerun_at_text"] == "Thu Nov 5, 8:15 PM ET" and d1["rerun_note"] == ""
    assert d2["rerun_at_text"] == "Thu Nov 5, 9:00 PM ET" and "default time" in d2["rerun_note"]
    assert rr.pending_lines(tmp_path, 10, 2026) == [
        "Thu Nov 5, 8:15 PM ET — Iowa Hawkeyes at Wisconsin Badgers (Total)",
        "Thu Nov 5, 9:00 PM ET — Iowa Hawkeyes at Wisconsin Badgers (Spread)"]

    assert rr.claim_due(tmp_path, et(5, 20, 0)) == ([], [])                 # nothing due yet
    due, missed = rr.claim_due(tmp_path, et(5, 20, 15))
    assert [i["bet_type"] for i in due] == ["total"] and not missed
    assert rr.claim_due(tmp_path, et(5, 20, 16)) == ([], [])                # already running: not taken twice
    rr.finish(tmp_path, due[0], status="done", result="pass")
    assert rr.load_schedule(tmp_path, 10, 2026)[0]["status"] == "done"


def test_a_rerun_the_laptop_slept_through_runs_on_waking_or_passes_after_the_latest_time(tmp_path):
    rr.schedule_deferrals([_deferral()], {"g1": KICKOFF}, {("g1", "total"): "Thursday Nov 5, 8:15 PM ET"},
                          TUESDAY, 10, 2026, tmp_path)
    due, _ = rr.claim_due(tmp_path, et(6, 7, 3))                            # woke Friday morning: runs now
    assert len(due) == 1
    rr.finish(tmp_path, due[0], status="scheduled")                         # (as if it had been put back)
    due, missed = rr.claim_due(tmp_path, et(7, 14, 6))                       # past 90 minutes (+5 grace) before kickoff
    assert not due and missed[0]["status"] == "missed" and missed[0]["result"] == "pass"


def test_a_rerun_due_at_the_latest_slot_runs_when_the_job_starts_a_few_seconds_late(tmp_path):
    """Nov 23, 2026: launchd starts the job seconds after the quarter; the latest slot used to be marked missed."""
    rr.schedule_deferrals([_deferral()], {"g1": KICKOFF}, {("g1", "total"): "Saturday Nov 7, 2:00 PM ET"},
                          TUESDAY, 10, 2026, tmp_path)
    due, missed = rr.claim_due(tmp_path, et(7, 14, 0) + timedelta(seconds=5))
    assert len(due) == 1 and not missed
    # A missing RERUN_AT for a game before Thursday night defaults to the latest slot, which must also run
    thursday = datetime(2026, 11, 5, 19, 30, tzinfo=EASTERN)
    rr.schedule_deferrals([_deferral(game_id="g2")], {"g2": thursday}, {}, TUESDAY, 10, 2026, tmp_path)
    due, missed = rr.claim_due(tmp_path, et(5, 18, 0) + timedelta(seconds=5))
    assert [i["game_id"] for i in due] == ["g2"] and not missed
    assert rr.too_late(et(5, 18, 5), thursday) is False and rr.too_late(et(5, 18, 6), thursday) is True


def test_a_failed_rerun_is_tried_once_more_then_left_undecided(tmp_path):
    rr.schedule_deferrals([_deferral()], {"g1": KICKOFF}, {}, TUESDAY, 10, 2026, tmp_path)
    due, _ = rr.claim_due(tmp_path, et(5, 21))
    assert rr.release_failed(tmp_path, due[0], "usage limit", et(5, 21, 20)) is True
    due, _ = rr.claim_due(tmp_path, et(5, 21, 30))
    assert rr.release_failed(tmp_path, due[0], "usage limit", et(5, 21, 50)) is False
    assert rr.load_schedule(tmp_path, 10, 2026)[0]["status"] == "failed"


def test_an_interrupted_run_is_taken_again_after_three_hours(tmp_path):
    rr.schedule_deferrals([_deferral()], {"g1": KICKOFF}, {}, TUESDAY, 10, 2026, tmp_path)
    assert len(rr.claim_due(tmp_path, et(5, 21))[0]) == 1
    assert rr.claim_due(tmp_path, et(5, 22))[0] == []
    assert len(rr.claim_due(tmp_path, et(5, 21) + timedelta(hours=3, minutes=1))[0]) == 1


def test_rerun_lines_are_read_from_deferral_blocks():
    text = ("analysis\n---\nGAME: A at B\nBET_TYPE: Total\nDEFER: QB?\nWAITING_FOR: report\n"
            "**RERUN_AT:** Thursday Nov 5, 8:15 PM ET\nPICK_IF: Under\n---\nGAME: A at B\nBET_TYPE: spread\n"
            "DEFER: wind\nPICK_IF: x\n---\nGAME: A at B\nBET_TYPE: moneyline\nPASS: no value\n---\n")
    assert rr.rerun_lines(text) == {"total": "Thursday Nov 5, 8:15 PM ET", "spread": ""}


def test_an_error_after_an_item_was_decided_leaves_it_decided(tmp_path):
    """Nov 23, 2026: a late error in the batch used to put already-decided items back on the schedule."""
    rr.schedule_deferrals([_deferral("total"), _deferral("spread")], {"g1": KICKOFF}, {}, TUESDAY, 10, 2026, tmp_path)
    due, _ = rr.claim_due(tmp_path, et(5, 21))
    rr.finish(tmp_path, due[0], status="done", result="pass")              # decided before the error
    again = [rr.release_failed(tmp_path, item, "late error", et(5, 21, 10)) for item in due]
    assert again == [False, True]
    statuses = {i["bet_type"]: i["status"] for i in rr.load_schedule(tmp_path, 10, 2026)}
    assert statuses == {due[0]["bet_type"]: "done", due[1]["bet_type"]: "scheduled"}
