"""Tests for the estimated Pinnacle fair figures (src/pinnacle_estimate.py). OddsPapi and past results are faked."""

import json
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import pytest
import requests

from src import pinnacle_estimate as pe
from src.oddspapi_client import OddsPapiClient, OddsPapiError
from tests.test_pick_logger import make_pick

KICKOFF = datetime(2026, 11, 15, 3, 30, tzinfo=timezone.utc)
SNAPSHOT = KICKOFF - timedelta(minutes=4, seconds=24)
DONE = KICKOFF + timedelta(hours=6)


def synthetic_history(seed: int = 7) -> list[dict]:
    """Past games where margins of 3 are common (a key number), as in real college football."""
    r = random.Random(seed)
    rows = []
    for spread in [s / 2 for s in range(-60, 61)]:
        for _ in range(40):
            margin = round(-spread + r.gauss(0, 15))
            if abs(abs(margin) - 3) <= 1 and r.random() < 0.5:
                margin = 3 if margin > 0 else -3
            margin = margin or 1                         # no ties since overtime
            total = 40 + (spread + 30) / 2
            rows.append(dict(season=2020, spread=spread, total=total, margin=margin,
                             points=max(0, round(total + r.gauss(0, 6 + total / 6)))))
    return rows


MODELS = pe.models_from(synthetic_history())


def pinnacle(*markets, key="pinnacle"):
    return {"key": key, "markets": [{"key": k, "outcomes": o} for k, o in markets]}


def boise_game(*books):
    """Oregon State @ Boise State with the given bookmakers."""
    return {"id": "evt_boise", "home_team": "Boise State Broncos", "away_team": "Oregon State Beavers",
            "bookmakers": list(books)}


def side(name, point, price):
    return {"name": name, "point": point, "price": price}


BOISE_PINNACLE = pinnacle(
    ("spreads", [side("Boise State Broncos", -17.5, -105), side("Oregon State Beavers", 17.5, -105)]),
    ("alternate_spreads", [side("Boise State Broncos", -15.5, -140), side("Oregon State Beavers", 15.5, 120),
                           side("Boise State Broncos", -14.5, -160)]),        # one-sided: left out
    ("totals", [side("Over", 55.5, -110), side("Under", 55.5, -110)]))


def boise_pick(**kw):
    fields = dict(game_id="evt_boise", week=11, home_team="Boise State Broncos", away_team="Oregon State Beavers",
                  commence_time=KICKOFF, bet_type="spread", selection="Boise State Broncos -14.5",
                  selection_side="home", line=-14.5, odds=-102, closing_snapshot_time=SNAPSHOT,
                  clv_pct_checked_at=DONE, pinnacle_checked_at=DONE, unit_size=0.25)
    fields.update(kw)
    return make_pick(**fields)


# ---------------------------------------------------------------------------
# The chance of the results in between
# ---------------------------------------------------------------------------

def test_conversion_adds_the_chance_of_the_results_in_between():
    m = MODELS["spread"]
    pmf = m.pmf(m.centre_for(0.5, -2.5))
    assert m.convert(0.5, -2.5, -3.5) == pytest.approx(0.5 + pmf[-3], abs=1e-9)
    assert m.convert(0.47, 5.5, 5.5) == 0.47
    # A whole-number line: the push is taken out, as Pinnacle's two-sided prices take it out
    pmf = m.pmf(m.centre_for(0.5, 2.5))
    assert m.convert(0.5, 2.5, 3.0) == pytest.approx((0.5 - pmf[3]) / (1 - pmf[3]), abs=1e-9)


def test_key_numbers_count_for_more():
    m = MODELS["spread"]
    across_3 = 0.5 - m.convert(0.5, 2.5, 3.5)
    across_5 = 0.5 - m.convert(0.5, 4.5, 5.5)
    assert across_3 > 1.5 * across_5


def test_totals_use_a_bell_curve_that_widens_with_the_total():
    m = MODELS["total"]
    assert m.sd(70) >= m.sd(45)
    assert 0.5 < m.convert(0.5, 55.5, 54.5) < 0.6


