"""
Game context: what a game looked like when it was analyzed.

Builds the AnalyzedGame record for each deep-dived game from things the
weekly job already has in hand — the rankings, the SP+ ratings, ESPN's
schedule (conferences, neutral site), and the odds snapshot — plus the
deep dive's own fair line and decisions. Nothing here calls an API.

Also works out the "market" numbers for a game (the median spread, total,
and moneylines across the configured books), used both for the line when
analyzed and, later, for the closing line.
"""

import hashlib
import json
import logging
import statistics
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any, Optional
from zoneinfo import ZoneInfo

from src.analysis_prompts import CFB_DEEP_DIVE, CFB_DEFER_SECTION, CFB_FOLLOWUP_NOTE
from src.data_models import AnalyzedGame, Pick
from src.game_filter import RANKINGS_FILE, find_rank, team_matches
from src.grading import american_to_probability, probability_to_american
from src.ratings import Ratings, load_name_map

logger = logging.getLogger(__name__)

EASTERN = ZoneInfo("America/New_York")

# ESPN conference IDs for FBS conferences (from ESPN's scoreboard feed).
# Any other ID belongs to an FCS conference.
ESPN_CONFERENCES = {
    "1": "ACC",
    "4": "Big 12",
    "5": "Big Ten",
    "8": "SEC",
    "9": "Pac-12",
    "12": "Conference USA",
    "15": "MAC",
    "17": "Mountain West",
    "18": "FBS Independents",
    "37": "Sun Belt",
    "151": "American",
}
POWER_4 = {"ACC", "Big 12", "Big Ten", "SEC"}
# Independents counted as Power 4
POWER_4_INDEPENDENTS = {"Notre Dame Fighting Irish"}


def deep_dive_prompt_version(stage: str = "main") -> str:
    """
    A short tag that changes whenever the deep-dive prompt's wording changes.

    Recorded on every analyzed game so results from different prompt
    versions can be compared fairly rather than mixed together.

    Args:
        stage: 'main' (the Tuesday run, which may defer), 'followup' (the
            Thursday look at deferred decisions), or 'on_demand'.
    """
    text = CFB_DEEP_DIVE + {"main": CFB_DEFER_SECTION, "followup": CFB_FOLLOWUP_NOTE}.get(stage, "")
    suffix = {"followup": "-followup", "on_demand": "-on-demand"}.get(stage, "")
    return "cfb-deep-dive-" + hashlib.sha256(text.encode()).hexdigest()[:8] + suffix


# ---------------------------------------------------------------------------
# Rankings
# ---------------------------------------------------------------------------

def load_rankings_file(path: Path | None = None) -> dict[str, Any]:
    """
    Read a rankings file with its details.

    Returns:
        {"teams": [...], "poll": "AP"|"CFP"|"", "as_of": "..."} — empty
        values if the file is missing or unreadable.
    """
    try:
        with open(path or RANKINGS_FILE) as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {"teams": [], "poll": "", "as_of": ""}
    return {"teams": data.get("teams", []), "poll": data.get("poll", ""), "as_of": data.get("as_of", "")}


def rank_number(team: str, rankings: list[Any]) -> Optional[int]:
    """A team's ranking as a number (None if unranked or ranked without a number)."""
    label = find_rank(team, rankings) or ""
    digits = label.lstrip("#").split(" ")[0]
    return int(digits) if digits.isdigit() else None


def ranked_label(team: str, rankings: list[Any]) -> str:
    """'#12 Miami Hurricanes' or just 'Clemson Tigers' if unranked."""
    rank = rank_number(team, rankings)
    return f"#{rank} {team}" if rank else team


# ---------------------------------------------------------------------------
# ESPN: conferences and neutral site
# ---------------------------------------------------------------------------

def conference_name(conference_id: str) -> str:
    """ESPN conference ID -> name ('FCS' for any non-FBS conference, '' if unknown)."""
    if not conference_id:
        return ""
    return ESPN_CONFERENCES.get(conference_id, "FCS")


def tier(conference: str, team: str) -> str:
    """'Power 4', 'Group of 5', 'FCS', or '' if the conference is unknown."""
    if not conference:
        return ""
    if conference in POWER_4 or team in POWER_4_INDEPENDENTS:
        return "Power 4"
    if conference == "FCS":
        return "FCS"
    return "Group of 5"


