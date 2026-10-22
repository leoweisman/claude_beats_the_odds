"""
Tests for the weekly job. Claude, ESPN, the ratings page, and the odds
API are all replaced — nothing here uses the network or starts Claude.
"""

from datetime import datetime, timezone
from unittest.mock import patch

import pytest

from src.claude_runner import ClaudeRun
from src.deep_dive import DeepDiveResult
from src.pick_logger import get_latest_session, get_picks
from src.rankings import RankingsStatus
from src.ratings import Ratings, TeamRating
from src.weekly_job import (
    WeeklyJobError,
    build_scan_prompt,
    current_week,
    parse_flags,
    run_weekly_job,
)
from tests.test_game_filter import ranked
from tests.test_pick_logger import make_pick
from tests.test_pick_parser import GAMES   # Auburn @ Georgia (19:30Z), Georgia Tech @ Clemson (23:00Z), Oct 3

CONFIG = {
    "season": {"year": 2026, "week_0_start": "2026-08-29"},
    "analysis": {"min_deep_dives": 3, "max_deep_dives": 8},
}
THURSDAY_8PM = datetime(2026, 10, 2, 0, 0, tzinfo=timezone.utc)   # Thu Oct 1, 8:00 PM Eastern
RANKINGS = [ranked(2, "Georgia", "Bulldogs"), ranked(9, "Clemson", "Tigers")]
RATINGS = Ratings(available=True, teams={
    "Georgia Bulldogs": TeamRating("Georgia", 1, 30.2, 41.6, 1, 11.8, 1),
    "Auburn Tigers": TeamRating("Auburn", 31, 11.4, 28.7, 53, 17.5, 16),
})

SCAN_TEXT = """Assessment of each game...

---
FLAG: Auburn Tigers at Georgia Bulldogs
WHY: Line looks two points too high against the ratings.
---

---
FLAG: Georgia Tech Yellow Jackets at Clemson Tigers
WHY: Total looks low.
---
"""


class TestCurrentWeek:
    @pytest.mark.parametrize("now,expected", [
        (datetime(2026, 8, 27, 12, tzinfo=timezone.utc), 0),    # Thursday before the Aug 29 games
        (datetime(2026, 9, 3, 12, tzinfo=timezone.utc), 1),
        (datetime(2026, 10, 1, 12, tzinfo=timezone.utc), 5),    # Thursday before Oct 3
        (datetime(2026, 10, 3, 12, tzinfo=timezone.utc), 5),    # the Saturday itself
        (datetime(2026, 10, 5, 12, tzinfo=timezone.utc), 6),    # Monday: next week
        (datetime(2026, 10, 2, 0, 0, tzinfo=timezone.utc), 5),  # Thursday 8 PM Eastern (already Friday in UTC)
        (datetime(2026, 10, 4, 3, 0, tzinfo=timezone.utc), 5),  # Saturday 11 PM Eastern (already Sunday in UTC)
    ])
    def test_week_number(self, now, expected):
        assert current_week(CONFIG, now) == expected

    def test_unreadable_config_date_is_explained(self):
        with pytest.raises(WeeklyJobError, match="week_0_start"):
            current_week({"season": {"week_0_start": "late August"}}, THURSDAY_8PM)


class TestParseFlags:
    def test_flags_are_matched_to_games_in_order(self):
        flagged, problems = parse_flags(SCAN_TEXT, GAMES)
        assert [g["id"] for g, _ in flagged] == ["evt_auburn_georgia", "evt_gt_clemson"]
        assert flagged[0][1] == "Line looks two points too high against the ratings."
        assert problems == []

    def test_short_names_work_and_duplicates_are_dropped(self):
        text = "FLAG: Auburn at Georgia\nWHY: a\n\nFLAG: Auburn Tigers at Georgia Bulldogs\nWHY: b\n"
        flagged, _ = parse_flags(text, GAMES)
        assert len(flagged) == 1

    def test_ranking_numbers_copied_from_the_headings_are_ignored(self):
        """Found in the launchd rehearsal: the scan wrote '#5 Ohio State Buckeyes at #14 Iowa Hawkeyes'."""
        text = (
            "FLAG: Auburn Tigers at #2 Georgia Bulldogs\nWHY: a\n\n"
            "FLAG: #12 Georgia Tech Yellow Jackets at #9 CFP Clemson Tigers\nWHY: b\n"
        )
        flagged, problems = parse_flags(text, GAMES)
        assert [g["id"] for g, _ in flagged] == ["evt_auburn_georgia", "evt_gt_clemson"]
        assert problems == []

    def test_flag_for_a_game_not_in_scope_is_reported(self):
        flagged, problems = parse_flags("FLAG: Alabama at LSU\nWHY: x\n", GAMES)
        assert flagged == []
        assert problems == ["'Alabama at LSU' — no single in-scope game matches this name."]

    def test_no_flags(self):
        assert parse_flags("Nothing stood out this week.", GAMES) == ([], [])


