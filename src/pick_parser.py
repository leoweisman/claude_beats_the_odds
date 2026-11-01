"""
Structured pick output parser.

Parses the structured output format used by Claude's analysis
into Pick objects and pass dicts. The format is:

---
GAME: Away Team vs. Home Team
BET_TYPE: spread | total | moneyline
SELECTION: Illinois +2.5
BOOK: FanDuel
ODDS: -110
PLAY_TO: -117
CONFIDENCE: high
UNITS: 1.0
KEY_FACTORS:
- factor 1
- factor 2
PRIMARY_RISK: one sentence
SOURCES: url1, url2
REASONING: paragraph text
---

Passes look like:
---
GAME: Away Team vs. Home Team
BET_TYPE: spread
PASS: No value found.
---

Deferrals (Tuesday football run only) look like:
---
GAME: Away Team at Home Team
BET_TYPE: total
DEFER: Is QB X playing?
WAITING_FOR: Wednesday's practice report
PICK_IF: If X starts: Under 47.5, play to -115; if not, pass
---

When the odds data for the session is passed in (the `games` argument),
every pick is also tied to the real game from The-Odds-API and checked
against that game's odds: the book must exist, and the line and price
must be what that book was actually offering. A pick that fails any
check is rejected and reported as an error instead of being logged.
"""

import logging
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional

from src.data_models import Pick
from src.team_names import match_strength, normalize_name, pick_side

logger = logging.getLogger(__name__)

VALID_BET_TYPES = {"spread", "total", "moneyline"}
VALID_CONFIDENCE = {"low", "medium", "high", "very_high", "max"}

# Which The-Odds-API market holds each bet type
MARKET_KEYS = {"spread": "spreads", "total": "totals", "moneyline": "h2h"}


@dataclass
class ParseResult:
    """Everything found in one piece of analysis output."""

    picks: list[Pick] = field(default_factory=list)
    passes: list[dict] = field(default_factory=list)
    # One human-readable message per pick block that was rejected
    errors: list[str] = field(default_factory=list)
    # Decisions put off to the Thursday follow-up ('game', 'bet_type',
    # 'reason', 'waiting_for', 'pick_if', and 'game_id' when known)
    deferrals: list[dict] = field(default_factory=list)


class PickError(Exception):
    """A pick block could not be turned into a valid pick. The message says why."""


def parse_analysis(
    text: str,
    sport: str = "ncaab",
    week: int = 0,
    season: int = 2026,
    games: list[dict[str, Any]] | None = None,
    game_id: str = "",
    pull_timing: str = "standard",
    model_version: str = "unknown",
) -> ParseResult:
    """
    Parse Claude's structured analysis output into picks, passes, and errors.

    Looks for --- delimited blocks containing GAME/BET_TYPE/SELECTION/etc.
    fields or GAME/BET_TYPE/PASS fields.

    Args:
        text: Full text of Claude's analysis output.
        sport: Sport alias.
        week: Week number.
        season: Season year.
        games: Game dicts from OddsClient.fetch_odds() for this session. When
            given, each pick is matched to its game and checked against the odds.
        game_id: Game ID to use when `games` is not given (if known).
        pull_timing: 'standard', 'early_pull', or 'on_demand'.
        model_version: The Claude model that produced the analysis.

    Returns:
        ParseResult with picks, passes, and a list of error messages for
        any pick blocks that were rejected.
    """
    result = ParseResult()

    # Split on --- delimiters to find structured blocks
    blocks = re.split(r"\n---\s*\n", text)

    for block in blocks:
        block = block.strip()
        if not block:
            continue

        # Check if this block has the required GAME field
        if not re.search(r"^GAME:", block, re.MULTILINE):
            continue

        game_name = _extract_field(block, "GAME")
        bet_type = _extract_field(block, "BET_TYPE")

        # A decision deferred to Thursday?
        defer_match = re.search(r"^DEFER:\s*(.+)", block, re.MULTILINE)
        if defer_match:
            deferral = {
                "game": game_name,
                "bet_type": bet_type.lower().strip(),
                "reason": defer_match.group(1).strip(),
                "waiting_for": _extract_field(block, "WAITING_FOR"),
                "pick_if": _extract_field(block, "PICK_IF"),
            }
            matched = _find_game(game_name, games) if games else None
            if matched:
                deferral["game_id"] = matched.get("id", "")
            result.deferrals.append(deferral)
            continue

        # Check if it's a PASS block
        pass_match = re.search(r"^PASS:\s*(.+)", block, re.MULTILINE)
        if pass_match:
            pass_dict = {
                "game": game_name,
                "bet_type": bet_type,
                "reason": pass_match.group(1).strip(),
            }
            matched = _find_game(game_name, games) if games else None
            if matched:
                pass_dict["game_id"] = matched.get("id", "")
            result.passes.append(pass_dict)
            continue

        # Otherwise it should be a pick
        try:
            result.picks.append(
                _parse_pick_block(
                    block, sport, week, season, games, game_id, pull_timing, model_version
                )
            )
        except PickError as e:
            message = f"{game_name or 'Unknown game'} ({bet_type or 'no bet type'}): {e}"
            logger.warning("Rejected pick block — %s", message)
            result.errors.append(message)

    logger.info(
        "Parsed %d pick(s), %d pass(es), %d deferral(s), %d rejected block(s) from analysis output.",
        len(result.picks),
        len(result.passes),
        len(result.deferrals),
        len(result.errors),
    )
    return result


