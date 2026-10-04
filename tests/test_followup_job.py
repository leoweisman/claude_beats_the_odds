"""
Tests for the Thursday follow-up on deferred decisions. Claude, ESPN, the
ratings page and the odds API are all replaced — no network, no Claude.
"""

from datetime import datetime, timezone
from unittest.mock import patch

import pytest

from src.claude_runner import ClaudeRun
from src.deep_dive import DeepDiveResult
from src.followup_job import followup_note, run_followup_job
from src.game_log import get_analyzed_games, log_analyzed_games
from src.pick_logger import get_latest_session, get_picks, log_session
from src.pick_parser import FairLine
from src.ratings import Ratings
from tests.test_exports import game as analyzed_game
from tests.test_pick_logger import make_pick
from tests.test_weekly_job import CONFIG, FOUR_GAMES, FOUR_RANKINGS, FakeOddsClient

THURSDAY_8PM = datetime(2026, 10, 2, 0, 0, tzinfo=timezone.utc)     # Thu Oct 1, 8 PM ET (week 5)
DEFERRAL = {"game": "Georgia Tech Yellow Jackets at Clemson Tigers", "game_id": "g2", "bet_type": "total",
            "reason": "Is Clemson's QB playing?", "waiting_for": "Wednesday's practice report",
            "pick_if": "If he sits: Under 47.5, play to -115", "scan_flagged": True}


class CountingClient(FakeOddsClient):
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.calls = 0

    def fetch_odds(self, sport):
        self.calls += 1
        return super().fetch_odds(sport)


class FakeFollowupDive:
    """Stands in for run_deep_dive in the follow-up; picks the deferred total."""

    def __init__(self, pick=True):
        self.calls, self.pick = [], pick

    def __call__(self, game, week, season, **kw):
        self.calls.append({"id": game["id"], **kw})
        run = ClaudeRun(ok=True, text="x", searches=8, fetches=6, num_turns=18, cost_usd=0.7, model="claude-opus-5-5")
        label = f"{game['away_team']} at {game['home_team']}"
        picks = [make_pick(game_id=game["id"], home_team=game["home_team"], away_team=game["away_team"],
                           bet_type="total", selection="Under 47.5", selection_side="under", line=47.5,
                           odds=-110, play_to_odds=-115, pull_timing="followup",
                           scan_flagged=kw.get("scan_flagged"))] if self.pick else []
        return DeepDiveResult(game=game, run=run, picks=picks, scan_flagged=kw.get("scan_flagged"),
                              fair_line=FairLine(home_spread=-6.5, total=45.5, home_win_pct=70))


@pytest.fixture
def env(tmp_path):
    def run(dive=None, client=None, now=THURSDAY_8PM, **kw):
        dive = dive or FakeFollowupDive()
        client = client or CountingClient()
        with patch("src.followup_job.run_deep_dive", side_effect=dive), \
             patch("src.followup_job.load_rankings", return_value=FOUR_RANKINGS), \
             patch("src.followup_job.load_rankings_file",
                   return_value={"teams": FOUR_RANKINGS, "poll": "AP", "as_of": "2026-09-27T07:00Z"}), \
             patch("src.followup_job.load_ratings", return_value=Ratings(available=False)), \
             patch("src.followup_job.load_espn_games", return_value=([], "")):
            report = run_followup_job(CONFIG, client, now=now, db_path=tmp_path / "t.db",
                                      picks_dir=tmp_path / "picks", save_dir=tmp_path / "dd", **kw)
        return report, dive, client

    def tuesday(deferrals):
        log_session("ncaaf", 5, 2026, [], [], tmp_path / "picks", deferrals=deferrals, stage="main",
                    games=[{"game": "Georgia Tech Yellow Jackets at Clemson Tigers", "game_id": "g2",
                            "scan_flagged": True, "picks": 0, "passes": 2}])

    run.tuesday, run.tmp = tuesday, tmp_path
    return run


def test_nothing_deferred_means_nothing_happens(env):
    env.tuesday([])
    report, dive, client = env()
    assert report.nothing_to_do is True and "nothing to do" in report.message
    assert client.calls == 0 and dive.calls == []
    assert get_picks(db_path=env.tmp / "t.db") == []


def test_no_tuesday_session_at_all_is_also_nothing_to_do(env):
    report, _, client = env()
    assert report.nothing_to_do is True and client.calls == 0


def test_deferred_game_gets_a_follow_up_with_tuesdays_context(env):
    env.tuesday([DEFERRAL])
    log_analyzed_games([analyzed_game(game_id="g2", home_team="Clemson Tigers",
                                      away_team="Georgia Tech Yellow Jackets", week=5,
                                      fair_home_spread=-7.0, fair_total=46.5, fair_home_win_pct=72)], env.tmp / "t.db")
    report, dive, client = env()

    assert client.calls == 1 and [c["id"] for c in dive.calls] == ["g2"]
    call = dive.calls[0]
    assert call["allow_defer"] is False and call["only_bet_types"] == {"total"}
    assert call["pull_timing"] == "followup" and call["scan_flagged"] is True
    note = call["extra_note"]
    assert "Is Clemson's QB playing?" in note and "Wednesday's practice report" in note
    assert "Tuesday said it would bet: If he sits: Under 47.5, play to -115" in note
    assert "Clemson Tigers -7, total 46.5, Clemson Tigers 72% to win" in note       # Tuesday's fair line

    picks = get_picks(db_path=env.tmp / "t.db")
    assert [(p.selection, p.pull_timing) for p in picks] == [("Under 47.5", "followup")]
    followup_rows = [g for g in get_analyzed_games(db_path=env.tmp / "t.db") if g.pull_timing == "followup"]
    assert len(followup_rows) == 1 and followup_rows[0].fair_total == 45.5
    assert followup_rows[0].total_decision == "pick: Under 47.5"
    assert followup_rows[0].prompt_version.endswith("-followup")
    session = get_latest_session("ncaaf", 5, 2026, env.tmp / "picks", stage="followup")
    assert session["stage"] == "followup" and session["games"][0]["picks"] == 1
    assert any("Thursday follow-up on 1 decision(s)" in n for n in report.notes)


def test_no_final_decision_becomes_a_pass(env):
    env.tuesday([DEFERRAL])
    report, _, _ = env(dive=FakeFollowupDive(pick=False))
    assert report.picks == []
    assert report.passes[0]["bet_type"] == "total" and "treated as a pass" in report.passes[0]["reason"]


def test_game_that_already_kicked_off_is_skipped_and_reported(env):
    env.tuesday([DEFERRAL])
    after_kickoff = datetime(2026, 10, 3, 20, 0, tzinfo=timezone.utc)
    report, dive, _ = env(now=after_kickoff, week=5)
    assert dive.calls == [] and "kicked off before the follow-up" in report.rejected[0]


def test_it_runs_once_per_week_unless_asked_to_rerun(env):
    env.tuesday([DEFERRAL])
    env()
    report, dive, client = env()
    assert report.nothing_to_do is True and "already run" in report.message
    assert dive.calls == [] and client.calls == 0
    report, dive, _ = env(rerun=True)
    assert len(dive.calls) == 1
    assert len(get_picks(db_path=env.tmp / "t.db")) == 1           # not logged twice


def test_followup_note_without_a_tuesday_record():
    note = followup_note([DEFERRAL], None)
    assert "Its Tuesday fair line was: none recorded." in note
    assert "Deferring again is not possible" in note