def test_scan_prompt_has_ratings_and_their_update_note():
    prompt = build_scan_prompt(GAMES, 5, 2026, RANKINGS, RATINGS, CONFIG)
    assert "### Auburn Tigers at #2 Georgia Bulldogs" in prompt
    assert "Ratings-implied spread: Georgia Bulldogs -21.3" in prompt
    assert "Georgia Tech Yellow Jackets has no SP+ rating" in prompt
    assert "FLAG: [Away Team] at [Home Team]" in prompt


# ─── The whole job, with everything external replaced ────────────────

import threading
import time


def _game(game_id, away, home, kickoff):
    """A game with no odds attached — enough for the filter, scan prompt, and fake deep dives."""
    return {"id": game_id, "commence_time": kickoff, "home_team": home, "away_team": away, "bookmakers": []}


# Four in-scope games (each involves a ranked team), in kickoff order
FOUR_GAMES = [
    _game("g1", "Auburn Tigers", "Georgia Bulldogs", "2026-10-03T16:00:00Z"),
    _game("g2", "Georgia Tech Yellow Jackets", "Clemson Tigers", "2026-10-03T19:30:00Z"),
    _game("g3", "Vanderbilt Commodores", "Alabama Crimson Tide", "2026-10-03T23:00:00Z"),
    _game("g4", "Florida Gators", "Texas Longhorns", "2026-10-04T00:00:00Z"),
]
FOUR_RANKINGS = RANKINGS + [ranked(7, "Alabama", "Crimson Tide"), ranked(1, "Texas", "Longhorns")]

# The scan flags games 1 and 3 (one written with ranking numbers), plus one that isn't in scope
SCAN_FOUR = """
---
FLAG: Auburn Tigers at #2 Georgia Bulldogs
WHY: Line looks two points too high.
---
---
FLAG: Vanderbilt Commodores at Alabama Crimson Tide
WHY: Total looks low.
---
---
FLAG: Oregon Ducks at UCLA Bruins
WHY: Not actually in scope.
---
"""


class FakeOddsClient:
    last_snapshot_path = "data/odds_snapshots/fake.json"

    def __init__(self, games=FOUR_GAMES, error=None):
        self.games, self.error = games, error

    def fetch_odds(self, sport):
        if self.error:
            raise RuntimeError(self.error)
        return self.games


def scan_run(text=SCAN_FOUR, ok=True, error=""):
    return ClaudeRun(ok=ok, text=text, error=error, searches=12, fetches=20, num_turns=40, cost_usd=1.5)


class FakeDives:
    """Stands in for run_deep_dive: records each call and how many ran at once."""

    def __init__(self, picks_for=("g1", "g4"), lazy=(), delay=0.05):
        self.picks_for, self.lazy, self.delay = set(picks_for), set(lazy), delay
        self.calls, self.running, self.max_running = [], 0, 0
        self.lock = threading.Lock()

    def __call__(self, game, week, season, **kw):
        with self.lock:
            self.calls.append({"id": game["id"], **kw})
            self.running += 1
            self.max_running = max(self.max_running, self.running)
        time.sleep(self.delay)
        with self.lock:
            self.running -= 1

        flag = kw.get("scan_flagged")
        label = f"{game['away_team']} at {game['home_team']}"
        if game["id"] in self.lazy:
            run = ClaudeRun(ok=True, text="x", searches=0, fetches=0, num_turns=3, cost_usd=0.1)
            return DeepDiveResult(game=game, run=run, scan_flagged=flag, attempts=2, rejected=[
                f"{label}: deep dive did NO web research (0 searches, 0 page fetches) in 2 attempts, "
                f"so its picks were discarded."])
        run = ClaudeRun(ok=True, text="x", searches=9, fetches=12, num_turns=22, cost_usd=0.8)
        picks = [make_pick(game_id=game["id"], home_team=game["home_team"], away_team=game["away_team"],
                           scan_flagged=flag)] if game["id"] in self.picks_for else []
        passes = [{"game": label, "bet_type": "total", "reason": "Fair.", "scan_flagged": flag}]
        return DeepDiveResult(game=game, run=run, picks=picks, passes=passes, scan_flagged=flag)

    def ids(self):
        return [call["id"] for call in self.calls]