# ---------------------------------------------------------------------------
# Ladders and one bet's estimate
# ---------------------------------------------------------------------------

def test_ladder_reads_two_sided_lines_in_over_terms():
    other = pinnacle(("spreads", [side("Boise State Broncos", -16.5, -110), side("Oregon State Beavers", 16.5, -110)]),
                     key="fanduel")
    ladder = pe.pinnacle_ladder([boise_game(BOISE_PINNACLE, other)], "spread")
    assert set(ladder) == {17.5, 15.5}                     # x = minus the home spread; -14.5 was one-sided
    assert ladder[17.5] == pytest.approx(0.5)
    assert ladder[15.5] > 0.5
    assert pe.pinnacle_ladder([boise_game(BOISE_PINNACLE)], "total") == {55.5: pytest.approx(0.5)}
    assert pe.pinnacle_ladder([boise_game(other)], "spread") == {}


def test_estimate_from_pinnacles_nearest_line():
    pick = boise_pick()
    base = pe._base(pick.pick_id, "pick", pick, SNAPSHOT)
    ladder = pe.pinnacle_ladder([boise_game(BOISE_PINNACLE)], "spread")
    est = pe.from_ladder(pick, ladder, MODELS, base, "close")
    q = MODELS["spread"].convert(ladder[15.5], 15.5, 14.5)
    assert (est.anchor_line, est.distance) == (-15.5, 1.0)
    assert est.clv_pct == pytest.approx((1 + 100 / 102) * q - 1, abs=1e-4)
    assert est.label().startswith("est +") and "-15.5 (1 pt away)" in est.describe()
    # The other side of the same game: Oregon State +14.5 is 'under' at 14.5
    away = boise_pick(selection="Oregon State Beavers +14.5", selection_side="away", line=14.5, odds=-110)
    est_away = pe.from_ladder(away, ladder, MODELS, pe._base(away.pick_id, "pick", away, SNAPSHOT), "close")
    assert est_away.fair_probability == pytest.approx(1 - q, abs=1e-4) and est_away.anchor_line == 15.5


def test_too_far_from_any_line_stays_nm():
    pick = boise_pick(line=-12.5, selection="Boise State Broncos -12.5")
    est = pe.from_ladder(pick, {17.5: 0.5}, MODELS, pe._base(pick.pick_id, "pick", pick, SNAPSHOT), "close")
    assert est.clv_pct is None and est.label() == "NM" and "5 points away" in est.note


# ---------------------------------------------------------------------------
# Stored estimates
# ---------------------------------------------------------------------------

def write_close(folder: Path, games, when=SNAPSHOT, name="ncaaf_closing_20261115_0330_20261115_090000.json"):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(json.dumps({"timestamp": when.strftime("%Y-%m-%dT%H:%M:%SZ"),
                                           "bookmakers_requested": ["pinnacle"], "games": games}))


def test_picks_are_estimated_once_and_again_after_a_new_close(tmp_path):
    closing, db = tmp_path / "closing", tmp_path / "test.db"
    write_close(closing, [boise_game(BOISE_PINNACLE)])
    nm, measured = boise_pick(), boise_pick(game_id="evt_other", clv_pct_pinnacle=-0.01)
    first = pe.estimate_picks([nm, measured], db, closing, models=MODELS)
    assert list(first) == [nm.pick_id] and first[nm.pick_id].source == "close"
    assert set(pe.get_estimates(db)) == {nm.pick_id}           # a measured pick is never given one

    with patch.object(pe, "estimate_one", side_effect=AssertionError("worked out again")):
        assert pe.estimate_picks([nm], db, closing, models=MODELS)[nm.pick_id].clv_pct == first[nm.pick_id].clv_pct

    # After a recheck took the close at another moment, it is worked out again from that pull
    later = SNAPSHOT + timedelta(hours=2)
    write_close(closing, [boise_game(BOISE_PINNACLE)], when=later, name="ncaaf_closing_20261115_0530_x.json")
    moved = nm.model_copy(update={"closing_snapshot_time": later})
    again = pe.estimate_picks([moved], db, closing, models=MODELS)
    assert pe.get_estimates(db)[nm.pick_id].closing_snapshot == later.isoformat() and nm.pick_id in again


