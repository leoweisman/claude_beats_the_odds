"""
Results job: grade picks, fetch closing lines, and build the post-mortem.

The nightly scheduled job (scripts/post_mortem.py) and the manual grading
command (scripts/grade_pick.py) both run the functions in this file, so a
pick is graded and its CLV computed the same way however the final score
was obtained.

What a run does, for each week whose post-mortem hasn't gone out (if
every week's has, it stops straight away — no backup, no API calls):
  1. Back up the picks database.
  2. If no pick's game has kicked off yet, stop — no API calls are made.
  3. Pull final scores from The-Odds-API (the only results source) and
     grade every pick whose game is final. Already-graded picks are skipped.
  4. For each distinct kickoff time, pull the historical odds snapshot at
     kickoff and record each pick's closing line, same-book CLV, and
     consensus CLV.
  5. Work out CLV % (the pick's price vs. the closing price at the pick's
     own line). Where some book closed on a different number, that game's
     closing alternate lines are pulled (one call per game, 10 credits per
     market). Picks whose line was everyone's closing line need no extra call.
  6. Send the post-mortem email once every pick for the week is graded,
     or on the final (Monday) run regardless. Anything that couldn't be
     graded is listed in the email with the game and the reason.
"""

import json
import logging
import statistics
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

from src.backup import backup_database
from src.config_loader import PROJECT_ROOT, get_bookmakers
from src.data_models import AnalyzedGame, Pick
from src.game_context import market_consensus
from src.game_log import get_analyzed_games, update_game_results
from src.grading import (
    ALT_MARKET_KEYS,
    MARKET_KEYS,
    MIN_CONSENSUS_BOOKS,
    GradingError,
    find_closing_lines,
    find_closing_prices,
    format_clv,
    format_clv_pct,
    grade_pick,
    needs_alternate_lines,
)
from src.odds_client import CLOSING_SNAPSHOTS_DIR, OddsAPIError, OddsClient
from src.pick_logger import get_deep_dive_games, get_picks, update_pick_post_mortem
from src.results_scorer import calculate_pnl
from src.team_names import match_strength

logger = logging.getLogger(__name__)

RESULTS_DIR = PROJECT_ROOT / "data" / "results"

# The-Odds-API only returns completed games from the last 3 days
SCORES_WINDOW = timedelta(days=3)

SPORT_NAMES = {"ncaaf": "CFB", "ncaab": "NCAAM", "ncaaw": "NCAAW"}

# Not a problem, so it isn't flagged: the game simply hasn't been played yet
NOT_STARTED = "game has not kicked off yet"


# ---------------------------------------------------------------------------
# Grading
# ---------------------------------------------------------------------------

def apply_grade(pick: Pick, home_score: int, away_score: int, db_path: Path | None = None) -> str:
    """
    Grade one pick from a final score and save the result.

    This is the single place a result is written: the nightly job and the
    manual grading command both come through here.

    Args:
        pick: The pick to grade.
        home_score: Final home team score.
        away_score: Final away team score.
        db_path: Optional override for database path.

    Returns:
        'win', 'loss', or 'push'.

    Raises:
        GradingError: If the pick can't be graded (e.g. no line recorded).
    """
    result = grade_pick(pick, home_score, away_score)
    pnl = round(calculate_pnl(pick.odds, pick.unit_size, result), 4)
    update_pick_post_mortem(
        pick.pick_id,
        db_path=db_path,
        result=result,
        pnl_units=pnl,
        home_score=home_score,
        away_score=away_score,
        graded_at=datetime.now(timezone.utc),
    )
    logger.info(
        "Graded %s (%s vs %s, %d-%d): %s, %+.2fu",
        pick.selection, pick.away_team, pick.home_team, away_score, home_score, result, pnl,
    )
    return result