@pytest.fixture
def job(tmp_path):
    """Run the weekly job with rankings, ratings, ESPN, and Claude replaced."""
    def run(scan=None, dives=None, client=None, ratings=RATINGS, rankings_fresh=True, now=THURSDAY_8PM,
            espn=(), espn_warning="", rankings_message=None, **kw):
        espn = list(espn) if espn is not None else None
        dives = dives or FakeDives()
        status = RankingsStatus(rankings_fresh, 4, "2026-09-27T07:00Z",
                                "Ranked teams are from the AP Top 25 (AP Poll Week 5, dated 2026-09-27)." if rankings_fresh else
                                "WARNING: rankings could not be updated. Using the previous rankings from 2026-09-20.")
        if rankings_message:
            status.message = rankings_message
        with patch("src.weekly_job.update_rankings", return_value=status), \
             patch("src.weekly_job.load_rankings", return_value=FOUR_RANKINGS), \
             patch("src.weekly_job.load_ratings", return_value=ratings), \
             patch("src.weekly_job.run_schedule_check", return_value=([], "")), \
             patch("src.weekly_job.load_espn_games", return_value=(espn, espn_warning)), \
             patch("src.weekly_job.load_rankings_file",
                   return_value={"teams": FOUR_RANKINGS, "poll": "AP", "as_of": "2026-09-27T07:00Z"}), \
             patch("src.weekly_job.run_claude", return_value=scan or scan_run()) as scan_mock, \
             patch("src.weekly_job.run_deep_dive", side_effect=dives):
            report = run_weekly_job(CONFIG, client or FakeOddsClient(), now=now,
                                    db_path=tmp_path / "t.db", picks_dir=tmp_path / "picks",
                                    save_dir=tmp_path / "dd", **kw)
        return report, scan_mock, dives

    run.tmp = tmp_path
    return run


class TestEveryGameGetsADeepDive:
    def test_all_in_scope_games_are_deep_dived_not_just_flagged_ones(self, job):
        report, _, dives = job()
        assert report.games_in_scope == 4
        assert sorted(dives.ids()) == ["g1", "g2", "g3", "g4"]
        assert len(report.deep_dived) == 4
        assert report.flagged == ["Auburn Tigers at Georgia Bulldogs", "Vanderbilt Commodores at Alabama Crimson Tide"]

    def test_picks_are_logged_without_confirmation(self, job):
        report, _, _ = job()
        assert len(report.logged) == 2
        assert len(get_picks(db_path=job.tmp / "t.db")) == 2

    def test_scan_runs_at_pinned_medium_effort(self, job):
        # Pinned so the operator's own /effort default can't change the Control's scan
        _, scan_mock, _ = job()
        assert scan_mock.call_args.kwargs["effort"] == "medium"

    def test_scan_failure_does_not_stop_the_deep_dives(self, job):
        report, _, dives = job(scan=scan_run(ok=False, error="Claude hit the turn limit before finishing its analysis"))
        assert len(dives.calls) == 4
        assert report.scan_ok is False
        assert {call["scan_flagged"] for call in dives.calls} == {None}
        assert any("the scan failed" in note and "turn limit" in note for note in report.notes)
        assert len(report.logged) == 2

    def test_unreadable_scan_output_leaves_labels_blank(self, job):
        report, _, dives = job(scan=scan_run(text="I liked a few games but forgot the format."))
        assert {call["scan_flagged"] for call in dives.calls} == {None}
        assert any("no readable FLAG blocks" in note for note in report.notes)


class TestScanLabel:
    def test_each_deep_dive_gets_the_right_label(self, job):
        _, _, dives = job()
        assert {call["id"]: call["scan_flagged"] for call in dives.calls} == {
            "g1": True, "g2": False, "g3": True, "g4": False}

    def test_label_is_stored_on_picks_passes_and_the_game_list(self, job):
        report, _, _ = job()
        stored = {p.game_id: p.scan_flagged for p in get_picks(db_path=job.tmp / "t.db")}
        assert stored == {"g1": True, "g4": False}

        session = get_latest_session("ncaaf", 5, 2026, picks_dir=job.tmp / "picks")
        assert {g["game_id"]: (g["scan_flagged"], g["picks"]) for g in session["games"]} == {
            "g1": (True, 1), "g2": (False, 0), "g3": (True, 0), "g4": (False, 1)}
        assert sorted(p["scan_flagged"] for p in session["passes"]) == [False, False, True, True]

    def test_deep_dives_are_not_told_why_the_scan_flagged_a_game(self, job):
        _, _, dives = job()
        assert all("extra_note" not in call for call in dives.calls)


