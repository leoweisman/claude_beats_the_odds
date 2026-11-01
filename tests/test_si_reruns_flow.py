"""
The Self-Improving deferral re-runs end to end (Week 10, 2026 on): the Tuesday
run schedules each deferral at its chosen time, and the re-run batch decides
it, moves it once, or passes when it is too late. Claude, CFBD, ESPN, rankings
and odds are all replaced — no network, no Claude.
"""

from datetime import datetime, timezone
from unittest.mock import patch

import pytest

from src.claude_runner import ClaudeRun
from src.deep_dive import DeepDiveResult
from src.game_filter import EASTERN
from src.game_log import get_analyzed_games
from src.pick_logger import get_latest_session, get_picks
from src.rankings import RankingsStatus
from src.ratings import Ratings
from src.self_improving import lessons as L
from src.self_improving import reruns as rr
from src.self_improving.sunday_lines import save_sunday_snapshot
from src.self_improving.weekly import SIPaths, run_si_followup_job, run_si_rerun_batch, run_si_weekly_job
from tests.test_pick_logger import make_pick
from tests.test_si_weekly import ANALYSIS, CONFIG, RANKINGS, FakeBuilder, FakeClient, _game

TUESDAY_11PM = datetime(2026, 11, 4, 4, 0, tzinfo=timezone.utc)           # Tue Nov 3, 11 PM Eastern (EST)
GAMES = [_game("g1", "Georgia Bulldogs", "Alabama Crimson Tide", "2026-11-07T20:30:00Z")]   # Sat 3:30 PM ET
CFBD = object.__new__(type("C", (), {"calls_made": 0}))


def et(day, hour, minute=0):
    return datetime(2026, 11, day, hour, minute, tzinfo=EASTERN)


@pytest.fixture
def env(tmp_path):
    paths = SIPaths(root=tmp_path / "si", sunday_dir=tmp_path / "sunday", lessons_dir=tmp_path / "lessons")
    save_sunday_snapshot(GAMES, 10, 2026, datetime(2026, 11, 1, 17, 0, tzinfo=timezone.utc), "live", paths.sunday_dir)
    L.save_cards({"seed": {"week": 5, "source": L.SEED_SOURCE, "card": "### SEED CARD"}}, paths.lessons_dir)
    seed = L.compose(10, 2026, "**1. Lesson.** (1 of 1)", L.load_cards(paths.lessons_dir), ["seed"])
    L.save_week(seed, "**1. Lesson.** (1 of 1)", "seed", [], paths.lessons_dir)
    status = RankingsStatus(fresh=True, team_count=2, as_of="2026-11-01", message="Ranked teams are from the AP Top 25.", poll="AP")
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


def deferral_block(rerun_at):
    return (f"\n---\nGAME: Georgia Bulldogs at Alabama Crimson Tide\nBET_TYPE: total\nDEFER: Is QB Milroe playing?\n"
            f"WAITING_FOR: SEC availability report, due Thursday 7:30 PM ET\nRERUN_AT: {rerun_at}\n"
            f"PICK_IF: If out: Under 55.5\n---\n")


def fake_dive(defer_at=None, pick_total=False):
    """A deep dive that picks the spread on Tuesday and, if asked, defers the total (RERUN_AT = defer_at)."""
    calls = []

    def dive(game, week, season, **kw):
        calls.append({"id": game["id"], **kw})
        text = ANALYSIS + "\n---\nGAME: x\nBET_TYPE: spread\nSELECTION: Georgia Bulldogs -1.5\nSOURCES: a\n---\n"
        deferrals = []
        if defer_at is not None and kw.get("allow_defer"):
            text += deferral_block(defer_at)
            deferrals = [{"game": "Georgia Bulldogs at Alabama Crimson Tide", "game_id": game["id"], "bet_type": "total",
                          "reason": "Is QB Milroe playing?", "waiting_for": "SEC availability report, due Thursday 7:30 PM ET",
                          "pick_if": "If out: Under 55.5"}]
        if kw.get("only_bet_types"):           # a re-run: only the total is decided
            picks = [make_pick(game_id=game["id"], week=week, home_team=game["home_team"], away_team=game["away_team"],
                               bet_type="total", selection="Under 55.5", selection_side="under", line=55.5,
                               pull_timing=kw["pull_timing"])] if pick_total and not deferrals else []
            passes = [] if (pick_total or deferrals) else [{"game": "x", "game_id": game["id"], "bet_type": "total",
                                                           "reason": "QB plays; no edge."}]
        else:
            picks = [make_pick(game_id=game["id"], week=week, home_team=game["home_team"], away_team=game["away_team"],
                               selection="Georgia Bulldogs -1.5", selection_side="away", line=-1.5)]
            passes = []
        run = ClaudeRun(ok=True, text=text, searches=6, fetches=8, num_turns=20)
        return DeepDiveResult(game=game, run=run, picks=picks, passes=passes, deferrals=deferrals)

    dive.calls = calls
    return dive


