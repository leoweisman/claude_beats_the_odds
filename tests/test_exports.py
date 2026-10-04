"""
Tests for the category labels and the CSV exports. No network.
"""

import csv
from datetime import datetime, timezone

from src.data_models import AnalyzedGame
from src.exports import (
    edge_vs_line,
    favourite_or_underdog,
    kickoff_slot,
    pick_categories,
    price_band,
    spread_band,
    total_band,
    venue,
    write_exports,
)
from src.game_log import log_analyzed_games
from src.pick_logger import log_pick, update_pick_post_mortem
from tests.test_pick_logger import make_pick


def game(**kw) -> AnalyzedGame:
    fields = dict(game_id="evt_georgia_auburn", sport="ncaaf", season=2026, week=5,
                  home_team="Georgia Bulldogs", away_team="Auburn Tigers",
                  commence_time=datetime(2026, 10, 3, 19, 30, tzinfo=timezone.utc),
                  home_rank=2, home_tier="Power 4", away_tier="Power 4", conference_game=True,
                  neutral_site=False, market_home_spread=-10.5, market_total=47.5,
                  sp_implied_home_spread=-14.6, fair_home_spread=-8.5, fair_total=46.5, fair_home_win_pct=74.0,
                  prompt_version="cfb-deep-dive-test")
    fields.update(kw)
    return AnalyzedGame(**fields)


class TestBands:
    def test_spread_band_uses_size_either_side(self):
        assert [spread_band(x) for x in (-3, 3, 3.5, -7, 7.5, 14, -14.5, None)] == \
               ["0-3", "0-3", "3.5-7", "3.5-7", "7.5-14", "7.5-14", "14.5+", ""]

    def test_total_band(self):
        assert [total_band(x) for x in (44.5, 45, 54.5, 55, 64.5, 65)] == \
               ["under 45", "45-54.5", "45-54.5", "55-64.5", "55-64.5", "65+"]

    def test_price_band(self):
        assert [price_band(x) for x in (-200, -150, -149, -121, -120, -110, 100, 250)] == \
               ["-150 or shorter", "-150 or shorter", "-149 to -121", "-149 to -121",
                "-120 to -101", "-120 to -101", "+100 or longer", "+100 or longer"]

    def test_kickoff_slot_in_eastern_time(self):
        utc = lambda h: datetime(2026, 10, 3, h, 0, tzinfo=timezone.utc)   # ET is UTC-4 in October
        assert kickoff_slot(utc(16)) == "early (before 2 PM)"     # noon ET
        assert kickoff_slot(utc(19)) == "afternoon"               # 3 PM ET
        assert kickoff_slot(utc(23)) == "evening"                 # 7 PM ET
        assert kickoff_slot(datetime(2026, 10, 4, 2, 30, tzinfo=timezone.utc)) == "late (10 PM+)"


class TestPickLabels:
    def test_road_underdog(self):
        pick = make_pick()      # Auburn +10.5, away
        assert favourite_or_underdog(pick) == "underdog"
        assert venue(pick, game()) == "road"
        labels = pick_categories(pick, game())
        assert labels["venue_and_role"] == "road underdog"
        assert labels["spread_band"] == "7.5-14"
        assert labels["game_total_band"] == "45-54.5"       # the game's total when analyzed
        assert labels["ranked_matchup"] == "unranked vs ranked"
        assert labels["conference_game"] == "yes"

    def test_home_favorite_at_a_neutral_site_is_neutral(self):
        pick = make_pick(selection="Georgia Bulldogs -10.5", selection_side="home", line=-10.5)
        assert pick_categories(pick, game(neutral_site=True))["venue_and_role"] == "neutral favorite"

    def test_total_picks_use_their_own_line_and_have_no_venue(self):
        pick = make_pick(bet_type="total", selection="Under 56.5", selection_side="under", line=56.5)
        labels = pick_categories(pick, game())
        assert labels["game_total_band"] == "55-64.5"
        assert labels["venue"] == "" and labels["favorite_or_underdog"] == ""

    def test_moneyline_favourite_by_price(self):
        pick = make_pick(bet_type="moneyline", selection="Georgia Bulldogs ML", selection_side="home",
                         line=None, odds=-400)
        assert favourite_or_underdog(pick) == "favorite"

    def test_edges_against_sp_and_the_fair_line(self):
        pick = make_pick()      # Auburn +10.5; SP+ says Georgia -14.6, fair line Georgia -8.5
        assert edge_vs_line(pick, -14.6, None) == -4.1      # SP+ thinks Auburn should get 14.6
        assert edge_vs_line(pick, -8.5, None) == 2.0        # the fair line agrees with the pick
        under = make_pick(bet_type="total", selection="Under 51", selection_side="under", line=51.0)
        assert edge_vs_line(under, None, 47.5) == 3.5

    def test_week_5_style_pick_with_no_game_record_or_fair_line(self):
        labels = pick_categories(make_pick(), None)
        assert labels["fair_edge_pts"] is None and labels["ranked_matchup"] == ""
        labels = pick_categories(make_pick(), game(fair_home_spread=None, fair_total=None))
        assert labels["fair_edge_pts"] is None and labels["sp_edge_pts"] == -4.1


def test_csv_files_are_rewritten_from_the_database(tmp_path):
    db = tmp_path / "t.db"
    pick = make_pick()
    log_pick(pick, db, tmp_path / "picks")
    update_pick_post_mortem(pick.pick_id, db_path=db, result="win", pnl_units=0.9091, clv_pct_consensus=0.06)
    log_analyzed_games([game(closing_home_spread=-9.5, closing_total=47.5, home_score=31, away_score=24),
                        game(game_id="evt_passed", home_team="Iowa Hawkeyes", away_team="Ohio State Buckeyes")], db)

    picks_csv, games_csv = write_exports("ncaaf", 2026, db_path=db, out_dir=tmp_path / "exports")
    rows = list(csv.DictReader(open(picks_csv)))
    assert len(rows) == 1
    assert rows[0]["venue_and_role"] == "road underdog"
    assert rows[0]["home_rank"] == "2" and rows[0]["away_rank"] == ""
    assert rows[0]["fair_edge_pts"] == "2.0" and rows[0]["clv_pct_consensus"] == "0.06"
    assert rows[0]["result"] == "win"

    games = {r["game_id"]: r for r in csv.DictReader(open(games_csv))}
    assert set(games) == {"evt_georgia_auburn", "evt_passed"}      # passes included
    georgia = games["evt_georgia_auburn"]
    assert georgia["spread_move_to_close"] == "1.0"                # -10.5 -> -9.5
    assert georgia["market_moved_toward_fair_spread"] == "yes"     # fair -8.5: the line came toward it
    assert georgia["home_margin"] == "7" and georgia["picks_made"] == "1"
    assert games["evt_passed"]["picks_made"] == "0"

    # Run again after more data: the file is rewritten, not appended to
    log_pick(make_pick(bet_type="total", selection="Under 47.5", selection_side="under", line=47.5),
             db, tmp_path / "picks")
    write_exports("ncaaf", 2026, db_path=db, out_dir=tmp_path / "exports")
    assert len(list(csv.DictReader(open(picks_csv)))) == 2
