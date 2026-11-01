"""Tests for the Self-Improving data pack's calculations and line movement (no API calls)."""

from datetime import datetime, timezone

from src.self_improving.data_pack import (
    aggregate_drives,
    aggregate_efficiency,
    aggregate_havoc,
    aggregate_scoring,
    drive_points,
    closing_line,
    fbs_game_ids,
    game_log_rows,
    qb_game_log,
    rank_values,
)
from src.self_improving.line_movement import book_lines, format_line_movement, implied_score

FBS = {"Alpha", "Beta"}
GAMES = [
    {"id": 1, "week": 1, "completed": True, "homeTeam": "Alpha", "awayTeam": "Beta", "homePoints": 31,
     "awayPoints": 17, "neutralSite": False, "startDate": "2026-09-05T16:00:00Z"},
    {"id": 2, "week": 2, "completed": True, "homeTeam": "Alpha", "awayTeam": "Cupcake State", "homePoints": 70,
     "awayPoints": 0, "neutralSite": False, "startDate": "2026-09-12T16:00:00Z"},
    {"id": 3, "week": 3, "completed": False, "homeTeam": "Beta", "awayTeam": "Alpha"},
]


def test_rank_values_handles_direction_ties_and_missing():
    values = {"A": 0.3, "B": 0.1, "C": 0.3, "D": None}
    assert rank_values(values, higher_is_better=True) == {"A": 1, "C": 1, "B": 3}
    assert rank_values(values, higher_is_better=False) == {"B": 1, "A": 2, "C": 2}


def test_fcs_games_are_left_out_of_efficiency():
    keep = fbs_game_ids(GAMES, FBS)
    assert keep == {1}
    stats = [
        {"gameId": 1, "team": "Alpha", "offense": {"plays": 60, "ppa": 0.2, "successRate": 0.5}, "defense": {"plays": 50, "ppa": 0.0}},
        {"gameId": 2, "team": "Alpha", "offense": {"plays": 70, "ppa": 0.9, "successRate": 0.8}, "defense": {"plays": 40, "ppa": -0.9}},
    ]
    eff = aggregate_efficiency(stats, keep)
    assert eff["Alpha"]["games"] == 1
    assert eff["Alpha"]["offense"]["ppa"] == 0.2
    assert eff["Alpha"]["offense"]["plays"] == 60


def test_efficiency_is_weighted_by_plays():
    stats = [
        {"gameId": 1, "team": "Alpha", "offense": {"plays": 60, "ppa": 0.2}},
        {"gameId": 4, "team": "Alpha", "offense": {"plays": 20, "ppa": 0.6}},
    ]
    eff = aggregate_efficiency(stats, {1, 4})
    assert abs(eff["Alpha"]["offense"]["ppa"] - 0.3) < 1e-9


def test_havoc_rates_made_and_allowed():
    rows = [{"gameId": 1, "team": "Alpha", "offense": {"totalHavocEvents": 6, "totalPlays": 60},
             "defense": {"totalHavocEvents": 10, "totalPlays": 50}}]
    havoc = aggregate_havoc(rows, {1})
    assert havoc["Alpha"] == {"made": 0.2, "allowed": 0.1}


def test_drive_figures():
    drives = [
        # Alpha drive to the 20 ending in a TD (7 points): a scoring opportunity
        {"gameId": 1, "offense": "Alpha", "defense": "Beta", "startYardsToGoal": 75, "endYardsToGoal": 0,
         "startOffenseScore": 0, "endOffenseScore": 7, "plays": 10, "elapsed": {"minutes": 4, "seconds": 0}},
        # Alpha drive that stalls at its own 45: not an opportunity
        {"gameId": 1, "offense": "Alpha", "defense": "Beta", "startYardsToGoal": 80, "endYardsToGoal": 55,
         "startOffenseScore": 7, "endOffenseScore": 7, "plays": 5, "elapsed": {"minutes": 2, "seconds": 30}},
        # A drive in an FCS game is ignored
        {"gameId": 2, "offense": "Alpha", "defense": "Cupcake State", "startYardsToGoal": 30, "endYardsToGoal": 0,
         "startOffenseScore": 0, "endOffenseScore": 7, "plays": 3, "elapsed": {"minutes": 1, "seconds": 0}},
    ]
    d = aggregate_drives(drives, {1})
    assert d["Alpha"]["ppo"] == 7.0
    assert d["Beta"]["ppo_allowed"] == 7.0
    assert d["Alpha"]["start"] == 22.5               # (25 + 20) / 2 yards from own goal
    assert d["Alpha"]["seconds_per_play"] == 26.0    # 390 seconds / 15 plays
    assert d["Alpha"]["plays_per_game"] == 15


def test_closing_line_prefers_draftkings():
    row = {"lines": [{"provider": "Bovada", "spread": -3}, {"provider": "DraftKings", "spread": -3.5}]}
    assert closing_line(row)["provider"] == "DraftKings"
    assert closing_line({"lines": [{"provider": "Other", "spread": 1}]})["provider"] == "Other"
    assert closing_line(None) is None


