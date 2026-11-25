"""
Tests for the results job: grading from the scores feed, closing lines,
flags, and when the post-mortem email goes out.

The odds API is replaced by a fake — no network, no credits. Every test
uses a temporary database.
"""

import json
from datetime import datetime, timedelta, timezone

import pytest
import requests

from src.odds_client import OddsAPIError
from src.pick_logger import get_picks, log_pick, update_pick_post_mortem
from src.results_job import (
    apply_grade,
    build_flags,
    find_picks_for_team,
    mark_post_mortem_sent,
    post_mortem_sent,
    run_results_job,
    scan_split,
    summarize,
)
from tests.test_grading import FIVE_BOOK_SPREADS, alternate_game, closing_game
from tests.test_pick_logger import make_pick

CONFIG = {"odds_api": {"bookmakers": ["fanduel", "draftkings", "betmgm", "williamhill_us", "fanatics"]}}
# Closing-odds requests name our books plus Pinnacle, the closing benchmark
WITH_PINNACLE = sorted(CONFIG["odds_api"]["bookmakers"] + ["pinnacle"])

KICKOFF = datetime(2026, 10, 3, 19, 30, tzinfo=timezone.utc)        # Saturday 3:30 PM ET
FRIDAY_NIGHT = datetime(2026, 10, 3, 3, 0, tzinfo=timezone.utc)      # before kickoff
SATURDAY_NIGHT = datetime(2026, 10, 4, 3, 0, tzinfo=timezone.utc)
SUNDAY_NIGHT = datetime(2026, 10, 5, 3, 0, tzinfo=timezone.utc)

IOWA = dict(game_id="evt_iowa", home_team="Iowa Hawkeyes", away_team="Ohio State Buckeyes",
            selection="Iowa Hawkeyes +14.5", selection_side="home", line=14.5,
            bookmaker="DraftKings", bookmaker_key="draftkings", unit_size=0.5)


def final_score(game_id, home, away, home_score, away_score, completed=True):
    return {"id": game_id, "home_team": home, "away_team": away, "completed": completed,
            "scores": [{"name": home, "score": str(home_score)}, {"name": away, "score": str(away_score)}]
            if home_score is not None else None}


GEORGIA_FINAL = final_score("evt_georgia_auburn", "Georgia Bulldogs", "Auburn Tigers", 31, 24)
IOWA_FINAL = final_score("evt_iowa", "Iowa Hawkeyes", "Ohio State Buckeyes", 17, 27)


# Closing alternate lines for Auburn @ Georgia: Auburn +10.5 (the default
# pick's line; the main line closed +9.5) at four books
GEORGIA_ALTS = alternate_game(spreads={
    "fanduel": [(9.5, -110), (10.5, -125), (11.5, -140)],
    "draftkings": [(10.5, -122)],
    "betmgm": [(10.5, -128)],
    "fanatics": [(10.5, -125)],
})


