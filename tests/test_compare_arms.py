"""Tests for the Control vs. Self-Improving comparison report (temporary databases)."""

from unittest.mock import patch

from scripts import compare_arms
from src.game_log import log_analyzed_games
from src.pick_logger import log_pick
from tests.test_exports import game
from tests.test_pick_logger import make_pick


def test_game_by_game_comparison(tmp_path):
    dbs = {"control": tmp_path / "c.db", "self_improving": tmp_path / "s.db"}
    shared = [game(game_id="g1", week=6), game(game_id="g2", week=6, home_team="Alabama Crimson Tide"),
              game(game_id="g3", week=6, home_team="Texas Longhorns")]
    for key in dbs:
        log_analyzed_games(shared, dbs[key])
    # g1: both bet the same side; g2: only Control bets; g3: both pass
    log_pick(make_pick(game_id="g1", week=6, clv_pct_consensus=0.03), db_path=dbs["control"], picks_dir=tmp_path / "pc")
    log_pick(make_pick(game_id="g2", week=6, home_team="Alabama Crimson Tide"), db_path=dbs["control"], picks_dir=tmp_path / "pc")
    log_pick(make_pick(game_id="g1", week=6, odds=-105), db_path=dbs["self_improving"], picks_dir=tmp_path / "ps")
    # A Control pick from Week 5 (before the Self-Improving arm existed) is left out of the totals
    log_pick(make_pick(game_id="g0", week=5), db_path=dbs["control"], picks_dir=tmp_path / "pc")

    with patch.object(compare_arms, "_db", lambda arm: dbs[arm.key]):
        report = compare_arms.build(2026)
    assert "## Totals (from Week 6, when both arms ran)" in report
    assert "| Control | 2 |" in report and "| Self-Improving | 1 |" in report
    assert "3 shared game(s): both passed on 1; same bet on 1; both bet but differently on 0; " \
           "only the Control bet on 1; only the Self-Improving arm bet on 0." in report
    assert "Self-Improving: Auburn Tigers +10.5 -105 1u" in report