def parse_analysis_output(
    text: str,
    sport: str = "ncaab",
    week: int = 0,
    season: int = 2026,
    game_id: str = "",
    pull_timing: str = "standard",
    games: list[dict[str, Any]] | None = None,
    model_version: str = "unknown",
) -> tuple[list[Pick], list[dict]]:
    """
    Parse analysis output and return just (picks, passes).

    Same as parse_analysis(), for callers that don't need the error list.
    Rejected pick blocks are logged as warnings.
    """
    result = parse_analysis(
        text,
        sport=sport,
        week=week,
        season=season,
        games=games,
        game_id=game_id,
        pull_timing=pull_timing,
        model_version=model_version,
    )
    return result.picks, result.passes


def _parse_pick_block(
    block: str,
    sport: str,
    week: int,
    season: int,
    games: list[dict[str, Any]] | None,
    game_id: str,
    pull_timing: str,
    model_version: str,
) -> Pick:
    """
    Parse a single structured pick block into a Pick object.

    Raises:
        PickError: If the block is missing fields or fails a check.
    """
    game = _extract_field(block, "GAME")
    bet_type = _extract_field(block, "BET_TYPE").lower().strip()
    selection = _extract_field(block, "SELECTION")
    odds_str = _extract_field(block, "ODDS")
    confidence = _extract_field(block, "CONFIDENCE")
    units_str = _extract_field(block, "UNITS")
    book = _extract_field(block, "BOOK")

    # Required fields
    missing = [
        name
        for name, value in [
            ("GAME", game), ("BET_TYPE", bet_type), ("SELECTION", selection), ("ODDS", odds_str)
        ]
        if not value
    ]
    if missing:
        raise PickError(f"missing required field(s): {', '.join(missing)}")

    if bet_type not in VALID_BET_TYPES:
        raise PickError(f"BET_TYPE '{bet_type}' is not spread, total, or moneyline")

    # Parse odds — handle formats like "-110", "+150", "−110" (unicode minus)
    try:
        odds = int(odds_str.replace("−", "-").strip())
    except ValueError:
        raise PickError(f"could not read ODDS '{odds_str}' as American odds")

    # The worst price the analysis would still take this bet at (same line).
    # Optional: a missing PLAY_TO leaves it blank. One BETTER than the price
    # on offer means the analysis itself says the bet isn't worth taking now.
    play_to = _parse_play_to(_extract_field(block, "PLAY_TO"), odds)

    # Parse units
    try:
        unit_size = float(units_str) if units_str else 0.5
    except ValueError:
        unit_size = 0.5

    # Normalize confidence
    confidence = (confidence or "medium").lower().strip()
    if confidence not in VALID_CONFIDENCE:
        # Try fuzzy matching
        confidence = confidence.replace(" ", "_").replace("-", "_")
        if confidence not in VALID_CONFIDENCE:
            confidence = "medium"

    # Work out which game this is
    commence_time: Optional[datetime] = None
    bookmaker_key = ""
    if games is not None:
        matched = _find_game(game, games)
        if matched is None:
            raise PickError(
                f"GAME '{game}' does not match exactly one game in the odds data"
            )
        home_team = matched.get("home_team", "")
        away_team = matched.get("away_team", "")
        game_id = matched.get("id", "")
        commence_time = _parse_time(matched.get("commence_time", ""))
    else:
        matched = None
        home_team, away_team = _parse_game_teams(game)
        game_id = game_id or f"manual_{home_team}_{away_team}".replace(" ", "_")

    # Work out the side and the number from the selection text
    side, line = _parse_selection(selection, bet_type, home_team, away_team)
    if matched is not None and side is None:
        raise PickError(f"could not tell which side SELECTION '{selection}' is")

    # Check the pick against what the book was actually offering
    if matched is not None:
        book, bookmaker_key = _check_against_odds(
            matched, bet_type, side, line, odds, book, home_team, away_team
        )

    # Parse key factors, primary risk, sources, reasoning
    key_factors = _extract_list(block, "KEY_FACTORS")
    primary_risk = _extract_field(block, "PRIMARY_RISK")
    sources_raw = _extract_field(block, "SOURCES")
    data_sources = [s.strip() for s in sources_raw.split(",")] if sources_raw else []
    reasoning = _extract_multiline_field(block, "REASONING")

    # If we have primary risk but it's not in reasoning, append it
    if primary_risk and reasoning and primary_risk not in reasoning:
        reasoning = f"{reasoning}\n\nPrimary risk: {primary_risk}"

    return Pick(
        pick_id=str(uuid.uuid4()),
        game_id=game_id,
        sport=sport,
        week=week,
        season=season,
        home_team=home_team,
        away_team=away_team,
        commence_time=commence_time,
        timestamp=datetime.now(timezone.utc),
        pull_timing=pull_timing,
        bet_type=bet_type,
        selection=selection,
        selection_side=side,
        line=line,
        odds=odds,
        play_to_odds=play_to,
        bookmaker=book or "",
        bookmaker_key=bookmaker_key,
        unit_size=min(unit_size, 2.0),
        confidence=confidence,
        reasoning=reasoning or "",
        key_factors=key_factors,
        data_sources=data_sources,
        model_version=model_version,
    )