def run_tuesday(paths, dive):
    with patch("src.self_improving.weekly.run_deep_dive", side_effect=dive):
        return run_si_weekly_job(CONFIG, FakeClient(GAMES), cfbd=CFBD, now=TUESDAY_11PM, paths=paths)


def run_batch(paths, dive, when, earlier_pulls=None, client=None):
    due, missed = rr.claim_due(paths.root, when)
    with patch("src.self_improving.weekly.run_deep_dive", side_effect=dive):
        report = run_si_rerun_batch(CONFIG, client or FakeClient(GAMES), due, rr.slot_label(when), cfbd=CFBD,
                                    now=when, paths=paths, earlier_pulls=earlier_pulls, missed=missed)
    return report, due, missed


def test_tuesday_schedules_each_deferral_at_its_chosen_time(env):
    dive = fake_dive(defer_at="Thursday Nov 5, 7:45 PM ET")
    report = run_tuesday(env, dive)
    prompt = dive.calls[0]["prompt"]
    assert "RERUN_AT:" in prompt and "later than Sat Nov 7, 2:00 PM ET (90 minutes before kickoff)" in prompt
    [item] = rr.load_schedule(env.root, 10, 2026)
    assert item["rerun_at_text"] == "Thu Nov 5, 7:45 PM ET" and item["status"] == "scheduled" and item["attempt"] == 1
    assert report.deferrals[0]["rerun_at_text"] == "Thu Nov 5, 7:45 PM ET"
    session = get_latest_session("ncaaf", 10, 2026, env.picks_dir, stage="main")
    assert session["deferrals"][0]["rerun_at_text"] == "Thu Nov 5, 7:45 PM ET"
    assert any("re-runs at the time shown" in n for n in report.notes)
    # The old Thursday follow-up does nothing from Week 10
    client = FakeClient(GAMES)
    assert run_si_followup_job(CONFIG, client, now=et(5, 21), paths=env).nothing_to_do and client.calls == 0


def test_an_unusable_time_falls_back_to_thursday_9pm_and_the_email_says_so(env):
    report = run_tuesday(env, fake_dive(defer_at="after the report comes out"))
    assert rr.load_schedule(env.root, 10, 2026)[0]["rerun_at_text"] == "Thu Nov 5, 9:00 PM ET"
    assert any("default time, Thu Nov 5, 9:00 PM ET" in n for n in report.notes)


def test_the_rerun_decides_only_the_deferred_bet_and_sees_the_weeks_earlier_pulls(env):
    run_tuesday(env, fake_dive(defer_at="Thursday Nov 5, 7:45 PM ET"))
    board = [dict(GAMES[0], bookmakers=[])]
    rerun = fake_dive(pick_total=True)
    report, due, _ = run_batch(env, rerun, et(5, 19, 45), earlier_pulls=[("Wed 9p", et(4, 21), board)])
    call = rerun.calls[0]
    assert call["only_bet_types"] == {"total"} and call["allow_defer"] is True
    assert call["pull_timing"] == "rerun_20261105T1945"
    assert "Re-run of deferred decision(s)" in call["prompt"] and "Wed 9p" in call["prompt"]
    assert "you may instead move the re-run of a deferred" in call["prompt"]
    picks = [p for p in get_picks(sport="ncaaf", season=2026, week=10, db_path=env.db_path)
             if p.pull_timing == "rerun_20261105T1945"]
    assert [p.selection for p in picks] == ["Under 55.5"]
    records = {g.pull_timing for g in get_analyzed_games("ncaaf", 2026, 10, env.db_path)}
    assert records == {"standard", "rerun_20261105T1945"}
    assert rr.load_schedule(env.root, 10, 2026)[0]["status"] == "done"
    assert rr.load_schedule(env.root, 10, 2026)[0]["result"] == "pick"
    assert report.stage == "rerun" and get_latest_session("ncaaf", 10, 2026, env.picks_dir, stage="rerun")["notes"]


