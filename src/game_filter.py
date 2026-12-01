"""
Game filter for the CFB Betting Analysis Agent.

Determines which games are in scope for analysis based on:
  1. Manual overrides (always included)
  2. Ranked teams: every game with at least one ranked team. The AP Top 25
     is used until the CFP rankings are released, then the CFP rankings
     replace it (see src/rankings.py).
  3. Optional early-season rule, OFF by default: in weeks 0-3, also include
     every Power-4 game. Turn it on with
     analysis.early_season_expanded_scope: true in config.yaml.
  4. Basketball: all available games (tournament mode)

Rankings are loaded from data/rankings.json, which src/rankings.py
refreshes from ESPN each week (it can also be edited by hand).

Also decides which games fall inside the time window for a run, so a
football run covers this week's slate and never next week's.
"""

import json
import logging
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any, Optional
from zoneinfo import ZoneInfo

from src.config_loader import PROJECT_ROOT
from src.team_names import match_strength, normalize_name

logger = logging.getLogger(__name__)

# Where rankings data is stored
RANKINGS_DIR = PROJECT_ROOT / "data"
RANKINGS_FILE = RANKINGS_DIR / "rankings.json"

# Football weeks are judged in Eastern time: a week's slate ends early Monday
EASTERN = ZoneInfo("America/New_York")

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


def load_rankings(filepath: Path | None = None) -> list[Any]:
    """
    Load current rankings from a local JSON file.

    The file holds a "teams" list. Each entry is either a dict written by
    src/rankings.py, or (if you edit the file by hand) a plain string with
    the team's full name exactly as The-Odds-API writes it.

    Example rankings.json:
    {
        "source": "ESPN rankings feed",
        "as_of": "2026-09-27T07:00Z",
        "teams": [
            {"rank": 1, "poll": "AP", "name": "Texas Longhorns",
             "location": "Texas", "mascot": "Longhorns"},
            "Georgia Bulldogs"
        ]
    }

    Args:
        filepath: Path to rankings file. Defaults to data/rankings.json.

    Returns:
        List of ranked team entries. Empty list if file not found.
    """
    path = filepath or RANKINGS_FILE
    if not path.exists():
        logger.warning(
            "Rankings file not found at %s. Run scripts/update_rankings.py "
            "to create it.",
            path,
        )
        return []

    with open(path) as f:
        data = json.load(f)

    teams = data.get("teams", [])
    logger.info("Loaded %d ranked team entries from %s", len(teams), path)
    return teams


def find_rank(team_name: str, rankings: list[Any]) -> Optional[str]:
    """
    Look up a team's ranking by its full The-Odds-API name.

    Args:
        team_name: Full team name from the odds data, e.g. "Georgia Bulldogs".
        rankings: Ranked team entries from load_rankings().

    Returns:
        A label like "#5" (or "#5 CFP" for a CFP ranking, which takes
        priority over the AP poll), "ranked" for hand-entered teams with
        no number, or None if the team isn't ranked.
    """
    best: Optional[tuple[int, int, str]] = None  # (poll priority, rank, label)
    for entry in rankings:
        if not _entry_matches(entry, team_name):
            continue
        if isinstance(entry, str) or "rank" not in entry:
            candidate = (2, 0, "ranked")
        elif entry.get("poll") == "CFP":
            candidate = (0, entry["rank"], f"#{entry['rank']} CFP")
        else:
            candidate = (1, entry["rank"], f"#{entry['rank']}")
        if best is None or candidate < best:
            best = candidate
    return best[2] if best else None


def _entry_matches(entry: Any, team_name: str) -> bool:
    """
    Check whether one rankings entry refers to the given team.

    Polls call a team "Georgia"; the odds data calls it "Georgia Bulldogs".
    Matching on location AND mascot keeps "Texas" from matching Texas Tech
    and "Miami" from matching Miami (OH).
    """
    full = normalize_name(team_name)
    if isinstance(entry, str):
        return normalize_name(entry) == full

    if normalize_name(entry.get("name", "")) == full:
        return True
    location = normalize_name(entry.get("location", ""))
    mascot = normalize_name(entry.get("mascot", ""))
    return bool(location and mascot) and full.startswith(location + " ") and full.endswith(" " + mascot)