def _parse_play_to(text: str, odds: int) -> Optional[int]:
    """
    Read a PLAY_TO price and check it against the price on offer.

    Returns:
        The play-to price, or None if the field is missing or unreadable.

    Raises:
        PickError: If the play-to price is better than the price on offer
            (by the analysis's own numbers, the bet isn't worth it yet).
    """
    cleaned = text.replace("−", "-").strip().strip("*").strip()
    if not cleaned:
        return None
    if cleaned.lower() in ("even", "ev", "evens"):
        play_to = 100
    else:
        match = re.match(r"^([+-]?\d+)", cleaned)
        if not match or int(match.group(1)) in range(-99, 100):
            logger.warning("Could not read PLAY_TO '%s'; left blank.", text)
            return None
        play_to = int(match.group(1))
    if _decimal(play_to) > _decimal(odds) + 1e-9:
        raise PickError(
            f"PLAY_TO {play_to:+d} is a better price than the {odds:+d} on offer, so by the "
            f"analysis's own numbers this bet isn't worth taking at the current price"
        )
    return play_to


def _decimal(american: int) -> float:
    """American odds as decimal odds (-110 -> 1.909)."""
    return 1 + (100 / abs(american) if american < 0 else american / 100)


# ---------------------------------------------------------------------------
# Matching picks to games and odds
# ---------------------------------------------------------------------------

def _find_game(game_str: str, games: list[dict[str, Any]]) -> Optional[dict[str, Any]]:
    """
    Find the one game in the odds data that a GAME field refers to.

    The two teams may be written in either order and with short names
    ("Auburn at Georgia" matches "Auburn Tigers" @ "Georgia Bulldogs").

    Returns:
        The matching game dict, or None if zero or several games match.
    """
    first, second = _parse_game_teams(game_str)
    if first == second:
        # No recognizable separator between the team names
        return None

    best_score, best_games = 0, []
    for game in games:
        home, away = game.get("home_team", ""), game.get("away_team", "")
        # Try both orderings and keep the better one
        straight = min(match_strength(first, home), match_strength(second, away))
        flipped = min(match_strength(first, away), match_strength(second, home))
        score = max(straight, flipped)
        if score > best_score:
            best_score, best_games = score, [game]
        elif score == best_score and score > 0:
            best_games.append(game)

    return best_games[0] if len(best_games) == 1 else None


