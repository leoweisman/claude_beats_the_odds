"""
Tests for the Self-Improving weekly run and Thursday follow-up. Claude, CFBD,
ESPN, rankings and odds are all replaced — no network, no Claude.
"""

from datetime import datetime, timezone
from unittest.mock import patch

import pytest

from src.claude_runner import ClaudeRun
from src.deep_dive import DeepDiveResult
from src.game_log import get_analyzed_games
from src.pick_logger import get_latest_session, get_picks
from src.rankings import RankingsStatus
from src.ratings import Ratings
from src.self_improving import lessons as L
from src.self_improving.data_pack import DataPack
from src.self_improving.records import get_game_extras, get_pick_extras
from src.self_improving.sunday_lines import save_sunday_snapshot
from src.self_improving.weekly import SIPaths, run_si_followup_job, run_si_weekly_job
from tests.test_game_filter import ranked
from tests.test_pick_logger import make_pick

CONFIG = {"season": {"year": 2026, "week_0_start": "2026-08-29"}, "analysis": {}}
TUESDAY_11PM = datetime(2026, 10, 7, 3, 0, tzinfo=timezone.utc)      # Tue Oct 6, 11 PM Eastern
THURSDAY_8PM = datetime(2026, 10, 9, 0, 0, tzinfo=timezone.utc)
RANKINGS = [ranked(1, "Georgia", "Bulldogs"), ranked(6, "Alabama", "Crimson Tide")]


def _game(game_id, away, home, kickoff):
    return {"id": game_id, "commence_time": kickoff, "home_team": home, "away_team": away, "bookmakers": []}


GAMES = [_game("g1", "Georgia Bulldogs", "Alabama Crimson Tide", "2026-10-10T23:30:00Z"),
         _game("g2", "Kansas Jayhawks", "Utah Utes", "2026-10-11T02:15:00Z"),        # not in scope
         _game("g3", "Auburn Tigers", "Georgia Tech Yellow Jackets", "2026-10-10T16:00:00Z")]  # not in scope


class FakeClient:
    def __init__(self, games=GAMES):
        self.games, self.calls = games, 0

    def fetch_odds(self, sport, snapshot_dir=None, **kw):
        self.calls += 1
        return self.games


class FakeBuilder:
    def __init__(self, cfbd, season, week, now=None):
        self.now, self.fbs, self.problems = now or TUESDAY_11PM, set(range(138)), []

    def load(self):
        pass

    def build(self, game, preview=None):
        return DataPack(text=f"PACK FOR {game['id']}", cfbd_game_id=1)


ANALYSIS = """MARKET_READ
IMPLIED_SCORE: Alabama 27.5, Georgia 29.5
MOVEMENT: Spread moved a point toward Georgia since Sunday.
LIKELY_REASON: Sharp money after the poll.
END_MARKET_READ
"""


def fake_dive(defer_for=()):
    calls = []

    def dive(game, week, season, **kw):
        calls.append({"id": game["id"], **kw})
        run = ClaudeRun(ok=True, text=ANALYSIS + "\n---\nGAME: x\nBET_TYPE: spread\nSELECTION: Georgia Bulldogs -1.5\n"
                        "PATTERN_CHECK: none — no lesson applies.\nSOURCES: a\n---\n",
                        searches=6, fetches=8, num_turns=20, other_tools={"mcp__cfbd__team_drives": 3})
        picks = [make_pick(game_id=game["id"], week=week, home_team=game["home_team"], away_team=game["away_team"],
                           selection="Georgia Bulldogs -1.5", selection_side="away", line=-1.5,
                           pull_timing=kw.get("pull_timing", "standard"))]
        deferrals = [{"game": "Georgia Bulldogs at Alabama Crimson Tide", "game_id": game["id"], "bet_type": "total",
                      "reason": "QB status", "waiting_for": "Wed report", "pick_if": "Under 55.5 if out"}] \
            if game["id"] in defer_for and kw.get("allow_defer") else []
        return DeepDiveResult(game=game, run=run, picks=picks, passes=[], deferrals=deferrals)

    dive.calls = calls
    return dive


@pytest.fixture
def env(tmp_path):
    """Paths with a Sunday snapshot and seeded lessons, plus every outside service replaced."""
    paths = SIPaths(root=tmp_path / "si", sunday_dir=tmp_path / "sunday", lessons_dir=tmp_path / "lessons")
    save_sunday_snapshot(GAMES, 6, 2026, datetime(2026, 10, 4, 16, 0, tzinfo=timezone.utc), "live", paths.sunday_dir)
    L.save_cards({"seed": {"week": 5, "source": L.SEED_SOURCE, "card": "### SEED CARD"}}, paths.lessons_dir)
    seed = L.compose(6, 2026, "**1. Lesson.** (1 of 1)", L.load_cards(paths.lessons_dir), ["seed"])
    L.save_week(seed, "**1. Lesson.** (1 of 1)", "seed", [], paths.lessons_dir)

    status = RankingsStatus(fresh=True, team_count=2, as_of="2026-10-04", message="Ranked teams are from the AP Top 25.", poll="AP")
    patches = [
        patch("src.self_improving.weekly.update_rankings", return_value=status),
        patch("src.self_improving.weekly.load_rankings", return_value=RANKINGS),
        patch("src.self_improving.weekly.load_rankings_file", return_value={"teams": [], "poll": "AP", "as_of": ""}),
        patch("src.self_improving.weekly.load_ratings", return_value=Ratings(available=False, message="none")),
        patch("src.self_improving.weekly.load_espn_games", return_value=(None, "")),
        patch("src.self_improving.weekly.run_schedule_check", return_value=([], "")),
        patch("src.self_improving.weekly.schedule_section", return_value=["schedule"]),
        patch("src.self_improving.weekly.PackBuilder", FakeBuilder),
        patch("src.self_improving.weekly.fetch_preview", return_value=None),
    ]
    for p in patches:
        p.start()
    yield paths
    for p in patches:
        p.stop()


