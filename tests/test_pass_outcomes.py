"""Tests for the pass outcomes: each pass's lean as a stand-in bet, measured like a pick. No API calls."""

import json
from datetime import datetime, timezone

import pytest

from src import line_path as lp
from src import pass_outcomes as po
from src.data_models import AnalyzedGame
from src.game_log import log_analyzed_games

CONFIG = {"season": {"week_0_start": "2026-08-29"}, "odds_api": {"bookmakers": ["fanduel", "draftkings"]}}
HOME, AWAY = "Georgia Bulldogs", "Auburn Tigers"
KICKOFF = datetime(2026, 10, 17, 19, 30, tzinfo=timezone.utc)
TUESDAY = datetime(2026, 10, 14, 3, 0, tzinfo=timezone.utc)


def record(**kw):
    base = dict(game_id="g1", sport="ncaaf", season=2026, week=7, home_team=HOME, away_team=AWAY,
                commence_time=KICKOFF, analyzed_at=TUESDAY, market_home_spread=-10.5, fair_home_spread=-11.0,
                market_total=50.5, fair_total=50.5, market_home_ml=-400, market_away_ml=300, fair_home_win_pct=78,
                spread_decision="pass", total_decision="pass", moneyline_decision="pass")
    base.update(kw)
    return AnalyzedGame(**base)


def outcome(name, point, price):
    return {"name": name, "point": point, "price": price} if point is not None else {"name": name, "price": price}


def board(home_spread=-10.5, home_price=-110, novig_home=-104, pinnacle=(-105, -105), total=50.5):
    def bk(key, spread_price, pin=False):
        return {"key": key, "markets": [
            {"key": "spreads", "outcomes": [outcome(HOME, home_spread, spread_price), outcome(AWAY, -home_spread, -110)]},
            {"key": "totals", "outcomes": [outcome("Over", total, -110), outcome("Under", total, -110)]},
            {"key": "h2h", "outcomes": [outcome(HOME, None, -400 if not pin else -380), outcome(AWAY, None, 300)]}]}
    pin = bk("pinnacle", pinnacle[0], pin=True)
    pin["markets"][0]["outcomes"][1]["price"] = pinnacle[1]
    return [{"id": "g1", "home_team": HOME, "away_team": AWAY, "commence_time": KICKOFF.isoformat(),
             "bookmakers": [bk("fanduel", home_price), bk("novig", novig_home), pin]}]


@pytest.fixture
def env(tmp_path):
    class Env:
        db = tmp_path / "si.db"
        dir = tmp_path / "line_path"
        closing = tmp_path / "closing"
        dives = tmp_path / "deep_dives"
        config = {**CONFIG, "odds_api": {"bookmakers": ["fanduel", "novig"]}}

        def checkpoint(self, label="tue_pull", when=TUESDAY, games=None):
            lp.save_checkpoint(lp._new_checkpoint(7, 2026, label, when, "live", games or board(), []), self.dir)

        def close(self, games):
            self.closing.mkdir(exist_ok=True)
            (self.closing / "ncaaf_closing_20261017_1930_x.json").write_text(json.dumps(
                {"requested": "2026-10-17T19:30:00Z", "bookmakers_requested": ["fanduel", "novig", "pinnacle"],
                 "games": games}))
    e = Env()
    e.closing.mkdir()
    return e


def test_leans_for_each_bet_type():
    r = record()
    assert po.lean_of(r, "spread") == (HOME, 0.5)                 # fair -11 vs market -10.5: home
    assert po.lean_of(r, "total") == "none"
    side, size = po.lean_of(r, "moneyline")                       # 78% vs no-vig about 76.2%: home
    assert side == HOME and 1.5 < size < 2.0
    assert po.lean_of(record(fair_total=None), "total") is None
    assert po.lean_of(record(fair_total=49.0), "total") == ("Under", 1.5)


def test_a_deferred_bet_counts_with_the_run_that_settled_it(env):
    log_analyzed_games([record(total_decision="defer"),
                        record(pull_timing="rerun_20261015T2015", total_decision="pass",
                               spread_decision="", moneyline_decision="")], env.db)
    passes = po.decided_passes(7, 2026, env.db)
    assert [(r.pull_timing, bt, d) for r, bt, d in passes] == [
        ("standard", "moneyline", False), ("standard", "spread", False), ("rerun_20261015T2015", "total", True)]