def read_scores(events: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """
    Index the scores feed by game ID.

    Returns:
        {game_id: {"completed": bool, "home_score": int|None, "away_score": int|None}}
    """
    by_id = {}
    for event in events:
        points = {}
        for entry in event.get("scores") or []:
            try:
                points[entry.get("name")] = int(entry.get("score"))
            except (TypeError, ValueError):
                continue
        by_id[event.get("id", "")] = {
            "completed": bool(event.get("completed")),
            "home_score": points.get(event.get("home_team")),
            "away_score": points.get(event.get("away_team")),
        }
    return by_id


def grade_from_scores(
    picks: list[Pick],
    events: list[dict[str, Any]],
    now: datetime,
    db_path: Path | None = None,
) -> dict[str, str]:
    """
    Grade every ungraded pick whose game is final in the scores feed.

    Args:
        picks: Picks to consider (already-graded ones are skipped).
        events: The scores feed from OddsClient.fetch_scores().
        now: Current time.
        db_path: Optional override for database path.

    Returns:
        {pick_id: reason} for each pick that could NOT be graded this run.
    """
    scores = read_scores(events)
    reasons: dict[str, str] = {}

    for pick in picks:
        if pick.result is not None:
            continue
        if pick.commence_time is None:
            reasons[pick.pick_id] = "no kickoff time recorded for this pick, so it can't be matched to a result"
            continue
        if pick.commence_time > now:
            reasons[pick.pick_id] = NOT_STARTED
            continue

        game = scores.get(pick.game_id)
        if game is None:
            if now - pick.commence_time > SCORES_WINDOW:
                reasons[pick.pick_id] = (
                    "the final score is no longer available from The-Odds-API "
                    "(it only keeps results for 3 days)"
                )
            else:
                reasons[pick.pick_id] = "game is not in The-Odds-API scores feed"
            continue
        if not game["completed"]:
            reasons[pick.pick_id] = "game was not final when the results job ran"
            continue
        if game["home_score"] is None or game["away_score"] is None:
            reasons[pick.pick_id] = "The-Odds-API marked the game final but gave no score"
            continue

        try:
            apply_grade(pick, game["home_score"], game["away_score"], db_path)
        except GradingError as e:
            reasons[pick.pick_id] = str(e)

    return reasons


# ---------------------------------------------------------------------------
# Closing lines
# ---------------------------------------------------------------------------

def fetch_closing_lines(
    picks: list[Pick],
    client: OddsClient,
    bookmaker_keys: list[str],
    now: datetime,
    db_path: Path | None = None,
    snapshots: dict[datetime, list[dict]] | None = None,
    also_games: dict[datetime, set[str]] | None = None,
) -> dict[str, str]:
    """
    Record closing lines and both CLV values for picks whose games have kicked off.

    Makes one historical-odds call per distinct kickoff time (10 credits
    per market), asking for the snapshot at kickoff. Picks that already
    have a closing snapshot recorded are skipped.

    Args:
        picks: Picks to consider.
        client: Odds client.
        bookmaker_keys: The configured bookmakers (for the consensus).
        now: Current time.
        db_path: Optional override for database path.
        snapshots: If given, each snapshot's games are added to it under
            the kickoff time, so the CLV % step can reuse them.
        also_games: Analyzed games (by kickoff) still needing closing lines.
            Where one shares a kickoff with a pick, it is added to the same
            call with all three main markets, so it needs no call of its own.

    Returns:
        {pick_id: reason} for each pick whose closing lines could NOT be recorded.
    """
    problems: dict[str, str] = {}
    by_kickoff: dict[datetime, list[Pick]] = {}
    for pick in picks:
        if pick.closing_snapshot_time is not None:
            continue
        if pick.commence_time is None or pick.selection_side is None:
            problems[pick.pick_id] = "no kickoff time or side recorded, so closing lines can't be looked up"
            continue
        if pick.commence_time > now:
            continue
        by_kickoff.setdefault(pick.commence_time, []).append(pick)

    for kickoff, group in sorted(by_kickoff.items()):
        sport = group[0].sport
        markets = sorted({MARKET_KEYS[p.bet_type] for p in group if p.bet_type in MARKET_KEYS})
        event_ids = sorted({p.game_id for p in group})
        extra = (also_games or {}).get(kickoff, set())
        if extra:
            markets = sorted(MARKET_KEYS.values())
            event_ids = sorted(set(event_ids) | extra)
        try:
            snapshot = client.fetch_historical_odds(sport, kickoff, markets=markets, event_ids=event_ids)
        except OddsAPIError as e:
            for pick in group:
                problems[pick.pick_id] = f"closing lines could not be retrieved: {e}"
            continue

        if snapshots is not None:
            snapshots[kickoff] = snapshot.get("games", [])
        games = {g.get("id"): g for g in snapshot.get("games", [])}
        snapshot_time = _parse_time(snapshot.get("timestamp"))
        for pick in group:
            closing = find_closing_lines(pick, games.get(pick.game_id), bookmaker_keys)
            if games.get(pick.game_id) is None or snapshot_time is None:
                problems[pick.pick_id] = "game not found in the closing odds snapshot"
                continue
            update_pick_post_mortem(
                pick.pick_id,
                db_path=db_path,
                closing_line=closing.closing_line,
                closing_odds=closing.closing_odds,
                clv_same_book=closing.clv_same_book,
                consensus_closing_line=closing.consensus_closing_line,
                consensus_closing_odds=closing.consensus_closing_odds,
                clv_consensus=closing.clv_consensus,
                closing_snapshot_time=snapshot_time,
            )
            logger.info(
                "Closing lines for %s: same-book CLV %s, consensus CLV %s",
                pick.selection,
                format_clv(pick, closing.clv_same_book),
                format_clv(pick, closing.clv_consensus),
            )

    return problems


def _covers(games: list[dict], group: list[Pick]) -> bool:
    """Does a closing snapshot have every pick's game, with its market posted somewhere?"""
    by_id = {g.get("id"): g for g in games}
    for pick in group:
        game = by_id.get(pick.game_id)
        if game is None:
            return False
        market = MARKET_KEYS.get(pick.bet_type)
        if not any(m.get("key") == market for b in game.get("bookmakers", []) for m in b.get("markets", [])):
            return False
    return True


def _main_closing_games(
    group: list[Pick],
    kickoff: datetime,
    client: OddsClient,
    snapshots: dict[datetime, list[dict]],
    closing_dir: Path,
) -> dict[str, dict]:
    """
    The main-market closing odds for a group of picks sharing a kickoff time.

    Uses, in order: the snapshot pulled earlier in this run, a snapshot
    saved by an earlier run that has every pick's game and market, or
    (only if neither exists) a new historical pull.

    Raises:
        OddsAPIError: If a new pull was needed and failed.
    """
    games = snapshots.get(kickoff)
    if games is None:
        sport = group[0].sport
        pattern = f"{sport}_closing_{kickoff.astimezone(timezone.utc).strftime('%Y%m%d_%H%M')}_*.json"
        games = None
        for path in sorted(closing_dir.glob(pattern), reverse=True):
            try:
                saved = json.loads(path.read_text()).get("games", [])
            except (OSError, ValueError):
                continue
            if _covers(saved, group):
                games = saved
                logger.info("Reusing saved closing snapshot %s", path.name)
                break
        if games is None:
            markets = sorted({MARKET_KEYS[p.bet_type] for p in group if p.bet_type in MARKET_KEYS})
            event_ids = sorted({p.game_id for p in group})
            games = client.fetch_historical_odds(sport, kickoff, markets=markets, event_ids=event_ids).get("games", [])
        snapshots[kickoff] = games
    return {g.get("id"): g for g in games}


def fetch_closing_prices(
    picks: list[Pick],
    client: OddsClient,
    bookmaker_keys: list[str],
    now: datetime,
    db_path: Path | None = None,
    snapshots: dict[datetime, list[dict]] | None = None,
    closing_dir: Path | None = None,
) -> dict[str, str]:
    """
    Record CLV % for picks whose closing lines are already in.

    CLV % compares the pick's price with the closing price for the exact
    same bet (same side and line). For a spread or total where some book
    closed on a different number, the game's closing alternate lines are
    pulled — one call per game covering every alternate market its picks
    need (10 credits per market). Picks already done are skipped.

    Args:
        picks: Picks to consider.
        client: Odds client.
        bookmaker_keys: The configured bookmakers.
        now: Current time (recorded as when CLV % was worked out).
        db_path: Optional override for database path.
        snapshots: Main closing snapshots already pulled this run, by kickoff.
        closing_dir: Where saved closing snapshots are (default data/odds_snapshots/closing/).

    Returns:
        {pick_id: reason} for each pick whose CLV % could NOT be worked out this run.
    """
    snapshots = snapshots if snapshots is not None else {}
    closing_dir = closing_dir or CLOSING_SNAPSHOTS_DIR
    problems: dict[str, str] = {}

    by_kickoff: dict[datetime, list[Pick]] = {}
    for pick in picks:
        if pick.closing_snapshot_time is None or pick.clv_pct_checked_at is not None:
            continue
        if pick.commence_time is None:
            continue
        by_kickoff.setdefault(pick.commence_time, []).append(pick)

    for kickoff, group in sorted(by_kickoff.items()):
        try:
            main_games = _main_closing_games(group, kickoff, client, snapshots, closing_dir)
        except OddsAPIError as e:
            for pick in group:
                problems[pick.pick_id] = f"closing odds could not be retrieved: {e}"
            continue

        # Which games need their alternate lines, and for which markets
        needed: dict[str, set[str]] = {}
        for pick in group:
            if needs_alternate_lines(pick, main_games.get(pick.game_id), bookmaker_keys):
                needed.setdefault(pick.game_id, set()).add(ALT_MARKET_KEYS[pick.bet_type])

        alt_games: dict[str, Optional[dict]] = {}
        alt_errors: dict[str, str] = {}
        for game_id, markets in sorted(needed.items()):
            try:
                result = client.fetch_historical_event_odds(group[0].sport, game_id, kickoff, sorted(markets))
                alt_games[game_id] = result.get("game")
            except OddsAPIError as e:
                alt_errors[game_id] = str(e)

        for pick in group:
            if pick.game_id in alt_errors:
                problems[pick.pick_id] = f"closing alternate lines could not be retrieved: {alt_errors[pick.game_id]}"
                continue
            main = main_games.get(pick.game_id)
            if main is None:
                problems[pick.pick_id] = "game not found in the closing odds snapshot"
                continue

            prices = find_closing_prices(pick, [main, alt_games.get(pick.game_id)], bookmaker_keys)
            update_pick_post_mortem(
                pick.pick_id,
                db_path=db_path,
                closing_price_at_line=prices.same_book_price,
                clv_pct_same_book=prices.clv_pct_same_book,
                consensus_price_at_line=prices.consensus_price,
                clv_pct_consensus=prices.clv_pct_consensus,
                clv_pct_books=len(prices.books_used),
                clv_pct_checked_at=now,
            )
            logger.info(
                "CLV %% for %s: same book %s, consensus %s (%d book(s))",
                pick.selection,
                format_clv_pct(prices.clv_pct_same_book),
                format_clv_pct(prices.clv_pct_consensus),
                len(prices.books_used),
            )

    return problems


def fill_game_results(
    games: list[AnalyzedGame],
    client: OddsClient,
    bookmaker_keys: list[str],
    events: list[dict[str, Any]],
    now: datetime,
    db_path: Path | None = None,
    snapshots: dict[datetime, list[dict]] | None = None,
    snapshot_times: dict[datetime, datetime] | None = None,
) -> list[str]:
    """
    Fill in the closing lines and final score for analyzed games (passes included).

    Closing lines come from snapshots already pulled this run where possible;
    other kickoff times get one historical call each (all three main markets,
    every analyzed game at that time). Best effort: a failure is logged and
    retried on the next run, and never holds up the post-mortem email.

    Returns:
        Short descriptions of anything that couldn't be filled in.
    """
    snapshots = snapshots if snapshots is not None else {}
    problems: list[str] = []
    scores = read_scores(events)

    for game in games:
        if game.home_score is None and game.commence_time is not None and game.commence_time <= now:
            final = scores.get(game.game_id)
            if final and final["completed"] and final["home_score"] is not None and final["away_score"] is not None:
                update_game_results(game, db_path, home_score=final["home_score"], away_score=final["away_score"])

    by_kickoff: dict[datetime, list[AnalyzedGame]] = {}
    for game in games:
        if game.closing_snapshot_time is None and game.commence_time is not None and game.commence_time <= now:
            by_kickoff.setdefault(game.commence_time, []).append(game)

    for kickoff, group in sorted(by_kickoff.items()):
        cached = {g.get("id"): g for g in snapshots.get(kickoff, [])}
        timestamp = (snapshot_times or {}).get(kickoff)
        if not all(g.game_id in cached for g in group):
            try:
                snapshot = client.fetch_historical_odds(
                    group[0].sport, kickoff, markets=sorted(MARKET_KEYS.values()),
                    event_ids=sorted({g.game_id for g in group}),
                )
            except OddsAPIError as e:
                problems.append(f"closing lines for {len(group)} analyzed game(s) at {kickoff:%a %H:%M} UTC: {e}")
                continue
            timestamp = _parse_time(snapshot.get("timestamp"))
            cached.update({g.get("id"): g for g in snapshot.get("games", [])})
        for game in group:
            closing_game = cached.get(game.game_id)
            if closing_game is None:
                problems.append(f"{game.away_team} at {game.home_team}: not in the closing odds snapshot")
                continue
            market = market_consensus(closing_game, bookmaker_keys)
            update_game_results(
                game, db_path,
                closing_snapshot_time=timestamp or kickoff,
                closing_home_spread=market["home_spread"],
                closing_total=market["total"],
                closing_home_ml=market["home_ml"],
                closing_away_ml=market["away_ml"],
            )

    for problem in problems:
        logger.warning("Analyzed-game results: %s", problem)
    return problems


def _parse_time(value: Optional[str]) -> Optional[datetime]:
    """Parse an ISO time string from the API."""
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return None


# ---------------------------------------------------------------------------
# Summaries and flags
# ---------------------------------------------------------------------------

def summarize(picks: list[Pick]) -> dict[str, Any]:
    """
    Summarize a set of picks: record, units, P&L, ROI, and average CLV.

    CLV % is averaged across every bet type, weighted by units risked.
    The points-based CLV is averaged separately for spreads/totals
    (points) and moneylines (probability), since those are in different units.
    """
    graded = [p for p in picks if p.result is not None]
    wins = sum(1 for p in graded if p.result == "win")
    losses = sum(1 for p in graded if p.result == "loss")
    pushes = sum(1 for p in graded if p.result == "push")
    risked = sum(p.unit_size for p in graded)
    pnl = sum(p.pnl_units or 0.0 for p in graded)

    def average(values: list[float]) -> Optional[float]:
        return round(statistics.mean(values), 4) if values else None

    def weighted(attribute: str) -> Optional[float]:
        """Unit-weighted average of a CLV % field over the picks that have one."""
        rows = [(p.unit_size, getattr(p, attribute)) for p in picks if getattr(p, attribute) is not None]
        units = sum(u for u, _ in rows)
        return round(sum(u * v for u, v in rows) / units, 4) if units else None

    line_picks = [p for p in picks if p.bet_type != "moneyline"]
    ml_picks = [p for p in picks if p.bet_type == "moneyline"]
    return {
        "picks": len(picks),
        # Information only — there is no limit on either of these
        "units": round(sum(p.unit_size for p in picks), 4),
        "big_picks": sum(1 for p in picks if p.confidence in ("very_high", "max")),
        "graded": len(graded),
        "ungraded": len(picks) - len(graded),
        "record": f"{wins}-{losses}-{pushes}",
        "risked": round(risked, 4),
        "pnl": round(pnl, 4),
        "roi_pct": round(pnl / risked * 100, 1) if risked else None,
        "clv_pct_same_book": weighted("clv_pct_same_book"),
        "clv_pct_consensus": weighted("clv_pct_consensus"),
        "clv_same_book_pts": average([p.clv_same_book for p in line_picks if p.clv_same_book is not None]),
        "clv_consensus_pts": average([p.clv_consensus for p in line_picks if p.clv_consensus is not None]),
        "clv_same_book_ml": average([p.clv_same_book for p in ml_picks if p.clv_same_book is not None]),
        "clv_consensus_ml": average([p.clv_consensus for p in ml_picks if p.clv_consensus is not None]),
    }


def scan_split(picks: list[Pick], games: list[dict] | None = None) -> list[str]:
    """
    Compare picks on scan-flagged games with picks on games the scan didn't flag.

    The scan is only a label — every in-scope game gets a deep dive — so
    this shows whether the scan's flags actually point to value: how often
    a deep dive produced a pick in each group, and how those picks did.

    Args:
        picks: Picks to split (a week's or a season's).
        games: Deep-dived games from the weekly runs (dicts with
            'scan_flagged' and 'picks'), for the "picks on N of M games" part.

    Returns:
        One line per group that has any games or picks.
    """
    groups = [
        (True, "Scan-flagged games"),
        (False, "Games the scan did not flag"),
        (None, "No scan label (interactive runs, or the scan failed)"),
    ]
    lines = []
    for flag, title in groups:
        group_picks = [p for p in picks if p.scan_flagged is flag]
        group_games = [g for g in (games or []) if g.get("scan_flagged") is flag]
        if not group_picks and not group_games:
            continue

        parts = []
        if group_games:
            with_pick = sum(1 for g in group_games if g.get("picks", 0) > 0)
            parts.append(f"{len(group_games)} deep dive(s), {with_pick} produced a pick")
        summary = summarize(group_picks)
        roi = f", ROI {summary['roi_pct']:+.1f}%" if summary["roi_pct"] is not None else ""
        parts.append(
            f"{summary['picks']} pick(s), record {summary['record']}, "
            f"{summary['pnl']:+.2f}u on {summary['risked']:g}u risked{roi}"
        )
        parts.append(f"avg consensus CLV % {format_clv_pct(summary['clv_pct_consensus'])}")
        parts.append(f"avg consensus line move {_clv_summary(summary, 'consensus')}")
        lines.append(f"{title}: " + "; ".join(parts))
    return lines


def build_flags(
    picks: list[Pick],
    grade_reasons: dict[str, str],
    closing_problems: dict[str, str],
    price_problems: dict[str, str] | None = None,
) -> list[str]:
    """
    List everything in a week that needs the operator's attention.

    Covers picks that couldn't be graded (with the game and the reason),
    picks with no closing lines, picks whose own book had no closing
    line (same-book CLV blank; consensus CLV still shown), and the same
    for CLV %.
    """
    price_problems = price_problems or {}
    flags = []
    for pick in picks:
        game = f"{pick.away_team} at {pick.home_team}"
        what = f"{game} — {pick.selection} ({pick.bookmaker or 'no book'})"

        if pick.result is None:
            reason = grade_reasons.get(pick.pick_id, "not graded yet")
            if reason != NOT_STARTED:
                flags.append(f"NOT GRADED: {what}. Reason: {reason}.")

        if pick.closing_snapshot_time is None:
            if pick.pick_id in closing_problems:
                flags.append(f"NO CLOSING LINES: {what}. Reason: {closing_problems[pick.pick_id]}.")
        else:
            if pick.clv_same_book is None:
                book = pick.bookmaker or "the pick's book"
                flags.append(
                    f"SAME-BOOK CLV BLANK: {what}. {book} had no closing line for this bet; "
                    f"consensus CLV is {format_clv(pick, pick.clv_consensus)}."
                )
            if pick.clv_consensus is None:
                flags.append(f"CONSENSUS CLV BLANK: {what}. No configured book had a closing line.")

        if pick.clv_pct_checked_at is None:
            if pick.pick_id in price_problems:
                flags.append(f"NO CLV %: {what}. Reason: {price_problems[pick.pick_id]}.")
        elif pick.clv_pct_consensus is None:
            flags.append(f"CLV % BLANK: {what}. No configured book had a closing price at the pick's line.")
        elif pick.clv_pct_same_book is None:
            book = pick.bookmaker or "the pick's book"
            flags.append(
                f"SAME-BOOK CLV % BLANK: {what}. {book} had no closing price at the pick's line; "
                f"consensus CLV % is {format_clv_pct(pick.clv_pct_consensus)}."
            )
    return flags


# ---------------------------------------------------------------------------
# Post-mortem email
# ---------------------------------------------------------------------------

def _line_text(pick: Pick, line: Optional[float], odds: Optional[float]) -> str:
    """Format a closing line and price, e.g. '+9.5 (-110)' or '(+280)'."""
    if odds is None and line is None:
        return "n/a"
    price = f"({odds:+.0f})" if odds is not None else ""
    if pick.bet_type == "moneyline" or line is None:
        return price
    number = f"{line:g}" if pick.bet_type == "total" else f"{line:+g}"
    return f"{number} {price}".strip()


# Footer text for the post-mortem email and the season report
CLV_EXPLANATION = [
    "CLV % compares the pick's price with the closing price for the same bet at",
    "the same line: decimal odds / closing decimal odds - 1. Positive means the",
    "pick's price beat the close. Averages are weighted by units risked. Where",
    "the line moved, the closing price at the pick's line comes from the books'",
    "alternate lines, which carry a bigger margin, so CLV % flatters those picks",
    "a little. Line move is the points the line moved in the pick's favour by",
    "kickoff (for moneylines, the change in implied win probability).",
]


def _clv_pct_lines(pick: Pick) -> list[str]:
    """The CLV % line for one pick in the post-mortem email."""
    if pick.clv_pct_checked_at is None:
        return ["     CLV %: not worked out yet"]
    same = format_clv_pct(pick.clv_pct_same_book)
    if pick.closing_price_at_line is not None:
        same += f" ({pick.bookmaker or 'same book'} closed {pick.closing_price_at_line:+d} at this line)"
    consensus = format_clv_pct(pick.clv_pct_consensus)
    if pick.consensus_price_at_line is not None:
        books = pick.clv_pct_books or 0
        few = " — few books, treat with care" if books < MIN_CONSENSUS_BOOKS else ""
        consensus += f" (median {pick.consensus_price_at_line:+.0f}, {books} book{'s' if books != 1 else ''}{few})"
    return [f"     CLV %: {same}; consensus {consensus}"]


def _clv_summary(summary: dict[str, Any], kind: str) -> str:
    """Describe average CLV for the email, e.g. '+0.75 pts (spreads/totals)'."""
    parts = []
    points = summary[f"clv_{kind}_pts"]
    moneyline = summary[f"clv_{kind}_ml"]
    if points is not None:
        parts.append(f"{points:+.2f} pts (spreads/totals)")
    if moneyline is not None:
        parts.append(f"{moneyline * 100:+.1f}% (moneylines)")
    return ", ".join(parts) or "n/a"


def build_post_mortem_email(
    week_picks: list[Pick],
    season_picks: list[Pick],
    flags: list[str],
    sport: str,
    week: int,
    season: int,
    final: bool,
    week_games: list[dict] | None = None,
    season_games: list[dict] | None = None,
    analyzed: list[AnalyzedGame] | None = None,
) -> tuple[str, str, str]:
    """
    Build the post-mortem email.

    Args:
        week_picks: This week's picks (with results and closing lines filled in).
        season_picks: Every pick this season for the sport, for the season-to-date line.
        flags: Attention items from build_flags().
        sport: Sport alias.
        week: Week number.
        season: Season year.
        final: True if this is the last run for the week (some picks may be ungraded).
        week_games: This week's deep-dived games (for the scan split).
        season_games: The season's deep-dived games (for the scan split).
        analyzed: This week's analyzed-game records, for each team's ranking
            at the time of the pick.

    Returns:
        (subject, plain-text body, HTML body).
    """
    label = SPORT_NAMES.get(sport, sport.upper())
    week_summary = summarize(week_picks)
    season_summary = summarize(season_picks)

    subject = (
        f"[{label}] Results — Week {week}, {season}: "
        f"{week_summary['record']}, {week_summary['pnl']:+.2f}u"
    )
    if week_summary["ungraded"]:
        subject += f" ({week_summary['ungraded']} not graded)"

    lines = [f"{label} Agent Results — Week {week}, {season}", "=" * 50, ""]
    roi = f"{week_summary['roi_pct']:+.1f}%" if week_summary["roi_pct"] is not None else "n/a"
    lines += [
        f"Record:        {week_summary['record']} (W-L-P)",
        f"Units risked:  {week_summary['risked']:g}u",
        f"Profit/loss:   {week_summary['pnl']:+.2f}u  (ROI {roi})",
        f"Avg CLV %, same book:  {format_clv_pct(week_summary['clv_pct_same_book'])}",
        f"Avg CLV %, consensus:  {format_clv_pct(week_summary['clv_pct_consensus'])}",
        f"Avg line move, same book:  {_clv_summary(week_summary, 'same_book')}",
        f"Avg line move, consensus:  {_clv_summary(week_summary, 'consensus')}",
        "",
    ]

    if flags:
        lines += ["-" * 50, "NEEDS ATTENTION", "-" * 50]
        lines += [f"  - {flag}" for flag in flags]
        if any(flag.startswith("NOT GRADED") for flag in flags):
            lines += [
                "",
                "  To grade a game by hand (same grading and CLV code as this job):",
                '    python scripts/grade_pick.py --team "Team Name" --home-score 27 --away-score 24',
            ]
        lines.append("")

    lines += ["-" * 50, "PICKS", "-" * 50]
    for i, pick in enumerate(week_picks, 1):
        record = next((g for g in analyzed or []
                       if g.game_id == pick.game_id and g.pull_timing == pick.pull_timing), None)
        away = f"#{record.away_rank} {pick.away_team}" if record and record.away_rank else pick.away_team
        home = f"#{record.home_rank} {pick.home_team}" if record and record.home_rank else pick.home_team
        score = (
            f"{away} {pick.away_score}, {home} {pick.home_score}"
            if pick.home_score is not None and pick.away_score is not None
            else f"{away} at {home} (no final score)"
        )
        outcome = (
            f"{pick.result.upper()}  {pick.pnl_units:+.2f}u" if pick.result else "NOT GRADED"
        )
        lines += [
            "",
            f"  {i}. {outcome} — {pick.selection} ({pick.odds:+d}) at {pick.bookmaker or '?'}, "
            f"{pick.unit_size:g}u [{pick.confidence}]",
            f"     Final: {score}",
            *_clv_pct_lines(pick),
        ]
        if pick.bet_type != "moneyline":
            lines += [
                f"     Line move: {pick.bookmaker or 'same book'} closed "
                f"{_line_text(pick, pick.closing_line, pick.closing_odds)}"
                f" ({format_clv(pick, pick.clv_same_book)}); median of books "
                f"{_line_text(pick, pick.consensus_closing_line, pick.consensus_closing_odds)}"
                f" ({format_clv(pick, pick.clv_consensus)})",
            ]

    lines += ["", "-" * 50, "DID THE SCAN PREDICT VALUE? — THIS WEEK", "-" * 50]
    lines += [f"  {line}" for line in scan_split(week_picks, week_games)] or ["  No picks this week."]

    season_roi = f"{season_summary['roi_pct']:+.1f}%" if season_summary["roi_pct"] is not None else "n/a"
    lines += [
        "",
        "-" * 50,
        f"SEASON TO DATE ({season})",
        "-" * 50,
        f"  Record:       {season_summary['record']} from {season_summary['graded']} graded pick(s)",
        f"  Profit/loss:  {season_summary['pnl']:+.2f}u on {season_summary['risked']:g}u risked (ROI {season_roi})",
        f"  Avg CLV %, same book:  {format_clv_pct(season_summary['clv_pct_same_book'])}",
        f"  Avg CLV %, consensus:  {format_clv_pct(season_summary['clv_pct_consensus'])}",
        f"  Avg line move, same book:  {_clv_summary(season_summary, 'same_book')}",
        f"  Avg line move, consensus:  {_clv_summary(season_summary, 'consensus')}",
        "",
        "  Scan-flagged vs. not flagged, season to date:",
        *[f"    {line}" for line in scan_split(season_picks, season_games)],
        "",
        "Every in-scope game gets a deep dive; the scan's flag is only a label.",
        "",
        *CLV_EXPLANATION,
        "",
        "— CFB Betting Analysis Agent",
        "",
    ]
    text_body = "\n".join(lines)

    # A simple HTML version: the same text in a monospace block reads well on mobile
    html_body = (
        "<!DOCTYPE html><html><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'></head>"
        "<body style='font-family:-apple-system,BlinkMacSystemFont,Segoe UI,Roboto,sans-serif;"
        "max-width:680px;margin:0 auto;padding:16px;color:#333;'>"
        f"<pre style='font-family:ui-monospace,Menlo,Consolas,monospace;font-size:13px;"
        f"white-space:pre-wrap;line-height:1.45;'>{_escape(text_body)}</pre>"
        "</body></html>"
    )
    return subject, text_body, html_body


def _escape(text: str) -> str:
    """Basic HTML escaping."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


# ---------------------------------------------------------------------------
# Tracking which weeks have had their post-mortem sent
# ---------------------------------------------------------------------------

def _sent_marker(sport: str, week: int, season: int, results_dir: Path | None) -> Path:
    return (results_dir or RESULTS_DIR) / f"{sport}_week_{week}_{season}_postmortem_sent.json"


def post_mortem_sent(sport: str, week: int, season: int, results_dir: Path | None = None) -> bool:
    """Has this week's post-mortem email already gone out?"""
    return _sent_marker(sport, week, season, results_dir).exists()


def mark_post_mortem_sent(
    sport: str, week: int, season: int, summary: dict[str, Any], results_dir: Path | None = None
) -> None:
    """Record that a week's post-mortem email was sent."""
    marker = _sent_marker(sport, week, season, results_dir)
    marker.parent.mkdir(parents=True, exist_ok=True)
    with open(marker, "w") as f:
        json.dump({"sent_at": datetime.now(timezone.utc).isoformat(), "summary": summary}, f, indent=2)


def save_week_results(
    sport: str, week: int, season: int, picks: list[Pick], flags: list[str],
    results_dir: Path | None = None,
) -> Path:
    """Write the week's graded picks and flags to a readable JSON file in data/results/."""
    directory = results_dir or RESULTS_DIR
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{sport}_week_{week}_{season}_results.json"
    payload = {
        "sport": sport,
        "week": week,
        "season": season,
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "summary": summarize(picks),
        "flags": flags,
        "picks": [p.model_dump(mode="json", exclude={"reasoning", "key_factors", "data_sources"}) for p in picks],
    }
    with open(path, "w") as f:
        json.dump(payload, f, indent=2, default=str)
    return path


# ---------------------------------------------------------------------------
# The job
# ---------------------------------------------------------------------------

@dataclass
class WeekReport:
    """What the results job did for one week."""

    week: int
    picks: list[Pick] = field(default_factory=list)
    flags: list[str] = field(default_factory=list)
    all_graded: bool = False
    email: Optional[tuple[str, str, str]] = None  # (subject, text, html) if one is due


@dataclass
class JobReport:
    """What a results-job run did overall."""

    weeks: list[WeekReport] = field(default_factory=list)
    api_calls_made: bool = False
    message: str = ""
    backup_path: Optional[Path] = None


def run_results_job(
    sport: str,
    season: int,
    client: OddsClient,
    config: dict,
    now: datetime | None = None,
    final: bool = False,
    only_week: int | None = None,
    resend: bool = False,
    db_path: Path | None = None,
    results_dir: Path | None = None,
    backup_dir: Path | None = None,
    picks_dir: Path | None = None,
    closing_dir: Path | None = None,
) -> JobReport:
    """
    Grade what has finished, fetch closing lines, and prepare any post-mortem emails due.

    This function does NOT send email or mark weeks as sent — it returns
    the emails that are due so the caller can send them (or just print
    them in a dry run).

    Args:
        sport: Sport alias.
        season: Season year.
        client: Odds client.
        config: Loaded config dict.
        now: Current time (tests pass a fixed value).
        final: Treat this as the last run for every pending week: the
            post-mortem goes out even if some picks couldn't be graded.
        only_week: Only process this week.
        resend: Process weeks even if their post-mortem was already sent
            (used after grading a game by hand).
        db_path: Optional override for database path.
        results_dir: Optional override for data/results/.
        backup_dir: Optional override for data/backups/.
        picks_dir: Optional override for data/picks/ (where the weekly
            runs record which games were deep-dived and scan-flagged).
        closing_dir: Optional override for data/odds_snapshots/closing/
            (saved closing snapshots are reused instead of pulled again).

    Returns:
        JobReport.
    """
    now = now or datetime.now(timezone.utc)
    report = JobReport()

    season_picks = get_picks(sport=sport, season=season, db_path=db_path)
    season_games = get_analyzed_games(sport, season, db_path=db_path)
    # Weeks with picks get the full treatment; weeks with only passes just get
    # their analyzed games' closing lines and scores filled in
    weeks = sorted({p.week for p in season_picks} | {g.week for g in season_games})
    if only_week is not None:
        weeks = [w for w in weeks if w == only_week]
    pending = [w for w in weeks if resend or not post_mortem_sent(sport, w, season, results_dir)]
    if not pending:
        # e.g. the Monday run after Sunday's run sent the email: stop here, touching nothing
        report.message = "Nothing to do: every week's post-mortem has already been sent."
        return report

    report.backup_path = backup_database(db_path, backup_dir)

    def week_picks(week: int) -> list[Pick]:
        return get_picks(sport=sport, season=season, week=week, db_path=db_path)

    def week_games(week: int) -> list[AnalyzedGame]:
        return get_analyzed_games(sport, season, week, db_path)

    # Work is only possible once a game has kicked off
    started = [
        p for w in pending for p in week_picks(w)
        if p.commence_time is not None and p.commence_time <= now
    ]
    needs_grading = [p for p in started if p.result is None]
    needs_closing = [p for p in started if p.closing_snapshot_time is None]
    needs_prices = [p for p in started if p.clv_pct_checked_at is None]
    games_started = [
        g for w in pending for g in week_games(w)
        if g.commence_time is not None and g.commence_time <= now
    ]
    games_need_scores = [g for g in games_started if g.home_score is None and now - g.commence_time <= SCORES_WINDOW]
    games_need_closing = [g for g in games_started if g.closing_snapshot_time is None]

    # One scores pull covers every pending week
    events: list[dict[str, Any]] = []
    scores_error = ""
    if needs_grading or games_need_scores:
        report.api_calls_made = True
        try:
            events = client.fetch_scores(sport, days_from=3)
        except OddsAPIError as e:
            scores_error = f"scores could not be retrieved from The-Odds-API: {e}"
            logger.error(scores_error)

    for week in pending:
        picks = week_picks(week)

        # Analyzed games still needing closing lines, by kickoff (shared with the picks' calls)
        also_games: dict[datetime, set[str]] = {}
        for game in games_need_closing:
            if game.week == week:
                also_games.setdefault(game.commence_time, set()).add(game.game_id)

        if scores_error:
            grade_reasons = {p.pick_id: scores_error for p in picks if p.result is None}
        else:
            grade_reasons = grade_from_scores(picks, events, now, db_path)

        closing_problems: dict[str, str] = {}
        snapshots: dict[datetime, list[dict]] = {}
        if any(p.week == week for p in needs_closing):
            report.api_calls_made = True
            closing_problems = fetch_closing_lines(
                picks, client, get_bookmakers(config), now, db_path,
                snapshots=snapshots, also_games=also_games,
            )

        price_problems: dict[str, str] = {}
        if any(p.week == week for p in needs_prices):
            report.api_calls_made = True
            price_problems = fetch_closing_prices(
                week_picks(week),  # reloaded: CLV % needs the closing lines just recorded
                client, get_bookmakers(config), now, db_path,
                snapshots=snapshots, closing_dir=closing_dir,
            )

        # Closing lines and scores for every analyzed game, passes included (best effort)
        if any(g.week == week for g in games_need_closing + games_need_scores):
            report.api_calls_made = True
            snapshot_times = {
                p.commence_time: p.closing_snapshot_time
                for p in week_picks(week) if p.closing_snapshot_time is not None
            }
            fill_game_results(
                [g for g in games_started if g.week == week], client, get_bookmakers(config),
                [] if scores_error else events, now, db_path,
                snapshots=snapshots, snapshot_times=snapshot_times,
            )

        if not picks:
            continue   # a week of passes only: no post-mortem email

        picks = week_picks(week)  # reload with results and closing lines filled in
        flags = build_flags(picks, grade_reasons, closing_problems, price_problems)
        week_report = WeekReport(
            week=week,
            picks=picks,
            flags=flags,
            all_graded=bool(picks) and all(p.result is not None for p in picks),
        )
        save_week_results(sport, week, season, picks, flags, results_dir)

        # A week is also treated as final once its last game is past the scores window
        kickoffs = [p.commence_time for p in picks if p.commence_time is not None]
        too_late = bool(kickoffs) and now - max(kickoffs) > SCORES_WINDOW
        # "Complete" means graded AND closing lines and CLV % recorded; a
        # closing-odds failure waits for a later run rather than going out half-finished
        complete = week_report.all_graded and all(
            p.closing_snapshot_time is not None and p.clv_pct_checked_at is not None for p in picks
        )
        if complete or final or too_late:
            week_report.email = build_post_mortem_email(
                picks,
                get_picks(sport=sport, season=season, db_path=db_path),
                flags,
                sport,
                week,
                season,
                final=final or too_late,
                week_games=get_deep_dive_games(sport, season, week, picks_dir),
                season_games=get_deep_dive_games(sport, season, picks_dir=picks_dir),
                analyzed=week_games(week),
            )
        report.weeks.append(week_report)

    if not report.api_calls_made:
        report.message = "Nothing to grade yet: no pick's game has kicked off. No API calls were made."
    return report


def find_picks_for_team(
    team: str,
    sport: str,
    season: int,
    week: int | None = None,
    db_path: Path | None = None,
) -> list[Pick]:
    """
    Find the picks on a team's game (for the manual grading command).

    Args:
        team: Team name or the start of it (e.g. "Iowa" or "Iowa Hawkeyes").
        sport: Sport alias.
        season: Season year.
        week: Optional week number to narrow the search.
        db_path: Optional override for database path.

    Returns:
        Picks whose home or away team matches.
    """
    picks = get_picks(sport=sport, season=season, week=week, db_path=db_path)
    return [
        p for p in picks
        if max(match_strength(team, p.home_team), match_strength(team, p.away_team)) >= 2
    ]
