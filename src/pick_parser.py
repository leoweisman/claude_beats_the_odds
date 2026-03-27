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
"""

import logging
import re
import uuid
from datetime import datetime, timezone
from typing import Any

from src.data_models import Pick

logger = logging.getLogger(__name__)


def parse_analysis_output(
    text: str,
    sport: str = "ncaab",
    week: int = 0,
    season: int = 2026,
    game_id: str = "",
    pull_timing: str = "standard",
) -> tuple[list[Pick], list[dict]]:
    """
    Parse Claude's structured analysis output into Pick objects and passes.

    Looks for --- delimited blocks containing GAME/BET_TYPE/SELECTION/etc.
    fields or GAME/BET_TYPE/PASS fields.

    Args:
        text: Full text of Claude's analysis output.
        sport: Sport alias.
        week: Week number.
        season: Season year.
        game_id: Game ID from The-Odds-API (if known).
        pull_timing: 'standard' or 'early_pull'.

    Returns:
        Tuple of (list of Pick objects, list of pass dicts).
    """
    picks: list[Pick] = []
    passes: list[dict] = []

    # Split on --- delimiters to find structured blocks
    blocks = re.split(r"\n---\s*\n", text)

    for block in blocks:
        block = block.strip()
        if not block:
            continue

        # Check if this block has the required GAME field
        if not re.search(r"^GAME:", block, re.MULTILINE):
            continue

        # Check if it's a PASS block
        pass_match = re.search(r"^PASS:\s*(.+)", block, re.MULTILINE)
        if pass_match:
            game_name = _extract_field(block, "GAME")
            bet_type = _extract_field(block, "BET_TYPE")
            passes.append({
                "game": game_name,
                "bet_type": bet_type,
                "reason": pass_match.group(1).strip(),
            })
            continue

        # Try to parse as a pick
        try:
            pick = _parse_pick_block(
                block, sport, week, season, game_id, pull_timing
            )
            if pick:
                picks.append(pick)
        except Exception as e:
            logger.warning("Failed to parse pick block: %s\nBlock:\n%s", e, block[:200])

    logger.info("Parsed %d pick(s) and %d pass(es) from analysis output.", len(picks), len(passes))
    return picks, passes


def _parse_pick_block(
    block: str,
    sport: str,
    week: int,
    season: int,
    game_id: str,
    pull_timing: str,
) -> Pick | None:
    """Parse a single structured pick block into a Pick object."""
    game = _extract_field(block, "GAME")
    bet_type = _extract_field(block, "BET_TYPE")
    selection = _extract_field(block, "SELECTION")
    odds_str = _extract_field(block, "ODDS")
    confidence = _extract_field(block, "CONFIDENCE")
    units_str = _extract_field(block, "UNITS")
    book = _extract_field(block, "BOOK")

    # Required fields
    if not all([game, bet_type, selection, odds_str]):
        logger.warning("Missing required fields in pick block: game=%s, bet_type=%s, selection=%s, odds=%s",
                       game, bet_type, selection, odds_str)
        return None

    # Parse odds — handle formats like "-110", "+150", "−110" (unicode minus)
    odds_str = odds_str.replace("−", "-").replace("+", "+").strip()
    try:
        odds = int(odds_str)
    except ValueError:
        logger.warning("Could not parse odds '%s'", odds_str)
        return None

    # Parse units
    try:
        unit_size = float(units_str) if units_str else 0.5
    except ValueError:
        unit_size = 0.5

    # Normalize confidence
    confidence = (confidence or "medium").lower().strip()
    valid_confidence = {"low", "medium", "high", "very_high", "max"}
    if confidence not in valid_confidence:
        # Try fuzzy matching
        confidence = confidence.replace(" ", "_").replace("-", "_")
        if confidence not in valid_confidence:
            confidence = "medium"

    # Parse team names from GAME field
    home_team, away_team = _parse_game_teams(game)

    # Parse key factors
    key_factors = _extract_list(block, "KEY_FACTORS")

    # Parse primary risk
    primary_risk = _extract_field(block, "PRIMARY_RISK")

    # Parse sources
    sources_raw = _extract_field(block, "SOURCES")
    data_sources = [s.strip() for s in sources_raw.split(",")] if sources_raw else []

    # Parse reasoning (can be multi-line)
    reasoning = _extract_multiline_field(block, "REASONING")

    # If we have primary risk but it's not in reasoning, prepend it
    if primary_risk and reasoning and primary_risk not in reasoning:
        reasoning = f"{reasoning}\n\nPrimary risk: {primary_risk}"

    return Pick(
        pick_id=str(uuid.uuid4()),
        game_id=game_id or f"manual_{home_team}_{away_team}".replace(" ", "_"),
        sport=sport,
        week=week,
        season=season,
        home_team=home_team,
        away_team=away_team,
        timestamp=datetime.now(timezone.utc),
        pull_timing=pull_timing,
        bet_type=bet_type.lower().strip(),
        selection=selection,
        odds=odds,
        bookmaker=book or "",
        unit_size=min(unit_size, 2.0),
        confidence=confidence,
        reasoning=reasoning or "",
        key_factors=key_factors,
        data_sources=data_sources,
    )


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