class TestUnmatchedFlags:
    def test_unmatched_flags_get_their_own_section_and_are_not_rejections(self, job):
        report, _, _ = job()
        assert report.unmatched_flags == ["'Oregon Ducks at UCLA Bruins' — no single in-scope game matches this name."]
        assert report.rejected == []                       # so the subject line has no "(N rejected)"
        sections = dict(report.sections)
        assert sections["Scan flags that matched no in-scope game"][1].startswith("'Oregon Ducks at UCLA Bruins'")

        session = get_latest_session("ncaaf", 5, 2026, picks_dir=job.tmp / "picks")
        assert session["rejected"] == []

    def test_no_unmatched_section_when_every_flag_matched(self, job):
        clean = SCAN_FOUR.replace("FLAG: Oregon Ducks at UCLA Bruins", "NOTE: nothing")
        report, _, _ = job(scan=scan_run(text=clean))
        assert report.unmatched_flags == []
        assert "Scan flags that matched no in-scope game" not in dict(report.sections)

    def test_sections_are_in_reading_order(self, job):
        report, _, _ = job()
        assert [title for title, _ in report.sections] == [
            "Scan flags that matched no in-scope game", "Games the scan flagged",
            "Deep dives and research", "Ranked teams this week"]


class TestBatchesAndCap:
    def test_deep_dives_run_in_batches_of_four_by_default(self, job):
        six = FOUR_GAMES + [
            _game("g5", "UCF Knights", "Georgia Bulldogs", "2026-10-04T01:00:00Z"),
            _game("g6", "Rice Owls", "Texas Longhorns", "2026-10-04T02:00:00Z"),
        ]
        _, _, dives = job(client=FakeOddsClient(games=six))
        assert len(dives.calls) == 6
        assert dives.max_running == 4          # never more than four at once

    def test_batch_size_can_be_changed(self, job):
        _, _, dives = job(batch_size=2)
        assert dives.max_running == 2

    def test_no_deep_dive_is_told_about_other_picks(self, job):
        """Every game is judged independently, whichever batch it lands in."""
        _, _, dives = job(batch_size=2)     # batch 1 produces a pick before batch 2 starts
        assert all("extra_note" not in call for call in dives.calls)

    def test_default_cap_is_25(self, job):
        thirty = [_game(f"g{i}", f"Team {i}", "Georgia Bulldogs", f"2026-10-03T{10 + i // 3:02d}:{i % 3 * 20:02d}:00Z")
                  for i in range(30)]
        report, _, dives = job(client=FakeOddsClient(games=thirty), dives=FakeDives(picks_for=(), delay=0))
        assert len(dives.calls) == 25
        assert any("safety cap is 25" in note and "Team 29 at Georgia Bulldogs" in note for note in report.notes)

    def test_cap_takes_the_earliest_kickoffs(self, job):
        report, _, dives = job(max_deep_dives=2)
        assert sorted(dives.ids()) == ["g1", "g2"]
        assert any("safety cap is 2" in note for note in report.notes)