def test_stand_in_is_the_best_ny_price_at_the_main_number(env):
    log_analyzed_games([record()], env.db)
    env.checkpoint()
    bets = {b.bet_type: b for b in po.pass_bets(7, 2026, env.config, env.db, env.dir)}
    spread = bets["spread"].pick
    assert spread.selection == f"{HOME} -10.5" and spread.bookmaker == "novig" and spread.odds == -104
    assert spread.pick_id == "pass:g1:spread:standard" and spread.pull_timing == "standard"
    assert bets["total"].lean == "none" and bets["total"].pick is None
    assert bets["moneyline"].pick.selection == f"{HOME} ML"
    assert "pinnacle" not in {b.pick.bookmaker for b in bets.values() if b.pick}


def test_stated_leans_are_read_from_pass_blocks():
    text = ("---\nGAME: A at B\nBET_TYPE: total\nPASS: no edge.\nLEAN: Under 47.5\nLEAN_PRICE: Novig -104\n"
            "LEAN_WIN_PROB: 51.6% (EV +0.6%)\nHELD_BACK_BY: blend toward the market\n---\n"
            "GAME: A at B\nBET_TYPE: spread\nSELECTION: B -3\nEST_WIN_PROB: 55%\n---\n")
    assert po.parse_stated_leans(text) == {"total": {
        "lean": "Under 47.5", "lean_price": "Novig -104", "lean_win_prob": "51.6% (EV +0.6%)",
        "held_back_by": "blend toward the market"}}


class FakeClient:
    def __init__(self, closing_dir, alt_game=None):
        self.closing_dir, self.alt_game, self.calls = closing_dir, alt_game, []

    def fetch_historical_event_odds(self, sport, event_id, when, markets, bookmakers=None, save_snapshot=True):
        self.calls.append((event_id, when, markets))
        stamp = when.astimezone(timezone.utc).strftime("%Y%m%d_%H%M")
        (self.closing_dir / f"ncaaf_closing-alt_{event_id}_{stamp}_x.json").write_text(json.dumps(
            {"markets": markets, "game": self.alt_game}))
        return {"game": self.alt_game}


def test_close_measures_the_stand_ins_and_buys_alternates_only_when_needed(env):
    log_analyzed_games([record(home_score=31, away_score=17)], env.db)
    env.checkpoint()
    env.close(board(pinnacle=(-115, -105)))                       # closed on the same number: no alternates
    client = FakeClient(env.closing)
    report = po.close_passes(client, env.config, 7, 2026, env.db, env.dir, env.closing,
                             now=datetime(2026, 10, 19, tzinfo=timezone.utc))
    assert client.calls == [] and report.stored == 3
    rows = {r["bet_type"]: r for r in po.get_outcomes(2026, 7, env.db)}
    assert rows["spread"]["result"] == "win" and rows["spread"]["clv_pct_pinnacle"] is not None
    assert rows["total"]["lean"] == "none" and rows["total"]["clv_pct_pinnacle"] is None
    assert rows["spread"]["ev_at_decision"] is not None


def test_close_buys_the_closing_alternates_a_moved_line_needs(env):
    log_analyzed_games([record(home_score=31, away_score=17)], env.db)
    env.checkpoint()
    env.close(board(home_spread=-12.5))                           # the line moved off -10.5
    alt = {"id": "g1", "bookmakers": [{"key": "pinnacle", "markets": [{"key": "alternate_spreads", "outcomes": [
        outcome(HOME, -10.5, -150), outcome(AWAY, 10.5, 130)]}]}]}
    client = FakeClient(env.closing, alt)
    po.close_passes(client, env.config, 7, 2026, env.db, env.dir, env.closing, now=datetime(2026, 10, 19, tzinfo=timezone.utc))
    assert client.calls == [("g1", datetime(2026, 10, 17, 19, 30, tzinfo=timezone.utc), ["alternate_spreads"])]
    spread = {r["bet_type"]: r for r in po.get_outcomes(2026, 7, env.db)}["spread"]
    assert spread["clv_pct_pinnacle"] is not None and spread["clv_pct_pinnacle"] > 0.1     # the market came to the lean
    # A second run buys nothing more
    client2 = FakeClient(env.closing, alt)
    po.close_passes(client2, env.config, 7, 2026, env.db, env.dir, env.closing, now=datetime(2026, 10, 19, tzinfo=timezone.utc))
    assert client2.calls == []


