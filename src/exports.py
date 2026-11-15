"""
Category labels and CSV exports for end-of-season analysis.

Each pick is joined to its analyzed-game record (rankings, SP+, conferences,
market, fair line, closing numbers) and given a fixed set of category
labels — favourite or underdog, home or road, spread size, total size,
price band, and so on. The same labels feed the season report's CLV
breakdown and the CSV files, so both always agree.

Two CSV files per sport and season, rewritten from the database on every
weekly and results run (so they always match it):

  data/exports/{sport}_{season}_picks.csv   one row per pick
  data/exports/{sport}_{season}_games.csv   one row per analyzed game (passes included)

Nothing here calls an API or changes the database.
"""

import csv
import logging
from datetime import datetime
from pathlib import Path
from typing import Any, Optional
from zoneinfo import ZoneInfo

from src.config_loader import PROJECT_ROOT
from src.data_models import AnalyzedGame, Pick
from src.game_log import get_analyzed_games
from src.pick_logger import get_picks
from src.review_log import get_reviews
from src.self_improving.reruns import is_rerun

logger = logging.getLogger(__name__)

EXPORTS_DIR = PROJECT_ROOT / "data" / "exports"
EASTERN = ZoneInfo("America/New_York")


# ---------------------------------------------------------------------------
# Category labels
# ---------------------------------------------------------------------------

def _band(value: Optional[float], bands: list[tuple[float, str]], last: str) -> str:
    """Put a number in the first band whose upper limit it doesn't exceed."""
    if value is None:
        return ""
    for upper, label in bands:
        if value <= upper:
            return label
    return last


def spread_band(line: Optional[float]) -> str:
    """Size of a spread, either side: '0-3', '3.5-7', '7.5-14', '14.5+'."""
    return _band(abs(line) if line is not None else None,
                 [(3, "0-3"), (7, "3.5-7"), (14, "7.5-14")], "14.5+")


def total_band(total: Optional[float]) -> str:
    """Size of a total: 'under 45', '45-54.5', '55-64.5', '65+'."""
    return _band(total, [(44.5, "under 45"), (54.5, "45-54.5"), (64.5, "55-64.5")], "65+")


def price_band(odds: Optional[int]) -> str:
    """'-150 or shorter', '-149 to -121', '-120 to -101', '+100 or longer'."""
    if odds is None:
        return ""
    if odds >= 100:
        return "+100 or longer"
    return _band(odds, [(-150, "-150 or shorter"), (-121, "-149 to -121")], "-120 to -101")


def kickoff_slot(kickoff: Optional[datetime]) -> str:
    """Eastern-time kickoff window: 'early (before 2 PM)', 'afternoon', 'evening', 'late (10 PM+)'."""
    if kickoff is None:
        return ""
    hour = kickoff.astimezone(EASTERN).hour
    return _band(hour, [(13, "early (before 2 PM)"), (17, "afternoon"), (21, "evening")], "late (10 PM+)")


def favourite_or_underdog(pick: Pick) -> str:
    """'favorite', 'underdog', or "pick'em" for spreads and moneylines; '' for totals."""
    if pick.bet_type == "spread" and pick.line is not None:
        return "favorite" if pick.line < 0 else "underdog" if pick.line > 0 else "pick'em"
    if pick.bet_type == "moneyline":
        return "favorite" if pick.odds < 0 else "underdog"
    return ""


def venue(pick: Pick, game: Optional[AnalyzedGame]) -> str:
    """Where the picked team plays: 'home', 'road', or 'neutral' ('' for totals)."""
    if pick.selection_side not in ("home", "away"):
        return ""
    if game is not None and game.neutral_site:
        return "neutral"
    return "home" if pick.selection_side == "home" else "road"


def _side_value(pick: Pick, home_value: Optional[float], away_value: Optional[float]) -> Optional[float]:
    if pick.selection_side == "home":
        return home_value
    if pick.selection_side == "away":
        return away_value
    return None


def edge_vs_line(pick: Pick, home_spread: Optional[float], total: Optional[float]) -> Optional[float]:
    """
    Points by which a reference line (SP+ or the fair line) favoured the pick
    over the line taken. Positive means the reference agreed with the pick.

    Spread: taking +10.5 when the reference says +7 is +3.5.
    Total: taking Under 51 when the reference says 47.5 is +3.5.
    """
    if pick.line is None:
        return None
    if pick.bet_type == "spread" and home_spread is not None and pick.selection_side in ("home", "away"):
        reference = home_spread if pick.selection_side == "home" else -home_spread
        return round(pick.line - reference, 2)
    if pick.bet_type == "total" and total is not None:
        return round(total - pick.line if pick.selection_side == "over" else pick.line - total, 2)
    return None


