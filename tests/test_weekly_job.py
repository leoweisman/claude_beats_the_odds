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
        assert "Alabama at LSU" in problems[0]

    def test_no_flags(self):
        assert parse_flags("Nothing stood out this week.", GAMES) == ([], [])


def test_scan_prompt_has_ratings_and_their_update_note():
    prompt = build_scan_prompt(GAMES, 5, 2026, RANKINGS, RATINGS, CONFIG)
    assert "### Auburn Tigers at #2 Georgia Bulldogs" in prompt
    assert "Ratings-implied spread: Georgia Bulldogs -21.3" in prompt
    assert "Georgia Tech Yellow Jackets has no SP+ rating" in prompt
    assert "FLAG: [Away Team] at [Home Team]" in prompt


# ─── The whole job, with everything external replaced ────────────────


class FakeOddsClient:
    last_snapshot_path = "data/odds_snapshots/fake.json"

    def __init__(self, games=GAMES, error=None):
        self.games, self.error = games, error

    def fetch_odds(self, sport):
        if self.error:
            raise RuntimeError(self.error)
        return self.games


def scan_run(text=SCAN_TEXT, ok=True, error=""):
    return ClaudeRun(ok=ok, text=text, error=error, searches=12, fetches=20, num_turns=40, cost_usd=1.5)


def dive_result(game, picks=(), passes=(), rejected=(), searches=9):
    run = ClaudeRun(ok=True, text="x", searches=searches, fetches=12, num_turns=22, cost_usd=0.8)
    return DeepDiveResult(game=game, run=run, picks=list(picks), passes=list(passes), rejected=list(rejected))


@pytest.fixture
def job(tmp_path):
    """Run the weekly job with rankings, ratings, ESPN, and Claude replaced."""
    def run(scan=None, dives=None, client=None, ratings=RATINGS, rankings_fresh=True, **kw):
        dives = dives if dives is not None else [
            dive_result(GAMES[0], picks=[make_pick(game_id="evt_auburn_georgia")],
                        passes=[{"game": "Auburn Tigers at Georgia Bulldogs", "bet_type": "total", "reason": "Fair."}]),
            dive_result(GAMES[1], rejected=["Georgia Tech at Clemson (spread): FanDuel is offering X, not Y"]),
        ]
        status = RankingsStatus(rankings_fresh, 2, "2026-09-27T07:00Z",
                                "Rankings updated." if rankings_fresh else "WARNING: rankings could not be updated. Using the previous rankings from 2026-09-20.")
        with patch("src.weekly_job.update_rankings", return_value=status), \
             patch("src.weekly_job.load_rankings", return_value=RANKINGS), \
             patch("src.weekly_job.load_ratings", return_value=ratings), \
             patch("src.weekly_job.run_schedule_check", return_value=([], "")), \
             patch("src.weekly_job.run_claude", return_value=scan or scan_run()) as scan_mock, \
             patch("src.weekly_job.run_deep_dive", side_effect=list(dives)) as dive_mock:
            report = run_weekly_job(CONFIG, client or FakeOddsClient(), now=THURSDAY_8PM,
                                    db_path=tmp_path / "t.db", picks_dir=tmp_path / "picks",
                                    save_dir=tmp_path / "dd", **kw)
        return report, scan_mock, dive_mock

    run.tmp = tmp_path
    return run


def test_full_run_logs_picks_and_records_the_session(job):
    report, _, dive_mock = job()

    assert (report.week, report.season) == (5, 2026)
    assert report.games_in_scope == 2
    assert report.flagged == ["Auburn Tigers at Georgia Bulldogs", "Georgia Tech Yellow Jackets at Clemson Tigers"]
    assert len(report.logged) == 1
    assert len(get_picks(db_path=job.tmp / "t.db")) == 1          # logged without confirmation
    assert dive_mock.call_count == 2
    assert dive_mock.call_args_list[0].kwargs["pull_timing"] == "standard"

    session = get_latest_session("ncaaf", 5, 2026, picks_dir=job.tmp / "picks")
    assert len(session["passes"]) == 1
    assert "FanDuel is offering X, not Y" in session["rejected"][0]       # rejections reach the email
    titles = [title for title, _ in session["sections"]]
    assert titles == ["Research done", "Ranked teams this week"]


def test_ratings_update_date_is_in_the_email_notes(job):
    ratings = Ratings(available=True, teams=RATINGS.teams,
                      page_updated=datetime(2026, 9, 30, 12, tzinfo=timezone.utc))
    report, _, _ = job(ratings=ratings)
    assert any("page last updated Wed Sep 30, 2026" in note for note in report.notes)


