"""The results job measures passes in every week, picks or not (code review #9; the operator's OK, Dec 14, 2026)."""

import sqlite3
from argparse import Namespace
from datetime import datetime, timedelta, timezone

from scripts.post_mortem import pass_weeks
from src.data_models import AnalyzedGame
from src.game_log import log_analyzed_games
from src.pass_outcomes import CREATE_OUTCOMES

NOW = datetime(2026, 12, 14, 18, 0, tzinfo=timezone.utc)
ARGS = Namespace(sport="ncaaf", week=None)


def record(gid, week, kickoff, **kw):
    base = dict(game_id=gid, sport="ncaaf", season=2026, week=week, home_team="Army Black Knights",
                away_team="Navy Midshipmen", commence_time=kickoff, analyzed_at=kickoff - timedelta(days=2),
                market_home_spread=-1.0, fair_home_spread=-2.0, market_total=37.0, fair_total=37.5,
                market_home_ml=-120, market_away_ml=100, fair_home_win_pct=55,
                spread_decision="pass", total_decision="pass", moneyline_decision="pass")
    base.update(kw)
    return AnalyzedGame(**base)


def test_a_week_with_passes_and_no_picks_is_measured(tmp_path):
    db = tmp_path / "si.db"
    log_analyzed_games([record("g15", 15, NOW - timedelta(days=2)),           # Army-Navy: passes only
                        record("old", 10, NOW - timedelta(days=40))], db)    # too old to keep trying
    assert pass_weeks(ARGS, 2026, db, NOW) == [15]


def test_a_week_whose_passes_are_all_measured_is_left_alone(tmp_path):
    db = tmp_path / "si.db"
    log_analyzed_games([record("g15", 15, NOW - timedelta(days=2))], db)
    with sqlite3.connect(db) as conn:
        conn.execute(CREATE_OUTCOMES)
        for bet in ("spread", "total", "moneyline"):
            conn.execute("INSERT INTO pass_outcomes (pass_id, season, week, bet_type, lean, book, clv_pct_consensus, result) "
                         "VALUES (?, 2026, 15, ?, 'lean', 'novig', 0.01, 'win')", (f"pass:g15:{bet}:standard", bet))
    assert pass_weeks(ARGS, 2026, db, NOW) == []
    with sqlite3.connect(db) as conn:      # one still without its result: tried again
        conn.execute("UPDATE pass_outcomes SET result = NULL WHERE bet_type = 'total'")
    assert pass_weeks(ARGS, 2026, db, NOW) == [15]