def test_no_pinnacle_and_no_oddspapi_stays_nm_with_a_note(tmp_path):
    closing, db = tmp_path / "closing", tmp_path / "test.db"
    write_close(closing, [boise_game(pinnacle(("spreads", [side("Boise State Broncos", -16.5, -110),
                                                           side("Oregon State Beavers", 16.5, -110)]), key="fanduel"))])
    assert pe.estimate_picks([boise_pick()], db, closing, oddspapi=None, models=MODELS) == {}
    assert "OddsPapi not available" in next(iter(pe.get_estimates(db).values())).note


# ---------------------------------------------------------------------------
# OddsPapi: Pinnacle's last price before it took the game down, then Circa
# ---------------------------------------------------------------------------

CATALOGUE = {
    "h175": {"marketId": "h175", "marketName": "Handicap (incl. overtime)", "handicap": -17.5,
             "outcomes": [{"outcomeId": 1, "outcomeName": "1"}, {"outcomeId": 2, "outcomeName": "2"}]},
    "h165": {"marketId": "h165", "marketName": "Handicap (incl. overtime)", "handicap": -16.5,
             "outcomes": [{"outcomeId": 1, "outcomeName": "1"}, {"outcomeId": 2, "outcomeName": "2"}]},
    "h155": {"marketId": "h155", "marketName": "Handicap (incl. overtime)", "handicap": -15.5,
             "outcomes": [{"outcomeId": 1, "outcomeName": "1"}, {"outcomeId": 2, "outcomeName": "2"}]},
}


def snaps(price, at, down=None):
    rows = [{"createdAt": at.strftime("%Y-%m-%dT%H:%M:%S.000Z"), "price": price, "active": True}]
    if down:
        rows.append({"createdAt": down.strftime("%Y-%m-%dT%H:%M:%S.000Z"), "price": price, "active": False})
    return {"players": {"0": rows}}


def market(p1, p2, at, down=None):
    return {"outcomes": {"1": snaps(p1, at, down), "2": snaps(p2, at, down)}}


class FakePapi:
    available = True

    def __init__(self, pinnacle_markets, circa_markets, home_first=True):
        self.history = {"bookmakers": {"pinnacle": {"markets": pinnacle_markets},
                                       "circasports": {"markets": circa_markets}}}
        names = ["Boise State Broncos", "Oregon State Beavers"]
        p1, p2 = names if home_first else names[::-1]
        self.fixture = {"fixtureId": "fx1", "participant1Name": p1, "participant2Name": p2,
                        "startTime": KICKOFF.strftime("%Y-%m-%dT%H:%M:%S.000Z")}

    def fixtures(self, date_from, date_to):
        return [self.fixture]

    def historical_odds(self, fixture_id, bookmakers="pinnacle,circasports"):
        return self.history

    def markets(self):
        return CATALOGUE


def no_pinnacle_close(tmp_path):
    closing = tmp_path / "closing"
    write_close(closing, [boise_game()])
    return closing


def test_pinnacles_last_price_before_it_took_the_game_down(tmp_path):
    t = KICKOFF - timedelta(minutes=75)
    papi = FakePapi({"h155": market(1.70, 2.25, t, down=KICKOFF - timedelta(minutes=60)),
                     "h175": market(1.95, 1.95, t - timedelta(minutes=20)),
                     "h165": market(1.80, 2.10, t - timedelta(hours=3))},       # stale: left out
                    {"h165": market(1.909, 1.909, KICKOFF - timedelta(minutes=5))})
    est = pe.estimate_picks([boise_pick()], tmp_path / "t.db", no_pinnacle_close(tmp_path), papi, MODELS)
    e = next(iter(est.values()))
    assert e.source == "pinnacle_earlier" and e.minutes_before_kickoff == 75
    assert (e.anchor_line, e.distance) == (-15.5, 1.0)
    assert "75 min before kickoff" in e.describe()


