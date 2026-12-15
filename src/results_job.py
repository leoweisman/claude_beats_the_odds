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
import textwrap
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

from src.exchange_fees import fee_adjust_game, fee_adjust_games
from src.backup import backup_database
from src.config_loader import PROJECT_ROOT, get_bookmakers
from src.data_models import AnalyzedGame, Pick
from src.game_context import market_consensus, short_matchup, short_selection, short_team_name
from src.game_log import get_analyzed_games, update_game_results
from src.grading import (
    ALT_MARKET_KEYS,
    BENCHMARK_BOOK,
    MARKET_KEYS,
    MIN_CONSENSUS_BOOKS,
    GradingError,
    find_benchmark_price,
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
from src.schedule_check import espn_kickoff_corrections
from src.team_names import match_strength

logger = logging.getLogger(__name__)

RESULTS_DIR = PROJECT_ROOT / "data" / "results"

# The-Odds-API only returns completed games from the last 3 days
SCORES_WINDOW = timedelta(days=3)

SPORT_NAMES = {"ncaaf": "CFB", "ncaab": "NCAAM", "ncaaw": "NCAAW"}

# Not a problem, so it isn't flagged: the game simply hasn't been played yet
NOT_STARTED = "game has not kicked off yet"


def closing_books(bookmaker_keys: list[str]) -> list[str]:
    """
    The books to name in closing-odds requests: ours plus Pinnacle, the
    closing benchmark. Pinnacle rides along at no extra cost (up to 10 named
    books cost the same as one region) and is used only for its own CLV
    number — consensus lines, CLV % and game records use `bookmaker_keys` only.
    """
    return sorted(set(bookmaker_keys) | {BENCHMARK_BOOK})


def _has_benchmark(snapshot: dict[str, Any]) -> bool:
    """Was a saved closing snapshot pulled with Pinnacle among its books? (Older ones weren't.)"""
    return BENCHMARK_BOOK in snapshot.get("bookmakers_requested", [])


# ---------------------------------------------------------------------------
# Grading
# ---------------------------------------------------------------------------

def closing_kickoff(game_id: str, listed: datetime, kickoffs: dict[str, datetime] | None) -> datetime:
    """
    When to take a game's closing line: the listed kickoff, or ESPN's if ESPN
    has the game starting more than 15 minutes earlier or later (a delay or postponement;
    see schedule_check.espn_kickoff_corrections).
    """
    return (kickoffs or {}).get(game_id, listed)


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
    pnl = round(calculate_pnl(pick.paid_odds or pick.odds, pick.unit_size, result), 4)     # after any Novig fee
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
            "points": points,                                   # by team name (scores_for)
        }
    return by_id


def scores_for(entry: dict[str, Any], home_team: str, away_team: str) -> tuple[Optional[int], Optional[int]]:
    """
    (home, away) points for OUR home and away teams, by name: the scores feed can list a neutral-site game the
    other way round from our record (Army–Navy, Week 15, 2026; Dec 15, 2026). Falls back to the feed's order
    only if a name isn't in it.
    """
    points = entry.get("points") or {}
    if home_team in points and away_team in points:
        return points[home_team], points[away_team]
    return entry.get("home_score"), entry.get("away_score")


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
        home_score, away_score = scores_for(game, pick.home_team, pick.away_team)
        if home_score is None or away_score is None:
            reasons[pick.pick_id] = "The-Odds-API marked the game final but gave no score"
            continue

        try:
            apply_grade(pick, home_score, away_score, db_path)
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
    reuse_dir: Path | None = None,
    kickoffs: dict[str, datetime] | None = None,
    redo: set[str] | None = None,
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
            the closing kickoff time, so the CLV % step can reuse them.
        also_games: Analyzed games (by kickoff) still needing closing lines.
            Where one shares a kickoff with a pick, it is added to the same
            call with all three main markets, so it needs no call of its own.
        reuse_dir: If given (the Self-Improving arm), a closing snapshot already
            saved there that has every pick's game and market is used instead
            of a new pull.
        kickoffs: Games whose closing line is taken at ESPN's (earlier)
            kickoff instead of the listed one, by game ID.
        redo: Pick IDs whose closing lines are taken again even though some
            were recorded (--recheck-clv: their snapshot came after the real kickoff).

    Returns:
        {pick_id: reason} for each pick whose closing lines could NOT be recorded.
    """
    problems: dict[str, str] = {}
    by_kickoff: dict[datetime, list[Pick]] = {}
    for pick in picks:
        if pick.closing_snapshot_time is not None and pick.pick_id not in (redo or set()):
            continue
        if pick.commence_time is None or pick.selection_side is None:
            problems[pick.pick_id] = "no kickoff time or side recorded, so closing lines can't be looked up"
            continue
        if closing_kickoff(pick.game_id, pick.commence_time, kickoffs) > now:
            continue                 # not started yet (a delayed or postponed game waits for its real kickoff)
        by_kickoff.setdefault(closing_kickoff(pick.game_id, pick.commence_time, kickoffs), []).append(pick)

    for kickoff, group in sorted(by_kickoff.items()):
        sport = group[0].sport
        markets = sorted({MARKET_KEYS[p.bet_type] for p in group if p.bet_type in MARKET_KEYS})
        event_ids = sorted({p.game_id for p in group})
        extra = (also_games or {}).get(kickoff, set())
        if extra:
            markets = sorted(MARKET_KEYS.values())
            event_ids = sorted(set(event_ids) | extra)
        snapshot = None
        if reuse_dir is not None:
            snapshot = _saved_closing_snapshot(sport, kickoff, reuse_dir, lambda games: _covers(games, group),
                                               need_benchmark=True)
        if snapshot is None:
            try:
                snapshot = client.fetch_historical_odds(sport, kickoff, markets=markets, event_ids=event_ids,
                                                        bookmakers=closing_books(bookmaker_keys))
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


def _saved_closing_snapshot(
    sport: str, kickoff: datetime, closing_dir: Path, covers: Any, need_benchmark: bool = False,
) -> Optional[dict[str, Any]]:
    """
    A closing snapshot saved by an earlier run (either arm) for this kickoff that
    `covers(games)` accepts, or None. Used by the Self-Improving arm so the same
    closing odds aren't bought twice; the odds are identical whichever arm pulled them.
    """
    pattern = f"{sport}_closing_{kickoff.astimezone(timezone.utc).strftime('%Y%m%d_%H%M')}_*.json"
    for path in sorted(closing_dir.glob(pattern), reverse=True):
        try:
            saved = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if need_benchmark and not _has_benchmark(saved):
            continue
        if saved.get("timestamp") and covers(saved.get("games", [])):
            logger.info("Reusing saved closing snapshot %s", path.name)
            return dict(saved, games=fee_adjust_games(saved.get("games", []), saved["timestamp"]))
    return None


def _main_closing_games(
    group: list[Pick],
    kickoff: datetime,
    client: OddsClient,
    snapshots: dict[datetime, list[dict]],
    closing_dir: Path,
    bookmaker_keys: list[str],
) -> dict[str, dict]:
    """
    The main-market closing odds for a group of picks sharing a kickoff time.

    Uses, in order: the snapshot pulled earlier in this run, a snapshot
    saved by an earlier run that has every pick's game and market and was
    pulled with Pinnacle among its books, or (only if neither exists) a new
    historical pull.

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
                saved_snapshot = json.loads(path.read_text())
            except (OSError, ValueError):
                continue
            saved = fee_adjust_games(saved_snapshot.get("games", []), saved_snapshot.get("timestamp") or kickoff)
            if _has_benchmark(saved_snapshot) and _covers(saved, group):
                games = saved
                logger.info("Reusing saved closing snapshot %s", path.name)
                break
        if games is None:
            markets = sorted({MARKET_KEYS[p.bet_type] for p in group if p.bet_type in MARKET_KEYS})
            event_ids = sorted({p.game_id for p in group})
            games = client.fetch_historical_odds(sport, kickoff, markets=markets, event_ids=event_ids,
                                                 bookmakers=closing_books(bookmaker_keys)).get("games", [])
        snapshots[kickoff] = games
    return {g.get("id"): g for g in games}


