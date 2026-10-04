"""
Tests for the analyzed-game record (rankings, SP+, conferences, market,
fair line) and the table it is stored in. No network.
"""

from datetime import datetime, timezone

import pytest

from src.data_models import AnalyzedGame
from src.game_context import (
    build_analyzed_game,
    conference_name,
    deep_dive_prompt_version,
    find_espn_game,
    market_consensus,
    rank_number,
    ranked_label,
    tier,
)
from src.game_log import get_analyzed_games, log_analyzed_games, update_game_results
from src.pick_parser import FairLine
from src.ratings import Ratings, TeamRating
from tests.test_pick_logger import make_pick
from tests.test_pick_parser import GAMES

GAME = GAMES[0]   # Auburn Tigers at Georgia Bulldogs; FanDuel and Caesars odds

RANKINGS = {
    "poll": "AP",
    "as_of": "2026-09-27T07:00Z",
    "teams": [
        {"rank": 2, "poll": "AP", "name": "Georgia Bulldogs", "location": "Georgia", "mascot": "Bulldogs"},
        {"rank": 19, "poll": "AP", "name": "Auburn Tigers", "location": "Auburn", "mascot": "Tigers"},
    ],
}

ESPN = [{
    "home": {"name": "Georgia Bulldogs", "location": "Georgia", "mascot": "Bulldogs", "conference_id": "8"},
    "away": {"name": "Auburn Tigers", "location": "Auburn", "mascot": "Tigers", "conference_id": "8"},
    "kickoff": datetime(2026, 10, 3, 19, 30, tzinfo=timezone.utc),
    "neutral_site": False,
    "conference_game": True,
}]


def ratings() -> Ratings:
    r = Ratings(available=True, page_updated=datetime(2026, 9, 30, tzinfo=timezone.utc))
    r.teams["Georgia Bulldogs"] = TeamRating("Georgia", 3, 24.1, 38.0, 10, 13.9, 4)
    r.teams["Auburn Tigers"] = TeamRating("Auburn", 21, 12.0, 30.0, 40, 18.0, 20)
    return r


class TestRankings:
    def test_rank_numbers_and_labels(self):
        assert rank_number("Georgia Bulldogs", RANKINGS["teams"]) == 2
        assert rank_number("Clemson Tigers", RANKINGS["teams"]) is None
        assert ranked_label("Auburn Tigers", RANKINGS["teams"]) == "#19 Auburn Tigers"
        assert ranked_label("Clemson Tigers", RANKINGS["teams"]) == "Clemson Tigers"

    def test_cfp_label_reads_as_a_number(self):
        teams = [{"rank": 7, "poll": "CFP", "name": "Georgia Bulldogs", "location": "Georgia", "mascot": "Bulldogs"}]
        assert rank_number("Georgia Bulldogs", teams) == 7


class TestConferences:
    def test_names_and_tiers(self):
        assert conference_name("8") == "SEC"
        assert conference_name("37") == "Sun Belt"
        assert conference_name("30") == "FCS"          # any non-FBS conference
        assert conference_name("") == ""
        assert tier("SEC", "Georgia Bulldogs") == "Power 4"
        assert tier("Sun Belt", "James Madison Dukes") == "Group of 5"
        assert tier("Pac-12", "Boise State Broncos") == "Group of 5"
        assert tier("FBS Independents", "Notre Dame Fighting Irish") == "Power 4"
        assert tier("FBS Independents", "UConn Huskies") == "Group of 5"
        assert tier("FCS", "McNeese Cowboys") == "FCS"
        assert tier("", "Anyone") == ""

    def test_espn_game_found_either_way_round(self):
        assert find_espn_game(GAME, ESPN) == (ESPN[0], False)
        swapped = dict(GAME, home_team="Auburn Tigers", away_team="Georgia Bulldogs")
        assert find_espn_game(swapped, ESPN) == (ESPN[0], True)
        assert find_espn_game(GAMES[1], ESPN) is None


def test_market_consensus_is_the_median_of_books():
    # FanDuel: Georgia -10.5, total 47.5, ML -400/+310; Caesars: -10, 48, -410/+320
    market = market_consensus(GAME)
    assert market["home_spread"] == -10.25
    assert market["total"] == 47.75
    assert market["home_ml"] == pytest.approx(-405, abs=1)
    assert market["away_ml"] == pytest.approx(315, abs=1)
    assert market_consensus(GAME, ["fanduel"])["home_spread"] == -10.5
    assert market_consensus(None) == {"home_spread": None, "total": None, "home_ml": None, "away_ml": None}