class TestNotesAndFlags:
    def test_ratings_update_date_is_in_the_email_notes(self, job):
        ratings = Ratings(available=True, teams=RATINGS.teams,
                          page_updated=datetime(2026, 9, 30, 12, tzinfo=timezone.utc))
        report, _, _ = job(ratings=ratings)
        assert any("page last updated Wed Sep 30, 2026" in note for note in report.notes)

    def test_run_without_ratings_says_so_and_carries_on(self, job):
        no_ratings = Ratings(available=False, message="WARNING: SP+ ratings could not be read (ValueError: layout). This run used no power ratings.")
        report, scan_mock, dives = job(ratings=no_ratings)
        assert any("used no power ratings" in note for note in report.notes)
        assert "Ratings-implied spread" not in scan_mock.call_args.args[0]
        assert all(call["ratings"] is None for call in dives.calls)
        assert len(report.logged) == 2

    def test_stale_rankings_are_noted(self, job):
        report, _, _ = job(rankings_fresh=False)
        assert any("Using the previous rankings" in note for note in report.notes)

    def test_the_email_always_says_which_poll_set_the_scope(self, job):
        report, _, _ = job()
        assert report.notes[0] == "Ranked teams are from the AP Top 25 (AP Poll Week 5, dated 2026-09-27)."

    def test_deep_dive_with_no_research_is_flagged_in_the_email(self, job):
        report, _, _ = job(dives=FakeDives(lazy=("g1",)))
        research = dict(report.sections)["Deep dives and research"]
        line = next(l for l in research if l.startswith("Auburn Tigers at Georgia Bulldogs"))
        assert "[scan-flagged]" in line and "NO WEB RESEARCH, picks discarded" in line
        assert any("did NO web research" in message for message in report.rejected)

    def test_research_section_shows_each_games_label(self, job):
        report, _, _ = job()
        research = dict(report.sections)["Deep dives and research"]
        assert any(l.startswith("Georgia Tech Yellow Jackets at Clemson Tigers [not flagged]") for l in research)
        assert any(l.startswith("Vanderbilt Commodores at Alabama Crimson Tide [scan-flagged]") for l in research)

    def test_games_already_kicked_off_get_no_deep_dive(self, job):
        after_first_kickoff = datetime(2026, 10, 3, 17, 0, tzinfo=timezone.utc)   # g1 started 16:00
        report, scan_mock, dives = job(now=after_first_kickoff)
        assert report.games_in_scope == 3
        assert "g1" not in dives.ids()
        assert "Auburn Tigers at" not in scan_mock.call_args.args[0]


class TestFailures:
    def test_odds_failure_stops_the_job(self, job):
        with pytest.raises(WeeklyJobError, match="odds pull failed"):
            job(client=FakeOddsClient(error="The-Odds-API returned HTTP 401"))

    def test_no_games_in_scope_is_not_an_error(self, job):
        report, scan_mock, dives = job(client=FakeOddsClient(games=[]))
        assert report.games_in_scope == 0
        assert scan_mock.call_count == 0 and dives.calls == []
        assert any("no analysis was run" in note for note in report.notes)


class TestAnalyzedGamesRecorded:
    """Every deep-dived game's context goes into the analyzed-games table, passes included."""

    ESPN = [{
        "home": {"name": "Georgia Bulldogs", "location": "Georgia", "mascot": "Bulldogs", "conference_id": "8"},
        "away": {"name": "Auburn Tigers", "location": "Auburn", "mascot": "Tigers", "conference_id": "8"},
        "kickoff": None, "neutral_site": False, "conference_game": True,
    }]

    def test_one_record_per_deep_dived_game(self, job):
        from src.game_log import get_analyzed_games
        report, _, _ = job(espn=self.ESPN)
        stored = get_analyzed_games(db_path=job.tmp / "t.db")
        assert sorted(g.game_id for g in stored) == ["g1", "g2", "g3", "g4"]
        georgia = next(g for g in stored if g.game_id == "g1")
        assert (georgia.home_rank, georgia.poll) == (2, "AP")
        assert (georgia.home_conference, georgia.home_tier, georgia.conference_game) == ("SEC", "Power 4", True)
        assert georgia.scan_flagged is True
        assert georgia.prompt_version.startswith("cfb-deep-dive-")
        assert georgia.total_decision == "pass"
        assert georgia.fair_home_spread is None     # the fake deep dives give no fair line

    def test_failed_or_no_research_deep_dives_are_not_recorded(self, job):
        from src.game_log import get_analyzed_games
        job(dives=FakeDives(lazy={"g2"}))
        assert "g2" not in {g.game_id for g in get_analyzed_games(db_path=job.tmp / "t.db")}

    def test_fair_line_is_recorded_and_shown_and_problems_noted(self, job):
        from src.game_log import get_analyzed_games
        from src.pick_parser import FairLine

        class WithFairLines(FakeDives):
            def __call__(self, game, *args, **kw):
                result = super().__call__(game, *args, **kw)
                if game["id"] == "g1":
                    result.fair_line = FairLine(home_spread=-8.5, total=46.5, home_win_pct=74.0)
                else:
                    result.notes.append(f"{result.label}: no FAIR_LINE block, so no fair line was recorded.")
                return result

        report, _, _ = job(dives=WithFairLines())
        georgia = next(g for g in get_analyzed_games(db_path=job.tmp / "t.db") if g.game_id == "g1")
        assert (georgia.fair_home_spread, georgia.fair_total, georgia.fair_home_win_pct) == (-8.5, 46.5, 74.0)
        sections = dict(report.sections)
        from src.game_context import game_heading, game_numbers
        assert game_heading(georgia) == "Auburn Tigers at #2 Georgia Bulldogs"
        line = game_numbers(georgia)
        assert "Fair line: Georgia Bulldogs -8.5, total 46.5, Georgia Bulldogs 74% to win" in line
        assert line.endswith("SP+: Georgia Bulldogs -21.3")
        assert len(sections["Fair line notes"]) == 3

    def test_espn_down_is_noted_and_the_run_carries_on(self, job):
        report, _, _ = job(espn=None, espn_warning="WARNING: ESPN's schedule could not be read (Timeout).")
        assert any("conference and neutral-site details are blank" in n for n in report.notes)
        assert len(report.analyzed) == 4 and report.analyzed[0].home_conference == ""