def test_run_without_ratings_says_so_and_carries_on(job):
    no_ratings = Ratings(available=False, message="WARNING: SP+ ratings could not be read (ValueError: layout). This run used no power ratings.")
    report, scan_mock, dive_mock = job(ratings=no_ratings)
    assert any("used no power ratings" in note for note in report.notes)
    assert "Ratings-implied spread" not in scan_mock.call_args.args[0]
    assert dive_mock.call_args_list[0].kwargs["ratings"] is None
    assert len(report.logged) == 1


def test_stale_rankings_are_noted(job):
    report, _, _ = job(rankings_fresh=False)
    assert any("Using the previous rankings" in note for note in report.notes)


def test_deep_dive_with_no_research_is_flagged_in_the_email(job):
    lazy = dive_result(GAMES[0], searches=0,
                       rejected=["Auburn Tigers at Georgia Bulldogs: deep dive did NO web research (0 searches, 0 page fetches) in 2 attempts, so its picks were discarded."])
    lazy.run.fetches = 0
    report, _, _ = job(dives=[lazy, dive_result(GAMES[1])])
    research = dict(report.sections)["Research done"]
    assert any("Auburn Tigers at Georgia Bulldogs" in line and "NO WEB RESEARCH, picks discarded" in line
               for line in research)
    assert any("did NO web research" in message for message in report.rejected)
    assert report.logged == []


def test_later_deep_dives_are_told_about_earlier_picks(job):
    _, _, dive_mock = job()
    first, second = dive_mock.call_args_list
    assert "Picks already made this week" not in first.kwargs["extra_note"]
    assert "1 pick(s) totalling 1 units" in second.kwargs["extra_note"]
    assert "Why the scan flagged this game: Total looks low." in second.kwargs["extra_note"]


def test_games_already_kicked_off_are_not_scanned(job):
    after_first_kickoff = datetime(2026, 10, 3, 20, 0, tzinfo=timezone.utc)   # Auburn-Georgia started 19:30
    with patch("src.weekly_job.update_rankings", return_value=RankingsStatus(True, 2, "", "ok")), \
         patch("src.weekly_job.load_rankings", return_value=RANKINGS), \
         patch("src.weekly_job.load_ratings", return_value=RATINGS), \
         patch("src.weekly_job.run_schedule_check", return_value=([], "")), \
         patch("src.weekly_job.run_claude", return_value=scan_run()) as scan_mock, \
         patch("src.weekly_job.run_deep_dive", side_effect=[dive_result(GAMES[1])]) as dive_mock:
        report = run_weekly_job(CONFIG, FakeOddsClient(), now=after_first_kickoff,
                                db_path=job.tmp / "t.db", picks_dir=job.tmp / "picks", save_dir=job.tmp / "dd")
    assert report.games_in_scope == 1
    assert "Auburn Tigers at" not in scan_mock.call_args.args[0]
    # The scan text still flags the started game, but it isn't in scope so it's reported, not analyzed
    assert dive_mock.call_count == 1
    assert any("doesn't match one in-scope game" in message for message in report.rejected)


def test_deep_dive_cap_is_respected_and_noted(job):
    report, _, dive_mock = job(dives=[dive_result(GAMES[0])], max_deep_dives=1)
    assert dive_mock.call_count == 1
    assert any("only the first 1 were deep-dived" in note for note in report.notes)
    assert any("flagged 2 for deep dives" in note for note in report.notes)


class TestFailures:
    def test_odds_failure_stops_the_job(self, job):
        with pytest.raises(WeeklyJobError, match="odds pull failed"):
            job(client=FakeOddsClient(error="The-Odds-API returned HTTP 401"))

    def test_scan_failure_stops_the_job(self, job):
        with pytest.raises(WeeklyJobError, match="scan failed.*turn limit"):
            job(scan=scan_run(ok=False, error="Claude hit the turn limit before finishing its analysis"))

    def test_scan_output_that_cannot_be_parsed_stops_the_job(self, job):
        with pytest.raises(WeeklyJobError, match="no FLAG blocks"):
            job(scan=scan_run(text="I liked a few games but forgot the format."))

    def test_no_games_in_scope_is_not_an_error(self, job):
        report, scan_mock, _ = job(client=FakeOddsClient(games=[]))
        assert report.games_in_scope == 0
        assert scan_mock.call_count == 0
        assert any("no analysis was run" in note for note in report.notes)
