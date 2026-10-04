"""
SP+ power ratings for the analysis prompts.

The ratings table is downloaded from cfbupdate.com/sp-ratings and read
directly, row by row. (Asking a model to summarize the page is NOT
reliable: it has dropped a team and invented numbers for another.)

SP+ ratings are in points relative to an average team, so the gap
between two teams, plus about 2.5 points for home field, is a rough
estimate of the point spread. The weekly job puts these numbers into
the scan and deep-dive prompts.

The page is a third-party site and its layout could change. If the
table can't be read, load_ratings() says so and the job carries on
without ratings (and says so in the picks email).
"""

import html
import json
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

import requests

from src.config_loader import PROJECT_ROOT

logger = logging.getLogger(__name__)

SP_PLUS_URL = "https://cfbupdate.com/sp-ratings"

# SP+ page name -> The-Odds-API team name
NAME_MAP_FILE = PROJECT_ROOT / "config" / "sp_plus_team_names.json"
# Each successful download is kept as a record of what a run used
RATINGS_DIR = PROJECT_ROOT / "data" / "ratings"

# Rough points for home-field advantage when turning ratings into a spread
HOME_FIELD_POINTS = 2.5

# A real table has ~135 teams; far fewer means the page layout changed
MIN_TEAMS = 100


@dataclass
class TeamRating:
    """One team's row from the SP+ table."""

    sp_name: str            # Name as written on the ratings page
    rank: int               # Overall SP+ rank
    rating: float           # Overall rating (points vs. an average team)
    offense: float
    offense_rank: Optional[int]
    defense: float          # Lower is better
    defense_rank: Optional[int]
    record: str = ""        # e.g. "4-0"

    def describe(self) -> str:
        """One-line description for a prompt."""
        off_rank = f" ({_ordinal(self.offense_rank)})" if self.offense_rank else ""
        def_rank = f" ({_ordinal(self.defense_rank)})" if self.defense_rank else ""
        return (
            f"SP+ #{self.rank}, rating {self.rating:+.1f}, "
            f"offense {self.offense:.1f}{off_rank}, defense {self.defense:.1f}{def_rank}"
        )


@dataclass
class Ratings:
    """The SP+ table, keyed by The-Odds-API team name."""

    available: bool = False
    # The-Odds-API team name -> TeamRating
    teams: dict[str, TeamRating] = field(default_factory=dict)
    # When the ratings page says it was last updated (worked out from its
    # "Last updated N hours ago" note), or None if the page didn't say
    page_updated: Optional[datetime] = None
    fetched_at: Optional[datetime] = None
    # Human-readable status for CLI output and the picks email
    message: str = ""
    # Page names with no entry in the name table (they get no rating)
    unmapped: list[str] = field(default_factory=list)

    def get(self, team_name: str) -> Optional[TeamRating]:
        """Look up a team by its The-Odds-API name. None if it has no rating."""
        return self.teams.get(team_name)

    def implied_home_spread(self, home_team: str, away_team: str) -> Optional[float]:
        """
        Estimate the home team's spread from the ratings.

        Returns:
            A spread from the home team's point of view (negative = home
            favored), e.g. -5.9, or None if either team has no rating.
        """
        home, away = self.get(home_team), self.get(away_team)
        if home is None or away is None:
            return None
        return round(-(home.rating - away.rating + HOME_FIELD_POINTS), 1)

    def update_note(self) -> str:
        """A short note on how fresh the ratings are, for prompts and emails."""
        if not self.available:
            return self.message
        if self.page_updated is None:
            return "SP+ ratings: the page did not show when it was last updated."
        age_days = (datetime.now(timezone.utc) - self.page_updated).days
        stale = " — possibly STALE" if age_days > 7 else ""
        return (
            f"SP+ ratings: page last updated {self.page_updated.strftime('%a %b %d, %Y')} "
            f"({age_days} day(s) ago{stale})."
        )


