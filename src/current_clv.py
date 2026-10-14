"""
Current CLV of upcoming picks — CFB Betting Analysis Agent

"If the game kicked off now, what would each pick's CLV be?" Takes every
logged pick that hasn't kicked off yet, pulls the current odds, and works
out CLV % exactly as the results job does at the close (same functions),
treating the current price as the closing price:

  - CLV % at the pick's book, and against the median across our books
  - Pinnacle: EV against Pinnacle's current fair (no-vig) price

For the operator only. Nothing is logged, saved or emailed, and none of it
is ever shown to a deep dive (Pinnacle is never shown to the analysts).

Credits: 3 for the main pull (spreads, totals, moneylines), plus 1 per
game and market where some book has moved off a pick's number, so the
alternate lines are needed to price the pick at its own line.
"""

import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional

from src.config_loader import get_bookmakers
from src.data_models import Pick
from src.game_context import kickoff_label, short_matchup, short_selection
from src.grading import (
    ALT_MARKET_KEYS,
    BenchmarkPrice,
    ClosingPrices,
    find_benchmark_price,
    find_closing_prices,
    needs_alternate_lines,
)
from src.pick_logger import get_picks
from src.results_job import closing_books

logger = logging.getLogger(__name__)


@dataclass
class CurrentCLV:
    """One pick and its CLV against the current odds."""

    pick: Pick
    prices: ClosingPrices = field(default_factory=ClosingPrices)
    pinnacle: BenchmarkPrice = field(default_factory=BenchmarkPrice)
    note: str = ""          # e.g. the game is no longer on the board


def upcoming_picks(db_path, season: int, sport: str = "ncaaf", week: Optional[int] = None,
                   now: Optional[datetime] = None) -> list[Pick]:
    """An arm's ungraded picks that haven't kicked off yet, earliest kickoff first."""
    now = now or datetime.now(timezone.utc)
    picks = [
        p for p in get_picks(sport=sport, season=season, week=week, db_path=db_path)
        if not p.result and p.commence_time and p.commence_time > now
    ]
    return sorted(picks, key=lambda p: (p.commence_time, p.away_team, p.bet_type))


def pull_current_odds(client, picks: list[Pick], config: dict, sport: str = "ncaaf",
                      alternates: bool = True) -> tuple[dict[str, dict], dict[str, list[dict]]]:
    """
    Pull the current odds the picks need: the main board once, then each
    needed game's alternate lines (once per game and market, however many
    picks share it).

    Returns:
        (main games by game_id, alternate-line game dicts by game_id)
    """
    books = closing_books(get_bookmakers(config))
    board = client.fetch_odds(sport, bookmakers=books, save_snapshot=False)
    main = {g["id"]: g for g in board}

    needed: dict[str, set[str]] = {}
    if alternates:
        for pick in picks:
            # Pinnacle counts too: its number moving also needs the alternates
            if needs_alternate_lines(pick, main.get(pick.game_id), books):
                needed.setdefault(pick.game_id, set()).add(ALT_MARKET_KEYS[pick.bet_type])
    extra: dict[str, list[dict]] = {}
    for game_id, markets in needed.items():
        game = client.fetch_event_odds(sport, game_id, sorted(markets), bookmakers=books)
        if game:
            extra.setdefault(game_id, []).append(game)
    return main, extra


def current_clv(picks: list[Pick], main: dict[str, dict], extra: dict[str, list[dict]],
                config: dict) -> list[CurrentCLV]:
    """Each pick's CLV % and Pinnacle number against the current odds."""
    books = get_bookmakers(config)
    rows = []
    for pick in picks:
        game = main.get(pick.game_id)
        if game is None:
            rows.append(CurrentCLV(pick, note="game not on the current board"))
            continue
        games = [game, *extra.get(pick.game_id, [])]
        rows.append(CurrentCLV(pick, find_closing_prices(pick, games, books), find_benchmark_price(pick, games)))
    return rows


def weighted(rows: list[CurrentCLV], value) -> tuple[Optional[float], int]:
    """Unit-weighted average of one CLV number over the rows that have it, and how many do."""
    have = [(value(r), r.pick.unit_size) for r in rows if value(r) is not None]
    units = sum(u for _, u in have)
    return (sum(v * u for v, u in have) / units if units else None), len(have)


def _pct(value: Optional[float]) -> str:
    return "NM" if value is None else f"{round(value * 100, 1) + 0.0:+.1f}%"   # no "-0.0%"


def _price(value: Optional[float]) -> str:
    return "—" if value is None else f"{round(value):+d}"


def format_table(label: str, rows: list[CurrentCLV]) -> str:
    """One arm's picks as a plain-text table, with unit-weighted averages."""
    if not rows:
        return f"\n{label}: no upcoming picks.\n"
    lines = [
        f"\n{label} — {len(rows)} upcoming pick(s)\n",
        f"{'Kickoff':22s} {'Matchup':26s} {'Pick':22s} {'Book':10s} {'Odds':>5s} {'Units':>5s} "
        f"{'Now':>5s} {'Median':>6s} │ {'CLV book':>8s} {'median':>7s} {'Pinnacle':>8s}",
    ]
    for r in rows:
        p = r.pick
        lines.append(
            f"{kickoff_label(p.commence_time):22.22s} {short_matchup(p.away_team, p.home_team):26.26s} "
            f"{short_selection(p):22.22s} {(p.bookmaker or p.bookmaker_key):10.10s} {p.odds:+5d} {p.unit_size:5.2f} "
            f"{_price(r.prices.same_book_price):>5s} {_price(r.prices.consensus_price):>6s} │ "
            f"{_pct(r.prices.clv_pct_same_book):>8s} {_pct(r.prices.clv_pct_consensus):>7s} "
            f"{_pct(r.pinnacle.clv_pct):>8s}" + (f"   ({r.note})" if r.note else "")
        )
    n = len(rows)
    book, nb = weighted(rows, lambda r: r.prices.clv_pct_same_book)
    med, nm = weighted(rows, lambda r: r.prices.clv_pct_consensus)
    pin, np_ = weighted(rows, lambda r: r.pinnacle.clv_pct)
    lines.append(
        f"\n  Unit-weighted: CLV {_pct(book)} at our book ({nb} of {n}), {_pct(med)} vs median ({nm} of {n}); "
        f"Pinnacle fair {_pct(pin)} ({np_} of {n})"
    )
    return "\n".join(lines) + "\n"