def find_game(game_str: str, games: list[dict[str, Any]]) -> Optional[dict[str, Any]]:
    """Find the one game a 'Away at Home' string refers to. (Public wrapper.)"""
    return _find_game(game_str, games)


def _parse_selection(
    selection: str, bet_type: str, home_team: str, away_team: str
) -> tuple[Optional[str], Optional[float]]:
    """
    Turn a selection like "Auburn +10.5", "Under 47.5", or "TCU ML" into
    a side ('home', 'away', 'over', 'under') and a number.

    Returns:
        (side, line). Either may be None if it can't be worked out; line
        is always None for moneylines.
    """
    text = selection.replace("−", "-").strip().strip('"')

    if bet_type == "total":
        match = re.match(r"^(over|under)\s+(\d+(?:\.\d+)?)", text, re.IGNORECASE)
        if not match:
            return None, None
        return match.group(1).lower(), float(match.group(2))

    if bet_type == "spread":
        match = re.match(
            r"^(.*?)\s*([+-]?\d+(?:\.\d+)?|pk|pick(?:'?em)?)$", text, re.IGNORECASE
        )
        if not match:
            return None, None
        number = match.group(2).lower()
        line = 0.0 if number.startswith("p") else float(number)
        return pick_side(match.group(1), home_team, away_team), line

    # Moneyline: drop a trailing "ML" / "moneyline"
    team = re.sub(r"\s*(ML|moneyline)\s*$", "", text, flags=re.IGNORECASE)
    return pick_side(team, home_team, away_team), None


def _check_against_odds(
    game: dict[str, Any],
    bet_type: str,
    side: str,
    line: Optional[float],
    odds: int,
    book: str,
    home_team: str,
    away_team: str,
) -> tuple[str, str]:
    """
    Confirm a pick's book, line, and price against the game's odds data.

    Returns:
        (bookmaker display name, bookmaker API key).

    Raises:
        PickError: If the book isn't in the data or wasn't offering that
            line at that price.
    """
    if not book:
        raise PickError("missing required field(s): BOOK")

    wanted = normalize_name(book)
    bookmaker = next(
        (
            bm
            for bm in game.get("bookmakers", [])
            if wanted in (normalize_name(bm.get("title", "")), normalize_name(bm.get("key", "")))
        ),
        None,
    )
    if bookmaker is None:
        available = ", ".join(bm.get("title", "?") for bm in game.get("bookmakers", []))
        raise PickError(f"BOOK '{book}' has no odds for this game (available: {available or 'none'})")

    title = bookmaker.get("title", book)
    market = next(
        (m for m in bookmaker.get("markets", []) if m.get("key") == MARKET_KEYS[bet_type]),
        None,
    )
    if market is None:
        raise PickError(f"{title} is not offering a {bet_type} on this game")

    outcome_name = {
        "home": home_team, "away": away_team, "over": "Over", "under": "Under"
    }[side]
    outcome = next(
        (o for o in market.get("outcomes", []) if o.get("name") == outcome_name), None
    )
    if outcome is None:
        raise PickError(f"{title} has no {bet_type} price for {outcome_name}")

    actual_line, actual_odds = outcome.get("point"), outcome.get("price")
    line_ok = bet_type == "moneyline" or (actual_line is not None and float(actual_line) == line)
    if not line_ok or actual_odds != odds:
        offered = _describe(outcome_name, bet_type, actual_line, actual_odds)
        picked = _describe(outcome_name, bet_type, line, odds)
        raise PickError(f"{title} is offering {offered}, not {picked}")

    return title, bookmaker.get("key", "")