def parse_ratings_page(page_html: str) -> tuple[list[TeamRating], Optional[timedelta]]:
    """
    Read every team row out of the ratings page's HTML table.

    Args:
        page_html: The raw HTML of the ratings page.

    Returns:
        (list of TeamRating, how long ago the page says it was updated or
        None if it doesn't say).

    Raises:
        ValueError: If the table isn't where we expect it.
    """
    rows = re.findall(r"<tr[^>]*>(.*?)</tr>", page_html, flags=re.S)
    ratings = []
    for row in rows:
        cells = [_clean(cell) for cell in re.findall(r"<td[^>]*>(.*?)</td>", row, flags=re.S)]
        if len(cells) < 4:
            continue  # header row or something else
        team = re.match(r"^(\d+)\.\s+(.+?)(?:\s+\((\d+-\d+(?:-\d+)?)\))?$", cells[0])
        if not team:
            continue
        try:
            offense, offense_rank = _number_and_rank(cells[2])
            defense, defense_rank = _number_and_rank(cells[3])
            ratings.append(
                TeamRating(
                    sp_name=team.group(2),
                    rank=int(team.group(1)),
                    rating=float(cells[1]),
                    offense=offense,
                    offense_rank=offense_rank,
                    defense=defense,
                    defense_rank=defense_rank,
                    record=team.group(3) or "",
                )
            )
        except ValueError:
            raise ValueError(f"Could not read the ratings row for '{team.group(2)}': {cells}")

    if len(ratings) < MIN_TEAMS:
        raise ValueError(
            f"Found only {len(ratings)} team rows in the ratings table "
            f"(expected at least {MIN_TEAMS}) — the page layout may have changed"
        )

    return ratings, _parse_age(page_html)


def _clean(cell_html: str) -> str:
    """Strip tags and collapse whitespace in a table cell."""
    text = html.unescape(re.sub(r"<[^>]+>", " ", cell_html))
    return re.sub(r"\s+", " ", text).strip()


def _number_and_rank(cell: str) -> tuple[float, Optional[int]]:
    """Split a cell like '41.6 (1)' into (41.6, 1)."""
    match = re.match(r"^(-?\d+(?:\.\d+)?)(?:\s+\((\d+)\))?$", cell)
    if not match:
        raise ValueError(f"unexpected cell '{cell}'")
    return float(match.group(1)), int(match.group(2)) if match.group(2) else None


def _parse_age(page_html: str) -> Optional[timedelta]:
    """Read the page's 'Last updated 18 hours ago' note as a time span."""
    match = re.search(
        r"Last updated\s+(?:(an?|\d+)\s+(second|minute|hour|day|week|month)s?\s+ago|(just now))",
        page_html,
        flags=re.I,
    )
    if not match:
        return None
    if match.group(3):
        return timedelta(0)
    count = 1 if match.group(1).lower() in ("a", "an") else int(match.group(1))
    unit = match.group(2).lower()
    days_per = {"week": 7, "month": 30}
    if unit in days_per:
        return timedelta(days=count * days_per[unit])
    return timedelta(**{f"{unit}s": count})