def saved_closing_alternates(game_id: str, kickoff: datetime, closing_dir: Path,
                             books: list[str]) -> tuple[list[dict], set[str]]:
    """
    A game's closing alternate lines already bought at this kickoff (saved files), and the markets they cover,
    so a re-run or the other arm doesn't buy them again (about 120-160 credits a recheck before Nov 16, 2026).
    A file counts only if it asked for every book in `books` (files from before that was recorded count if
    Pinnacle is in them, since the books were the same apart from Pinnacle).
    """
    stamp = kickoff.astimezone(timezone.utc).strftime("%Y%m%d_%H%M")
    games, markets = [], set()
    for path in sorted(closing_dir.glob(f"ncaaf_closing-alt_{game_id}_{stamp}_*.json")):
        try:
            saved = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        game = saved.get("game")
        asked = saved.get("bookmakers_requested")
        usable = set(books) <= set(asked) if asked is not None else \
            any(b.get("key") == BENCHMARK_BOOK for b in (game or {}).get("bookmakers", []))
        if game and usable:
            games.append(fee_adjust_game(game, saved.get("timestamp") or kickoff))
            markets |= set(saved.get("markets") or [])
    return games, markets


def fetch_closing_prices(
    picks: list[Pick],
    client: OddsClient,
    bookmaker_keys: list[str],
    now: datetime,
    db_path: Path | None = None,
    snapshots: dict[datetime, list[dict]] | None = None,
    closing_dir: Path | None = None,
    kickoffs: dict[str, datetime] | None = None,
    recheck: bool = False,
) -> dict[str, str]:
    """
    Record CLV % (and the Pinnacle comparison) for picks whose closing lines are already in.

    CLV % compares the pick's price with the closing price for the exact
    same bet (same side and line). For a spread or total where some book
    closed on a different number, the game's closing alternate lines are
    pulled — one call per game covering every alternate market its picks
    need (10 credits per market). Picks already done are skipped; a pick
    whose CLV % is in but whose Pinnacle comparison isn't (picks graded
    before Pinnacle was added) gets only the Pinnacle fields filled in.

    Args:
        picks: Picks to consider.
        client: Odds client.
        bookmaker_keys: The configured bookmakers.
        now: Current time (recorded as when CLV % was worked out).
        db_path: Optional override for database path.
        snapshots: Main closing snapshots already pulled this run, by kickoff.
        closing_dir: Where saved closing snapshots are (default data/odds_snapshots/closing/).
        kickoffs: Games whose close is taken at ESPN's earlier kickoff, by game ID.
        recheck: Work CLV % and Pinnacle out again even where already recorded
            (post_mortem.py --recheck-clv, after a fix to how closing prices are read).

    Returns:
        {pick_id: reason} for each pick whose CLV % could NOT be worked out this run.
    """
    snapshots = snapshots if snapshots is not None else {}
    closing_dir = closing_dir or CLOSING_SNAPSHOTS_DIR
    problems: dict[str, str] = {}

    by_kickoff: dict[datetime, list[Pick]] = {}
    for pick in picks:
        if pick.closing_snapshot_time is None or pick.commence_time is None:
            continue
        if recheck:
            pick = pick.model_copy(update={"clv_pct_checked_at": None, "pinnacle_checked_at": None})
        if pick.clv_pct_checked_at is not None and pick.pinnacle_checked_at is not None:
            continue
        if closing_kickoff(pick.game_id, pick.commence_time, kickoffs) > now:
            continue                 # a delayed or postponed game: its close comes after its real kickoff
        by_kickoff.setdefault(closing_kickoff(pick.game_id, pick.commence_time, kickoffs), []).append(pick)

    for kickoff, group in sorted(by_kickoff.items()):
        try:
            main_games = _main_closing_games(group, kickoff, client, snapshots, closing_dir, bookmaker_keys)
        except OddsAPIError as e:
            for pick in group:
                problems[pick.pick_id] = f"closing odds could not be retrieved: {e}"
            continue

        # Which games need their alternate lines, and for which markets
        needed: dict[str, set[str]] = {}
        for pick in group:
            # Only Pinnacle still to do: alternates are needed only if Pinnacle closed on another number
            books = [BENCHMARK_BOOK] if pick.clv_pct_checked_at is not None else closing_books(bookmaker_keys)
            if needs_alternate_lines(pick, main_games.get(pick.game_id), books):
                needed.setdefault(pick.game_id, set()).add(ALT_MARKET_KEYS[pick.bet_type])

        alt_games: dict[str, list[dict]] = {}
        alt_errors: dict[str, str] = {}
        for game_id, markets in sorted(needed.items()):
            # Reuse what is already saved at this kickoff; buy only the markets that aren't
            saved, covered = saved_closing_alternates(game_id, kickoff, closing_dir, closing_books(bookmaker_keys))
            alt_games[game_id] = saved
            missing = sorted(set(markets) - covered)
            if not missing:
                continue
            try:
                result = client.fetch_historical_event_odds(group[0].sport, game_id, kickoff, missing,
                                                            bookmakers=closing_books(bookmaker_keys))
                if result.get("game"):
                    alt_games[game_id].append(result["game"])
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

            closing_games = [main, *alt_games.get(pick.game_id, [])]
            benchmark = find_benchmark_price(pick, closing_games)
            update_pick_post_mortem(
                pick.pick_id,
                db_path=db_path,
                pinnacle_price_at_line=benchmark.price,
                pinnacle_other_price=benchmark.other_price,
                pinnacle_fair_probability=benchmark.fair_probability,
                clv_pct_pinnacle=benchmark.clv_pct,
                clv_pct_pinnacle_plain=benchmark.clv_pct_plain,
                pinnacle_checked_at=now,
            )
            logger.info("Pinnacle CLV %% (fair price) for %s: %s%s", pick.selection,
                        format_clv_pct(benchmark.clv_pct), f" ({benchmark.note})" if benchmark.note else "")
            if pick.clv_pct_checked_at is not None:
                continue   # CLV % was recorded on an earlier run; only Pinnacle was missing

            prices = find_closing_prices(pick, closing_games, bookmaker_keys)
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
    reuse_dir: Path | None = None,
    kickoffs: dict[str, datetime] | None = None,
    redo_games: set[str] | None = None,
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
            home_score, away_score = scores_for(final, game.home_team, game.away_team) if final else (None, None)
            if final and final["completed"] and home_score is not None and away_score is not None:
                update_game_results(game, db_path, home_score=home_score, away_score=away_score)

    by_kickoff: dict[datetime, list[AnalyzedGame]] = {}
    for game in games:
        needs = game.closing_snapshot_time is None or game.game_id in (redo_games or set())
        if needs and game.commence_time is not None and closing_kickoff(game.game_id, game.commence_time, kickoffs) <= now:
            by_kickoff.setdefault(closing_kickoff(game.game_id, game.commence_time, kickoffs), []).append(game)

    for kickoff, group in sorted(by_kickoff.items()):
        cached = {g.get("id"): g for g in snapshots.get(kickoff, [])}
        timestamp = (snapshot_times or {}).get(kickoff)
        if not all(g.game_id in cached for g in group) and reuse_dir is not None:
            saved = _saved_closing_snapshot(group[0].sport, kickoff, reuse_dir,
                                            lambda games: {g.game_id for g in group} <= {x.get("id") for x in games})
            if saved is not None:
                timestamp = _parse_time(saved.get("timestamp"))
                cached.update({g.get("id"): g for g in saved.get("games", [])})
        if not all(g.game_id in cached for g in group):
            try:
                snapshot = client.fetch_historical_odds(
                    group[0].sport, kickoff, markets=sorted(MARKET_KEYS.values()),
                    event_ids=sorted({g.game_id for g in group}), bookmakers=closing_books(bookmaker_keys),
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
            market = market_consensus(closing_game, bookmaker_keys, home_team=game.home_team)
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
        # Pinnacle (fair price, a different scale: 0 = break-even), with how many picks it covers
        "clv_pct_pinnacle": weighted("clv_pct_pinnacle"),
        "pinnacle_picks": sum(1 for p in picks if p.clv_pct_pinnacle is not None),
        "clv_pct_picks": sum(1 for p in picks if p.clv_pct_checked_at is not None),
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
        parts.append(f"avg CLV % vs. median of books {format_clv_pct(summary['clv_pct_consensus'])}")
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
    picks with no closing lines, and picks with a blank CLV % (at the
    pick's own book, or everywhere). The line move in points isn't in the
    email, so it isn't flagged; it's still recorded.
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

        if pick.closing_snapshot_time is None and pick.pick_id in closing_problems:
            flags.append(f"NO CLOSING LINES: {what}. Reason: {closing_problems[pick.pick_id]}.")

        if pick.clv_pct_checked_at is None:
            if pick.pick_id in price_problems:
                flags.append(f"NO CLV %: {what}. Reason: {price_problems[pick.pick_id]}.")
        elif pick.clv_pct_consensus is None:
            flags.append(f"CLV % BLANK: {what}. No configured book had a closing price at the pick's line.")
        elif pick.clv_pct_same_book is None and not _no_alternates_book(pick):
            book = pick.bookmaker or "the pick's book"
            flags.append(
                f"SAME-BOOK CLV % BLANK: {what}. {book} had no closing price at the pick's line; "
                f"consensus CLV % is {format_clv_pct(pick.clv_pct_consensus)}."
            )
    return flags


# Books whose alternate lines The-Odds-API doesn't carry (live or historical):
# once the line moves off a pick's number, their closing price at that line
# can't be found. Expected, so a footnote rather than a "needs attention" flag.
NO_ALTERNATES_BOOKS = {"williamhill_us"}       # Caesars


def _no_alternates_book(pick: Pick) -> bool:
    """A same-book CLV % that is blank only because the pick's book publishes no alternate lines."""
    return (pick.bookmaker_key in NO_ALTERNATES_BOOKS and pick.clv_pct_same_book is None
            and pick.clv_pct_consensus is not None)


# ---------------------------------------------------------------------------
# Post-mortem email
# ---------------------------------------------------------------------------

# Footer text: what CLV % means (the email and the season report)
CLV_PCT_EXPLANATION = [
    "CLV % compares the pick's price with the closing price for the same bet at",
    "the same line: decimal odds / closing decimal odds - 1. Positive means the",
    "pick's price beat the close. Averages are weighted by units risked. Where",
    "the line moved, the closing price at the pick's line comes from the books'",
    "alternate lines, which carry a bigger margin, so CLV % flatters those picks",
    "a little.",
    "",
    "Pinnacle (a sharp book we can't bet in NY, used only as a yardstick) is on",
    "a different scale: the pick's price against Pinnacle's closing price with",
    "its margin removed, i.e. the bet's estimated value against a fair price.",
    "0 is break-even, and a -110 bet whose line never moved shows about -4.5%.",
    "NM means Pinnacle had no price at the pick's line.",
]
# Extra footer text for the season report, which also shows line moves in points
LINE_MOVE_EXPLANATION = [
    "Line move is the points the line moved in the pick's favour by kickoff (for",
    "moneylines, the change in implied win probability).",
]
CLV_EXPLANATION = CLV_PCT_EXPLANATION + LINE_MOVE_EXPLANATION

RESULT_COLUMNS = ["Matchup", "Pick", "Odds", "Units", "Result", "P/L", "CLV % (book / median)", "Pinnacle"]
RESULT_COLORS = {"win": "#2e7d32", "loss": "#c62828", "push": "#777777"}


def _clv_summary(summary: dict[str, Any], kind: str) -> str:
    """Describe average line move in points, e.g. '+0.75 pts (spreads/totals)' (season report)."""
    parts = []
    points = summary[f"clv_{kind}_pts"]
    moneyline = summary[f"clv_{kind}_ml"]
    if points is not None:
        parts.append(f"{points:+.2f} pts (spreads/totals)")
    if moneyline is not None:
        parts.append(f"{moneyline * 100:+.1f}% (moneylines)")
    return ", ".join(parts) or "n/a"


def format_pinnacle(pick: Pick) -> str:
    """A pick's Pinnacle number for the results table: '+0.9%', 'NM' (no price at its line), or '—' (not done)."""
    if pick.pinnacle_checked_at is None:
        return "—"
    return "NM" if pick.clv_pct_pinnacle is None else format_clv_pct(pick.clv_pct_pinnacle)


def pinnacle_summary(summary: dict[str, Any]) -> str:
    """The Pinnacle average with its coverage, e.g. '-2.3% (8 of 9 picks)', or '' if none yet."""
    if not summary.get("clv_pct_picks") or summary.get("clv_pct_pinnacle") is None:
        return ""
    return (f"{format_clv_pct(summary['clv_pct_pinnacle'])} "
            f"({summary['pinnacle_picks']} of {summary['clv_pct_picks']} picks)")


def _record_for(pick: Pick, analyzed: list[AnalyzedGame] | None) -> Optional[AnalyzedGame]:
    """The analyzed-game record for a pick's game (same run type preferred)."""
    same_game = [g for g in analyzed or [] if g.game_id == pick.game_id]
    return next((g for g in same_game if g.pull_timing == pick.pull_timing), same_game[0] if same_game else None)


@dataclass
class _ResultRow:
    """One pick's row in the results table."""

    pick: Pick
    matchup: str            # '#5 Ohio State @ #14 Iowa'
    final: str              # 'Ohio State 31, Iowa 14' (or '')
    final_short: str        # '31-14', away first (plain-text table)
    selection: str
    odds: str
    units: str
    result: str             # 'WIN', 'LOSS', 'PUSH', 'Not graded'
    pnl: str
    clv: str                # '+6.1% / +8.1%'
    few_books: bool
    pinnacle: str = "—"     # '-2.4%', 'NM' or '—'


def _result_rows(picks: list[Pick], analyzed: list[AnalyzedGame] | None,
                 estimates: dict | None = None) -> list[_ResultRow]:
    """The results table, earliest kickoff first (an estimated Pinnacle figure, if any, in place of NM)."""
    rows = []
    ordered = sorted(picks, key=lambda p: (p.commence_time.isoformat() if p.commence_time else "9999", p.home_team))
    for pick in ordered:
        record = _record_for(pick, analyzed)
        scored = pick.home_score is not None and pick.away_score is not None
        away, home = short_team_name(pick.away_team), short_team_name(pick.home_team)
        few = pick.clv_pct_consensus is not None and (pick.clv_pct_books or 0) < MIN_CONSENSUS_BOOKS
        rows.append(_ResultRow(
            pick=pick,
            matchup=short_matchup(pick.away_team, pick.home_team,
                                  record.away_rank if record else None, record.home_rank if record else None,
                                  record.neutral_site if record else None),
            final=f"{away} {pick.away_score}, {home} {pick.home_score}" if scored else "",
            final_short=f"{pick.away_score}-{pick.home_score}" if scored else "—",
            selection=short_selection(pick),
            odds=f"{pick.odds:+d}",
            units=f"{pick.unit_size:g}u",
            result=pick.result.upper() if pick.result else "Not graded",
            pnl=f"{pick.pnl_units:+.2f}u" if pick.result and pick.pnl_units is not None else "—",
            clv=(f"{format_clv_pct(pick.clv_pct_same_book)} / {format_clv_pct(pick.clv_pct_consensus)}"
                 + ("*" if few else "")) if pick.clv_pct_checked_at else "—",
            few_books=few,
            pinnacle=(estimates[pick.pick_id].label() if estimates and pick.pick_id in estimates
                      else format_pinnacle(pick)),
        ))
    return rows


def _headline(summary: dict[str, Any], season: bool = False, estimated: str = "") -> list[tuple[str, str]]:
    """The key numbers for the top of the email, as (label, value) pairs (`estimated`: the Pinnacle
    average with estimates filling in NM picks, from src.pinnacle_estimate.estimates_line)."""
    roi = f" (ROI {summary['roi_pct']:+.1f}%)" if summary["roi_pct"] is not None else ""
    record = summary["record"] + ("" if season else " (W-L-P)")
    return [
        ("Record", record),
        ("Units risked", f"{summary['risked']:g}u"),
        ("Profit/loss", f"{summary['pnl']:+.2f}u{roi}"),
        ("CLV %", f"{format_clv_pct(summary['clv_pct_same_book'])} at our book, "
                  f"{format_clv_pct(summary['clv_pct_consensus'])} vs. median of books"),
    ] + ([("vs. Pinnacle", pinnacle_summary(summary) + ", fair price (0 = break-even)")]
         if pinnacle_summary(summary) else []) + ([("  with est.", estimated)] if estimated else [])


@dataclass
class EmailTable:
    """A table in an extra results-email section: first column left-aligned, the rest right-aligned."""
    header: list[str]
    rows: list[list[str]]
    total: list[str] | None = None      # a summary row, set off by a rule and shown bold
    caption: str = ""                   # small heading above the table
    highlight: str = ""                 # cells ending with this marker are shown bold
    subtitles: list[str] | None = None  # small grey line under each row's first cell (e.g. the matchup)


@dataclass
class EmailSection:
    """
    An extra block in the results email (the line path, the benchmark). Each
    item in `blocks` is a paragraph (str), a table (EmailTable), or a list of
    (name, value) pairs shown like the headline numbers.
    """
    title: str
    blocks: list = field(default_factory=list)


def _section_text(section: EmailSection) -> list[str]:
    """Plain-text version of an extra section (fixed-width tables, wrapped paragraphs)."""
    lines = ["-" * 50, section.title.upper(), "-" * 50]
    for block in section.blocks:
        if isinstance(block, EmailTable):
            rows = [[f"{r[0]} ({sub})" if sub else r[0]] + r[1:]
                    for r, sub in zip(block.rows, block.subtitles or [""] * len(block.rows))]
            every = [block.header] + rows + ([block.total] if block.total else [])
            widths = [max(len(r[i]) for r in every) for i in range(len(block.header))]
            render = lambda r: "  " + "  ".join(v.ljust(w) if i == 0 else v.rjust(w)
                                                for i, (v, w) in enumerate(zip(r, widths)))
            rule = "  " + "  ".join("-" * w for w in widths)
            if block.caption:
                lines.append(f"  {block.caption}:")
            lines += [render(block.header), rule] + [render(r) for r in rows]
            if block.total:
                lines += [rule, render(block.total)]
        elif isinstance(block, str):
            lines += textwrap.wrap(block, 96, initial_indent="  ", subsequent_indent="  ", break_on_hyphens=False)
        else:
            width = max(len(name) for name, _ in block) + 2
            lines += [f"  {(name + ':') if name else '':<{width}}{value}" for name, value in block]
        lines.append("")
    return lines


def _section_html(section: EmailSection) -> str:
    """HTML version of an extra section, styled like the results table."""
    cell = "padding:6px 8px;border-bottom:1px solid #e5e5e5;vertical-align:top;"
    parts = [f"<h3 style='color:#888;margin-top:24px;margin-bottom:8px;'>{_escape(section.title)}</h3>"]
    for block in section.blocks:
        if isinstance(block, EmailTable):
            align = lambda i: "text-align:left;" if i == 0 else "text-align:right;white-space:nowrap;"
            head = "".join(f"<th style='{cell}{align(i)}font-size:12px;color:#666;font-weight:600;'>{_escape(c)}</th>"
                           for i, c in enumerate(block.header))

            def row_html(row: list[str], total: bool = False, subtitle: str = "") -> str:
                extra = "font-weight:700;border-top:2px solid #ccc;" if total else ""
                tds = ""
                for i, value in enumerate(row):
                    bold = "font-weight:700;" if block.highlight and value.endswith(block.highlight) else ""
                    muted = "color:#aaa;" if value in ("·", "NM") else ""
                    sub = (f"<div style='font-size:12px;color:#888;margin-top:2px;font-weight:400;'>"
                           f"{_escape(subtitle)}</div>" if i == 0 and subtitle else "")
                    tds += f"<td style='{cell}{align(i)}{extra}{bold}{muted}'>{_escape(value)}{sub}</td>"
                return f"<tr>{tds}</tr>"

            subtitles = block.subtitles or [""] * len(block.rows)
            body = ("".join(row_html(r, subtitle=sub) for r, sub in zip(block.rows, subtitles))
                    + (row_html(block.total, True) if block.total else ""))
            caption = (f"<div style='margin:12px 0 4px 0;font-size:13px;font-weight:600;color:#666;'>"
                       f"{_escape(block.caption)}</div>" if block.caption else "")
            parts.append(f"{caption}<div style='overflow-x:auto;'><table style='border-collapse:collapse;"
                         f"width:100%;font-size:13px;'><thead><tr>{head}</tr></thead><tbody>{body}</tbody>"
                         f"</table></div>")
        elif isinstance(block, str):
            parts.append(f"<div style='margin:6px 0;font-size:12px;color:#888;'>{_escape(block)}</div>")
        else:
            items = "".join(
                f"<tr><td style='padding:2px 12px 2px 0;color:#666;white-space:nowrap;'>{_escape(name)}</td>"
                f"<td style='padding:2px 0;font-weight:600;'>{_escape(value)}</td></tr>"
                for name, value in block)
            parts.append(f"<div style='background:#f0f4f8;border-radius:8px;padding:12px 14px;margin:8px 0;'>"
                         f"<table style='font-size:14px;border-collapse:collapse;'>{items}</table></div>")
    return "".join(parts)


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
    arm_label: str = "",
    show_scan: bool = True,
    extra_sections: list[EmailSection] | None = None,
    pinnacle_estimates: dict | None = None,
) -> tuple[str, str, str]:
    """
    Build the post-mortem email.

    Layout: this week's key numbers, then the season's; anything needing
    attention; a results table (one row per pick, kickoff order, with the
    final score, result, P/L and CLV %); the scan comparison; the CLV note.

    Args:
        week_picks: This week's picks (with results and closing lines filled in).
        season_picks: Every pick this season for the sport, for the season-to-date numbers.
        flags: Attention items from build_flags().
        sport: Sport alias.
        week: Week number.
        season: Season year.
        final: True if this is the last run for the week (some picks may be ungraded).
        week_games: This week's deep-dived games (for the scan split).
        season_games: The season's deep-dived games (for the scan split).
        analyzed: This week's analyzed-game records, for each team's ranking
            at the time of the pick.
        arm_label: 'Control' or 'Self-Improving', shown in the subject and heading.
        show_scan: False for the Self-Improving arm, which has no scan.
        extra_sections: EmailSection blocks shown after the results and
            scan (the line path and benchmark).
        pinnacle_estimates: Estimated Pinnacle figures for NM picks, by pick id
            (src/pinnacle_estimate.py): shown as 'est +x%' in the table and as a
            "with est." average under the measured one. None leaves the email as before.

    Returns:
        (subject, plain-text body, HTML body).
    """
    label = SPORT_NAMES.get(sport, sport.upper())
    if arm_label:
        label = f"{label} {arm_label}"
    week_summary = summarize(week_picks)
    season_summary = summarize(season_picks)
    rows = _result_rows(week_picks, analyzed, pinnacle_estimates)
    week_estimated = season_estimated = est_note = ""
    if pinnacle_estimates:
        from src.pinnacle_estimate import ESTIMATE_NOTE, estimates_line
        week_estimated = estimates_line(week_picks, pinnacle_estimates)
        season_estimated = estimates_line(season_picks, pinnacle_estimates)
        est_note = ESTIMATE_NOTE if any(r.pinnacle.startswith("est") for r in rows) else ""
    week_scan = scan_split(week_picks, week_games)
    season_scan = scan_split(season_picks, season_games)
    needs_grading_help = any(flag.startswith("NOT GRADED") for flag in flags)
    grade_command = 'python scripts/grade_pick.py --team "Team Name" --home-score 27 --away-score 24'
    few_note = (f"* Median from fewer than {MIN_CONSENSUS_BOOKS} books — treat with care."
                if any(r.few_books for r in rows) else "")
    no_alt_books = sorted({p.bookmaker or p.bookmaker_key for p in week_picks if _no_alternates_book(p)})
    fee_picks = [p for p in week_picks if p.paid_odds is not None]
    if fee_picks:
        alt_note_extra = ("Novig's pregame fee (from Dec 1, 2026) wasn't in the prices these picks were logged at, so "
                          "their P/L and CLV % use the after-fee price: " +
                          "; ".join(f"{p.selection} {p.odds:+d} → {p.paid_odds:+d}" for p in fee_picks) + ".")
    else:
        alt_note_extra = ""
    alt_note = (f"{' and '.join(no_alt_books)} publishes no alternate lines, so where the line moved off the "
                f"pick's number, same-book CLV % is n/a; the median is shown." if no_alt_books else "")

    subject = (
        f"[{label}] Results — Week {week}, {season}: "
        f"{week_summary['record']}, {week_summary['pnl']:+.2f}u"
    )
    if week_summary["ungraded"]:
        subject += f" ({week_summary['ungraded']} not graded)"

    # ---- Plain text ----
    lines = [f"{label} Agent Results — Week {week}, {season}", "=" * 50, "", "THIS WEEK"]
    lines += [f"  {name + ':':<14}{value}" for name, value in _headline(week_summary, estimated=week_estimated)]
    lines += ["", "-" * 50, f"SEASON TO DATE ({season})"]
    lines += [f"  {name + ':':<14}{value}" for name, value in _headline(season_summary, season=True, estimated=season_estimated)]
    lines.append("")

    if flags:
        lines += ["-" * 50, "NEEDS ATTENTION", "-" * 50] + [f"  - {flag}" for flag in flags]
        if needs_grading_help:
            lines += ["", "  To grade a game by hand (same grading and CLV code as this job):", f"    {grade_command}"]
        lines.append("")

    lines += ["-" * 50, "RESULTS", "-" * 50]
    if rows:
        header = ["Matchup", "Final", "Pick", "Odds", "Units", "Result", "P/L", "CLV % (book / median)", "Pinnacle"]
        cells = [[r.matchup, r.final_short, r.selection, r.odds, r.units, r.result, r.pnl, r.clv, r.pinnacle]
                 for r in rows]
        widths = [max(len(c[i]) for c in [header] + cells) for i in range(len(header))]
        render = lambda c: "  " + "  ".join(v.ljust(w) for v, w in zip(c, widths)).rstrip()
        lines += [render(header), "  " + "  ".join("-" * w for w in widths)] + [render(c) for c in cells]
        lines.append("  (Final score is away team first.)")
        if few_note:
            lines.append(f"  {few_note}")
        if alt_note:
            lines.append(f"  {alt_note}")
        if alt_note_extra:
            lines.append(f"  {alt_note_extra}")
        if est_note:
            lines.append(f"  {est_note}")
    else:
        lines.append("  No picks this week.")

    if show_scan:
        lines += ["", "-" * 50, "DID THE SCAN PREDICT VALUE?", "-" * 50, "  This week:"]
        lines += [f"    {line}" for line in week_scan] or ["    No picks this week."]
        lines += ["  Season to date:"] + ([f"    {line}" for line in season_scan] or ["    No picks yet."])
        lines += ["", "  Every in-scope game gets a deep dive; the scan's flag is only a label.", ""]
    else:
        lines.append("")
    for section in extra_sections or []:
        lines += _section_text(section)
    lines += CLV_PCT_EXPLANATION + ["", "— CFB Betting Analysis Agent", ""]
    text_body = "\n".join(lines)

    # ---- HTML ----
    def stats_html(title: str, pairs: list[tuple[str, str]]) -> str:
        items = "".join(
            f"<tr><td style='padding:2px 12px 2px 0;color:#666;white-space:nowrap;'>{_escape(name)}</td>"
            f"<td style='padding:2px 0;font-weight:600;'>{_escape(value)}</td></tr>"
            for name, value in pairs
        )
        return (f"<div style='font-size:13px;color:#777;text-transform:uppercase;letter-spacing:0.04em;"
                f"margin-bottom:4px;'>{_escape(title)}</div><table style='font-size:14px;border-collapse:collapse;'>"
                f"{items}</table>")

    flags_html = ""
    if flags:
        items = "".join(f"<li style='margin:4px 0;'>{_escape(f)}</li>" for f in flags)
        hint = (f"<div style='margin-top:6px;font-size:13px;color:#555;'>To grade a game by hand: "
                f"<code>{_escape(grade_command)}</code></div>" if needs_grading_help else "")
        flags_html = f"""
        <div style="border:1px solid #e0a8a8;border-radius:8px;padding:14px;margin:16px 0;background:#fdf3f3;">
            <div style="font-size:15px;font-weight:bold;color:#a12626;">Needs attention ({len(flags)})</div>
            <ul style="margin:6px 0 0 0;padding-left:20px;font-size:14px;color:#333;">{items}</ul>{hint}
        </div>"""

    cell = "padding:6px 8px;border-bottom:1px solid #e5e5e5;vertical-align:top;"
    if rows:
        header = "".join(
            f"<th style='{cell}text-align:left;font-size:12px;color:#666;font-weight:600;'>{_escape(c)}</th>"
            for c in RESULT_COLUMNS
        )
        body = ""
        for r in rows:
            color = RESULT_COLORS.get(r.pick.result or "", "#a12626")
            final_html = (f"<div style='font-size:12px;color:#888;margin-top:2px;'>{_escape(r.final)}</div>"
                          if r.final else "")
            body += (
                "<tr>"
                f"<td style='{cell}'>{_escape(r.matchup)}{final_html}</td>"
                f"<td style='{cell}'>{_escape(r.selection)}</td>"
                f"<td style='{cell}white-space:nowrap;'>{_escape(r.odds)}</td>"
                f"<td style='{cell}white-space:nowrap;'>{_escape(r.units)}</td>"
                f"<td style='{cell}white-space:nowrap;color:{color};font-weight:700;'>{_escape(r.result)}</td>"
                f"<td style='{cell}white-space:nowrap;color:{color};'>{_escape(r.pnl)}</td>"
                f"<td style='{cell}white-space:nowrap;'>{_escape(r.clv)}</td>"
                f"<td style='{cell}white-space:nowrap;color:#666;'>{_escape(r.pinnacle)}</td>"
                "</tr>"
            )
        note = "".join(f"<div style='font-size:12px;color:#888;margin-top:6px;'>{_escape(n)}</div>"
                       for n in (few_note, alt_note, alt_note_extra, est_note) if n)
        results_html = (
            "<div style='overflow-x:auto;'><table style='border-collapse:collapse;width:100%;font-size:13px;'>"
            f"<thead><tr>{header}</tr></thead><tbody>{body}</tbody></table></div>{note}"
        )
    else:
        results_html = "<p style='color:#777;font-size:14px;'>No picks this week.</p>"

    def scan_html(title: str, scan_lines: list[str], empty: str) -> str:
        items = "".join(f"<div style='padding:3px 0;font-size:13px;color:#555;'>{_escape(l)}</div>"
                        for l in scan_lines) or f"<div style='font-size:13px;color:#777;'>{empty}</div>"
        return f"<div style='margin-top:8px;font-size:13px;font-weight:600;color:#666;'>{title}</div>{items}"

    scan_block = (
        f"""<h3 style="color:#888;margin-top:24px;">Did the scan predict value?</h3>
    {scan_html("This week", week_scan, "No picks this week.")}
    {scan_html("Season to date", season_scan, "No picks yet.")}
    <div style="margin-top:6px;font-size:12px;color:#888;">Every in-scope game gets a deep dive; the scan's flag is only a label.</div>"""
        if show_scan else ""
    )

    extra_html = "".join(_section_html(section) for section in extra_sections or [])

    html_body = f"""\
<!DOCTYPE html>
<html>
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"></head>
<body style="font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;max-width:640px;margin:0 auto;padding:16px;color:#333;">
    <h2 style="margin:0 0 4px 0;">{label} Agent Results</h2>
    <p style="margin:0 0 16px 0;color:#777;font-size:14px;">Week {week}, {season}</p>

    <div style="background:#f0f4f8;border-radius:8px;padding:12px 14px;margin-bottom:16px;">
        {stats_html("This week", _headline(week_summary, estimated=week_estimated))}
        <hr style="border:none;border-top:1px solid #d5dde6;margin:12px 0;">
        {stats_html(f"Season to date ({season})", _headline(season_summary, season=True, estimated=season_estimated))}
    </div>
    {flags_html}

    <h3 style="margin:0 0 8px 0;">Results</h3>
    {results_html}

    {scan_block}
    {extra_html}

    <p style="margin-top:20px;font-size:12px;color:#888;">{_escape(" ".join(CLV_PCT_EXPLANATION))}</p>
    <p style="margin-top:24px;color:#aaa;font-size:12px;">— CFB Betting Analysis Agent</p>
</body>
</html>"""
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
    arm_label: str = "",
    show_scan: bool = True,
    reuse_saved_closing: bool = False,
    kickoff_check=None,
    recheck_clv: bool = False,
    extra_sections=None,
    pinnacle_estimates=None,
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
        arm_label: 'Control' or 'Self-Improving', for the email.
        show_scan: False for the Self-Improving arm (no scan section).
        reuse_saved_closing: The Self-Improving arm: use closing snapshots the
            Control's run already saved instead of buying them again.
        kickoff_check: Finds games ESPN has kicking off earlier than listed
            (default: schedule_check.espn_kickoff_corrections; tests pass a fake).
        recheck_clv: Work out CLV % and the Pinnacle comparison again for
            every started pick in the week(s) processed, even where already
            recorded, and take closing lines again where the recorded snapshot
            came after ESPN's kickoff (post_mortem.py --recheck-clv, after a
            fix to how closing prices are read). Only post-mortem fields change.
        pinnacle_estimates: Optional function (picks) -> estimated Pinnacle figures by
            pick id for the NM ones (src/pinnacle_estimate.estimate_picks); used in
            the email. Leaving it out leaves the email as before.
        extra_sections: Optional function (week, that week's picks) -> list of
            EmailSection blocks for the email (the line path and benchmark). A
            failure there leaves those sections out; the email still goes.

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
    pending = [w for w in weeks if resend or recheck_clv or not post_mortem_sent(sport, w, season, results_dir)]
    if not weeks:
        report.message = "Nothing to do: no picks or analyzed games are recorded for this season yet."
        return report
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
    needs_prices = [p for p in started if p.clv_pct_checked_at is None or p.pinnacle_checked_at is None]
    games_started = [
        g for w in pending for g in week_games(w)
        if g.commence_time is not None and g.commence_time <= now
    ]
    games_need_scores = [g for g in games_started if g.home_score is None and now - g.commence_time <= SCORES_WINDOW]
    games_need_closing = [g for g in games_started if g.closing_snapshot_time is None]

    # Kickoff times checked against ESPN, so a listed time that's too late
    # doesn't turn the "closing" line into a live in-game price
    kickoffs: dict[str, datetime] = {}
    if recheck_clv:
        needs_prices = list(started)
    if needs_closing or needs_prices or games_need_closing:
        to_check = {p.game_id: (p.game_id, p.home_team, p.away_team, p.commence_time) for p in needs_closing + needs_prices}
        to_check.update({g.game_id: (g.game_id, g.home_team, g.away_team, g.commence_time)
                         for g in games_need_closing + (games_started if recheck_clv else [])})
        kickoffs, kickoff_warning = (kickoff_check or espn_kickoff_corrections)(list(to_check.values()))
        if kickoff_warning:
            logger.warning("%s The listed kickoff times are used.", kickoff_warning)

    # --recheck-clv: closing lines recorded from a snapshot taken after the real kickoff are taken again
    redo_closing: set[str] = set()
    redo_games: set[str] = set()
    if recheck_clv:
        # ...and those taken well before a delayed real kickoff (from Nov 15, 2026), once it has passed
        off = lambda snap, kick: snap > kick or (kick - snap > timedelta(minutes=30) and kick <= now)
        redo_closing = {p.pick_id for p in started if p.game_id in kickoffs and p.closing_snapshot_time is not None
                        and off(p.closing_snapshot_time, kickoffs[p.game_id])}
        redo_games = {g.game_id for g in games_started if g.game_id in kickoffs and g.closing_snapshot_time is not None
                      and off(g.closing_snapshot_time, kickoffs[g.game_id])}
        needs_closing = needs_closing + [p for p in started if p.pick_id in redo_closing]
        games_need_closing = games_need_closing + [g for g in games_started if g.game_id in redo_games]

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
                also_games.setdefault(closing_kickoff(game.game_id, game.commence_time, kickoffs), set()).add(game.game_id)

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
                reuse_dir=(closing_dir or CLOSING_SNAPSHOTS_DIR) if reuse_saved_closing else None,
                kickoffs=kickoffs, redo=redo_closing,
            )

        price_problems: dict[str, str] = {}
        if any(p.week == week for p in needs_prices):
            report.api_calls_made = True
            price_problems = fetch_closing_prices(
                week_picks(week),  # reloaded: CLV % needs the closing lines just recorded
                client, get_bookmakers(config), now, db_path,
                snapshots=snapshots, closing_dir=closing_dir, kickoffs=kickoffs, recheck=recheck_clv,
            )

        # Closing lines and scores for every analyzed game, passes included (best effort)
        if any(g.week == week for g in games_need_closing + games_need_scores):
            report.api_calls_made = True
            snapshot_times = {
                closing_kickoff(p.game_id, p.commence_time, kickoffs): p.closing_snapshot_time
                for p in week_picks(week) if p.closing_snapshot_time is not None
            }
            fill_game_results(
                [g for g in games_started if g.week == week], client, get_bookmakers(config),
                [] if scores_error else events, now, db_path,
                snapshots=snapshots, snapshot_times=snapshot_times,
                reuse_dir=(closing_dir or CLOSING_SNAPSHOTS_DIR) if reuse_saved_closing else None,
                kickoffs=kickoffs, redo_games=redo_games,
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
        # (its own name: `kickoffs` holds the ESPN corrections the next week still needs; reusing the name
        # crashed a run with two weeks pending, found Nov 23, 2026)
        kickoff_times = [p.commence_time for p in picks if p.commence_time is not None]
        too_late = bool(kickoff_times) and now - max(kickoff_times) > SCORES_WINDOW
        # "Complete" means graded AND closing lines and CLV % recorded; a
        # closing-odds failure waits for a later run rather than going out half-finished
        complete = week_report.all_graded and all(
            p.closing_snapshot_time is not None and p.clv_pct_checked_at is not None for p in picks
        )
        if complete or final or too_late:
            season_picks = get_picks(sport=sport, season=season, db_path=db_path)
            week_report.email = build_post_mortem_email(
                picks,
                season_picks,
                flags,
                sport,
                week,
                season,
                final=final or too_late,
                week_games=get_deep_dive_games(sport, season, week, picks_dir),
                season_games=get_deep_dive_games(sport, season, picks_dir=picks_dir),
                analyzed=week_games(week),
                arm_label=arm_label,
                show_scan=show_scan,
                extra_sections=_sections(extra_sections, week, picks),
                pinnacle_estimates=_estimates(pinnacle_estimates, season_picks),
            )
        report.weeks.append(week_report)

    if not report.api_calls_made:
        if started:
            report.message = "Nothing new to fetch: every started pick is already graded with closing lines. No API calls were made."
        else:
            report.message = "Nothing to grade yet: no pick's game has kicked off. No API calls were made."
    return report


def _estimates(pinnacle_estimates, picks: list[Pick]) -> dict | None:
    """The estimated Pinnacle figures for the email, or none if working them out fails (never stops the email)."""
    if pinnacle_estimates is None:
        return None
    try:
        return pinnacle_estimates(picks)
    except Exception as e:
        logger.warning("Estimated Pinnacle figures left out (%s: %s)", type(e).__name__, e)
        return None


def _sections(extra_sections, week: int, picks: list[Pick]) -> list[EmailSection]:
    """The email's extra sections, or none if working them out fails (never stops the email)."""
    if extra_sections is None:
        return []
    try:
        return extra_sections(week, picks)
    except Exception as e:
        logger.warning("Extra email sections left out (%s: %s)", type(e).__name__, e)
        return []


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