def test_circa_when_pinnacles_last_price_is_too_old(tmp_path):
    papi = FakePapi({"h155": market(1.70, 2.25, KICKOFF - timedelta(hours=8))},
                    {"h165": market(1.909, 1.909, KICKOFF - timedelta(minutes=5)),
                     "h175": market(1.909, 1.909, KICKOFF - timedelta(hours=2))},  # an older Circa line
                    home_first=False)          # OddsPapi lists the away team first here
    CATALOGUE_AWAY = {k: {**v, "handicap": -v["handicap"]} for k, v in CATALOGUE.items()}
    papi.markets = lambda: CATALOGUE_AWAY      # Oregon State +16.5 for participant 1 = Boise -16.5
    est = pe.estimate_picks([boise_pick()], tmp_path / "t.db", no_pinnacle_close(tmp_path), papi, MODELS)
    e = next(iter(est.values()))
    assert e.source == "circa" and e.anchor_line == -16.5 and e.distance == 2.0
    assert "Circa" in e.describe()


def test_nothing_usable_in_oddspapi_stays_nm(tmp_path):
    papi = FakePapi({}, {})
    assert pe.estimate_picks([boise_pick()], tmp_path / "t.db", no_pinnacle_close(tmp_path), papi, MODELS) == {}
    note = next(iter(pe.get_estimates(tmp_path / "t.db").values())).note
    assert "no Pinnacle price in OddsPapi" in note and "no Circa price" in note


def test_oddspapi_client_caches_and_never_shows_the_key(tmp_path):
    client = OddsPapiClient(api_key="SECRET123", cache_dir=tmp_path)

    class Reply:
        status_code, text = 200, "[]"

        def raise_for_status(self):
            pass

        def json(self):
            return [{"fixtureId": "fx1"}]

    with patch("src.oddspapi_client.requests.get", return_value=Reply()) as get, \
            patch("src.oddspapi_client.time.sleep"):
        assert client.fixtures("2026-11-14", "2026-11-15") == [{"fixtureId": "fx1"}]
        assert client.fixtures("2026-11-14", "2026-11-15") == [{"fixtureId": "fx1"}]
    assert get.call_count == 1 and client.calls_made == 1

    bad = requests.Response()
    bad.status_code, bad._content = 401, b"bad key SECRET123"
    with patch("src.oddspapi_client.requests.get", side_effect=requests.exceptions.HTTPError(response=bad)), \
            patch("src.oddspapi_client.time.sleep"):
        with pytest.raises(OddsPapiError) as e:
            client.get("markets")
    assert "SECRET123" not in str(e.value) and "401" in str(e.value)


# ---------------------------------------------------------------------------
# Summaries, and where the estimates may never go
# ---------------------------------------------------------------------------

def test_the_average_with_estimates_sits_next_to_the_measured_one():
    measured = boise_pick(game_id="a", unit_size=1.0, clv_pct_pinnacle=-0.02)
    nm = boise_pick(game_id="b", unit_size=1.0)
    est = pe.Estimate(item_id=nm.pick_id, kind="pick", game_id="b", season=2026, week=11, bet_type="spread",
                      closing_snapshot=SNAPSHOT.isoformat(), clv_pct=0.10)
    assert pe.with_estimates([measured, nm], {nm.pick_id: est}) == (0.04, 2, 2, 1)
    assert pe.estimates_line([measured, nm], {nm.pick_id: est}) == "+4.0% (2 of 2 picks, 1 estimated)"
    assert pe.estimates_line([measured], {}) == ""


def test_deep_dive_code_never_reads_the_estimates():
    """Estimates come from Pinnacle's prices, so nothing the analysts' prompts are built from may use them."""
    root = Path(__file__).parent.parent / "src"
    modules = [root / "deep_dive.py", root / "analysis_prompts.py", root / "weekly_job.py",
               root / "followup_job.py", root / "review_job.py", root / "pass_review.py",
               *sorted((root / "self_improving").glob("*.py"))]
    for module in modules:
        text = module.read_text()
        assert "pinnacle_estimate" not in text and "oddspapi" not in text.lower(), module.name
