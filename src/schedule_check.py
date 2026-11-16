"""
Schedule check for ranked teams.

The weekly job only analyzes games that appear in the odds pull. This
check makes sure a ranked team's game hasn't silently gone missing: it
reads the week's schedule from ESPN (the same free source as the
rankings), finds every ranked team's game, and compares it with the
odds data. Each ranked team ends up as one of:

  - game found in odds
  - bye week
  - on the schedule but MISSING from odds (with opponent and kickoff)

It also notes when ESPN and the odds data disagree about the kickoff
time, since the closing line is taken at the odds data's kickoff time.
"""

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Optional
from zoneinfo import ZoneInfo

import requests

from src.game_filter import _next_monday_morning, team_matches
from src.rankings import ESPN_LOCATION_ALIASES

logger = logging.getLogger(__name__)

ESPN_SCOREBOARD_URL = (
    "https://site.api.espn.com/apis/site/v2/sports/football/college-football/scoreboard"
)
EASTERN = ZoneInfo("America/New_York")

# Kickoff times further apart than this between ESPN and the odds data get a note
KICKOFF_TOLERANCE = timedelta(minutes=15)

IN_ODDS = "game found in odds"
BYE = "bye week"
MISSING = "on the schedule but MISSING from odds"
UNKNOWN = "schedule could not be checked"


@dataclass
class TeamStatus:
    """One ranked team's status for the week."""

    team: str                 # Full name, e.g. "Georgia Bulldogs"
    rank: str                 # e.g. "#2"
    status: str               # One of IN_ODDS, BYE, MISSING, UNKNOWN
    opponent: str = ""
    kickoff: Optional[datetime] = None
    note: str = ""            # e.g. kickoff mismatch, already kicked off

    def describe(self) -> str:
        """One line for the email, e.g. '#2 Georgia Bulldogs: game found in odds (vs Vanderbilt...)'."""
        text = f"{self.rank} {self.team}: {self.status}".strip()
        if self.opponent:
            when = f", {_format_time(self.kickoff)}" if self.kickoff else ""
            text += f" (vs {self.opponent}{when})"
        if self.note:
            text += f" — {self.note}"
        return text


def _format_time(when: datetime) -> str:
    local = when.astimezone(EASTERN)
    return f"{local.strftime('%a %b %d')}, {local.strftime('%I:%M %p').lstrip('0')} ET"


def _parse_time(value: str) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return None


def fetch_espn_games(now: datetime | None = None) -> list[dict[str, Any]]:
    """
    Read this week's FBS schedule from ESPN (today through Sunday night).

    Args:
        now: Current time (tests pass a fixed value).

    Returns:
        List of {"home": {...}, "away": {...}, "kickoff": datetime,
        "neutral_site": bool|None, "conference_game": bool|None}, where each
        team is a dict with 'name', 'location', and 'mascot' in the same
        form as the rankings entries, plus ESPN's 'conference_id'.

    Raises:
        requests.exceptions.RequestException or ValueError if ESPN can't be read.
    """
    now = now or datetime.now(timezone.utc)
    first_day = now.astimezone(EASTERN).date()
    last_day = _next_monday_morning(now).astimezone(EASTERN).date()

    games = []
    day = first_day
    while day < last_day:
        games.extend(fetch_espn_day(day))
        day += timedelta(days=1)
    return games


def fetch_espn_day(day) -> list[dict[str, Any]]:
    """
    One day's FBS games from ESPN's scoreboard (an Eastern-time date), in the
    form fetch_espn_games returns.

    Raises:
        requests.exceptions.RequestException or ValueError if ESPN can't be read.
    """
    games = []
    response = requests.get(
        ESPN_SCOREBOARD_URL,
        params={"dates": day.strftime("%Y%m%d"), "groups": "80", "limit": 300},
        timeout=30,
    )
    response.raise_for_status()
    for event in response.json().get("events", []):
        teams = {}
        competition = (event.get("competitions") or [{}])[0]
        for competitor in competition.get("competitors", []):
            team = competitor.get("team", {})
            location = team.get("location", "")
            location = ESPN_LOCATION_ALIASES.get(location, location)
            teams[competitor.get("homeAway")] = {
                "name": f"{location} {team.get('name', '')}".strip(),
                "location": location,
                "mascot": team.get("name", ""),
                "conference_id": str(team.get("conferenceId", "") or ""),
            }
        kickoff = _parse_time(event.get("date", ""))
        if "home" in teams and "away" in teams and kickoff is not None:
            games.append({
                "home": teams["home"],
                "away": teams["away"],
                "kickoff": kickoff,
                "neutral_site": competition.get("neutralSite"),
                "conference_game": competition.get("conferenceCompetition"),
            })
    return games


# Each day's ESPN schedule, once read, is kept for the rest of the run (for up to ESPN_KEEP), so one dropped
# connection later in a results run doesn't undo a kickoff correction an earlier step made (Nov 15, 2026:
# an SSL error while the Control's passes were measured sent them back to a stale close).
ESPN_KEEP = timedelta(hours=1)
_espn_days: dict[Any, tuple[datetime, list[dict[str, Any]]]] = {}