def test_game_log_shows_results_against_the_close_from_the_teams_side():
    lines = {1: {"lines": [{"provider": "DraftKings", "spread": -10.5, "overUnder": 50.5}]},
             2: {"lines": [{"provider": "DraftKings", "spread": -45.5, "overUnder": 60.5}]}}
    alpha = game_log_rows("Alpha", GAMES, lines, {"Beta": 40}, FBS)
    assert alpha[0] == ["Wk 1", "H", "Beta (SP+ #40)", "W 31-17", "-10.5 (covered by 3.5)", "50.5 (under by 2.5)"]
    assert alpha[1][2] == "Cupcake State (FCS)"
    assert alpha[1][4] == "-45.5 (covered by 24.5)" and alpha[1][5] == "60.5 (over by 9.5)"
    assert len(alpha) == 2   # the unplayed game is left out
    beta = game_log_rows("Beta", GAMES, lines, {}, FBS)
    assert beta[0][1] == "A" and beta[0][3] == "L 17-31" and beta[0][4] == "+10.5 (missed by 3.5)"


def test_qb_log_lists_passers_with_five_or_more_attempts():
    week = [{"teams": [{"team": "Alpha", "categories": [{"name": "passing", "types": [
        {"name": "C/ATT", "athletes": [{"name": "Starter", "stat": "20/30"}, {"name": "Backup", "stat": "3/6"},
                                       {"name": "Trick Play", "stat": "1/1"}]},
        {"name": "YDS", "athletes": [{"name": "Starter", "stat": "250"}, {"name": "Backup", "stat": "30"}, {"name": "Trick Play", "stat": "40"}]},
        {"name": "TD", "athletes": [{"name": "Starter", "stat": "2"}, {"name": "Backup", "stat": "0"}, {"name": "Trick Play", "stat": "1"}]},
        {"name": "INT", "athletes": [{"name": "Starter", "stat": "1"}, {"name": "Backup", "stat": "0"}, {"name": "Trick Play", "stat": "0"}]},
    ]}]}]}]
    log = qb_game_log("Alpha", {4: week})
    assert log == ["Wk 4: Starter 20/30, 250 yds, 2 TD, 1 INT; Backup 3/6, 30 yds, 0 TD, 0 INT"]


def _odds_game(spread: float, spread_price: int, total: float) -> dict:
    return {"id": "e1", "home_team": "Alpha Alphas", "away_team": "Beta Betas", "bookmakers": [{
        "key": "fanduel", "title": "FanDuel", "markets": [
            {"key": "spreads", "outcomes": [{"name": "Alpha Alphas", "point": spread, "price": spread_price},
                                            {"name": "Beta Betas", "point": -spread, "price": -110}]},
            {"key": "totals", "outcomes": [{"name": "Over", "point": total, "price": -110},
                                           {"name": "Under", "point": total, "price": -110}]},
        ]}]}


def test_book_lines_and_implied_score():
    lines = book_lines(_odds_game(-3.5, -110, 51.5))
    assert lines["FanDuel"]["spread"] == (-3.5, -110, -110)
    assert lines["FanDuel"]["total"][0] == 51.5
    assert implied_score(-3.5, 51.5) == (27.5, 24.0)


def test_line_movement_table_marks_a_missing_pull():
    sunday = datetime(2026, 10, 4, 16, 0, tzinfo=timezone.utc)
    tuesday = datetime(2026, 10, 7, 3, 0, tzinfo=timezone.utc)
    text = format_line_movement(_odds_game(-4.5, -112, 52.5), [
        ("Sunday noon", sunday, _odds_game(-3.5, -110, 51.5)),
        ("Tuesday", tuesday, _odds_game(-4.5, -112, 52.5)),
    ])
    assert "-3.5 (-110)" in text and "-4.5 (-112)" in text
    assert "Implied by the current median line: Alpha Alphas 28.5, Beta Betas 24.0." in text
    missing = format_line_movement(_odds_game(-4.5, -112, 52.5), [
        ("Sunday noon", None, None), ("Tuesday", tuesday, _odds_game(-4.5, -112, 52.5))])
    assert "No line from: Sunday noon" in missing