def ranked_matchup(pick: Pick, game: Optional[AnalyzedGame]) -> str:
    """For spreads/moneylines: 'ranked vs ranked', 'ranked vs unranked', 'unranked vs ranked'."""
    if game is None or pick.selection_side not in ("home", "away"):
        return ""
    mine = _side_value(pick, game.home_rank, game.away_rank)
    theirs = game.away_rank if pick.selection_side == "home" else game.home_rank
    return f"{'ranked' if mine else 'unranked'} vs {'ranked' if theirs else 'unranked'}"


def line_move(pick: Pick) -> str:
    """Did the line move toward the pick by kickoff? 'toward', 'away', or 'none' (consensus)."""
    if pick.clv_consensus is None or pick.bet_type == "moneyline":
        return ""
    return "toward" if pick.clv_consensus > 0 else "away" if pick.clv_consensus < 0 else "none"


def find_game(pick: Pick, games: list[AnalyzedGame]) -> Optional[AnalyzedGame]:
    """The analyzed-game record for a pick (same game and run type)."""
    return next((g for g in games if g.game_id == pick.game_id and g.pull_timing == pick.pull_timing), None)


def pick_categories(pick: Pick, game: Optional[AnalyzedGame]) -> dict[str, Any]:
    """Every category label for one pick."""
    fav = favourite_or_underdog(pick)
    where = venue(pick, game)
    game_total = pick.line if pick.bet_type == "total" else (game.market_total if game else None)
    return {
        "bet_type": pick.bet_type,
        "side": pick.selection_side or "",
        "favorite_or_underdog": fav,
        "venue": where,
        "venue_and_role": f"{where} {fav}" if where and fav else "",
        "spread_band": spread_band(pick.line) if pick.bet_type == "spread" else "",
        "game_total_band": total_band(game_total),
        "price_band": price_band(pick.odds),
        "kickoff_slot": kickoff_slot(pick.commence_time),
        "ranked_matchup": ranked_matchup(pick, game),
        "picked_team_tier": _side_value(pick, game.home_tier, game.away_tier) if game else "",
        "opponent_tier": (game.away_tier if pick.selection_side == "home" else
                          game.home_tier if pick.selection_side == "away" else "") if game else "",
        "conference_game": "" if game is None or game.conference_game is None else ("yes" if game.conference_game else "no"),
        "scan": {True: "flagged", False: "not flagged", None: "no label"}[pick.scan_flagged],
        "confidence": pick.confidence,
        "line_move": line_move(pick),
        "sp_edge_pts": edge_vs_line(pick, game.sp_implied_home_spread, None) if game else None,
        "fair_edge_pts": edge_vs_line(pick, game.fair_home_spread, game.fair_total) if game else None,
        "prompt_version": game.prompt_version if game else "",
        "run": "re-run" if is_rerun(pick.pull_timing) else
               {"standard": "main run", "followup": "Thursday follow-up", "on_demand": "on-demand"}.get(
            pick.pull_timing, pick.pull_timing),
    }


# ---------------------------------------------------------------------------
# CSV rows
# ---------------------------------------------------------------------------

PICK_COLUMNS = [
    "pick_id", "season", "week", "pull_timing", "commence_time", "away_team", "home_team",
    "bet_type", "selection", "side", "line", "odds", "play_to_odds", "bookmaker", "unit_size", "confidence",
    "scan", "run", "model_version", "prompt_version", "effort_level", "claude_code_version",
    "favorite_or_underdog", "venue", "venue_and_role", "spread_band", "game_total_band", "price_band",
    "kickoff_slot", "ranked_matchup", "picked_team_tier", "opponent_tier", "conference_game",
    "away_rank", "home_rank", "poll", "away_conference", "home_conference", "neutral_site",
    "away_sp_rating", "home_sp_rating", "sp_implied_home_spread", "sp_edge_pts",
    "fair_home_spread", "fair_total", "fair_home_win_pct", "fair_edge_pts",
    "market_home_spread", "market_total",
    "closing_line", "closing_odds", "clv_same_book", "consensus_closing_line", "clv_consensus", "line_move",
    "closing_price_at_line", "clv_pct_same_book", "consensus_price_at_line", "clv_pct_consensus", "clv_pct_books",
    "pinnacle_price_at_line", "pinnacle_other_price", "pinnacle_fair_probability", "clv_pct_pinnacle",
    "clv_pct_pinnacle_plain",
    # Estimated Pinnacle fair figure where the measured one is NM (src/pinnacle_estimate.py; never mixed in)
    "clv_pct_pinnacle_est", "pinnacle_est_source", "pinnacle_est_from_line", "pinnacle_est_distance",
    "pinnacle_est_minutes_before_kickoff",
    "away_score", "home_score", "result", "pnl_units",
    "review_verdict", "review_confidence", "review_surprise_sd", "review_summary",
]

GAME_COLUMNS = list(AnalyzedGame.model_fields) + [
    "fair_minus_market_spread", "fair_minus_market_total",
    "spread_move_to_close", "total_move_to_close",
    "market_moved_toward_fair_spread", "market_moved_toward_fair_total",
    "home_margin", "total_points", "picks_made",
]