def _describe(name: str, bet_type: str, line: Optional[float], odds: Optional[int]) -> str:
    """Format a line and price for an error message, e.g. 'Auburn Tigers +10.5 (-110)'."""
    price = f"({odds:+d})" if isinstance(odds, int) else "(no price)"
    if bet_type == "moneyline" or line is None:
        return f"{name} {price}"
    if bet_type == "total":
        return f"{name} {line:g} {price}"
    return f"{name} {line:+g} {price}"


def _parse_time(value: str) -> Optional[datetime]:
    """Parse an ISO time string from the API ('2026-10-03T19:30:00Z')."""
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return None


# ---------------------------------------------------------------------------
# Field extraction
# ---------------------------------------------------------------------------

def _extract_field(block: str, field_name: str) -> str:
    """Extract a single-line field value from a block."""
    pattern = rf"^{field_name}:\s*(.+?)$"
    match = re.search(pattern, block, re.MULTILINE)
    return match.group(1).strip() if match else ""


def _extract_multiline_field(block: str, field_name: str) -> str:
    """
    Extract a multi-line field that runs to the next field or end of block.
    """
    pattern = rf"^{field_name}:\s*(.+?)(?=\n[A-Z_]+:|$)"
    match = re.search(pattern, block, re.MULTILINE | re.DOTALL)
    if match:
        return match.group(1).strip()
    # Fallback: just get the single line
    return _extract_field(block, field_name)


def _extract_list(block: str, field_name: str) -> list[str]:
    """Extract a bulleted list field (lines starting with '- ')."""
    pattern = rf"^{field_name}:\s*\n((?:\s*-\s+.+\n?)+)"
    match = re.search(pattern, block, re.MULTILINE)
    if not match:
        return []
    items = []
    for line in match.group(1).strip().split("\n"):
        line = line.strip()
        if line.startswith("- "):
            items.append(line[2:].strip())
    return items


def _parse_game_teams(game_str: str) -> tuple[str, str]:
    """
    Parse 'Away Team vs. Home Team' or 'Away Team at Home Team' into
    (home_team, away_team).
    """
    # Try "vs." first, then "vs", then "at", then "@"
    for sep in [" vs. ", " vs ", " at ", " @ "]:
        if sep in game_str:
            parts = game_str.split(sep, 1)
            away = parts[0].strip()
            home = parts[1].strip()
            return home, away

    # Fallback — return as-is
    return game_str, game_str


# ---------------------------------------------------------------------------
# The deep dive's fair line
# ---------------------------------------------------------------------------

@dataclass
class FairLine:
    """The deep dive's own numbers for a game, all from the home team's side."""

    home_spread: Optional[float] = None
    total: Optional[float] = None
    home_win_pct: Optional[float] = None       # 0-100
    # Anything missing, unreadable, or inconsistent (shown in the picks email)
    problems: list[str] = field(default_factory=list)


_NUMBER = r"([+-]?\d+(?:\.\d+)?)"


def fair_line_field(body: str, name: str) -> str:
    """
    One field's value from a FAIR_LINE block ("" if it isn't there).

    Read as written ("FAIR_TOTAL: 51.5") or as a markdown list or bold text
    ("- **FAIR_TOTAL:** 51.5", "**FAIR_TOTAL**: 51.5"); a Self-Improving run in
    the Oct 29, 2026 variance test wrote it that way and nothing was read. A
    typographic minus ("−", U+2212) or en dash ("–") before a number is a minus
    sign; left as is, "Notre Dame −30" read as +30 (Week 9, 2026 test).
    """
    match = re.search(rf"^\s*(?:[-*•]\s+)?\**{name}\**\s*:\s*(.+?)\s*$", body, flags=re.MULTILINE)
    if not match:
        return ""
    value = re.sub(r"[−–]\s*(?=\d)", "-", match.group(1))
    return value.strip().strip("*").strip()