def test_a_rerun_may_move_once_and_the_second_look_must_decide(env):
    run_tuesday(env, fake_dive(defer_at="Thursday Nov 5, 7:45 PM ET"))
    first = fake_dive(defer_at="Friday Nov 6, 11:00 AM ET")
    report, _, _ = run_batch(env, first, et(5, 19, 45))
    items = rr.load_schedule(env.root, 10, 2026)
    assert [i["status"] for i in items] == ["moved", "scheduled"]
    assert items[1]["attempt"] == 2 and items[1]["rerun_at_text"] == "Fri Nov 6, 11:00 AM ET"
    assert report.deferrals and report.deferrals[0]["rerun_at_text"] == "Fri Nov 6, 11:00 AM ET"

    second = fake_dive(defer_at="Saturday Nov 7, 1:00 PM ET")          # tries to move again: not allowed
    report, _, _ = run_batch(env, second, et(6, 11))
    call = second.calls[0]
    assert call["allow_defer"] is False and "can't be moved again" in call["prompt"]
    assert rr.load_schedule(env.root, 10, 2026)[1]["status"] == "done"
    assert any(p.get("bet_type") == "total" for p in report.passes)    # no decision given: a pass


def test_too_late_is_a_pass_with_no_api_calls(env):
    run_tuesday(env, fake_dive(defer_at="Thursday Nov 5, 7:45 PM ET"))
    client = FakeClient(GAMES)
    report, due, missed = run_batch(env, fake_dive(), et(7, 14, 15), client=client)
    assert not due and len(missed) == 1 and client.calls == 0
    assert report.passes[0]["bet_type"] == "total" and "90 minutes before kickoff" in report.passes[0]["reason"]


def test_the_tuesday_email_puts_the_rerun_times_up_front(env):
    from src.notifier import _build_text_body
    report = run_tuesday(env, fake_dive(defer_at="Thursday Nov 5, 7:45 PM ET"))
    text = _build_text_body([], [], "College Football Self-Improving", "Week 10", 2026, [], [], [], report.analyzed,
                            report.deferrals, "No picks.")
    assert "DEFERRED — RE-RUN TIMES" in text and "Deferred (re-run times below): 1" in text
    assert "  - Thu Nov 5, 7:45 PM ET: " in text
    # A Control deferral (no re-run time) still reads as before
    control = _build_text_body([], [], "College Football Control", "Week 10", 2026, [], [], [], [],
                               [{"game": "A at B", "bet_type": "total", "waiting_for": "report", "pick_if": "Under"}],
                               "No picks.")
    assert "DEFERRED TO THURSDAY" in control and "Deferred to Thursday: 1" in control


def test_lessons_count_a_deferred_bet_with_its_rerun_decision(env):
    from src.data_models import AnalyzedGame
    from src.game_log import log_analyzed_games
    base = dict(game_id="g1", sport="ncaaf", season=2026, week=10, home_team="Alabama Crimson Tide",
                away_team="Georgia Bulldogs", market_total=55.5, fair_total=53.5, closing_total=54.5)
    log_analyzed_games([AnalyzedGame(pull_timing="standard", total_decision="defer", **base),
                        AnalyzedGame(pull_timing="rerun_20261105T1945", total_decision="defer", **base),
                        AnalyzedGame(pull_timing="rerun_20261106T1100", total_decision="pass", **base)], env.db_path)
    bets = [b for b in L.decided_bets(11, 2026, env.db_path) if b.bet_type == "total"]
    assert len(bets) == 1 and bets[0].decision == "pass" and bets[0].game.pull_timing == "rerun_20261106T1100"