class TestDeferralsInTheWeeklyRun:
    def test_deep_dives_may_defer_and_deferrals_are_recorded(self, job):
        from src.game_log import get_analyzed_games
        from src.pick_logger import get_latest_session

        class Defers(FakeDives):
            def __call__(self, game, *args, **kw):
                assert kw.get("allow_defer") is True        # only the main run may defer
                result = super().__call__(game, *args, **kw)
                if game["id"] == "g2":
                    result.deferrals = [{"game": result.label, "game_id": "g2", "bet_type": "spread",
                                         "reason": "QB status", "waiting_for": "Wednesday report",
                                         "pick_if": "If out: Georgia Tech +7.5", "scan_flagged": result.scan_flagged}]
                return result

        report, _, _ = job(dives=Defers())
        assert len(report.deferrals) == 1
        session = get_latest_session("ncaaf", report.week, 2026, job.tmp / "picks", stage="main")
        assert session["deferrals"][0]["game_id"] == "g2" and session["stage"] == "main"
        clemson = next(g for g in get_analyzed_games(db_path=job.tmp / "t.db") if g.game_id == "g2")
        assert clemson.spread_decision == "defer"
        assert any("1 decision(s) deferred to Thursday" in n for n in report.notes)

    def test_poll_age_warning_gets_its_own_note_at_the_top(self, job):
        message = ("Ranked teams are from the AP Top 25 (x). WARNING: the AP poll in use is dated "
                   "2026-09-27 (9 days ago), so this week's may not be out yet.")
        report, _, _ = job(rankings_message=message)
        assert "Ranked teams are from the AP Top 25 (x)." in report.notes
        assert any(n.startswith("WARNING: the AP poll in use is dated 2026-09-27") for n in report.notes)


def test_deep_dives_run_at_the_configured_effort(job):
    report, _, dives = job()
    assert {c["effort"] for c in dives.calls} == {"xhigh"}


def test_analyzed_games_record_effort_and_version(job):
    from src.game_log import get_analyzed_games
    from src.claude_runner import ClaudeRun

    class Versioned(FakeDives):
        def __call__(self, game, *args, **kw):
            result = super().__call__(game, *args, **kw)
            result.run.effort, result.run.claude_code_version = kw["effort"], "2.1.288"
            return result

    job(dives=Versioned())
    stored = get_analyzed_games(db_path=job.tmp / "t.db")
    assert {(g.effort_level, g.claude_code_version) for g in stored} == {("xhigh", "2.1.288")}


class TestRetry:
    """After a failure, only games with no completed deep dive are analyzed again."""

    def test_retry_skips_done_games_skips_the_scan_and_keeps_the_first_runs_record(self, job):
        first, _, _ = job(dives=FakeDives(lazy=("g3",)))           # g3 failed its research check: no record
        done = {g.game_id for g in first.analyzed}
        assert done == {"g1", "g2", "g4"}
        report, scan_mock, dives = job(skip_game_ids=done)
        scan_mock.assert_not_called()
        assert dives.ids() == ["g3"]
        assert dives.calls[0]["scan_flagged"] is None
        session = get_latest_session("ncaaf", 5, 2026, job.tmp / "picks", stage="main")
        assert {g["game_id"] for g in session["games"]} == {"g1", "g2", "g3", "g4"}
        assert "Retry run" in report.notes[0]
