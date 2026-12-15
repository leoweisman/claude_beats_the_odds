"""
Novig's pregame taker fee (from Dec 1, 2026): 0.03 × P × (1 − P) per contract. The-Odds-API's Novig prices leave
it out, so it is added once, to prices taken from Dec 1 on (Dec 15, 2026).
"""

import json
from datetime import datetime, timezone

import pytest

from src import exchange_fees as fx
from src.data_models import Pick
from src.grading import find_closing_prices
from src.line_path import load_checkpoint
from src.odds_client import OddsClient
from src.pick_logger import get_picks, log_pick
from src.results_job import apply_grade

NOV = datetime(2026, 11, 28, 17, 0, tzinfo=timezone.utc)
DEC = datetime(2026, 12, 5, 17, 0, tzinfo=timezone.utc)


def novig(price_a=100, price_b=-102):
    return {"key": "novig", "markets": [{"key": "h2h", "outcomes": [{"name": "A", "price": price_a},
                                                                    {"name": "B", "price": price_b}]}]}


def test_novig_published_examples():
    # Novig: 100 contracts at 50¢ cost 75¢ in fee, so 50.75¢ to win $1
    assert fx.novig_after_fee(100) == fx.probability_to_american(0.5075) == -103
    assert fx.novig_after_fee(-110) == -113            # 52.4¢ → 53.1¢
    assert fx.novig_after_fee(203) == 197
    assert fx.novig_after_fee(300) == 291              # 25¢ + 0.5625¢


def test_fee_only_from_dec_1_and_never_twice():
    assert fx.apply_exchange_fees(novig(), NOV) == novig()                       # November: no fee
    assert fx.apply_exchange_fees(novig(), datetime(2026, 12, 1, 4, 59, tzinfo=timezone.utc)) == novig()
    dec = fx.apply_exchange_fees(novig(), DEC)
    assert [o["price"] for o in dec["markets"][0]["outcomes"]] == [-103, -105]
    assert [o["quoted_price"] for o in dec["markets"][0]["outcomes"]] == [100, -102]
    assert dec["fee_adjusted"] == fx.NOVIG_FEE_NOTE
    assert fx.apply_exchange_fees(dec, DEC) is dec                               # already adjusted: unchanged
    kalshi = {"key": "kalshi", "markets": [{"key": "h2h", "outcomes": [{"name": "A", "price": -104}]}]}
    assert fx.apply_exchange_fees(kalshi, NOV)["markets"][0]["outcomes"][0]["price"] == -112     # Kalshi as before
    assert fx.apply_exchange_fees({"key": "fanduel", "markets": []}, DEC) == {"key": "fanduel", "markets": []}


def test_new_pulls_use_the_pulls_own_time():
    client = OddsClient.__new__(OddsClient)
    game = {"id": "g", "bookmakers": [novig()]}
    live = client._filter_bookmakers([game], {"novig"})[0]                        # live pull: now (after Dec 1)
    assert live["bookmakers"][0]["fee_adjusted"]
    old = client._filter_bookmakers([game], {"novig"}, NOV)[0]                    # historical pull of November
    assert "fee_adjusted" not in old["bookmakers"][0]


def test_saved_files_get_the_fee_when_read(tmp_path):
    def save(label, as_of, books):
        (tmp_path / f"ncaaf_2026_week_14_{label}.json").write_text(json.dumps(
            {"week": 14, "season": 2026, "label": label, "as_of": as_of.isoformat(),
             "games": [{"id": "g", "bookmakers": books}], "alternates": {"g": [{"id": "g", "bookmakers": books}]}}))
    save("tue_pull", DEC, [novig()])
    save("sun_noon", NOV, [novig()])
    save("wed_9pm", DEC, [fx.apply_exchange_fees(novig(), DEC)])                  # saved after the fix
    price = lambda cp, where: (cp["games"] if where == "main" else cp["alternates"]["g"])[0]["bookmakers"][0]["markets"][0]["outcomes"][0]["price"]
    tue = load_checkpoint(14, 2026, "tue_pull", tmp_path)
    assert price(tue, "main") == price(tue, "alt") == -103
    assert price(load_checkpoint(14, 2026, "sun_noon", tmp_path), "main") == 100
    assert price(load_checkpoint(14, 2026, "wed_9pm", tmp_path), "main") == -103                 # not -106


def pick(**kw):
    fields = dict(game_id="g", sport="ncaaf", week=14, season=2026, home_team="H", away_team="A",
                  commence_time=datetime(2026, 12, 6, 17, 0, tzinfo=timezone.utc), bet_type="moneyline",
                  selection="A ML", selection_side="away", odds=100, bookmaker="Novig", bookmaker_key="novig",
                  unit_size=1.0, confidence="low", reasoning="x", timestamp=datetime(2026, 12, 3, 0, 10, tzinfo=timezone.utc))
    fields.update(kw)
    return Pick(**fields)


def test_picks_logged_at_the_quoted_price_are_measured_after_the_fee(tmp_path):
    db = tmp_path / "t.db"
    log_pick(pick(), db, tmp_path / "picks")                                     # Dec 3, Novig +100 (quoted)
    log_pick(pick(game_id="g2", timestamp=datetime(2026, 12, 16, 4, 0, tzinfo=timezone.utc), odds=-103), db, tmp_path / "picks")
    log_pick(pick(game_id="g3", timestamp=NOV), db, tmp_path / "picks")          # before Dec 1: no fee
    log_pick(pick(game_id="g4", bookmaker="FanDuel", bookmaker_key="fanduel"), db, tmp_path / "picks")
    picks = {p.game_id: p for p in get_picks(season=2026, db_path=db)}
    assert picks["g"].odds == 100 and picks["g"].paid_odds == -103                # logged decision unchanged
    assert picks["g2"].paid_odds is None and picks["g3"].paid_odds is None and picks["g4"].paid_odds is None
    assert "paid_odds" not in picks["g"].model_dump()                            # never stored
    apply_grade(picks["g"], 20, 27, db)                                           # away team wins
    graded = {p.game_id: p for p in get_picks(season=2026, db_path=db)}["g"]
    assert graded.odds == 100 and graded.pnl_units == pytest.approx(100 / 103, abs=1e-4)
    close = {"id": "g", "home_team": "H", "away_team": "A",
             "bookmakers": [{"key": "novig", "markets": [{"key": "h2h", "outcomes": [
                 {"name": "A", "price": -103}, {"name": "H", "price": -105}]}]}]}
    assert find_closing_prices(picks["g"], [close], ["novig"]).clv_pct_same_book == 0.0    # -103 vs -103, not +3%