def test_games_not_played_yet_are_left_for_later(env):
    log_analyzed_games([record()], env.db)
    env.checkpoint()
    report = po.close_passes(FakeClient(env.closing), env.config, 7, 2026, env.db, env.dir, env.closing,
                             now=datetime(2026, 10, 16, tzinfo=timezone.utc))
    assert report.stored == 0


def test_the_line_path_buys_alternates_for_stand_ins_only_when_asked(env):
    """With no extra bets, fill_week behaves exactly as before (the Control's numbers can't change)."""
    log_analyzed_games([record()], env.db)
    env.checkpoint(games=board(home_spread=-11.5))                # Tuesday main line differs from the record's
    env.checkpoint("wed_9pm", datetime(2026, 10, 15, 1, 0, tzinfo=timezone.utc), board(home_spread=-12.5))

    class Client:
        calls = []

        def fetch_historical_odds(self, sport, when, bookmakers=None, save_snapshot=True):      # missing boards
            return {"timestamp": when.isoformat(), "games": board()}

        def fetch_historical_event_odds(self, sport, event_id, when, markets, bookmakers=None, save_snapshot=True):
            self.calls.append((event_id, markets))
            return {"game": None}
    client = Client()
    report = lp.fill_week(client, env.config, 7, 2026, [env.db], now=datetime(2026, 10, 19, tzinfo=timezone.utc),
                          directory=env.dir)
    assert client.calls == [] and report.alt_markets_bought == 0                     # no picks: nothing bought
    extra = po.all_stand_ins(7, 2026, env.config, [env.db], env.dir)
    lp.fill_week(client, env.config, 7, 2026, [env.db], now=datetime(2026, 10, 19, tzinfo=timezone.utc),
                 directory=env.dir, extra=extra)
    assert ("g1", ["alternate_spreads"]) in client.calls


def test_a_delayed_game_is_measured_at_its_real_kickoff(env, monkeypatch):
    """Nov 13, 2026 ground stop: the close is the snapshot at ESPN's (later) kickoff, not the listed one."""
    real = datetime(2026, 10, 17, 23, 0, tzinfo=timezone.utc)                       # 3.5 hours late
    monkeypatch.setattr("src.pass_outcomes.espn_kickoff_corrections", lambda games, fetch_day=None: ({"g1": real}, ""))
    log_analyzed_games([record(home_score=31, away_score=17)], env.db)
    env.checkpoint()
    env.close(board(pinnacle=(-115, -105)))                                         # at the listed 19:30
    (env.closing / "ncaaf_closing_20261017_2300_y.json").write_text(json.dumps(
        {"requested": "2026-10-17T23:00:00Z", "bookmakers_requested": ["fanduel", "novig", "pinnacle"],
         "games": board(pinnacle=(-130, 110))}))
    early = po.close_passes(FakeClient(env.closing), env.config, 7, 2026, env.db, env.dir, env.closing,
                            now=datetime(2026, 10, 17, 21, 0, tzinfo=timezone.utc))
    assert early.stored == 0                                                        # before the real kickoff: waits
    po.close_passes(FakeClient(env.closing), env.config, 7, 2026, env.db, env.dir, env.closing,
                    now=datetime(2026, 10, 19, tzinfo=timezone.utc))
    spread = {r["bet_type"]: r for r in po.get_outcomes(2026, 7, env.db)}["spread"]
    main_at_real, _, _ = po._main_close("g1", env.closing, real)
    assert main_at_real is not None and spread["clv_pct_pinnacle"] is not None
    listed_value = po.find_benchmark_price(po.pass_bets(7, 2026, env.config, env.db, env.dir)[0].pick or
                                           po.pass_bets(7, 2026, env.config, env.db, env.dir)[1].pick,
                                           [po._main_close("g1", env.closing)[0]]).clv_pct
    assert spread["clv_pct_pinnacle"] != listed_value                               # measured at 23:00, not 19:30


def test_a_tie_on_the_main_number_takes_the_one_better_for_the_side():
    """Nov 24, 2026: totals ties picked the worse number for both Over and Under."""
    def total_book(key, point):
        return {"key": key, "markets": [{"key": "totals", "outcomes": [
            {"name": "Over", "point": point, "price": -110}, {"name": "Under", "point": point, "price": -110}]}]}
    g = {"bookmakers": [total_book("fanduel", 49.5), total_book("draftkings", 49.5),
                        total_book("betmgm", 50.5), total_book("fanatics", 50.5)]}
    books = ["fanduel", "draftkings", "betmgm", "fanatics"]
    assert po._main_number(g, "totals", "Over", books, "Over") == 49.5
    assert po._main_number(g, "totals", "Under", books, "Under") == 50.5