def find_espn_game(game: dict[str, Any], espn_games: list[dict[str, Any]]) -> Optional[tuple[dict, bool]]:
    """
    Find an odds game in ESPN's schedule.

    Returns:
        (espn_game, swapped) — swapped is True if ESPN lists the teams the
        other way round (it happens at neutral sites) — or None if not found.
    """
    home, away = game.get("home_team", ""), game.get("away_team", "")
    for espn_game in espn_games:
        if team_matches(espn_game["home"], home) and team_matches(espn_game["away"], away):
            return espn_game, False
    for espn_game in espn_games:
        if team_matches(espn_game["home"], away) and team_matches(espn_game["away"], home):
            return espn_game, True
    return None


# ---------------------------------------------------------------------------
# Market numbers (median across books)
# ---------------------------------------------------------------------------

def market_consensus(game: Optional[dict[str, Any]], bookmaker_keys: list[str] | None = None, home_team: Optional[str] = None) -> dict[str, Optional[float]]:
    """
    The median main-market numbers for a game across the books in the data.

    Args:
        game: A game dict from an odds snapshot (current or historical).
        bookmaker_keys: Books to use (default: every book in the data).

    Returns:
        {"home_spread", "total", "home_ml", "away_ml"} — None where no book
        had that market. Moneylines are the median implied probability
        turned back into American odds.
    """
    result: dict[str, Optional[float]] = {"home_spread": None, "total": None, "home_ml": None, "away_ml": None}
    if not game:
        return result
    home, away = game.get("home_team", ""), game.get("away_team", "")
    if home_team and home_team == away:          # the snapshot lists our record's teams the other way round
        home, away = away, home
    spreads, totals, home_ml, away_ml = [], [], [], []
    for bookmaker in game.get("bookmakers", []):
        if bookmaker_keys is not None and bookmaker.get("key") not in bookmaker_keys:
            continue
        for market in bookmaker.get("markets", []):
            for outcome in market.get("outcomes", []):
                name, point, price = outcome.get("name"), outcome.get("point"), outcome.get("price")
                if market.get("key") == "spreads" and name == home and point is not None:
                    spreads.append(float(point))
                elif market.get("key") == "totals" and name == "Over" and point is not None:
                    totals.append(float(point))
                elif market.get("key") == "h2h" and price:
                    (home_ml if name == home else away_ml if name == away else []).append(price)
    if spreads:
        result["home_spread"] = statistics.median(spreads)
    if totals:
        result["total"] = statistics.median(totals)
    for key, prices in (("home_ml", home_ml), ("away_ml", away_ml)):
        if prices:
            probability = statistics.median(american_to_probability(p) for p in prices)
            result[key] = round(probability_to_american(probability), 1)
    return result


# ---------------------------------------------------------------------------
# The record
# ---------------------------------------------------------------------------

def _decision(bet_type: str, picks: list[Pick], passes: list[dict], deferrals: list[dict] | None = None) -> str:
    """'pick: Iowa Hawkeyes +14.5', 'defer', 'pass', or '' if the deep dive said nothing."""
    for pick in picks:
        if pick.bet_type == bet_type:
            return f"pick: {pick.selection}"
    for item in deferrals or []:
        if str(item.get("bet_type", "")).strip().lower() == bet_type:
            return "defer"
    for item in passes:
        if str(item.get("bet_type", "")).strip().lower() == bet_type:
            return "pass"
    return ""