# Games in scope whatever the rankings (the operator's choice, Nov 29, 2026)
ALWAYS_IN_TEAMS = [({"Army"}, {"Navy"}, "Army–Navy")]


def special_scope(games: list[dict[str, Any]], espn_games: Optional[list[dict[str, Any]]]) -> dict[str, str]:
    """
    Games in scope whatever the rankings, by The-Odds-API game id, with the reason: every conference
    championship game (ESPN's note says "... Championship", or its game type is "Conference Championship"),
    and Army–Navy. Matched to ESPN's schedule by both teams (either way round, since many are at neutral
    sites) and a kickoff within a day. No ESPN schedule means only the team rule (Army–Navy) can apply.
    """
    out: dict[str, str] = {}
    for g in games:
        home, away = g.get("home_team", ""), g.get("away_team", "")
        for a, b, reason in ALWAYS_IN_TEAMS:
            is_a = lambda name, side: any(name == x or name.startswith(x + " ") for x in side)
            if (is_a(home, a) and is_a(away, b)) or (is_a(home, b) and is_a(away, a)):
                out[g.get("id")] = reason
        if g.get("id") in out or not espn_games:
            continue
        try:
            kickoff = datetime.fromisoformat(str(g.get("commence_time", "")).replace("Z", "+00:00"))
            if kickoff.tzinfo is None:
                kickoff = kickoff.replace(tzinfo=timezone.utc)
        except ValueError:
            continue
        for e in espn_games:
            same = ((team_matches(e["home"], home) and team_matches(e["away"], away))
                    or (team_matches(e["home"], away) and team_matches(e["away"], home)))
            if not same or not isinstance(e.get("kickoff"), datetime) or abs(e["kickoff"] - kickoff) > timedelta(days=1):
                continue
            notes = [n for n in e.get("notes", []) if "championship" in n.lower()
                     and "national" not in n.lower() and "bowl" not in n.lower()]
            if notes or "conference championship" in str(e.get("game_type", "")).lower():
                out[g.get("id")] = notes[0] if notes else "Conference championship"
                break
    return out


def team_matches(entry: Any, team_name: str) -> bool:
    """Does a rankings entry refer to this The-Odds-API team name? (Public wrapper.)"""
    return _entry_matches(entry, team_name)


def unmatched_ranked_teams(rankings: list[Any], games: list[dict[str, Any]]) -> list[str]:
    """
    List ranked teams that don't appear in any game in the odds data.

    Usually this just means the team has a bye week, but it can also
    reveal a name the matcher doesn't recognize — worth a glance.

    Args:
        rankings: Ranked team entries from load_rankings().
        games: Every game returned by the odds API (before filtering).

    Returns:
        Display names of the ranked teams with no game.
    """
    api_names = {g.get(side, "") for g in games for side in ("home_team", "away_team")}
    missing = []
    for entry in rankings:
        if not any(_entry_matches(entry, name) for name in api_names):
            name = entry if isinstance(entry, str) else entry.get("name", "?")
            if name not in missing:
                missing.append(name)
    return missing