def test_scoring_counts_every_point():
    """Final scores, not drive points: a pick-six and overtime count, FCS games don't."""
    drives = [
        # Alpha: two TD drives (14) and a field goal (3) = 17 offensive points of its 31
        {"gameId": 1, "offense": "Alpha", "defense": "Beta", "startOffenseScore": 0, "endOffenseScore": 7},
        {"gameId": 1, "offense": "Alpha", "defense": "Beta", "startOffenseScore": 7, "endOffenseScore": 14},
        {"gameId": 1, "offense": "Alpha", "defense": "Beta", "startOffenseScore": 14, "endOffenseScore": 17},
        {"gameId": 1, "offense": "Alpha", "defense": "Beta", "startOffenseScore": 17, "endOffenseScore": 17},
        # Beta: 17 on its own drives
        {"gameId": 1, "offense": "Beta", "defense": "Alpha", "startOffenseScore": 0, "endOffenseScore": 7},
        {"gameId": 1, "offense": "Beta", "defense": "Alpha", "startOffenseScore": 7, "endOffenseScore": 14},
        {"gameId": 1, "offense": "Beta", "defense": "Alpha", "startOffenseScore": 14, "endOffenseScore": 17},
        {"gameId": 2, "offense": "Alpha", "defense": "Cupcake State", "startOffenseScore": 0, "endOffenseScore": 70},
    ]
    s = aggregate_scoring(GAMES, drives, {1})
    assert s["Alpha"]["games"] == 1 and s["Alpha"]["pts_pg"] == 31 and s["Alpha"]["allowed_pg"] == 17
    assert s["Alpha"]["total_pg"] == 48 and s["Alpha"]["drives_pg"] == 4
    assert s["Alpha"]["ppd"] == 17 / 4 and s["Alpha"]["ppd_allowed"] == 17 / 3
    assert s["Alpha"]["nonoffense_pg"] == 14                 # 31 final - 17 on its own drives
    assert s["Beta"]["nonoffense_pg"] == 0


def test_drive_points_are_cross_checked_when_cfbd_scores_are_wrong():
    def drive(n, result, start, end):
        return {"gameId": 1, "driveNumber": n, "offense": "USC", "defense": "Fresno",
                "driveResult": result, "startOffenseScore": start, "endOffenseScore": end}
    drives = [
        drive(1, "TD", 0, 7),
        drive(3, "TD", 0, 0),      # marked TD, score never moved, next drive still starts at 0: not a TD
        drive(5, "TD", 0, 16),     # start score wrong (should be 7): the next drive starts at 14, so 7
        drive(7, "TD", 14, 14),    # a real TD with a stale end score: the next drive starts at 21
        drive(9, "INT TD", 21, 28),  # a pick-six scores for the defense, never this offense
        drive(11, "FG", 21, 24),
        drive(13, "TD", 24, 40),   # last drive, impossible change: counted as 7
    ]
    assert drive_points(drives) == [7, 0, 7, 7, 0, 3, 7]
    # No result recorded: the score change, never below 0
    assert drive_points([{"startOffenseScore": 7, "endOffenseScore": 14}]) == [7]
    assert drive_points([{"startOffenseScore": 7, "endOffenseScore": 0}]) == [0]


def test_drive_points_use_the_previous_drive_when_the_start_already_counts_the_drive():
    def drive(n, result, start, end):
        return {"gameId": 1, "driveNumber": n, "offense": "UNM", "driveResult": result,
                "startOffenseScore": start, "endOffenseScore": end}
    drives = [
        drive(1, "TD", 0, 7),
        drive(3, "TD", 14, 14),    # start already includes this TD; no later drive: 14 - 7 from the previous drive
    ]
    assert drive_points(drives) == [7, 7]
    # A TD whose own change fits (6) but the next drive's start says 7 (the extra point was good)
    drives = [drive(1, "TD", 0, 6), drive(3, "PUNT", 7, 7)]
    assert drive_points(drives) == [7, 0]


def test_drive_score_check_flags_drives_over_the_final_and_big_gaps():
    from src.self_improving.data_pack import drive_check_note, drive_score_check
    games = [{"id": 1, "week": 1, "homeTeam": "Alpha", "awayTeam": "Beta", "homePoints": 7, "awayPoints": 24}]
    drives = [
        {"gameId": 1, "driveNumber": 1, "offense": "Alpha", "driveResult": "TD", "startOffenseScore": 0, "endOffenseScore": 7},
        {"gameId": 1, "driveNumber": 2, "offense": "Alpha", "driveResult": "FG", "startOffenseScore": 7, "endOffenseScore": 10},
        {"gameId": 1, "driveNumber": 3, "offense": "Beta", "driveResult": "TD", "startOffenseScore": 0, "endOffenseScore": 7},
    ]
    check = drive_score_check(games, drives, {1})
    assert check["team_games"] == 2
    assert check["over"] == [("Alpha wk 1", 3)]      # 10 on drives, 7 final
    assert check["short"] == [("Beta wk 1", 17)]     # 7 on drives, 24 final
    note = drive_check_note(check)
    assert "exceed the final score in 1 (by up to 3 pts)" in note and "Beta wk 1 by 17" in note


def test_sp_note_gives_the_national_averages():
    from src.self_improving.data_pack import PackBuilder
    b = PackBuilder.__new__(PackBuilder)
    b.sp_averages = (26.486, 25.928)
    note = b._sp_note()
    assert "offense 26.5, defense 25.9" in note and "overall = offense - defense + special teams" in note
    b.sp_averages = (None, None)
    assert "no national averages" in b._sp_note()
