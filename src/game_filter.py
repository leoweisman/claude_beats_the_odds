"""
Game filter for the CFB Betting Analysis Agent.

Determines which games are in scope for analysis based on:
  1. Manual overrides (always included)
  2. Ranked teams (AP Top 25 / CFP Rankings)
  3. Early-season fallback (Power-4 conference games, weeks 0-3)
  4. Basketball: all available games (tournament mode)

Rankings are loaded from a local JSON file that the operator updates
each week, or the system prompts for manual input.
"""

import json
import logging
from pathlib import Path
from typing import Any

from src.config_loader import PROJECT_ROOT

logger = logging.getLogger(__name__)

# Where rankings data is stored
RANKINGS_DIR = PROJECT_ROOT / "data"
RANKINGS_FILE = RANKINGS_DIR / "rankings.json"

# Power-4 conferences (post-realignment, 2024+)
POWER_4_CONFERENCES = {
    "SEC",
    "Big Ten",
    "Big 12",
    "ACC",
}

# Common Power-4 team names for matching when conference data isn't available.
# This is a fallback — the operator can update this list as needed.
POWER_4_TEAMS = {
    # SEC
    "Alabama", "Arkansas", "Auburn", "Florida", "Georgia",
    "Kentucky", "LSU", "Mississippi State", "Missouri", "Ole Miss",
    "Oklahoma", "South Carolina", "Tennessee", "Texas",
    "Texas A&M", "Vanderbilt",
    # Big Ten
    "Illinois", "Indiana", "Iowa", "Maryland", "Michigan",
    "Michigan State", "Minnesota", "Nebraska", "Northwestern",
    "Ohio State", "Oregon", "Penn State", "Purdue", "Rutgers",
    "UCLA", "USC", "Washington", "Wisconsin",
    # Big 12
    "Arizona", "Arizona State", "Baylor", "BYU", "Cincinnati",
    "Colorado", "Houston", "Iowa State", "Kansas", "Kansas State",
    "Oklahoma State", "TCU", "Texas Tech", "UCF", "Utah",
    "West Virginia",
    # ACC
    "Boston College", "Clemson", "Duke", "Florida State",
    "Georgia Tech", "Louisville", "Miami", "NC State",
    "North Carolina", "Notre Dame", "Pittsburgh", "SMU",
    "Stanford", "Syracuse", "Virginia", "Virginia Tech",
    "Wake Forest",
}


def load_rankings(filepath: Path | None = None) -> list[str]:
    """
    Load current rankings from a local JSON file.

    The file should contain a JSON object with a "teams" key holding
    an ordered list of team names (index 0 = #1, index 24 = #25).

    Example rankings.json:
    {
        "source": "AP Poll",
        "as_of": "2026-09-15",
        "teams": ["Georgia", "Ohio State", "Texas", ...]
    }

    Args:
        filepath: Path to rankings file. Defaults to data/rankings.json.

    Returns:
        List of ranked team names (up to 25). Empty list if file not found.
    """
    path = filepath or RANKINGS_FILE
    if not path.exists():
        logger.warning(
            "Rankings file not found at %s. "
            "Create it with current Top 25 teams, or use --early-pull mode "
            "which expands scope to all Power-4 games.",
            path,
        )
        return []

    with open(path) as f:
        data = json.load(f)

    teams = data.get("teams", [])
    logger.info("Loaded %d ranked teams from %s", len(teams), path)
    return teams


def filter_games(
    games: list[dict[str, Any]],
    sport: str = "ncaaf",
    week: int = 1,
    config: dict | None = None,
    manual_overrides: list[str] | None = None,
    rankings: list[str] | None = None,
    early_pull: bool = False,
) -> list[dict[str, Any]]:
    """
    Filter games to determine which are in scope for analysis.

    Priority order:
      1. Manual overrides — games matching any team name in the list
      2. Ranked teams — games involving a Top 25 team
      3. Early-season fallback — all Power-4 games (weeks 0-3, CFB only)
      4. Basketball — all games pass through (tournament mode)

    Args:
        games: List of game dicts from the odds API.
        sport: Sport alias ('ncaaf', 'ncaab', 'ncaaw').
        week: Week number for the current analysis.
        config: Loaded config dict (for analysis settings).
        manual_overrides: List of team names to always include.
        rankings: List of ranked team names. If None, loads from file.
        early_pull: If True, treat as early-season expanded scope.

    Returns:
        Filtered list of games that are in scope.
    """
    manual_overrides = manual_overrides or []

    # Basketball: return all games (tournament mode)
    if sport in ("ncaab", "ncaaw"):
        logger.info(
            "Basketball mode — all %d games are in scope.", len(games)
        )
        return games

    # CFB filtering logic
    if rankings is None:
        rankings = load_rankings()

    ranked_set = {t.lower() for t in rankings}
    override_set = {t.lower() for t in manual_overrides}

    # Check if we should use early-season expanded scope
    use_expanded = early_pull or _is_early_season(week, config)

    in_scope = []
    for game in games:
        home = game.get("home_team", "").strip()
        away = game.get("away_team", "").strip()
        home_lower = home.lower()
        away_lower = away.lower()

        # Priority 1: manual overrides
        if home_lower in override_set or away_lower in override_set:
            logger.debug("Manual override: %s vs %s", away, home)
            in_scope.append(game)
            continue

        # Priority 2: ranked teams
        if home_lower in ranked_set or away_lower in ranked_set:
            logger.debug("Ranked team match: %s vs %s", away, home)
            in_scope.append(game)
            continue

        # Priority 3: early-season Power-4 fallback
        if use_expanded and _is_power4_game(home, away):
            logger.debug("Power-4 early season: %s vs %s", away, home)
            in_scope.append(game)
            continue

    logger.info(
        "Filtered %d → %d in-scope games (week=%d, expanded=%s, ranked=%d, overrides=%d)",
        len(games),
        len(in_scope),
        week,
        use_expanded,
        len(ranked_set),
        len(override_set),
    )
    return in_scope


def _is_early_season(week: int, config: dict | None) -> bool:
    """Check if we're in the early-season expanded scope window (weeks 0-3)."""
    if config:
        expanded = config.get("analysis", {}).get("early_season_expanded_scope", True)
        if not expanded:
            return False
    return week <= 3


def _is_power4_game(home: str, away: str) -> bool:
    """Check if at least one team is from a Power-4 conference."""
    # Use fuzzy matching: check if any Power-4 team name is contained in the game team names
    for team in POWER_4_TEAMS:
        if team.lower() in home.lower() or team.lower() in away.lower():
            return True
    return False


def display_filtered_summary(
    in_scope: list[dict], total: int, sport: str, week: int
) -> str:
    """
    Display a summary of which games passed the filter.

    Args:
        in_scope: Filtered game list.
        total: Total games before filtering.
        sport: Sport alias.
        week: Week number.

    Returns:
        Formatted summary string.
    """
    lines = []
    lines.append(f"\n  IN-SCOPE GAMES: {len(in_scope)} of {total} ({sport.upper()}, Week {week})")
    lines.append(f"  {'-'*50}")

    for i, game in enumerate(in_scope, 1):
        home = game.get("home_team", "???")
        away = game.get("away_team", "???")
        lines.append(f"  {i:2d}. {away} @ {home}")

    lines.append("")
    return "\n".join(lines)
