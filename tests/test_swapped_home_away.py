"""
The odds feed can list a neutral-site game's teams the other way round from one pull to the next (Army–Navy,
Week 15, 2026: Army at home when analyzed, Navy at home at the close and in the scores feed). Prices and scores
are matched by team name (Dec 15, 2026).
"""

from datetime import datetime, timezone

from src.data_models import Pick
from src.game_context import market_consensus
from src.grading import find_benchmark_price, find_closing_prices, grade_pick
from src.pinnacle_estimate import pinnacle_ladder
from src.results_job import read_scores, scores_for

ARMY, NAVY = "Army Black Knights", "Navy Midshipmen"
KICK = datetime(2026, 12, 12, 20, 0, tzinfo=timezone.utc)


def pick(bet_type, selection, line, odds, side):
    return Pick(sport="ncaaf", week=15, season=2026, game_id="g", home_team=ARMY, away_team=NAVY,
                commence_time=KICK, bet_type=bet_type, selection=selection, line=line, odds=odds,
                bookmaker="Novig", bookmaker_key="novig", unit_size=0.25, confidence="low", reasoning="x", selection_side=side)


def book(key, army_ml, navy_ml, army_pt, army_sp, navy_sp):
    return {"key": key, "markets": [
        {"key": "h2h", "outcomes": [{"name": NAVY, "price": navy_ml}, {"name": ARMY, "price": army_ml}]},
        {"key": "spreads", "outcomes": [{"name": NAVY, "point": -army_pt, "price": navy_sp},
                                        {"name": ARMY, "point": army_pt, "price": army_sp}]}]}


# The close, listed with NAVY at home (the other way round from the pick)
CLOSE = {"id": "g", "home_team": NAVY, "away_team": ARMY, "commence_time": KICK.isoformat(), "bookmakers": [
    book("novig", 145, -170, 3.0, -104, -112), book("fanduel", 142, -176, 3.5, -115, -105),
    book("pinnacle", 150, -175, 3.0, -105, -111)]}


def test_closing_prices_are_the_picked_teams_whatever_the_feed_calls_home():
    ml = pick("moneyline", f"{ARMY} ML", None, 133, "home")
    close = find_closing_prices(ml, [CLOSE], ["novig", "fanduel"])
    assert close.same_book_price == 145                           # Army's closing price, not Navy's -170
    assert close.clv_pct_same_book < 0                            # +133 against a +145 close
    fair = find_benchmark_price(ml, [CLOSE])
    assert fair.clv_pct is not None and fair.clv_pct < 0          # Army +133 against Pinnacle's fair price for Army
    spread = find_closing_prices(pick("spread", f"{ARMY} +3", 3.0, -112, "home"), [CLOSE], ["novig", "fanduel"])
    assert spread.same_book_price == -104                         # Army +3 at Novig, not Navy -3's -112


def test_scores_are_assigned_by_team_name():
    feed = [{"id": "g", "completed": True, "home_team": NAVY, "away_team": ARMY,
             "scores": [{"name": NAVY, "score": "24"}, {"name": ARMY, "score": "27"}]}]
    entry = read_scores(feed)["g"]
    assert scores_for(entry, ARMY, NAVY) == (27, 24)              # Army (our home team) won 27-24
    assert grade_pick(pick("moneyline", f"{ARMY} ML", None, 133, "home"), *scores_for(entry, ARMY, NAVY)) == "win"
    assert grade_pick(pick("spread", f"{ARMY} +3", 3.0, -112, "home"), *scores_for(entry, ARMY, NAVY)) == "win"


def test_closing_market_and_pinnacle_ladder_follow_our_home_team():
    market = market_consensus(CLOSE, ["novig", "fanduel"], home_team=ARMY)
    assert market["home_spread"] > 0 and market["home_ml"] > 0    # Army is the underdog: +3/+3.5, plus money
    assert market_consensus(CLOSE, ["novig", "fanduel"])["home_spread"] < 0     # without it: the feed's home (Navy)
    ladder = pinnacle_ladder([CLOSE], "spread", home_team=ARMY)
    assert list(ladder) == [-3.0] and round(ladder[-3.0], 3) == 0.493   # Army +3 (x = -3): -105 against Navy's -111
    assert list(pinnacle_ladder([CLOSE], "spread")) == [3.0]            # without it, oriented to the feed's home (Navy)