class TestBuildAnalyzedGame:
    def test_everything_recorded(self):
        pick = make_pick(game_id=GAME["id"], selection="Auburn Tigers +10.5")
        record = build_analyzed_game(
            GAME, "ncaaf", 2026, 5, RANKINGS, ratings(), ESPN,
            fair_line=FairLine(home_spread=-8.5, total=46.5, home_win_pct=74.0),
            picks=[pick], passes=[{"bet_type": "total", "reason": "fair"}],
            scan_flagged=True, model_version="claude-opus-5-5", prompt_version="v1",
        )
        assert (record.home_rank, record.away_rank, record.poll) == (2, 19, "AP")
        assert record.poll_date == "2026-09-27T07:00Z"
        assert (record.home_sp_rating, record.away_sp_rank) == (24.1, 21)
        assert record.sp_implied_home_spread == -14.6       # -(24.1 - 12.0 + 2.5)
        assert (record.home_conference, record.home_tier) == ("SEC", "Power 4")
        assert record.conference_game is True and record.neutral_site is False
        assert record.market_home_spread == -10.25
        assert (record.fair_home_spread, record.fair_total, record.fair_home_win_pct) == (-8.5, 46.5, 74.0)
        assert record.spread_decision == "pick: Auburn Tigers +10.5"
        assert record.total_decision == "pass"
        assert record.moneyline_decision == ""
        assert record.commence_time == datetime(2026, 10, 3, 19, 30, tzinfo=timezone.utc)

    def test_missing_inputs_leave_fields_blank(self):
        """Week 5 has no fair lines; ESPN or SP+ can be down. Nothing fails."""
        record = build_analyzed_game(GAMES[1], "ncaaf", 2026, 5, {"teams": [], "poll": "", "as_of": ""},
                                     None, None)
        assert record.home_rank is None and record.poll == ""
        assert record.home_sp_rating is None and record.sp_implied_home_spread is None
        assert record.home_conference == "" and record.neutral_site is None
        assert record.fair_home_spread is None
        assert record.market_home_spread == -3.5            # the market is always there

    def test_unrated_team_and_unmatched_espn_game(self):
        r = ratings()
        record = build_analyzed_game(GAMES[1], "ncaaf", 2026, 5, RANKINGS, r, ESPN)
        assert record.home_sp_rating is None
        assert record.home_conference == ""


def test_prompt_version_is_stable_and_tagged():
    assert deep_dive_prompt_version() == deep_dive_prompt_version()
    assert deep_dive_prompt_version().startswith("cfb-deep-dive-")


class TestGameLog:
    def record(self, **kw):
        return build_analyzed_game(GAME, "ncaaf", 2026, 5, RANKINGS, ratings(), ESPN,
                                   fair_line=FairLine(-8.5, 46.5, 74.0), **kw)

    def test_round_trip(self, tmp_path):
        db = tmp_path / "t.db"
        assert log_analyzed_games([self.record(), build_analyzed_game(GAMES[1], "ncaaf", 2026, 5, RANKINGS, None, None)], db) == 2
        games = get_analyzed_games("ncaaf", 2026, 5, db)
        assert [g.game_id for g in games] == ["evt_auburn_georgia", "evt_gt_clemson"]   # kickoff order
        assert games[0] == self.record().model_copy(update={"analyzed_at": games[0].analyzed_at})
        assert games[0].conference_game is True and games[1].fair_home_spread is None

    def test_first_analysis_stands_on_a_rerun(self, tmp_path):
        db = tmp_path / "t.db"
        log_analyzed_games([self.record()], db)
        assert log_analyzed_games([self.record(scan_flagged=False)], db) == 0
        assert get_analyzed_games(db_path=db)[0].scan_flagged is None

    def test_on_demand_analysis_is_a_separate_row(self, tmp_path):
        db = tmp_path / "t.db"
        log_analyzed_games([self.record(), self.record(pull_timing="on_demand")], db)
        assert len(get_analyzed_games(db_path=db)) == 2

    def test_only_closing_and_result_fields_can_be_filled_in(self, tmp_path):
        db = tmp_path / "t.db"
        record = self.record()
        log_analyzed_games([record], db)
        update_game_results(record, db, closing_home_spread=-9.5, home_score=31, away_score=24)
        saved = get_analyzed_games(db_path=db)[0]
        assert (saved.closing_home_spread, saved.home_score) == (-9.5, 31)
        with pytest.raises(ValueError, match="can't be changed"):
            update_game_results(record, db, fair_home_spread=-3.0)
        with pytest.raises(ValueError, match="can't be changed"):
            update_game_results(record, db, home_rank=1)

    def test_lives_alongside_the_picks_table(self, tmp_path):
        from src.pick_logger import get_picks, log_pick
        db = tmp_path / "t.db"
        log_pick(make_pick(), db, tmp_path / "picks")
        log_analyzed_games([self.record()], db)
        assert len(get_picks(db_path=db)) == 1 and len(get_analyzed_games(db_path=db)) == 1
        assert isinstance(get_analyzed_games(db_path=db)[0], AnalyzedGame)