class FakeClient:
    """Stands in for OddsClient; records the calls made."""

    def __init__(self, scores=None, closing_games=None, scores_error=None, closing_error=None,
                 alt_games=None, alt_error=None):
        self.scores = scores or []
        self.closing_games = closing_games if closing_games is not None else [closing_game(FIVE_BOOK_SPREADS)]
        self.alt_games = alt_games if alt_games is not None else {"evt_georgia_auburn": GEORGIA_ALTS}
        self.scores_error, self.closing_error, self.alt_error = scores_error, closing_error, alt_error
        self.score_calls, self.historical_calls, self.event_calls = 0, [], []

    def fetch_scores(self, sport_alias, days_from=3):
        self.score_calls += 1
        if self.scores_error:
            raise OddsAPIError(self.scores_error)
        return self.scores

    def fetch_historical_odds(self, sport_alias, when, markets=None, event_ids=None, bookmakers=None):
        self.historical_calls.append({"when": when, "markets": markets, "event_ids": event_ids,
                                      "bookmakers": bookmakers})
        if self.closing_error:
            raise OddsAPIError(self.closing_error)
        return {"timestamp": (when - timedelta(minutes=3)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "bookmakers_requested": sorted(bookmakers or []),
                "games": [g for g in self.closing_games if g["id"] in (event_ids or [])]}

    def fetch_historical_event_odds(self, sport_alias, event_id, when, markets, bookmakers=None,
                                    save_snapshot=True):
        self.event_calls.append({"event_id": event_id, "when": when, "markets": markets, "bookmakers": bookmakers})
        if self.alt_error:
            raise OddsAPIError(self.alt_error)
        return {"timestamp": (when - timedelta(minutes=3)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "game": self.alt_games.get(event_id)}


@pytest.fixture
def env(tmp_path):
    """Temporary database and folders, plus a helper to run the job."""
    db = tmp_path / "test.db"

    def log(**overrides):
        pick = make_pick(**overrides)
        log_pick(pick, db, tmp_path / "picks")
        return pick

    def run(client, now, **kw):
        return run_results_job("ncaaf", 2026, client, CONFIG, now=now, db_path=db,
                               results_dir=tmp_path / "results", backup_dir=tmp_path / "backups",
                               closing_dir=tmp_path / "closing", **kw)

    return type("Env", (), {"db": db, "log": staticmethod(log), "run": staticmethod(run),
                            "results": tmp_path / "results", "backups": tmp_path / "backups",
                            "picks": staticmethod(lambda: get_picks(db_path=db))})


class TestNoWorkNoCalls:
    def test_before_any_kickoff_no_api_calls_are_made(self, env):
        env.log()
        client = FakeClient()
        report = env.run(client, FRIDAY_NIGHT)

        assert client.score_calls == 0 and client.historical_calls == []
        assert report.api_calls_made is False
        assert "No API calls were made" in report.message
        assert report.weeks[0].email is None
        assert report.weeks[0].flags == []      # a game that hasn't been played is not a problem

    def test_database_is_backed_up_every_run(self, env):
        env.log()
        report = env.run(FakeClient(), FRIDAY_NIGHT)
        assert report.backup_path.exists()
        assert report.backup_path.parent == env.backups


class TestGrading:
    def test_finished_game_is_graded_with_score_and_pnl(self, env):
        env.log()   # Auburn +10.5 (-110), 1.0u; Georgia wins 31-24, so Auburn covers
        report = env.run(FakeClient(scores=[GEORGIA_FINAL]), SATURDAY_NIGHT)

        pick = env.picks()[0]
        assert pick.result == "win"
        assert pick.pnl_units == 0.9091
        assert (pick.home_score, pick.away_score) == (31, 24)
        assert pick.graded_at is not None
        assert report.weeks[0].all_graded is True

    def test_already_graded_picks_are_left_alone(self, env):
        pick = env.log()
        env.run(FakeClient(scores=[GEORGIA_FINAL]), SATURDAY_NIGHT)
        graded_at = env.picks()[0].graded_at

        # Next night the feed (wrongly) shows a different score; the graded pick must not change
        changed = final_score("evt_georgia_auburn", "Georgia Bulldogs", "Auburn Tigers", 50, 0)
        client = FakeClient(scores=[changed])
        env.run(client, SUNDAY_NIGHT, resend=True)

        after = env.picks()[0]
        assert after.result == "win" and after.home_score == 31
        assert after.graded_at == graded_at
        assert client.score_calls == 0          # nothing left to grade, so no scores pull
        assert client.historical_calls == []    # closing lines already recorded

    def test_grades_what_finished_and_waits_for_the_rest(self, env):
        env.log()
        env.log(**IOWA, commence_time=KICKOFF + timedelta(hours=7))   # late game, not final yet
        late_not_final = final_score("evt_iowa", "Iowa Hawkeyes", "Ohio State Buckeyes", 3, 7, completed=False)
        report = env.run(FakeClient(scores=[GEORGIA_FINAL, late_not_final]), SATURDAY_NIGHT)

        results = {p.game_id: p.result for p in env.picks()}
        assert results == {"evt_georgia_auburn": "win", "evt_iowa": None}
        assert report.weeks[0].email is None    # not every pick is graded, and it's not the final run
        assert any("NOT GRADED" in f and "not final" in f for f in report.weeks[0].flags)


class TestClosingLines:
    def test_one_historical_call_per_kickoff_time_with_only_needed_markets(self, env):
        env.log()                                                        # spread, 19:30
        env.log(bet_type="total", selection="Under 47.5", selection_side="under", line=47.5)  # same game
        env.log(**IOWA)                                                  # spread, same kickoff
        env.log(game_id="evt_late", home_team="USC Trojans", away_team="Washington Huskies",
                selection="USC Trojans ML", bet_type="moneyline", selection_side="home", line=None,
                odds=-380, commence_time=KICKOFF + timedelta(hours=4))   # different kickoff
        client = FakeClient(scores=[])
        env.run(client, SUNDAY_NIGHT)

        assert len(client.historical_calls) == 2
        first, second = client.historical_calls
        assert first["when"] == KICKOFF
        assert first["markets"] == ["spreads", "totals"]
        assert first["event_ids"] == ["evt_georgia_auburn", "evt_iowa"]
        assert second["markets"] == ["h2h"]

    def test_same_book_and_consensus_clv_are_recorded(self, env):
        env.log()   # Auburn +10.5 at FanDuel; FanDuel closed +9.5, median +9.5
        env.run(FakeClient(scores=[GEORGIA_FINAL]), SATURDAY_NIGHT)
        pick = env.picks()[0]
        assert (pick.closing_line, pick.closing_odds, pick.clv_same_book) == (9.5, -110, 1.0)
        assert (pick.consensus_closing_line, pick.clv_consensus) == (9.5, 1.0)
        assert pick.closing_snapshot_time == KICKOFF - timedelta(minutes=3)

    def test_pick_book_without_a_closing_line_is_flagged_and_consensus_kept(self, env):
        env.log()
        four_books = {k: v for k, v in FIVE_BOOK_SPREADS.items() if k != "fanduel"}
        report = env.run(FakeClient(scores=[GEORGIA_FINAL], closing_games=[closing_game(four_books)]),
                         SATURDAY_NIGHT)
        pick = env.picks()[0]
        assert pick.clv_same_book is None
        assert pick.clv_consensus == 1.0
        # The line move in points isn't in the email any more, so it isn't flagged
        assert not any("SAME-BOOK CLV BLANK" in f for f in report.weeks[0].flags)
        assert report.weeks[0].email is not None

    def test_closing_line_failure_is_flagged_and_retried_next_run(self, env):
        env.log()
        report = env.run(FakeClient(scores=[GEORGIA_FINAL], closing_error="HTTP 500"), SATURDAY_NIGHT)
        assert env.picks()[0].result == "win"                       # grading still happened
        assert env.picks()[0].closing_snapshot_time is None
        assert any("NO CLOSING LINES" in f and "HTTP 500" in f for f in report.weeks[0].flags)
        assert report.weeks[0].email is None                        # wait for the closing lines

        client = FakeClient(scores=[GEORGIA_FINAL])
        report = env.run(client, SUNDAY_NIGHT)
        assert client.score_calls == 0 and len(client.historical_calls) == 1
        assert env.picks()[0].clv_same_book == 1.0
        assert report.weeks[0].email is not None


class TestWhenTheEmailGoesOut:
    def test_sent_as_soon_as_everything_is_graded(self, env):
        env.log()
        report = env.run(FakeClient(scores=[GEORGIA_FINAL]), SATURDAY_NIGHT)
        subject, text, _ = report.weeks[0].email
        assert subject == "[CFB] Results — Week 5, 2026: 1-0-0, +0.91u"
        row = next(line for line in text.splitlines() if "Auburn @ Georgia" in line)
        for value in ("24-31", "Auburn +10.5", "-110", "1u", "WIN", "+0.91u", "+6.1% / +6.1%"):
            assert value in row
        assert "Line move" not in text and " pts" not in text
        assert "NEEDS ATTENTION" not in text

    def test_final_run_sends_with_the_ungraded_game_and_reason(self, env):
        env.log()
        env.log(**IOWA)
        # Iowa's game never shows up in the scores feed
        report = env.run(FakeClient(scores=[GEORGIA_FINAL]), SUNDAY_NIGHT, final=True)
        subject, text, _ = report.weeks[0].email
        assert "(1 not graded)" in subject
        assert "NOT GRADED: Ohio State Buckeyes at Iowa Hawkeyes — Iowa Hawkeyes +14.5 (DraftKings)" in text
        assert "not in The-Odds-API scores feed" in text
        assert "scripts/grade_pick.py" in text

    def test_missed_scores_window_is_named_as_the_reason(self, env):
        env.log()
        a_week_later = KICKOFF + timedelta(days=7)
        report = env.run(FakeClient(scores=[]), a_week_later)
        text = report.weeks[0].email[1]     # past the window, so the email goes out without --final
        assert "only keeps results for 3 days" in text

    def test_scores_api_failure_is_the_reason_given(self, env):
        env.log()
        report = env.run(FakeClient(scores_error="The-Odds-API returned HTTP 500"), SUNDAY_NIGHT, final=True)
        assert "scores could not be retrieved" in report.weeks[0].email[1]
        assert env.picks()[0].result is None

    def test_week_already_sent_is_skipped_unless_resend(self, env):
        env.log()
        env.run(FakeClient(scores=[GEORGIA_FINAL]), SATURDAY_NIGHT)
        mark_post_mortem_sent("ncaaf", 5, 2026, {}, env.results)
        assert post_mortem_sent("ncaaf", 5, 2026, env.results)

        report = env.run(FakeClient(), SUNDAY_NIGHT)
        assert report.weeks == [] and "already been sent" in report.message

        report = env.run(FakeClient(), SUNDAY_NIGHT, resend=True)
        assert report.weeks[0].email is not None

    def test_season_to_date_includes_earlier_weeks(self, env):
        earlier = env.log(week=4, game_id="evt_week4", commence_time=KICKOFF - timedelta(days=7))
        update_pick_post_mortem(earlier.pick_id, db_path=env.db, result="loss", pnl_units=-1.0,
                                closing_snapshot_time=KICKOFF - timedelta(days=7))
        mark_post_mortem_sent("ncaaf", 4, 2026, {}, env.results)
        env.log()
        report = env.run(FakeClient(scores=[GEORGIA_FINAL]), SATURDAY_NIGHT)
        text = report.weeks[0].email[1]
        assert "Record:       1-1-0\n" in text and "graded pick(s)" not in text
        season = text[text.index("SEASON TO DATE"):text.index("RESULTS")]
        assert "Profit/loss:  -0.09u (ROI -4.5%)" in season and "Units risked: 2u" in season


class TestManualGrading:
    def test_manual_grade_matches_the_automatic_result(self, env):
        auto = env.log()
        env.run(FakeClient(scores=[GEORGIA_FINAL]), SATURDAY_NIGHT)
        automatic = env.picks()[0]

        manual = make_pick()
        log_pick(manual, env.db.parent / "manual.db", env.db.parent / "picks2")
        assert apply_grade(manual, 31, 24, env.db.parent / "manual.db") == automatic.result
        by_hand = get_picks(db_path=env.db.parent / "manual.db")[0]
        assert (by_hand.result, by_hand.pnl_units, by_hand.home_score, by_hand.away_score) == \
               (automatic.result, automatic.pnl_units, automatic.home_score, automatic.away_score)

    def test_find_picks_by_short_team_name(self, env):
        env.log()
        env.log(**IOWA)
        found = find_picks_for_team("Iowa", "ncaaf", 2026, db_path=env.db)
        assert [p.game_id for p in found] == ["evt_iowa"]
        assert find_picks_for_team("Ohio State", "ncaaf", 2026, db_path=env.db)[0].game_id == "evt_iowa"
        assert find_picks_for_team("Alabama", "ncaaf", 2026, db_path=env.db) == []


def test_only_post_mortem_fields_can_be_changed(tmp_path):
    pick = make_pick()
    log_pick(pick, tmp_path / "t.db", tmp_path / "picks")
    with pytest.raises(ValueError, match="can't be changed"):
        update_pick_post_mortem(pick.pick_id, db_path=tmp_path / "t.db", odds=-105)
    with pytest.raises(ValueError, match="can't be changed"):
        update_pick_post_mortem(pick.pick_id, db_path=tmp_path / "t.db", selection="Georgia -10.5")


def test_summarize_separates_points_and_moneyline_clv():
    picks = [
        make_pick(result="win", pnl_units=0.9091, clv_same_book=1.0, clv_consensus=0.5),
        make_pick(result="loss", pnl_units=-1.0, clv_same_book=-0.5, clv_consensus=-0.5),
        make_pick(bet_type="moneyline", line=None, result="push", pnl_units=0.0,
                  clv_same_book=0.02, clv_consensus=0.03),
        make_pick(),   # ungraded
    ]
    summary = summarize(picks)
    assert summary["record"] == "1-1-1"
    assert summary["units"] == 4.0 and summary["big_picks"] == 0
    assert (summary["graded"], summary["ungraded"]) == (3, 1)
    assert summary["pnl"] == -0.0909 and summary["risked"] == 3.0
    assert summary["roi_pct"] == -3.0
    assert summary["clv_same_book_pts"] == 0.25 and summary["clv_consensus_pts"] == 0.0
    assert summary["clv_same_book_ml"] == 0.02 and summary["clv_consensus_ml"] == 0.03


class TestScanSplit:
    PICKS = [
        make_pick(scan_flagged=True, result="win", pnl_units=0.9091, clv_consensus=1.0, clv_pct_consensus=0.06),
        make_pick(scan_flagged=True, result="loss", pnl_units=-1.0, clv_consensus=0.5, clv_pct_consensus=0.02),
        make_pick(scan_flagged=False, result="win", pnl_units=0.9091, unit_size=1.0, clv_consensus=-0.5),
        make_pick(scan_flagged=None, result="push", pnl_units=0.0),
    ]
    GAMES = [
        {"game": "A at B", "scan_flagged": True, "picks": 2, "passes": 1},
        {"game": "C at D", "scan_flagged": True, "picks": 0, "passes": 3},
        {"game": "E at F", "scan_flagged": False, "picks": 1, "passes": 2},
        {"game": "G at H", "scan_flagged": False, "picks": 0, "passes": 3},
        {"game": "I at J", "scan_flagged": False, "picks": 0, "passes": 3},
    ]

    def test_split_shows_pick_rate_results_and_clv_for_each_group(self):
        flagged, not_flagged, unlabelled = scan_split(self.PICKS, self.GAMES)
        assert flagged == ("Scan-flagged games: 2 deep dive(s), 1 produced a pick; 2 pick(s), record 1-1-0, "
                           "-0.09u on 2u risked, ROI -4.5%; avg CLV % vs. median of books +4.0%")
        assert not_flagged.startswith("Games the scan did not flag: 3 deep dive(s), 1 produced a pick; "
                                      "1 pick(s), record 1-0-0, +0.91u on 1u risked")
        assert unlabelled.startswith("No scan label (interactive runs, or the scan failed): 1 pick(s), record 0-0-1")

    def test_groups_with_nothing_in_them_are_left_out(self):
        lines = scan_split([p for p in self.PICKS if p.scan_flagged is True])
        assert len(lines) == 1 and lines[0].startswith("Scan-flagged games: 2 pick(s)")

    def test_post_mortem_email_has_the_split_for_the_week_and_the_season(self, env):
        from src.pick_logger import log_session
        env.log(scan_flagged=True)
        log_session("ncaaf", 5, 2026, [], [], env.db.parent / "picks",
                    games=[{"game": "Auburn Tigers at Georgia Bulldogs", "game_id": "evt_georgia_auburn",
                            "scan_flagged": True, "picks": 1, "passes": 2},
                           {"game": "X at Y", "game_id": "evt_x", "scan_flagged": False, "picks": 0, "passes": 3}])
        report = env.run(FakeClient(scores=[GEORGIA_FINAL]), SATURDAY_NIGHT, picks_dir=env.db.parent / "picks")
        text = report.weeks[0].email[1]
        assert "DID THE SCAN PREDICT VALUE?" in text and "  This week:" in text
        assert "Scan-flagged games: 1 deep dive(s), 1 produced a pick; 1 pick(s), record 1-0-0, +0.91u" in text
        assert "Games the scan did not flag: 1 deep dive(s), 0 produced a pick; 0 pick(s)" in text
        assert text.index("  This week:") < text.index("  Season to date:")


def test_summarize_weights_clv_pct_by_units_across_bet_types():
    picks = [
        make_pick(unit_size=1.0, clv_pct_same_book=0.10, clv_pct_consensus=0.08),
        make_pick(bet_type="moneyline", line=None, unit_size=0.25,
                  clv_pct_same_book=-0.04, clv_pct_consensus=-0.02),
        make_pick(unit_size=0.5),   # no CLV % yet: left out of the average
    ]
    summary = summarize(picks)
    # (1.0 x 10% + 0.25 x -4%) / 1.25 = 7.2%;  (1.0 x 8% + 0.25 x -2%) / 1.25 = 6.0%
    assert summary["clv_pct_same_book"] == 0.072
    assert summary["clv_pct_consensus"] == 0.06
    assert summarize([make_pick()])["clv_pct_consensus"] is None


class TestClvPercent:
    def test_recorded_from_the_closing_alternate_lines_when_the_line_moved(self, env):
        env.log()   # Auburn +10.5 -110 at FanDuel; the main line closed +9.5
        client = FakeClient(scores=[GEORGIA_FINAL])
        report = env.run(client, SATURDAY_NIGHT)

        assert client.event_calls == [{"event_id": "evt_georgia_auburn", "when": KICKOFF,
                                       "markets": ["alternate_spreads"], "bookmakers": WITH_PINNACLE}]
        assert len(client.historical_calls) == 1    # the main snapshot is reused, not pulled again
        pick = env.picks()[0]
        assert pick.closing_price_at_line == -125
        assert pick.clv_pct_same_book == pytest.approx(0.0606, abs=1e-4)   # 1.909 / 1.800 - 1
        assert pick.consensus_price_at_line == -125.0
        assert pick.clv_pct_books == 4
        assert pick.clv_pct_checked_at == SATURDAY_NIGHT
        assert report.weeks[0].email is not None and report.weeks[0].flags == []

    def test_no_alternate_call_when_every_book_closed_on_the_pick_line(self, env):
        env.log()
        everyone_on_our_line = {k: (-10.5, -110, -110) for k in CONFIG["odds_api"]["bookmakers"]}
        client = FakeClient(scores=[GEORGIA_FINAL], closing_games=[closing_game(everyone_on_our_line)])
        env.run(client, SATURDAY_NIGHT)

        assert client.event_calls == []
        pick = env.picks()[0]
        assert pick.clv_pct_same_book == 0.0 and pick.clv_pct_books == 5

    def test_moneyline_needs_no_alternate_call(self, env):
        env.log(bet_type="moneyline", selection="Auburn Tigers ML", selection_side="away", line=None, odds=310)
        client = FakeClient(scores=[GEORGIA_FINAL],
                            closing_games=[closing_game({}, moneylines={"fanduel": (-380, 280)})])
        env.run(client, SATURDAY_NIGHT)

        assert client.event_calls == []
        assert env.picks()[0].clv_pct_same_book == pytest.approx(0.0789, abs=1e-4)

    def test_one_alternate_call_per_game_covering_both_markets(self, env):
        env.log()
        env.log(bet_type="total", selection="Over 47.5", selection_side="over", line=47.5)
        main = closing_game(FIVE_BOOK_SPREADS, totals={"fanduel": (48.5, -110, -110)})
        alts = alternate_game(spreads={"fanduel": [(10.5, -125)]}, totals={"fanduel": [(47.5, -125)]})
        client = FakeClient(scores=[GEORGIA_FINAL], closing_games=[main], alt_games={"evt_georgia_auburn": alts})
        env.run(client, SATURDAY_NIGHT)

        assert len(client.event_calls) == 1
        assert client.event_calls[0]["markets"] == ["alternate_spreads", "alternate_totals"]
        assert all(p.closing_price_at_line == -125 for p in env.picks())

    def test_alternate_lines_failure_is_flagged_and_retried(self, env):
        env.log()
        report = env.run(FakeClient(scores=[GEORGIA_FINAL], alt_error="HTTP 500"), SATURDAY_NIGHT)
        assert env.picks()[0].clv_pct_checked_at is None
        assert any("NO CLV %" in f and "HTTP 500" in f for f in report.weeks[0].flags)
        assert report.weeks[0].email is None        # waits for CLV %, like the closing lines

        client = FakeClient(scores=[GEORGIA_FINAL])
        report = env.run(client, SUNDAY_NIGHT)
        assert client.score_calls == 0 and len(client.event_calls) == 1
        assert env.picks()[0].closing_price_at_line == -125
        assert report.weeks[0].email is not None

    def test_filled_in_later_for_picks_closed_before_this_feature(self, env, tmp_path):
        """Week 5 was graded before CLV % existed: the saved snapshot is reused."""
        import json
        pick = env.log()
        update_pick_post_mortem(pick.pick_id, db_path=env.db, result="win", pnl_units=0.9091,
                                home_score=31, away_score=24, closing_line=9.5, closing_odds=-110,
                                closing_snapshot_time=KICKOFF - timedelta(minutes=3))
        mark_post_mortem_sent("ncaaf", 5, 2026, {}, env.results)
        saved = tmp_path / "closing" / "ncaaf_closing_20261003_1930_20261004_060009.json"
        saved.parent.mkdir()
        saved.write_text(json.dumps({"games": [closing_game(FIVE_BOOK_SPREADS)], "bookmakers_requested": WITH_PINNACLE}))

        client = FakeClient()
        report = env.run(client, SUNDAY_NIGHT, only_week=5, resend=True)

        assert client.score_calls == 0 and client.historical_calls == []   # nothing pulled again
        assert len(client.event_calls) == 1                                # just the alternate lines
        assert env.picks()[0].closing_price_at_line == -125
        assert env.picks()[0].result == "win"                              # untouched
        assert "+6.1% / +6.1%" in report.weeks[0].email[1]

    def test_book_without_the_line_is_flagged_and_few_books_noted(self, env):
        env.log()
        alts = alternate_game(spreads={"draftkings": [(10.5, -122)]})
        report = env.run(FakeClient(scores=[GEORGIA_FINAL], alt_games={"evt_georgia_auburn": alts}),
                         SATURDAY_NIGHT)
        flag = next(f for f in report.weeks[0].flags if "SAME-BOOK CLV % BLANK" in f)
        assert "FanDuel had no closing price at the pick's line" in flag
        text = report.weeks[0].email[1]
        assert "n/a / +4.9%*" in text and "* Median from fewer than 3 books" in text

    def test_caesars_without_the_line_is_a_footnote_not_a_flag(self, env):
        """Caesars publishes no alternate lines, so a moved line can't be priced there: expected, not flagged."""
        env.log(bookmaker="Caesars", bookmaker_key="williamhill_us")
        alts = alternate_game(spreads={"draftkings": [(10.5, -122)], "fanduel": [(10.5, -120)]})
        report = env.run(FakeClient(scores=[GEORGIA_FINAL], alt_games={"evt_georgia_auburn": alts}),
                         SATURDAY_NIGHT)
        assert env.picks()[0].clv_pct_same_book is None and env.picks()[0].clv_pct_consensus is not None
        assert not any("SAME-BOOK CLV % BLANK" in f for f in report.weeks[0].flags)
        text, html = report.weeks[0].email[1], report.weeks[0].email[2]
        assert "Caesars publishes no alternate lines" in text and "Caesars publishes no alternate lines" in html
        assert "Needs attention" not in html


class TestAnalyzedGames:
    """Closing lines and scores for every analyzed game, passes included."""

    def analyzed(self, env, game_id="evt_georgia_auburn", home="Georgia Bulldogs", away="Auburn Tigers",
                 kickoff=KICKOFF, week=5, **kw):
        from src.data_models import AnalyzedGame
        from src.game_log import log_analyzed_games
        game = AnalyzedGame(game_id=game_id, sport="ncaaf", season=2026, week=week, home_team=home,
                            away_team=away, commence_time=kickoff, home_rank=2, **kw)
        log_analyzed_games([game], env.db)
        return game

    def iowa_closing(self):
        game = closing_game({k: (-14.5, -110, -110) for k in CONFIG["odds_api"]["bookmakers"]},
                            totals={"fanduel": (44.5, -110, -110)}, moneylines={"fanduel": (-900, 600)})
        game = dict(game, id="evt_iowa", home_team="Iowa Hawkeyes", away_team="Ohio State Buckeyes")
        # closing_game names Georgia/Auburn; rename the outcomes for Iowa/Ohio State
        for book in game["bookmakers"]:
            for market in book["markets"]:
                for outcome in market["outcomes"]:
                    outcome["name"] = {"Georgia Bulldogs": "Iowa Hawkeyes",
                                       "Auburn Tigers": "Ohio State Buckeyes"}.get(outcome["name"], outcome["name"])
        return game

    def stored(self, env, game_id):
        from src.game_log import get_analyzed_games
        return next(g for g in get_analyzed_games(db_path=env.db) if g.game_id == game_id)

    def test_passed_game_at_a_picks_kickoff_shares_its_call(self, env):
        env.log()                                                          # pick on Georgia game
        self.analyzed(env)
        self.analyzed(env, "evt_iowa", "Iowa Hawkeyes", "Ohio State Buckeyes")   # passed, same kickoff
        iowa_final = final_score("evt_iowa", "Iowa Hawkeyes", "Ohio State Buckeyes", 14, 31)
        client = FakeClient(scores=[GEORGIA_FINAL, iowa_final],
                            closing_games=[closing_game(FIVE_BOOK_SPREADS), self.iowa_closing()])
        env.run(client, SATURDAY_NIGHT)

        assert len(client.historical_calls) == 1
        call = client.historical_calls[0]
        assert call["markets"] == ["h2h", "spreads", "totals"]
        assert call["event_ids"] == ["evt_georgia_auburn", "evt_iowa"]
        iowa = self.stored(env, "evt_iowa")
        assert (iowa.closing_home_spread, iowa.closing_total) == (-14.5, 44.5)
        assert iowa.closing_home_ml == -900.0
        assert (iowa.home_score, iowa.away_score) == (14, 31)
        assert iowa.closing_snapshot_time == KICKOFF - timedelta(minutes=3)
        georgia = self.stored(env, "evt_georgia_auburn")
        assert georgia.closing_home_spread == -9.5 and georgia.home_score == 31

    def test_passed_game_at_another_kickoff_gets_its_own_call(self, env):
        env.log()
        self.analyzed(env)
        self.analyzed(env, "evt_iowa", "Iowa Hawkeyes", "Ohio State Buckeyes", kickoff=KICKOFF + timedelta(hours=4))
        client = FakeClient(scores=[GEORGIA_FINAL],
                            closing_games=[closing_game(FIVE_BOOK_SPREADS), self.iowa_closing()])
        env.run(client, SATURDAY_NIGHT)

        assert len(client.historical_calls) == 2
        assert client.historical_calls[1]["event_ids"] == ["evt_iowa"]
        assert client.historical_calls[1]["markets"] == ["h2h", "spreads", "totals"]
        assert self.stored(env, "evt_iowa").closing_home_spread == -14.5

    def test_week_of_only_passes_is_filled_in_with_no_email(self, env):
        self.analyzed(env, "evt_iowa", "Iowa Hawkeyes", "Ohio State Buckeyes")
        iowa_final = final_score("evt_iowa", "Iowa Hawkeyes", "Ohio State Buckeyes", 14, 31)
        client = FakeClient(scores=[iowa_final], closing_games=[self.iowa_closing()])
        report = env.run(client, SATURDAY_NIGHT)

        assert report.weeks == []
        assert self.stored(env, "evt_iowa").home_score == 14
        assert self.stored(env, "evt_iowa").closing_total == 44.5

    def test_nothing_is_pulled_once_games_are_complete(self, env):
        self.analyzed(env, "evt_iowa", "Iowa Hawkeyes", "Ohio State Buckeyes")
        iowa_final = final_score("evt_iowa", "Iowa Hawkeyes", "Ohio State Buckeyes", 14, 31)
        env.run(FakeClient(scores=[iowa_final], closing_games=[self.iowa_closing()]), SATURDAY_NIGHT)
        client = FakeClient()
        report = env.run(client, SUNDAY_NIGHT)
        assert client.score_calls == 0 and client.historical_calls == []
        assert "No API calls were made" in report.message

    def test_game_closing_failure_does_not_hold_up_the_email(self, env):
        env.log()
        self.analyzed(env, "evt_iowa", "Iowa Hawkeyes", "Ohio State Buckeyes", kickoff=KICKOFF + timedelta(hours=4))

        class FailsForIowa(FakeClient):
            def fetch_historical_odds(self, sport_alias, when, markets=None, event_ids=None, bookmakers=None):
                if event_ids == ["evt_iowa"]:
                    raise OddsAPIError("HTTP 500")
                return super().fetch_historical_odds(sport_alias, when, markets, event_ids, bookmakers)

        report = env.run(FailsForIowa(scores=[GEORGIA_FINAL]), SATURDAY_NIGHT)
        assert report.weeks[0].email is not None
        assert self.stored(env, "evt_iowa").closing_snapshot_time is None    # retried next run

    def test_results_email_shows_rankings_at_the_time(self, env):
        env.log()
        self.analyzed(env, away_rank=19)
        report = env.run(FakeClient(scores=[GEORGIA_FINAL]), SATURDAY_NIGHT)
        subject, text, html = report.weeks[0].email
        assert "#19 Auburn @ #2 Georgia" in text and "24-31" in text
        # HTML: the score sits on its own line under the matchup, with full school names
        assert "#19 Auburn @ #2 Georgia<div" in html and "Auburn 24, Georgia 31" in html


def test_run_after_the_email_went_out_touches_nothing(env):
    """The Monday run, when Sunday's run already sent the week's email."""
    env.log()
    env.run(FakeClient(scores=[GEORGIA_FINAL]), SATURDAY_NIGHT)
    mark_post_mortem_sent("ncaaf", 5, 2026, {}, env.results)
    backups_before = sorted(env.backups.glob("*"))

    client = FakeClient()
    report = env.run(client, SUNDAY_NIGHT, final=True)
    assert report.weeks == [] and "already been sent" in report.message
    assert report.backup_path is None and sorted(env.backups.glob("*")) == backups_before
    assert client.score_calls == 0 and client.historical_calls == [] and client.event_calls == []


def test_sunday_run_sends_nothing_while_a_pick_is_ungraded_and_monday_sends_once(env):
    env.log()
    env.log(**IOWA, commence_time=KICKOFF + timedelta(hours=7))
    late_not_final = final_score("evt_iowa", "Iowa Hawkeyes", "Ohio State Buckeyes", 3, 7, completed=False)
    sunday = env.run(FakeClient(scores=[GEORGIA_FINAL, late_not_final]), SATURDAY_NIGHT)
    assert sunday.weeks[0].email is None

    iowa_final = final_score("evt_iowa", "Iowa Hawkeyes", "Ohio State Buckeyes", 14, 31)
    monday = env.run(FakeClient(scores=[iowa_final]), SUNDAY_NIGHT, final=True)
    assert monday.weeks[0].email is not None and "not graded" not in monday.weeks[0].email[0]


class TestResultsEmailLayout:
    def test_top_section_then_attention_then_table_then_scan(self, env):
        env.log()
        env.log(**IOWA)                       # never shows up in the scores feed
        report = env.run(FakeClient(scores=[GEORGIA_FINAL]), SUNDAY_NIGHT, final=True)
        subject, text, html = report.weeks[0].email
        order = ["THIS WEEK\n", "SEASON TO DATE (2026)", "NEEDS ATTENTION", "RESULTS",
                 "DID THE SCAN PREDICT VALUE?", "CLV % compares"]
        positions = [text.index(heading) for heading in order]
        assert positions == sorted(positions)
        assert "CLV %:        +6.1% at our book, +6.1% vs. median of books" in text
        iowa = next(line for line in text.splitlines() if "Ohio State @ Iowa" in line)
        assert "Not graded" in iowa and "—" in iowa
        assert "scripts/grade_pick.py" in text

    def test_html_is_a_styled_table_not_plain_text(self, env):
        env.log()
        html = env.run(FakeClient(scores=[GEORGIA_FINAL]), SATURDAY_NIGHT).weeks[0].email[2]
        assert "<pre" not in html and "<table" in html and "<th" in html
        assert ">This week</div>" in html and "Season to date (2026)" in html and "(Week 5)" not in html
        assert "color:#2e7d32;font-weight:700;'>WIN</td>" in html          # wins in green
        assert html.index("Results</h3>") < html.index("Did the scan predict value?")


def test_message_when_everything_is_already_done(env):
    env.log()
    env.run(FakeClient(scores=[GEORGIA_FINAL]), SATURDAY_NIGHT)
    report = env.run(FakeClient(), SUNDAY_NIGHT, resend=True)
    assert report.message.startswith("Nothing new to fetch")


class TestPinnacle:
    """Pinnacle rides along in the closing requests and gets its own CLV number only."""

    PINNACLE_MAIN = {**FIVE_BOOK_SPREADS, "pinnacle": (-9.5, -104, -106)}

    @staticmethod
    def alts_with_pinnacle():
        game = alternate_game(spreads={"fanduel": [(10.5, -125)], "draftkings": [(10.5, -122)],
                                       "betmgm": [(10.5, -128)], "fanatics": [(10.5, -125)]})
        game["bookmakers"].append({"key": "pinnacle", "title": "Pinnacle", "markets": [
            {"key": "alternate_spreads", "outcomes": [
                {"name": "Auburn Tigers", "price": -122, "point": 10.5},
                {"name": "Georgia Bulldogs", "price": 102, "point": -10.5}]}]})
        return game

    def test_closing_requests_name_pinnacle_and_the_pick_gets_a_fair_price_clv(self, env):
        env.log()   # Auburn +10.5 -110 at FanDuel
        client = FakeClient(scores=[GEORGIA_FINAL], closing_games=[closing_game(self.PINNACLE_MAIN)],
                            alt_games={"evt_georgia_auburn": self.alts_with_pinnacle()})
        report = env.run(client, SATURDAY_NIGHT)

        assert client.historical_calls[0]["bookmakers"] == WITH_PINNACLE
        assert client.event_calls[0]["bookmakers"] == WITH_PINNACLE
        pick = env.picks()[0]
        assert (pick.pinnacle_price_at_line, pick.pinnacle_other_price) == (-122, 102)
        fair = (122 / 222) / (122 / 222 + 100 / 202)
        assert pick.clv_pct_pinnacle == pytest.approx((1 + 100 / 110) * fair - 1, abs=1e-4)
        assert pick.pinnacle_checked_at == SATURDAY_NIGHT
        # Our own CLV % is unchanged by Pinnacle being in the snapshot
        assert pick.clv_pct_books == 4 and pick.clv_pct_same_book == pytest.approx(0.0606, abs=1e-4)
        text = report.weeks[0].email[1]
        assert "Pinnacle" in text and "(1 of 1 picks)" in text

    def test_nm_when_pinnacle_had_no_price_at_our_line(self, env):
        env.log()
        client = FakeClient(scores=[GEORGIA_FINAL], closing_games=[closing_game(self.PINNACLE_MAIN)])
        report = env.run(client, SATURDAY_NIGHT)   # the default alternates have no Pinnacle
        pick = env.picks()[0]
        assert pick.clv_pct_pinnacle is None and pick.pinnacle_checked_at == SATURDAY_NIGHT
        assert report.weeks[0].email is not None                       # never holds up the email
        assert "NM" in report.weeks[0].email[1]

    def test_an_nm_picks_estimate_is_shown_next_to_the_measured_figures(self, env):
        """Nov 15, 2026: an estimated Pinnacle figure stands in for NM, marked est., with its own average."""
        from src.pinnacle_estimate import ESTIMATE_NOTE, Estimate
        env.log()
        client = FakeClient(scores=[GEORGIA_FINAL], closing_games=[closing_game(self.PINNACLE_MAIN)])
        seen = []

        def estimates(picks):
            seen.append(len(picks))
            return {p.pick_id: Estimate(item_id=p.pick_id, kind="pick", game_id=p.game_id, season=2026, week=5,
                                        bet_type="spread", closing_snapshot=None, source="close", anchor_line=9.5,
                                        distance=1.0, clv_pct=0.031)
                    for p in picks if p.clv_pct_pinnacle is None}

        report = env.run(client, SATURDAY_NIGHT, pinnacle_estimates=estimates)
        text, html = report.weeks[0].email[1], report.weeks[0].email[2]
        assert seen == [1]
        assert "est +3.1%" in text and "with est.:" in text and "+3.1% (1 of 1 picks, 1 estimated)" in text
        assert ESTIMATE_NOTE in text and "est +3.1%" in html
        # A failure working them out never holds up the email
        env.log(game_id="evt_iowa2", home_team="Iowa Hawkeyes", away_team="Ohio State Buckeyes")
        broken = env.run(client, SATURDAY_NIGHT, resend=True, pinnacle_estimates=lambda picks: 1 / 0)
        assert broken.weeks and "with est." not in (broken.weeks[0].email or ("", "", ""))[1]

    def test_filled_in_later_without_touching_clv_pct(self, env, tmp_path):
        """A week graded before Pinnacle was added: only the Pinnacle fields are filled in."""
        import json
        pick = env.log()
        update_pick_post_mortem(pick.pick_id, db_path=env.db, result="win", pnl_units=0.9091,
                                home_score=31, away_score=24, closing_line=9.5, closing_odds=-110,
                                closing_snapshot_time=KICKOFF - timedelta(minutes=3),
                                closing_price_at_line=-125, clv_pct_same_book=0.0606,
                                consensus_price_at_line=-125.0, clv_pct_consensus=0.0606, clv_pct_books=4,
                                clv_pct_checked_at=SATURDAY_NIGHT)
        mark_post_mortem_sent("ncaaf", 5, 2026, {}, env.results)
        saved = tmp_path / "closing" / "ncaaf_closing_20261003_1930_20261004_060009.json"
        saved.parent.mkdir()
        saved.write_text(json.dumps({"games": [closing_game(FIVE_BOOK_SPREADS)]}))   # pulled before Pinnacle

        client = FakeClient(closing_games=[closing_game(self.PINNACLE_MAIN)],
                            alt_games={"evt_georgia_auburn": self.alts_with_pinnacle()})
        env.run(client, SUNDAY_NIGHT, only_week=5, resend=True)

        assert len(client.historical_calls) == 1          # the old snapshot has no Pinnacle, so it's pulled again
        assert client.historical_calls[0]["bookmakers"] == WITH_PINNACLE
        after = env.picks()[0]
        assert after.clv_pct_pinnacle is not None
        assert after.clv_pct_checked_at == SATURDAY_NIGHT and after.clv_pct_same_book == 0.0606   # untouched

    def test_summary_counts_coverage(self):
        done = datetime(2026, 10, 4, tzinfo=timezone.utc)
        picks = [make_pick(unit_size=1.0, clv_pct_checked_at=done, pinnacle_checked_at=done, clv_pct_pinnacle=-0.02),
                 make_pick(unit_size=1.0, clv_pct_checked_at=done, pinnacle_checked_at=done)]
        summary = summarize(picks)
        assert summary["clv_pct_pinnacle"] == -0.02
        assert (summary["pinnacle_picks"], summary["clv_pct_picks"]) == (1, 2)


class TestKickoffCheck:
    """A listed kickoff that's too late would make the 'closing' line a live in-game price."""

    def test_closing_line_taken_at_espns_earlier_kickoff(self, env):
        env.log()
        early = KICKOFF - timedelta(hours=2)
        seen = []
        def check(games):
            seen.extend(games)
            return {"evt_georgia_auburn": early}, ""
        client = FakeClient(scores=[GEORGIA_FINAL])
        env.run(client, SATURDAY_NIGHT, kickoff_check=check)

        assert seen[0][:3] == ("evt_georgia_auburn", "Georgia Bulldogs", "Auburn Tigers")
        assert client.historical_calls[0]["when"] == early
        assert client.event_calls[0]["when"] == early
        assert env.picks()[0].closing_snapshot_time == early - timedelta(minutes=3)

    def test_espn_unreadable_means_the_listed_time(self, env):
        env.log()
        client = FakeClient(scores=[GEORGIA_FINAL])
        env.run(client, SATURDAY_NIGHT, kickoff_check=lambda games: ({}, "ESPN down"))
        assert client.historical_calls[0]["when"] == KICKOFF


def test_earlier_espn_kickoffs_matches_teams_and_ignores_delays():
    from src.schedule_check import earlier_espn_kickoffs
    team = lambda loc, mascot: {"name": f"{loc} {mascot}", "location": loc, "mascot": mascot}
    listed = datetime(2026, 10, 11, 2, 15, tzinfo=timezone.utc)          # 10:15 PM ET
    espn = [
        {"home": team("Utah", "Utes"), "away": team("Kansas", "Jayhawks"),
         "kickoff": datetime(2026, 10, 11, 0, 0, tzinfo=timezone.utc)},  # really 8:00 PM ET
        {"home": team("Fresno State", "Bulldogs"), "away": team("Boise State", "Broncos"),
         "kickoff": datetime(2026, 10, 11, 2, 45, tzinfo=timezone.utc)}, # later: ignored
    ]
    days = []
    def fetch_day(day):
        days.append(day)
        return espn if len(days) == 1 else []
    games = [("ku", "Utah Utes", "Kansas Jayhawks", listed),
             ("fresno", "Fresno State Bulldogs", "Boise State Broncos", listed)]
    earlier, warning = earlier_espn_kickoffs(games, fetch_day=fetch_day)
    assert earlier == {"ku": datetime(2026, 10, 11, 0, 0, tzinfo=timezone.utc)} and warning == ""
    assert len(days) == 2                                                # the listed ET date and the day before

    import requests
    def broken(day):
        raise requests.exceptions.Timeout("slow")
    assert earlier_espn_kickoffs(games, fetch_day=broken)[0] == {}


def test_kickoff_corrections_cover_delays_and_postponements():
    """Nov 13, 2026 ground stop: later kickoffs are corrected too, including a game moved to the next day."""
    from src.schedule_check import espn_kickoff_corrections
    team = lambda loc, mascot: {"name": f"{loc} {mascot}", "location": loc, "mascot": mascot}
    listed = datetime(2026, 11, 14, 21, 15, tzinfo=timezone.utc)          # Sat 4:15 PM ET
    espn = {1: [{"home": team("Oklahoma", "Sooners"), "away": team("Ole Miss", "Rebels"),
                 "kickoff": datetime(2026, 11, 15, 18, 0, tzinfo=timezone.utc)}],      # Sun 1:00 PM ET
            0: [{"home": team("BYU", "Cougars"), "away": team("Baylor", "Bears"),
                 "kickoff": datetime(2026, 11, 15, 0, 5, tzinfo=timezone.utc)},        # 3.5 hours late
                {"home": team("Iowa", "Hawkeyes"), "away": team("Purdue", "Boilermakers"),
                 "kickoff": datetime(2026, 11, 14, 21, 20, tzinfo=timezone.utc)}]}     # 5 minutes: ignored
    fetch_day = lambda day: espn.get((day - listed.date()).days, [])
    games = [("om", "Oklahoma Sooners", "Ole Miss Rebels", listed), ("by", "BYU Cougars", "Baylor Bears", listed),
             ("pi", "Iowa Hawkeyes", "Purdue Boilermakers", listed)]
    corrected, warning = espn_kickoff_corrections(games, fetch_day=fetch_day)
    assert warning == "" and corrected == {"om": datetime(2026, 11, 15, 18, 0, tzinfo=timezone.utc),
                                           "by": datetime(2026, 11, 15, 0, 5, tzinfo=timezone.utc)}


class TestRecheckClv:
    """post_mortem.py --recheck-clv: CLV % worked out again after a fix; only post-mortem fields change."""

    def graded_week(self, env, closing_time=KICKOFF - timedelta(minutes=3)):
        pick = env.log()
        update_pick_post_mortem(pick.pick_id, db_path=env.db, result="win", pnl_units=0.9091,
                                home_score=31, away_score=24, closing_line=9.5, closing_odds=-110,
                                closing_snapshot_time=closing_time, closing_price_at_line=None,
                                clv_pct_same_book=None, consensus_price_at_line=-140.0, clv_pct_consensus=-0.2,
                                clv_pct_books=1, clv_pct_checked_at=SATURDAY_NIGHT, pinnacle_checked_at=SATURDAY_NIGHT)
        mark_post_mortem_sent("ncaaf", 5, 2026, {}, env.results)
        return pick

    def test_recheck_recomputes_already_recorded_clv(self, env):
        pick = self.graded_week(env)
        client = FakeClient()
        env.run(client, SUNDAY_NIGHT, only_week=5, recheck_clv=True)
        after = env.picks()[0]
        assert after.clv_pct_same_book == pytest.approx(0.0606, abs=1e-4) and after.clv_pct_books == 4
        assert after.clv_pct_checked_at == SUNDAY_NIGHT
        # The decision is untouched, and the closing lines weren't taken again (snapshot was before kickoff)
        assert (after.selection, after.odds, after.line, after.unit_size) == (pick.selection, pick.odds, pick.line, pick.unit_size)
        assert after.closing_snapshot_time == KICKOFF - timedelta(minutes=3)

    def test_without_recheck_a_sent_week_is_left_alone(self, env):
        self.graded_week(env)
        client = FakeClient()
        env.run(client, SUNDAY_NIGHT)
        assert client.historical_calls == [] and env.picks()[0].clv_pct_same_book is None

    def test_a_close_taken_after_the_real_kickoff_is_taken_again(self, env):
        self.graded_week(env, closing_time=KICKOFF - timedelta(minutes=3))
        early = KICKOFF - timedelta(hours=2)
        client = FakeClient()
        env.run(client, SUNDAY_NIGHT, only_week=5, recheck_clv=True,
                kickoff_check=lambda games: ({"evt_georgia_auburn": early}, ""))
        assert client.historical_calls[0]["when"] == early
        assert env.picks()[0].closing_snapshot_time == early - timedelta(minutes=3)


class TestSavedAlternatesReused:
    """Nov 16, 2026: closing alternate lines already bought at this kickoff aren't bought again (rechecks, other arm)."""

    def saved(self, tmp_path, markets, game, books=WITH_PINNACLE, name="x"):
        folder = tmp_path / "closing"
        folder.mkdir(exist_ok=True)
        record = {"requested": "2026-10-03T19:30:00Z", "markets": markets, "timestamp": "2026-10-03T19:27:00Z",
                  "game": game}
        if books is not None:
            record["bookmakers_requested"] = books
        (folder / f"ncaaf_closing-alt_evt_georgia_auburn_20261003_1930_{name}.json").write_text(json.dumps(record))

    def test_a_recheck_reads_the_saved_lines_instead_of_buying(self, env, tmp_path):
        TestRecheckClv().graded_week(env)
        self.saved(tmp_path, ["alternate_spreads"], GEORGIA_ALTS)
        client = FakeClient()
        env.run(client, SUNDAY_NIGHT, only_week=5, recheck_clv=True)
        assert client.event_calls == []
        assert env.picks()[0].clv_pct_same_book == pytest.approx(0.0606, abs=1e-4)

    def test_only_the_markets_not_saved_are_bought(self, env, tmp_path):
        TestRecheckClv().graded_week(env)
        self.saved(tmp_path, ["alternate_totals"], GEORGIA_ALTS)
        client = FakeClient()
        env.run(client, SUNDAY_NIGHT, only_week=5, recheck_clv=True)
        assert [c["markets"] for c in client.event_calls] == [["alternate_spreads"]]

    def test_a_file_that_didnt_ask_for_every_book_is_bought_again(self, env, tmp_path):
        TestRecheckClv().graded_week(env)
        self.saved(tmp_path, ["alternate_spreads"], GEORGIA_ALTS, books=["fanduel"], name="a")
        self.saved(tmp_path, ["alternate_spreads"], GEORGIA_ALTS, books=None, name="b")   # older, no Pinnacle in it
        client = FakeClient()
        env.run(client, SUNDAY_NIGHT, only_week=5, recheck_clv=True)
        assert len(client.event_calls) == 1


def test_one_espn_read_is_kept_for_the_rest_of_the_run(monkeypatch):
    """Nov 15, 2026: an SSL error in a later step mustn't undo an earlier step's kickoff correction."""
    from src import schedule_check as sc
    team = lambda loc, mascot: {"name": f"{loc} {mascot}", "location": loc, "mascot": mascot}
    listed = datetime(2026, 11, 14, 21, 15, tzinfo=timezone.utc)
    moved = datetime(2026, 11, 15, 18, 0, tzinfo=timezone.utc)
    calls = []

    def fetch(day):
        calls.append(day)
        if len(calls) > 5:                       # every read after the first round fails
            raise requests.exceptions.SSLError("dropped")
        return [{"home": team("Oklahoma", "Sooners"), "away": team("Ole Miss", "Rebels"), "kickoff": moved}] \
            if day == moved.astimezone(sc.EASTERN).date() else []

    monkeypatch.setattr(sc, "fetch_espn_day", fetch)
    monkeypatch.setattr(sc, "_espn_days", {})
    games = [("om", "Oklahoma Sooners", "Ole Miss Rebels", listed)]
    assert sc.espn_kickoff_corrections(games)[0] == {"om": moved}
    assert sc.espn_kickoff_corrections(games)[0] == {"om": moved} and len(calls) == 5


def test_two_pending_weeks_are_both_processed(env):
    """Nov 23, 2026: a variable reused inside the week loop crashed the run when two weeks were pending."""
    env.log()                                                        # Week 5, Auburn @ Georgia
    env.log(week=6, **IOWA)                                          # Week 6, also started, also not sent
    client = FakeClient(scores=[GEORGIA_FINAL, IOWA_FINAL])
    report = env.run(client, SATURDAY_NIGHT)
    assert [w.week for w in report.weeks] == [5, 6]