def fetch_espn_day_kept(day) -> list[dict[str, Any]]:
    """fetch_espn_day, but a day read successfully in the last hour isn't read again."""
    now = datetime.now(timezone.utc)
    kept = _espn_days.get(day)
    if kept is not None and now - kept[0] < ESPN_KEEP:
        return kept[1]
    games = fetch_espn_day(day)
    _espn_days[day] = (now, games)
    return games


def espn_kickoff_corrections(
    games: list[tuple[str, str, str, datetime]],
    fetch_day=None,
) -> tuple[dict[str, datetime], str]:
    """
    Games whose real kickoff (ESPN) differs from The-Odds-API's listed time by
    more than 15 minutes, EARLIER or LATER, so the closing line is taken at the
    real kickoff. Earlier: a too-late listed time would make the "close" a live
    in-game price (Kansas at Utah, Week 6 2026). Later: a delay or postponement
    would make the close hours or a day early (the FAA ground stop of Nov 13,
    2026: Baylor at BYU and Utah at Arizona started about 3 hours late, Ole Miss
    at Oklahoma moved to the next day). Looks from the day before the listed
    kickoff to three days after it. Never raises.

    Returns:
        ({game_id: ESPN kickoff}, warning). The warning says why ESPN couldn't
        be read, if so; the listed times are then used.
    """
    fetch_day = fetch_day or fetch_espn_day_kept
    days = sorted({listed.astimezone(EASTERN).date() + timedelta(days=d) for _, _, _, listed in games
                   for d in (-1, 0, 1, 2, 3)})
    espn: list[dict[str, Any]] = []
    try:
        for day in days:
            espn.extend(fetch_day(day))
    except (requests.exceptions.RequestException, ValueError, KeyError) as e:
        warning = f"ESPN's schedule could not be read to check kickoff times ({type(e).__name__}: {e})."
        logger.warning(warning)
        return {}, warning

    corrected: dict[str, datetime] = {}
    for game_id, home, away, listed in games:
        matches = [g for g in espn if team_matches(g["home"], home) and team_matches(g["away"], away)
                   and timedelta(hours=-12) <= g["kickoff"] - listed <= timedelta(days=3)]
        if not matches:
            continue
        g = min(matches, key=lambda m: abs(m["kickoff"] - listed))
        if abs(g["kickoff"] - listed) > KICKOFF_TOLERANCE:
            corrected[game_id] = g["kickoff"]
            logger.warning("%s at %s: ESPN kickoff %s differs from the odds data's %s; "
                           "the closing line is taken at ESPN's time", away, home,
                           _format_time(g["kickoff"]), _format_time(listed))
    return corrected, ""


def earlier_espn_kickoffs(
    games: list[tuple[str, str, str, datetime]],
    fetch_day=None,
) -> tuple[dict[str, datetime], str]:
    """
    Games that ESPN says kicked off EARLIER than The-Odds-API's listed time.

    The closing line is the snapshot at kickoff, so a listed kickoff that is
    too late means the "closing" odds are really live in-game odds (Kansas at
    Utah, Week 6 2026: listed 10:15 PM ET, kicked off 8:00 PM). The results
    job uses the ESPN time for those games. A later ESPN time (a delay) is
    ignored: taking the close a little early does no harm. Never raises.

    Args:
        games: (game_id, home_team, away_team, listed kickoff) for each game.
        fetch_day: One day's ESPN games (tests pass a fake).

    Returns:
        ({game_id: ESPN kickoff} for games ESPN has more than 15 minutes
        earlier, warning). The warning says why ESPN couldn't be read, if so;
        the listed times are then used.
    """
    fetch_day = fetch_day or fetch_espn_day_kept
    days = sorted({d for _, _, _, listed in games
                   for d in (listed.astimezone(EASTERN).date(), listed.astimezone(EASTERN).date() - timedelta(days=1))})
    espn: list[dict[str, Any]] = []
    try:
        for day in days:
            espn.extend(fetch_day(day))
    except (requests.exceptions.RequestException, ValueError, KeyError) as e:
        warning = f"ESPN's schedule could not be read to check kickoff times ({type(e).__name__}: {e})."
        logger.warning(warning)
        return {}, warning

    earlier: dict[str, datetime] = {}
    for game_id, home, away, listed in games:
        for g in espn:
            if (team_matches(g["home"], home) and team_matches(g["away"], away)
                    and abs(g["kickoff"] - listed) <= timedelta(hours=12)):
                if listed - g["kickoff"] > KICKOFF_TOLERANCE:
                    earlier[game_id] = g["kickoff"]
                    logger.warning("%s at %s: ESPN kickoff %s is earlier than the odds data's %s; "
                                   "the closing line is taken at ESPN's time", away, home,
                                   _format_time(g["kickoff"]), _format_time(listed))
                break
    return earlier, ""


