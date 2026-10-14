"""Tests for the current-CLV check of upcoming picks. No API calls are made."""

from datetime import datetime, timedelta, timezone

from src.current_clv import current_clv, format_table, pull_current_odds, upcoming_picks, weighted
from src.pick_logger import log_pick
from tests.test_pick_logger import make_pick

CONFIG = {"odds_api": {"bookmakers": ["fanduel", "draftkings"]}}
HOME, AWAY = "Georgia Bulldogs", "Auburn Tigers"


def book(key, market, home, away):
    """A book's two-sided spread market: (line, price) for the home and away sides."""
    return {"key": key, "title": key, "markets": [{"key": market, "outcomes": [
        {"name": HOME, "point": home[0], "price": home[1]},
        {"name": AWAY, "point": away[0], "price": away[1]},
    ]}]}


def game(*books, game_id="evt_georgia_auburn"):
    return {"id": game_id, "home_team": HOME, "away_team": AWAY, "bookmakers": list(books)}


class FakeClient:
    def __init__(self, board, alternates=None):
        self.board, self.alternates, self.calls = board, alternates or {}, []
        self.credits_remaining = 100

    def fetch_odds(self, sport, bookmakers=None, save_snapshot=True):
        self.calls.append(("main", sorted(bookmakers)))
        assert save_snapshot is False                               # nothing is saved
        return self.board

    def fetch_event_odds(self, sport, event_id, markets, bookmakers=None):
        self.calls.append(("event", event_id, markets))
        return self.alternates.get(event_id)


def test_only_ungraded_picks_that_have_not_kicked_off(tmp_path):
    db, now = tmp_path / "t.db", datetime(2026, 10, 14, 18, tzinfo=timezone.utc)
    log_pick(make_pick(week=7, commence_time=now + timedelta(days=3)), db, tmp_path)
    log_pick(make_pick(week=7, game_id="started", commence_time=now - timedelta(hours=1)), db, tmp_path)
    picks = upcoming_picks(db, 2026, now=now)
    assert [p.game_id for p in picks] == ["evt_georgia_auburn"]


def test_unmoved_line_needs_no_alternates_and_matches_the_close_math():
    pick = make_pick(odds=-110)                                     # Auburn +10.5 at FanDuel
    board = [game(book("fanduel", "spreads", (-10.5, -110), (10.5, -110)),
                  book("draftkings", "spreads", (-10.5, -105), (10.5, -115)),
                  book("pinnacle", "spreads", (-10.5, -105), (10.5, -105)))]
    client = FakeClient(board)
    main, extra = pull_current_odds(client, [pick], CONFIG)
    assert client.calls == [("main", ["draftkings", "fanduel", "pinnacle"])] and extra == {}

    [row] = current_clv([pick], main, extra, CONFIG)
    assert row.prices.clv_pct_same_book == 0.0
    assert row.prices.clv_pct_consensus > 0                         # median of -110 and -115
    assert round(row.pinnacle.clv_pct, 3) == -0.045                 # -110 vs a fair 50%


def test_moved_line_pulls_alternates_once_per_game():
    picks = [make_pick(), make_pick(pick_id="second", unit_size=0.25)]   # both arms took it
    board = [game(book("fanduel", "spreads", (-9.5, -110), (9.5, -110)),
                  book("pinnacle", "spreads", (-9.5, -105), (9.5, -105)))]
    alts = {"evt_georgia_auburn": game(book("fanduel", "alternate_spreads", (-10.5, -130), (10.5, +110)),
                                       book("pinnacle", "alternate_spreads", (-10.5, -125), (10.5, +115)))}
    client = FakeClient(board, alts)
    main, extra = pull_current_odds(client, picks, CONFIG)
    assert client.calls[1:] == [("event", "evt_georgia_auburn", ["alternate_spreads"])]

    rows = current_clv(picks, main, extra, CONFIG)
    assert rows[0].prices.same_book_price == 110 and rows[0].prices.clv_pct_same_book < 0
    assert rows[0].pinnacle.clv_pct is not None


def test_no_alternates_flag_and_missing_game():
    pick = make_pick()
    client = FakeClient([game(book("fanduel", "spreads", (-9.5, -110), (9.5, -110)))])
    main, extra = pull_current_odds(client, [pick], CONFIG, alternates=False)
    assert len(client.calls) == 1
    [row] = current_clv([pick], main, extra, CONFIG)
    assert row.prices.clv_pct_same_book is None                     # NM, not a wrong number

    [gone] = current_clv([pick], {}, {}, CONFIG)
    assert gone.note == "game not on the current board"
    assert "NM" in format_table("Control", [gone])


def test_unit_weighted_average_and_coverage():
    board = [game(book("fanduel", "spreads", (-10.5, -110), (10.5, -100)))]
    picks = [make_pick(odds=-110, unit_size=1.0), make_pick(odds=-110, bookmaker_key="draftkings", unit_size=0.25)]
    rows = current_clv(picks, {g["id"]: g for g in board}, {}, CONFIG)
    value, count = weighted(rows, lambda r: r.prices.clv_pct_same_book)
    assert count == 1 and round(value, 4) == round((1 + 100 / 110) / 2.0 - 1, 4)     # took -110, now -100
    assert "(1 of 2)" in format_table("Self-Improving", rows)