def test_a_delayed_game_uses_its_recorded_close_never_the_stale_one(env, tmp_path):
    """Nov 24, 2026 (code review): with two closing pulls and no ESPN, the earliest (stale) one used to be taken."""
    stale, real = board(home_spread=-10.5), board(home_spread=-13.5)
    for stamp, games, ts in (("20261017_1930", stale, "2026-10-17T19:25:36Z"), ("20261017_2300", real, "2026-10-17T22:55:36Z")):
        (env.closing / f"ncaaf_closing_{stamp}_x.json").write_text(json.dumps(
            {"requested": f"2026-10-17T{stamp[9:11]}:{stamp[11:]}:00Z", "timestamp": ts,
             "bookmakers_requested": ["fanduel", "novig", "pinnacle"], "games": games}))
    recorded = datetime(2026, 10, 17, 22, 55, 36, tzinfo=timezone.utc)
    main, moment, _ = po._main_close("g1", env.closing, snapshot_time=recorded)
    assert main["bookmakers"][0]["markets"][0]["outcomes"][0]["point"] == -13.5
    assert moment == datetime(2026, 10, 17, 23, 0, tzinfo=timezone.utc)
    assert po._main_close("g1", env.closing) == (None, None, [])            # two pulls, nothing to choose by
    assert lp._closing_games("g1", env.closing, recorded)[0]["bookmakers"][0]["markets"][0]["outcomes"][0]["point"] == -13.5


# --- The stand-in takes the side of the deep dive's stated lean (the operator's choice, Dec 2, 2026) ---

def write_up(env, blocks):
    folder = env.dives / "ncaaf_week_7_2026"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{TUESDAY:%Y%m%d_%H%M%S}_auburn_tigers_at_georgia_bulldogs.md").write_text(
        "".join(f"---\nGAME: {AWAY} at {HOME}\nBET_TYPE: {bt}\nPASS: no edge.\nLEAN: {lean}\n"
                f"LEAN_PRICE: Novig -104\n" for bt, lean in blocks) + "---\n")


def test_stated_side_reads_full_and_short_names():
    r = record()
    assert po.stated_side(r, "moneyline", {"lean": f"{AWAY} ML"}) == AWAY
    assert po.stated_side(r, "spread", {"lean": "Auburn +10.5"}) == AWAY
    assert po.stated_side(r, "spread", {"lean": "Georgia Bulldogs -10.5"}) == HOME
    assert po.stated_side(r, "total", {"lean": "Under 50.5"}) == "Under"
    assert po.stated_side(r, "total", {"lean": "none"}) is None
    assert po.stated_side(r, "spread", {}) is None


def test_the_stated_lean_decides_the_side(env):
    # Fair line: spread leans Georgia, total matches the market, moneyline leans Georgia
    log_analyzed_games([record()], env.db)
    env.checkpoint()
    write_up(env, [("spread", f"{AWAY} +10.5"), ("total", "Under 50.5"), ("moneyline", "none")])
    bets = {b.bet_type: b for b in po.pass_bets(7, 2026, env.config, env.db, env.dir, env.dives)}
    assert bets["spread"].side == AWAY and bets["spread"].pick.selection == f"{AWAY} +10.5"
    assert bets["spread"].lean_size is None and "favored the other side" in bets["spread"].note
    assert bets["total"].lean == "lean" and bets["total"].pick.selection == "Under 50.5"
    assert "matched the market" in bets["total"].note
    assert bets["moneyline"].side == HOME and bets["moneyline"].lean_size is not None   # "none": the fair-line side


def test_the_arms_own_deep_dives_are_found_from_its_database(env):
    log_analyzed_games([record()], env.db)
    env.checkpoint()
    write_up(env, [("spread", f"{AWAY} +10.5")])
    bets = {b.bet_type: b for b in po.pass_bets(7, 2026, env.config, env.db, env.dir)}   # no deep_dives_dir given
    assert bets["spread"].side == AWAY                    # the line path and pass path price the same stand-in


def test_without_a_stated_lean_nothing_changes(env):
    log_analyzed_games([record()], env.db)
    env.checkpoint()
    bets = {b.bet_type: b for b in po.pass_bets(7, 2026, env.config, env.db, env.dir)}
    assert bets["spread"].side == HOME and bets["spread"].lean_size == 0.5 and bets["spread"].note == ""