def _ordinal(n: int) -> str:
    """1 -> '1st', 2 -> '2nd', 11 -> '11th'."""
    if 10 <= n % 100 <= 20:
        return f"{n}th"
    suffix = {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def load_name_map(path: Path | None = None) -> dict[str, str]:
    """Load the SP+ page name -> The-Odds-API name table."""
    with open(path or NAME_MAP_FILE, encoding="utf-8") as f:
        return json.load(f)["teams"]


def load_ratings(
    save_dir: Path | None = None,
    name_map: dict[str, str] | None = None,
    save: bool = True,
) -> Ratings:
    """
    Download and read the SP+ ratings table.

    Never raises: if anything goes wrong the returned Ratings has
    available=False and a message explaining why, so the caller can carry
    on without ratings.

    Args:
        save_dir: Where to keep a dated copy of the parsed table.
            Defaults to data/ratings/.
        name_map: Optional override for the name table (used by tests).
        save: Set to False to skip saving the dated copy.

    Returns:
        Ratings (check .available before using).
    """
    fetched_at = datetime.now(timezone.utc)
    try:
        response = requests.get(SP_PLUS_URL, timeout=30, headers={"User-Agent": "Mozilla/5.0"})
        response.raise_for_status()
        rows, age = parse_ratings_page(response.text)
        names = name_map if name_map is not None else load_name_map()
    except (requests.exceptions.RequestException, ValueError, OSError, KeyError) as e:
        message = (
            f"WARNING: SP+ ratings could not be read ({type(e).__name__}: {e}). "
            f"This run used no power ratings."
        )
        logger.warning(message)
        return Ratings(available=False, fetched_at=fetched_at, message=message)

    ratings = Ratings(available=True, fetched_at=fetched_at)
    ratings.page_updated = fetched_at - age if age is not None else None
    for row in rows:
        api_name = names.get(row.sp_name)
        if api_name:
            ratings.teams[api_name] = row
        else:
            ratings.unmapped.append(row.sp_name)

    ratings.message = f"SP+ ratings loaded for {len(ratings.teams)} teams. {ratings.update_note()}"
    if ratings.unmapped:
        ratings.message += (
            f" No name match for: {', '.join(ratings.unmapped)} "
            f"(add them to config/sp_plus_team_names.json)."
        )
    logger.info(ratings.message)

    if save:
        _save(ratings, save_dir or RATINGS_DIR)
    return ratings


def _save(ratings: Ratings, directory: Path) -> None:
    """Keep a dated copy of the parsed table (one per day)."""
    try:
        directory.mkdir(parents=True, exist_ok=True)
        payload: dict[str, Any] = {
            "source": SP_PLUS_URL,
            "fetched_at": ratings.fetched_at.isoformat() if ratings.fetched_at else None,
            "page_updated": ratings.page_updated.isoformat() if ratings.page_updated else None,
            "teams": {
                name: {
                    "sp_name": r.sp_name, "rank": r.rank, "rating": r.rating,
                    "offense": r.offense, "offense_rank": r.offense_rank,
                    "defense": r.defense, "defense_rank": r.defense_rank, "record": r.record,
                }
                for name, r in ratings.teams.items()
            },
        }
        stamp = (ratings.fetched_at or datetime.now(timezone.utc)).strftime("%Y-%m-%d")
        with open(directory / f"sp_plus_{stamp}.json", "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2, ensure_ascii=False)
    except OSError as e:
        logger.warning("Could not save a copy of the ratings: %s", e)


def ratings_note_for_game(ratings: Ratings, home_team: str, away_team: str) -> str:
    """
    Build the ratings paragraph for one game's deep-dive prompt.

    Returns "" if ratings aren't available at all; if only one team is
    missing, says so rather than leaving it out silently.
    """
    if not ratings.available:
        return ""

    lines = [
        "Reference power ratings (SP+; points vs. an average team). The gap between "
        f"the two teams plus about {HOME_FIELD_POINTS:g} for home field is a rough "
        "estimate of the spread — verify and refine it with your own research:"
    ]
    for team in (away_team, home_team):
        rating = ratings.get(team)
        lines.append(f"- {team}: {rating.describe() if rating else 'no SP+ rating available'}")

    spread = ratings.implied_home_spread(home_team, away_team)
    if spread is not None:
        lines.append(f"- Ratings-implied spread: {home_team} {spread:+.1f}")
    lines.append(ratings.update_note())
    return "\n".join(lines)


def load_saved_ratings(path: Path, name_map: dict[str, str] | None = None) -> Ratings:
    """
    Load a dated copy of the ratings table saved by an earlier run (data/ratings/).

    Used to record what a past week's games looked like with the ratings
    that week actually used. Never raises; returns available=False if the
    file can't be read.
    """
    try:
        with open(path, encoding="utf-8") as f:
            payload = json.load(f)
    except (OSError, ValueError) as e:
        return Ratings(available=False, message=f"Saved ratings {path} could not be read ({e}).")

    def parse_time(value: Optional[str]) -> Optional[datetime]:
        try:
            return datetime.fromisoformat(value) if value else None
        except ValueError:
            return None

    ratings = Ratings(
        available=True,
        page_updated=parse_time(payload.get("page_updated")),
        fetched_at=parse_time(payload.get("fetched_at")),
    )
    for name, row in payload.get("teams", {}).items():
        ratings.teams[name] = TeamRating(**row)
    ratings.message = f"SP+ ratings loaded for {len(ratings.teams)} teams from the saved copy {path.name}."
    return ratings