def run_tuesday(paths, dive, client=None, **kw):
    with patch("src.self_improving.weekly.run_deep_dive", side_effect=dive):
        return run_si_weekly_job(CONFIG, client or FakeClient(), cfbd=object.__new__(type("C", (), {"calls_made": 0})),
                                 now=TUESDAY_11PM, paths=paths, **kw)


def test_only_in_scope_games_get_a_deep_dive_with_the_pack_movement_lessons_and_tool(env):
    dive = fake_dive()
    report = run_tuesday(env, dive)
    assert [c["id"] for c in dive.calls] == ["g1"]
    call = dive.calls[0]
    prompt = call["prompt"]
    assert "PACK FOR g1" in prompt and "### SEED CARD" in prompt and "**1. Lesson.** (1 of 1)" in prompt
    assert "Sunday noon" in prompt and "Tuesday" in prompt
    assert call["mcp_config"]["mcpServers"]["cfbd"]["args"][4] == "15"     # the lookup cap
    assert call["allow_defer"] is True and call["scan_flagged"] is None
    assert len(report.logged) == 1 and report.week == 6


def test_everything_is_written_to_the_self_improving_folders_only(env):
    run_tuesday(env, fake_dive())
    picks = get_picks(sport="ncaaf", season=2026, week=6, db_path=env.db_path)
    assert len(picks) == 1
    games = get_analyzed_games("ncaaf", 2026, 6, env.db_path)
    assert games[0].prompt_version.startswith("si-deep-dive-")
    extras = get_game_extras(2026, 6, env.db_path)[0]
    assert extras["market_movement"] == "Spread moved a point toward Georgia since Sunday." and extras["cfbd_lookups"] == 3
    assert get_pick_extras(env.db_path)[picks[0].pick_id]["pattern_check"] == "none — no lesson applies."
    assert list((env.root / "data_packs").rglob("*.md"))
    assert get_latest_session("ncaaf", 6, 2026, env.picks_dir, stage="main")["games"][0]["game_id"] == "g1"


def test_missed_sunday_pull_is_bought(env):
    for f in env.sunday_dir.glob("*.json"):
        f.unlink()
    with patch("src.self_improving.weekly.buy_missed_sunday_lines") as buy:
        report = run_tuesday(env, fake_dive())
    buy.assert_called_once()
    assert any("no Sunday-noon line" in n or "bought" in n for n in report.notes)


def test_retry_skips_games_already_done_and_keeps_the_first_runs_deferrals(env):
    run_tuesday(env, fake_dive(defer_for=("g1",)))
    second = fake_dive()
    run_tuesday(env, second, skip_game_ids={"g1"})
    assert second.calls == []
    assert get_latest_session("ncaaf", 6, 2026, env.picks_dir, stage="main")["deferrals"][0]["game_id"] == "g1"


def test_followup_does_nothing_without_deferrals(env):
    run_tuesday(env, fake_dive())
    client = FakeClient()
    report = run_si_followup_job(CONFIG, client, now=THURSDAY_8PM, paths=env)
    assert report.nothing_to_do and client.calls == 0


def test_followup_decides_only_the_deferred_bet_with_three_point_movement(env):
    run_tuesday(env, fake_dive(defer_for=("g1",)))
    thursday = fake_dive()
    with patch("src.self_improving.weekly.run_deep_dive", side_effect=thursday):
        report = run_si_followup_job(CONFIG, FakeClient(), cfbd=object.__new__(type("C", (), {"calls_made": 0})),
                                     now=THURSDAY_8PM, paths=env)
    call = thursday.calls[0]
    assert call["only_bet_types"] == {"total"} and call["allow_defer"] is False
    assert call["pull_timing"] == "followup"
    assert "Thursday follow-up" in call["prompt"] and "Thursday" in call["prompt"]
    assert report.stage == "followup"


def test_two_games_with_the_same_selection_each_keep_their_own_pattern_check(env):
    """Week 7, 2026: two 'Under 43.5' picks got each other's PATTERN_CHECK and EST_WIN_PROB."""
    games = [GAMES[0], _game("g4", "Texas Longhorns", "Georgia Bulldogs", "2026-10-10T19:30:00Z")]

    def dive(game, week, season, **kw):
        text = (ANALYSIS + f"\n---\nGAME: x\nBET_TYPE: total\nSELECTION: Under 43.5\nEST_WIN_PROB: {game['id']} 53%\n"
                f"PATTERN_CHECK: check for {game['id']}\nSOURCES: a\n---\n")
        run = ClaudeRun(ok=True, text=text, searches=6, fetches=8, num_turns=20)
        picks = [make_pick(game_id=game["id"], week=week, home_team=game["home_team"], away_team=game["away_team"],
                           bet_type="total", selection="Under 43.5", selection_side="under", line=43.5)]
        return DeepDiveResult(game=game, run=run, picks=picks, passes=[], deferrals=[])

    report = run_tuesday(env, dive, client=FakeClient(games))
    assert len(report.logged) == 2
    extras = get_pick_extras(env.db_path)
    for pick in report.logged:
        assert extras[pick.pick_id]["pattern_check"] == f"check for {pick.game_id}"
        assert extras[pick.pick_id]["est_win_prob"] == f"{pick.game_id} 53%"