def check_ranked_schedule(
    rankings: list[Any],
    espn_games: list[dict[str, Any]],
    odds_games: list[dict[str, Any]],
    now: datetime | None = None,
) -> list[TeamStatus]:
    """
    Work out each ranked team's status for the week.

    Args:
        rankings: Ranked team entries (dicts from src/rankings.py).
        espn_games: This week's schedule from fetch_espn_games().
        odds_games: EVERY game in the odds pull (before any filtering).
        now: Current time.

    Returns:
        One TeamStatus per ranked team, in ranking order.
    """
    now = now or datetime.now(timezone.utc)
    week_end = _next_monday_morning(now)
    statuses: list[TeamStatus] = []
    seen: set[str] = set()

    for entry in rankings:
        if isinstance(entry, str):
            entry = {"name": entry, "location": "", "mascot": ""}
        name = entry.get("name", "?")
        if name in seen:   # a team can be in both the AP and CFP polls
            continue
        seen.add(name)
        rank = f"#{entry['rank']}" if "rank" in entry else ""

        # The team's game in the odds data this week, if any
        odds_game = next(
            (
                g for g in odds_games
                if (team_matches(entry, g.get("home_team", "")) or team_matches(entry, g.get("away_team", "")))
                and (_parse_time(g.get("commence_time", "")) or week_end) <= week_end
            ),
            None,
        )
        # The team's game on ESPN's schedule this week, if any
        espn_game = next(
            (g for g in espn_games if name in (g["home"]["name"], g["away"]["name"])),
            None,
        )

        if espn_game is None and odds_game is None:
            statuses.append(TeamStatus(name, rank, BYE))
            continue

        if espn_game is not None:
            opponent = espn_game["away"]["name"] if espn_game["home"]["name"] == name else espn_game["home"]["name"]
            kickoff = espn_game["kickoff"]
        else:
            is_home = team_matches(entry, odds_game.get("home_team", ""))
            opponent = odds_game.get("away_team" if is_home else "home_team", "")
            kickoff = _parse_time(odds_game.get("commence_time", ""))

        notes = []
        if kickoff is not None and kickoff <= now:
            notes.append("already kicked off, so it was skipped")

        if odds_game is None:
            # A game that started before the run legitimately drops out of the odds
            status = IN_ODDS if kickoff is not None and kickoff <= now else MISSING
            if status == IN_ODDS:
                notes = ["kicked off before the run, so it was skipped (no longer in the odds data)"]
            statuses.append(TeamStatus(name, rank, status, opponent, kickoff, "; ".join(notes)))
            continue

        odds_kickoff = _parse_time(odds_game.get("commence_time", ""))
        if (
            espn_game is not None and odds_kickoff is not None
            and abs(odds_kickoff - espn_game["kickoff"]) > KICKOFF_TOLERANCE
        ):
            notes.append(
                f"kickoff differs: ESPN says {_format_time(espn_game['kickoff'])}, "
                f"odds data says {_format_time(odds_kickoff)}"
            )
        statuses.append(TeamStatus(name, rank, IN_ODDS, opponent, kickoff, "; ".join(notes)))

    return statuses


def load_espn_games(now: datetime | None = None) -> tuple[Optional[list[dict[str, Any]]], str]:
    """
    Fetch this week's ESPN schedule. Never raises.

    Returns:
        (games, warning): games is None if ESPN couldn't be read, and
        warning then says why; otherwise warning is "".
    """
    try:
        return fetch_espn_games(now), ""
    except (requests.exceptions.RequestException, ValueError, KeyError) as e:
        warning = f"WARNING: ESPN's schedule could not be read ({type(e).__name__}: {e})."
        logger.warning(warning)
        return None, warning


def run_schedule_check(
    rankings: list[Any],
    odds_games: list[dict[str, Any]],
    now: datetime | None = None,
    espn: tuple[Optional[list[dict[str, Any]]], str] | None = None,
) -> tuple[list[TeamStatus], str]:
    """
    Fetch ESPN's schedule and check every ranked team. Never raises.

    Args:
        rankings: Ranked team entries.
        odds_games: Every game in the odds pull.
        now: Current time.
        espn: The result of load_espn_games(), if already fetched.

    Returns:
        (statuses, warning). If ESPN can't be read, every team's status is
        UNKNOWN and `warning` explains why; otherwise `warning` is "".
    """
    espn_games, warning = espn if espn is not None else load_espn_games(now)
    if espn_games is None:
        warning = warning.replace("ESPN's schedule could not be read", "the schedule check could not read ESPN")
        statuses = [
            TeamStatus(
                entry if isinstance(entry, str) else entry.get("name", "?"),
                "" if isinstance(entry, str) else f"#{entry.get('rank', '')}",
                UNKNOWN,
            )
            for entry in rankings
        ]
        return statuses, warning
    return check_ranked_schedule(rankings, espn_games, odds_games, now), ""


def schedule_section(statuses: list[TeamStatus], warning: str = "") -> list[str]:
    """Build the lines of the picks email's 'Ranked teams this week' section."""
    lines = [warning] if warning else []
    problems = [s for s in statuses if s.status == MISSING]
    if problems:
        lines.append(f"{len(problems)} ranked team(s) have a game that is MISSING from the odds data:")
    lines += [s.describe() for s in statuses]
    return lines