def parse_fair_line(text: str, home_team: str, away_team: str) -> Optional[FairLine]:
    """
    Read the FAIR_LINE block from a deep dive's output.

    Expected format (each team named in full, any team may be used):

        FAIR_LINE
        FAIR_SPREAD: Clemson Tigers +14.5
        FAIR_TOTAL: 51.5
        FAIR_WIN_PROB: Clemson Tigers 18%
        END_FAIR_LINE

    Args:
        text: The deep dive's full output.
        home_team: Home team's full name.
        away_team: Away team's full name.

    Returns:
        FairLine with values turned to the home team's side and any problems
        listed, or None if there is no FAIR_LINE block at all.
    """
    block = re.search(r"^\s*\**FAIR_LINE\**\s*$(.*?)(?:^\s*\**END_FAIR_LINE\**\s*$|\Z)",
                      text, flags=re.MULTILINE | re.DOTALL)
    if not block:
        return None
    body = block.group(1)
    fair = FairLine()

    def field_text(name: str) -> str:
        return fair_line_field(body, name)

    # Spread: "<team> -3.5" (or "PK" / "pick'em" for zero)
    spread_text = field_text("FAIR_SPREAD")
    match = re.match(rf"^(.*?)\s*(?:{_NUMBER}|(pk|pick'?em|even))$", spread_text, flags=re.IGNORECASE)
    if not spread_text:
        fair.problems.append("no FAIR_SPREAD")
    elif not match:
        fair.problems.append(f"FAIR_SPREAD '{spread_text}' is not a team and a number")
    else:
        number = 0.0 if match.group(3) else float(match.group(2))
        side = pick_side(match.group(1), home_team, away_team) if match.group(1) else None
        if number == 0.0:
            fair.home_spread = 0.0
        elif side is None:
            fair.problems.append(f"FAIR_SPREAD '{spread_text}' doesn't name one of the two teams")
        else:
            fair.home_spread = number if side == "home" else -number

    total_text = field_text("FAIR_TOTAL")
    match = re.search(_NUMBER, total_text)
    if not total_text:
        fair.problems.append("no FAIR_TOTAL")
    elif not match or float(match.group(1)) <= 0:
        fair.problems.append(f"FAIR_TOTAL '{total_text}' is not a number")
    else:
        fair.total = float(match.group(1))

    # Win probability: "<team> 62%"
    prob_text = field_text("FAIR_WIN_PROB")
    match = re.match(r"^(.*?)\s*(\d+(?:\.\d+)?)\s*%?$", prob_text)
    if not prob_text:
        fair.problems.append("no FAIR_WIN_PROB")
    elif not match or not 0 <= float(match.group(2)) <= 100:
        fair.problems.append(f"FAIR_WIN_PROB '{prob_text}' is not a team and a percentage")
    else:
        side = pick_side(match.group(1), home_team, away_team)
        if side is None:
            fair.problems.append(f"FAIR_WIN_PROB '{prob_text}' doesn't name one of the two teams")
        else:
            pct = float(match.group(2))
            fair.home_win_pct = pct if side == "home" else 100.0 - pct

    # The favourite by spread should also be the favourite to win
    if fair.home_spread is not None and fair.home_win_pct is not None and fair.home_spread != 0:
        home_favoured = fair.home_spread < 0
        if (home_favoured and fair.home_win_pct < 50) or (not home_favoured and fair.home_win_pct > 50):
            fair.problems.append(
                f"fair spread (home {fair.home_spread:+g}) and win probability "
                f"(home {fair.home_win_pct:g}%) point to different favourites"
            )
    return fair


def fair_line_conflicts(fair: FairLine, picks: list[Pick]) -> list[str]:
    """
    Picks that disagree with the deep dive's own fair line.

    Taking the home team at -3 when your fair line is home -1 means you
    think the line is too high, yet you bet it. These are flagged in the
    email, never rejected.
    """
    conflicts = []
    for pick in picks:
        if pick.line is None:
            continue
        if pick.bet_type == "spread" and fair.home_spread is not None and pick.selection_side in ("home", "away"):
            fair_for_side = fair.home_spread if pick.selection_side == "home" else -fair.home_spread
            # The side's fair spread should be more favourable (lower) than the line taken
            if fair_for_side > pick.line:
                conflicts.append(
                    f"{pick.selection}: the deep dive's fair line for this side is {fair_for_side:+g}, "
                    f"worse than the {pick.line:+g} it took"
                )
        elif pick.bet_type == "total" and fair.total is not None:
            if (pick.selection_side == "over" and fair.total < pick.line) or \
               (pick.selection_side == "under" and fair.total > pick.line):
                conflicts.append(
                    f"{pick.selection}: the deep dive's fair total is {fair.total:g}, on the other side of {pick.line:g}"
                )
    return conflicts