def pick_row(pick: Pick, game: Optional[AnalyzedGame]) -> dict[str, Any]:
    """One CSV row for a pick: its own fields, its categories, and its game's context."""
    row: dict[str, Any] = pick.model_dump(mode="json")
    row.update(pick_categories(pick, game))
    row["line"] = pick.line
    if game is not None:
        for name in ("away_rank", "home_rank", "poll", "away_conference", "home_conference", "neutral_site",
                     "away_sp_rating", "home_sp_rating", "sp_implied_home_spread", "fair_home_spread",
                     "fair_total", "fair_home_win_pct", "market_home_spread", "market_total"):
            row[name] = getattr(game, name)
    return row


def _toward(fair: Optional[float], opening: Optional[float], closing: Optional[float]) -> str:
    """Did the market move toward the deep dive's fair number? 'yes', 'no', 'no move', or ''."""
    if fair is None or opening is None or closing is None:
        return ""
    if closing == opening:
        return "no move"
    return "yes" if abs(fair - closing) < abs(fair - opening) else "no"


def _difference(a: Optional[float], b: Optional[float]) -> Optional[float]:
    return round(a - b, 2) if a is not None and b is not None else None


def game_row(game: AnalyzedGame, picks: list[Pick]) -> dict[str, Any]:
    """One CSV row for an analyzed game, with a few comparisons worked out."""
    row: dict[str, Any] = game.model_dump(mode="json")
    row["fair_minus_market_spread"] = _difference(game.fair_home_spread, game.market_home_spread)
    row["fair_minus_market_total"] = _difference(game.fair_total, game.market_total)
    row["spread_move_to_close"] = _difference(game.closing_home_spread, game.market_home_spread)
    row["total_move_to_close"] = _difference(game.closing_total, game.market_total)
    row["market_moved_toward_fair_spread"] = _toward(game.fair_home_spread, game.market_home_spread, game.closing_home_spread)
    row["market_moved_toward_fair_total"] = _toward(game.fair_total, game.market_total, game.closing_total)
    if game.home_score is not None and game.away_score is not None:
        row["home_margin"] = game.home_score - game.away_score
        row["total_points"] = game.home_score + game.away_score
    row["picks_made"] = sum(1 for p in picks if p.game_id == game.game_id and p.pull_timing == game.pull_timing)
    return row


def _write(path: Path, columns: list[str], rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    with open(temporary, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({k: ("" if v is None else v) for k, v in row.items()})
    temporary.replace(path)   # never leaves a half-written file behind


def write_exports(
    sport: str,
    season: int,
    db_path: Path | None = None,
    out_dir: Path | None = None,
) -> tuple[Path, Path]:
    """
    Rewrite the season's CSV files from the database (picks, games, and for
    college football each pick's CLV at every line-path checkpoint).

    Returns:
        (picks CSV path, games CSV path)
    """
    picks = get_picks(sport=sport, season=season, db_path=db_path)
    games = get_analyzed_games(sport, season, db_path=db_path)
    directory = out_dir or EXPORTS_DIR
    picks_path = directory / f"{sport}_{season}_picks.csv"
    games_path = directory / f"{sport}_{season}_games.csv"
    picks = sorted(picks, key=lambda p: (p.week, p.commence_time.isoformat() if p.commence_time else "", p.home_team, p.bet_type))
    reviews = get_reviews(sport, season, db_path=db_path)
    from src.pinnacle_estimate import stored_for        # imported here to keep this module light
    estimates = stored_for(picks, db_path) if sport == "ncaaf" else {}
    rows = []
    for p in picks:
        row = pick_row(p, find_game(p, games))
        est = estimates.get(p.pick_id)
        if est:
            row.update(clv_pct_pinnacle_est=est.clv_pct, pinnacle_est_source=est.source,
                       pinnacle_est_from_line=est.anchor_line, pinnacle_est_distance=est.distance,
                       pinnacle_est_minutes_before_kickoff=est.minutes_before_kickoff)
        review = reviews.get(p.pick_id)
        if review:
            row.update(review_verdict=review.verdict, review_confidence=review.confidence,
                       review_surprise_sd=review.surprise_sd, review_summary=review.summary)
        rows.append(row)
    _write(picks_path, PICK_COLUMNS, rows)
    _write(games_path, GAME_COLUMNS, [game_row(g, picks) for g in games])
    if sport == "ncaaf":
        from src.line_path import EXPORT_COLUMNS, export_rows   # imported here to keep this module light
        _write(directory / f"{sport}_{season}_clv_path.csv", EXPORT_COLUMNS, export_rows(picks, db_path))
    logger.info("Exports updated: %s (%d picks), %s (%d games)", picks_path, len(picks), games_path, len(games))
    return picks_path, games_path