def filter_by_window(
    games: list[dict[str, Any]],
    sport: str = "ncaaf",
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """
    Keep only the games inside the time window for this run.

    Football: games that have NOT kicked off yet and start before 6:00 AM
    Eastern on the coming Monday — i.e. the rest of this week's slate.
    The odds API also lists next week's games; those are left out.

    Basketball: games from 6 hours ago to 36 hours ahead (tonight's and
    tomorrow's tournament games).

    Args:
        games: Game dicts from the odds API.
        sport: Sport alias ('ncaaf', 'ncaab', 'ncaaw').
        now: The current time (timezone-aware). Defaults to the real time;
            tests pass a fixed value.

    Returns:
        The games inside the window, in their original order.
    """
    now = now or datetime.now(timezone.utc)

    if sport == "ncaaf":
        window_start = now
        window_end = _next_monday_morning(now)
    else:
        window_start = now - timedelta(hours=6)
        window_end = now + timedelta(hours=36)

    in_window = []
    for game in games:
        try:
            kickoff = datetime.fromisoformat(game.get("commence_time", "").replace("Z", "+00:00"))
        except (ValueError, AttributeError):
            continue
        # Football uses a strict start so a game kicking off right now is excluded
        after_start = kickoff > window_start if sport == "ncaaf" else kickoff >= window_start
        if after_start and kickoff <= window_end:
            in_window.append(game)

    logger.info(
        "Time window (%s): %d of %d games between %s and %s",
        sport,
        len(in_window),
        len(games),
        window_start.astimezone(EASTERN).strftime("%a %b %d %I:%M %p ET"),
        window_end.astimezone(EASTERN).strftime("%a %b %d %I:%M %p ET"),
    )
    return in_window


def _next_monday_morning(now: datetime) -> datetime:
    """Return the first Monday 6:00 AM Eastern after the given time."""
    local = now.astimezone(EASTERN)
    days_ahead = (0 - local.weekday()) % 7  # Monday is weekday 0
    candidate = datetime.combine(local.date() + timedelta(days=days_ahead), time(6, 0), EASTERN)
    if candidate <= local:
        candidate = datetime.combine(candidate.date() + timedelta(days=7), time(6, 0), EASTERN)
    return candidate


def filter_games(
    games: list[dict[str, Any]],
    sport: str = "ncaaf",
    week: int = 1,
    config: dict | None = None,
    manual_overrides: list[str] | None = None,
    rankings: list[Any] | None = None,
    early_pull: bool = False,
    always_in: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """
    Filter games to determine which are in scope for analysis.

    Priority order:
      1. Manual overrides — games matching any team name in the list
      2. Ranked teams — games involving at least one ranked team
      3. Early-season rule — all Power-4 games in weeks 0-3 (CFB only), and
         only if analysis.early_season_expanded_scope is true in config
      4. Basketball — all games pass through (tournament mode)

    Args:
        games: List of game dicts from the odds API.
        sport: Sport alias ('ncaaf', 'ncaab', 'ncaaw').
        week: Week number for the current analysis.
        config: Loaded config dict (for analysis settings).
        manual_overrides: Team names to always include. Short names work
            ("Memphis" matches "Memphis Tigers").
        rankings: Ranked team entries. If None, loads from file.
        early_pull: If True, apply the early-season rule whatever the week
            (still only if the rule is switched on in config).
        always_in: Game ids in scope whatever the rankings, with the reason
            (special_scope(): conference championships and Army–Navy).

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

    # The Power-4 rule applies only if it is switched on in config
    use_expanded = _expanded_scope_enabled(config) and (early_pull or week <= 3)

    in_scope = []
    for game in games:
        home = game.get("home_team", "").strip()
        away = game.get("away_team", "").strip()

        # Priority 1: manual overrides (exact name or the start of it)
        if any(
            match_strength(override, team) >= 2
            for override in manual_overrides
            for team in (home, away)
        ):
            logger.debug("Manual override: %s vs %s", away, home)
            in_scope.append(game)
            continue

        # Priority 1b: conference championships and Army–Navy, ranked or not
        if always_in and game.get("id") in always_in:
            logger.info("In scope (%s): %s vs %s", always_in[game.get("id")], away, home)
            in_scope.append(game)
            continue

        # Priority 2: ranked teams
        if find_rank(home, rankings) or find_rank(away, rankings):
            logger.debug("Ranked team match: %s vs %s", away, home)
            in_scope.append(game)
            continue

        # Priority 3: early-season Power-4 fallback
        if use_expanded and _is_power4_game(home, away):
            logger.debug("Power-4 early season: %s vs %s", away, home)
            in_scope.append(game)
            continue

    logger.info(
        "Filtered %d → %d in-scope games (week=%d, expanded=%s, ranked entries=%d, overrides=%d)",
        len(games),
        len(in_scope),
        week,
        use_expanded,
        len(rankings),
        len(manual_overrides),
    )
    return in_scope


def _expanded_scope_enabled(config: dict | None) -> bool:
    """Is the optional early-season Power-4 rule switched on in config? (Off by default.)"""
    if not config:
        return False
    return bool(config.get("analysis", {}).get("early_season_expanded_scope", False))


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