def build_analyzed_game(
    game: dict[str, Any],
    sport: str,
    season: int,
    week: int,
    rankings_info: dict[str, Any],
    ratings: Optional[Ratings],
    espn_games: Optional[list[dict[str, Any]]],
    pull_timing: str = "standard",
    snapshot_time: Optional[datetime] = None,
    bookmaker_keys: list[str] | None = None,
    fair_line: Any = None,
    picks: list[Pick] | None = None,
    passes: list[dict] | None = None,
    scan_flagged: Optional[bool] = None,
    model_version: str = "unknown",
    prompt_version: str = "",
    analyzed_at: Optional[datetime] = None,
    deferrals: list[dict] | None = None,
    effort_level: str = "",
    claude_code_version: str = "",
) -> AnalyzedGame:
    """
    Build one game's record. Missing inputs (no ratings, ESPN down, no
    fair line) leave the matching fields blank rather than failing.

    Args:
        game: The game's dict from the odds snapshot used for the analysis.
        sport, season, week: Which slate this is.
        rankings_info: From load_rankings_file().
        ratings: SP+ ratings, or None.
        espn_games: ESPN's schedule for the week, or None if it couldn't be read.
        pull_timing: 'standard' or 'on_demand'.
        snapshot_time: When the odds snapshot was pulled.
        bookmaker_keys: The configured books, for the market medians.
        fair_line: The deep dive's FairLine (or None).
        picks, passes: What the deep dive decided for this game.
        deferrals: Decisions it put off to the Thursday follow-up.
        scan_flagged: The scan's label for this game.
        model_version: The model that ran the deep dive.
        prompt_version: From deep_dive_prompt_version().
        effort_level, claude_code_version: How the deep dive's Claude session ran.
        analyzed_at: When the analysis ran.
    """
    home, away = game.get("home_team", ""), game.get("away_team", "")
    teams = rankings_info.get("teams", [])
    picks, passes = picks or [], passes or []
    try:
        kickoff = datetime.fromisoformat(game.get("commence_time", "").replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        kickoff = None

    record = AnalyzedGame(
        game_id=game.get("id", ""),
        sport=sport,
        season=season,
        week=week,
        pull_timing=pull_timing,
        home_team=home,
        away_team=away,
        commence_time=kickoff,
        analyzed_at=analyzed_at or datetime.now(timezone.utc),
        model_version=model_version,
        prompt_version=prompt_version,
        effort_level=effort_level,
        claude_code_version=claude_code_version,
        poll=rankings_info.get("poll", "") if teams else "",
        poll_date=rankings_info.get("as_of", "") if teams else "",
        home_rank=rank_number(home, teams),
        away_rank=rank_number(away, teams),
        market_snapshot_time=snapshot_time,
        scan_flagged=scan_flagged,
        spread_decision=_decision("spread", picks, passes, deferrals),
        total_decision=_decision("total", picks, passes, deferrals),
        moneyline_decision=_decision("moneyline", picks, passes, deferrals),
    )

    if ratings is not None and ratings.available:
        record.ratings_date = ratings.page_updated
        for side, team in (("home", home), ("away", away)):
            rating = ratings.get(team)
            if rating:
                setattr(record, f"{side}_sp_rating", rating.rating)
                setattr(record, f"{side}_sp_rank", rating.rank)
        record.sp_implied_home_spread = ratings.implied_home_spread(home, away)

    if espn_games:
        found = find_espn_game(game, espn_games)
        if found:
            espn_game, swapped = found
            espn_home, espn_away = (espn_game["away"], espn_game["home"]) if swapped else (espn_game["home"], espn_game["away"])
            record.home_conference = conference_name(espn_home.get("conference_id", ""))
            record.away_conference = conference_name(espn_away.get("conference_id", ""))
            record.home_tier = tier(record.home_conference, home)
            record.away_tier = tier(record.away_conference, away)
            record.conference_game = espn_game.get("conference_game")
            record.neutral_site = espn_game.get("neutral_site")
        else:
            logger.info("No ESPN schedule entry matched %s at %s; conference fields left blank.", away, home)

    market = market_consensus(game, bookmaker_keys)
    record.market_home_spread = market["home_spread"]
    record.market_total = market["total"]
    record.market_home_ml = market["home_ml"]
    record.market_away_ml = market["away_ml"]

    if fair_line is not None:
        record.fair_home_spread = fair_line.home_spread
        record.fair_total = fair_line.total
        record.fair_home_win_pct = fair_line.home_win_pct
    return record


# ---------------------------------------------------------------------------
# Display (emails)
# ---------------------------------------------------------------------------

def game_heading(game: AnalyzedGame) -> str:
    """'#19 Auburn Tigers at #2 Georgia Bulldogs' (rankings when analyzed), plus '(neutral site)'."""
    away = f"#{game.away_rank} {game.away_team}" if game.away_rank else game.away_team
    home = f"#{game.home_rank} {game.home_team}" if game.home_rank else game.home_team
    return f"{away} at {home}" + (" (neutral site)" if game.neutral_site else "")


def _spread_text(game: AnalyzedGame, home_spread: Optional[float]) -> str:
    """A home-side spread written from the favourite's side: 'Georgia Bulldogs -10.5'."""
    if home_spread is None:
        return "n/a"
    if home_spread == 0:
        return "pick'em"
    if home_spread < 0:
        return f"{game.home_team} {home_spread:+g}"
    return f"{game.away_team} {-home_spread:+g}"


def fair_line_text(game: AnalyzedGame) -> str:
    """'Georgia Bulldogs -8.5, total 46.5, Georgia Bulldogs 74% to win', or 'none recorded'."""
    if game.fair_home_spread is None and game.fair_total is None and game.fair_home_win_pct is None:
        return "none recorded"
    fair = [_spread_text(game, game.fair_home_spread)]
    if game.fair_total is not None:
        fair.append(f"total {game.fair_total:g}")
    if game.fair_home_win_pct is not None:
        favourite, pct = (
            (game.home_team, game.fair_home_win_pct) if game.fair_home_win_pct >= 50
            else (game.away_team, 100 - game.fair_home_win_pct)
        )
        fair.append(f"{favourite} {pct:g}% to win")
    return ", ".join(fair)


def game_numbers(game: AnalyzedGame) -> str:
    """
    One line comparing the market, the deep dive's fair line, and SP+, e.g.
    'Market: Georgia Bulldogs -10.25, total 47.75 | Fair line: Georgia Bulldogs -8.5,
    total 46.5, Georgia Bulldogs 74% to win | SP+: Georgia Bulldogs -14.6'.
    """
    parts = [
        f"Market: {_spread_text(game, game.market_home_spread)}, total "
        f"{game.market_total:g}" if game.market_total is not None else
        f"Market: {_spread_text(game, game.market_home_spread)}"
    ]
    parts.append(f"Fair line: {fair_line_text(game)}")
    if game.sp_implied_home_spread is not None:
        parts.append(f"SP+: {_spread_text(game, game.sp_implied_home_spread)}")
    return " | ".join(parts)


# ---------------------------------------------------------------------------
# Short names and kickoff labels (picks email summary table)
# ---------------------------------------------------------------------------

# Where the SP+ page's school name isn't the one people use
SHORT_NAME_OVERRIDES = {"Hawai'i": "Hawaii", "Massachusetts": "UMass"}

# First words of two-word mascots, for teams not in the school-name table
_TWO_WORD_MASCOT_STARTS = {
    "Crimson", "Fighting", "Scarlet", "Horned", "Tar", "Yellow", "Golden", "Nittany",
    "Mean", "Rainbow", "Demon", "Ragin'", "Thundering", "Runnin'",
}


@lru_cache(maxsize=1)
def _school_names() -> dict[str, str]:
    """The-Odds-API team name -> school name, from the SP+ name table."""
    try:
        table = load_name_map()
    except (OSError, ValueError, KeyError):
        return {}
    return {api: SHORT_NAME_OVERRIDES.get(school, school) for school, api in table.items()}


def short_team_name(team: str) -> str:
    """'Georgia Bulldogs' -> 'Georgia'; 'Alabama Crimson Tide' -> 'Alabama'."""
    known = _school_names().get(team)
    if known:
        return known
    words = team.split()
    if len(words) <= 1:
        return team
    words = words[:-1]
    if len(words) > 1 and words[-1] in _TWO_WORD_MASCOT_STARTS:
        words = words[:-1]
    return " ".join(words)


def short_selection(pick: Pick) -> str:
    """'Alabama Crimson Tide +2.5' -> 'Alabama +2.5'; totals are left as they are."""
    text = pick.selection
    for team in sorted((pick.home_team, pick.away_team), key=len, reverse=True):
        if team and team in text:
            return text.replace(team, short_team_name(team), 1)
    return text


def short_matchup(away: str, home: str, away_rank: Optional[int] = None,
                  home_rank: Optional[int] = None, neutral: Optional[bool] = None) -> str:
    """'#2 Georgia @ #7 Alabama' ('vs' instead of '@' at a neutral site)."""
    away_text = f"#{away_rank} {short_team_name(away)}" if away_rank else short_team_name(away)
    home_text = f"#{home_rank} {short_team_name(home)}" if home_rank else short_team_name(home)
    return f"{away_text} {'vs' if neutral else '@'} {home_text}"


def kickoff_label(kickoff: Optional[datetime]) -> str:
    """'Friday 9:00 PM ET' (Eastern time), or 'Time TBD'."""
    if kickoff is None:
        return "Time TBD"
    local = kickoff.astimezone(EASTERN)
    return f"{local.strftime('%A')} {local.strftime('%I:%M %p').lstrip('0')} ET"
