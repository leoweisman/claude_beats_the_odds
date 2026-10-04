"""
College football rankings for the game filter.

The-Odds-API doesn't provide rankings, so they come from ESPN's public
rankings feed (unofficial, no API key needed).

Which poll decides what's in scope:
  - Before the CFP rankings are released (early November): the AP Top 25.
  - Once the CFP rankings are released: the CFP rankings INSTEAD of the AP.

If the feed can't be reached or returns something unexpected, the
rankings file from the last successful update is left in place and the
caller is told the rankings are stale, so a weekly run can carry on and
say so in its email.
"""

import json
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests

from src.config_loader import PROJECT_ROOT

logger = logging.getLogger(__name__)

ESPN_RANKINGS_URL = (
    "https://site.api.espn.com/apis/site/v2/sports/football/college-football/rankings"
)

# ESPN writes a few FBS schools differently from The-Odds-API. Map ESPN's
# school name to the odds API's so those teams still match if they're ranked.
# (Found by comparing every ESPN team name against the odds API's team list.)
ESPN_LOCATION_ALIASES = {
    "App State": "Appalachian State",
    "Massachusetts": "UMass",
}

# Current rankings (read by the game filter)
RANKINGS_FILE = PROJECT_ROOT / "data" / "rankings.json"
# One dated copy per poll release, kept as a record of what each run used
RANKINGS_ARCHIVE_DIR = PROJECT_ROOT / "data" / "rankings"


@dataclass
class RankingsStatus:
    """The outcome of a rankings update."""

    fresh: bool  # True if the rankings were just downloaded successfully
    team_count: int  # How many ranked teams are in the current file
    as_of: str  # Poll date of the rankings now in the file ("" if none)
    message: str  # Human-readable summary, suitable for CLI output or an email
    poll: str = ""  # Which poll decides what's in scope: "AP" or "CFP"


def fetch_espn_rankings() -> dict[str, Any]:
    """
    Download the rankings that decide what's in scope from ESPN.

    The CFP rankings are used if they have been released; otherwise the
    AP Top 25. Only the poll in use is saved — the two are never mixed.

    Returns:
        A rankings dict ready to save:
        {
            "source": "ESPN rankings feed",
            "poll": "AP",
            "headline": "2026 NCAA Football Rankings - AP Poll Week 5",
            "as_of": "2026-09-27T07:00Z",
            "fetched_at": "...",
            "teams": [
                {"rank": 1, "poll": "AP", "name": "Texas Longhorns",
                 "location": "Texas", "mascot": "Longhorns"},
                ...
            ]
        }

    Raises:
        ValueError: If the feed's contents aren't what we expect.
        requests.exceptions.RequestException: If the feed can't be reached.
    """
    response = requests.get(ESPN_RANKINGS_URL, timeout=20)
    response.raise_for_status()
    polls = response.json().get("rankings", [])

    ap = next((p for p in polls if p.get("type") == "ap"), None)
    if ap is None:
        raise ValueError("ESPN feed did not include the AP Top 25")

    teams = _teams_from_poll(ap, "AP")
    if len(teams) != 25:
        raise ValueError(f"ESPN's AP poll had {len(teams)} teams, expected 25")
    poll, label, note = ap, "AP", ""

    # CFP rankings only exist from early November. Once released, they
    # replace the AP poll for deciding which games are in scope.
    cfp = next(
        (p for p in polls if p.get("type") == "cfp" or "playoff" in p.get("name", "").lower()),
        None,
    )
    if cfp is not None:
        cfp_teams = _teams_from_poll(cfp, "CFP")
        if len(cfp_teams) == 25:
            poll, label, teams = cfp, "CFP", cfp_teams
        else:
            note = (
                f"ESPN's CFP rankings had {len(cfp_teams)} teams instead of 25, "
                f"so the AP Top 25 was used."
            )

    return {
        "source": "ESPN rankings feed",
        "poll": label,
        "headline": poll.get("headline", "") or poll.get("name", ""),
        "as_of": poll.get("date", ""),
        "fetched_at": datetime.now(timezone.utc).isoformat(),
        "note": note,
        "teams": teams,
    }


def _teams_from_poll(poll: dict[str, Any], label: str) -> list[dict[str, Any]]:
    """Pull rank, location, and mascot for each team in one ESPN poll."""
    teams = []
    for entry in poll.get("ranks", []):
        team = entry.get("team", {})
        location, mascot = team.get("location", ""), team.get("name", "")
        if not location or "current" not in entry:
            raise ValueError(f"Unexpected team entry in ESPN's {label} poll")
        location = ESPN_LOCATION_ALIASES.get(location, location)
        teams.append(
            {
                "rank": entry["current"],
                "poll": label,
                "name": f"{location} {mascot}".strip(),
                "location": location,
                "mascot": mascot,
            }
        )
    return teams


# A poll older than this when the weekly job runs is probably last week's
# (the AP poll comes out Sunday, the CFP rankings Tuesday evening)
STALE_POLL_DAYS = 6


def poll_age_warning(as_of: str, poll: str, now: datetime | None = None) -> str:
    """
    A warning if the poll looks like last week's, else "".

    Args:
        as_of: The poll's date as ESPN gives it (e.g. "2026-09-27T07:00Z").
        poll: "AP" or "CFP".
        now: Current time (tests pass a fixed value).
    """
    try:
        dated = datetime.fromisoformat(as_of.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return ""
    if dated.tzinfo is None:
        dated = dated.replace(tzinfo=timezone.utc)
    age = ((now or datetime.now(timezone.utc)) - dated).days
    if age <= STALE_POLL_DAYS:
        return ""
    name = "CFP rankings in use are" if poll == "CFP" else "AP poll in use is"
    return (f"WARNING: the {name} dated {as_of[:10]} ({age} days ago), so this week's "
            f"may not be out yet (or ESPN's feed hasn't caught up).")


def update_rankings(
    rankings_file: Path | None = None,
    archive_dir: Path | None = None,
    now: datetime | None = None,
) -> RankingsStatus:
    """
    Refresh the rankings file from ESPN, falling back to the existing file.

    Args:
        rankings_file: Optional override for the rankings file path.
        archive_dir: Optional override for the dated-copies folder.
        now: Current time, for the poll-age check (tests pass a fixed value).

    Returns:
        RankingsStatus describing whether the rankings are fresh or stale.
    """
    path = rankings_file or RANKINGS_FILE
    archive = archive_dir or RANKINGS_ARCHIVE_DIR

    try:
        rankings = fetch_espn_rankings()
    except (requests.exceptions.RequestException, ValueError, KeyError) as e:
        reason = f"{type(e).__name__}: {e}"
        logger.warning("Could not update rankings from ESPN (%s).", reason)
        return _stale_status(path, reason)

    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w") as f:
        json.dump(rankings, f, indent=2)

    # Keep a dated copy (one per poll release; re-running the same week overwrites it)
    archive.mkdir(parents=True, exist_ok=True)
    poll_date = rankings["as_of"][:10] or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    with open(archive / f"rankings_{poll_date}.json", "w") as f:
        json.dump(rankings, f, indent=2)

    poll_name = "CFP rankings" if rankings["poll"] == "CFP" else "AP Top 25"
    message = (
        f"Ranked teams are from the {poll_name} "
        f"({rankings['headline']}, dated {rankings['as_of'][:10] or 'unknown'})."
    )
    if rankings["note"]:
        message += f" WARNING: {rankings['note']}"
    age_warning = poll_age_warning(rankings["as_of"], rankings["poll"], now)
    if age_warning:
        message += f" {age_warning}"
    logger.info(message)
    return RankingsStatus(
        fresh=True,
        team_count=len(rankings["teams"]),
        as_of=rankings["as_of"],
        message=message,
        poll=rankings["poll"],
    )


def _stale_status(path: Path, reason: str) -> RankingsStatus:
    """Describe the rankings we're falling back to after a failed update."""
    if not path.exists():
        return RankingsStatus(
            fresh=False,
            team_count=0,
            as_of="",
            message=(
                f"WARNING: rankings could not be updated ({reason}) and there is no "
                f"earlier rankings file, so no games will match the ranked-team filter."
            ),
        )

    with open(path) as f:
        existing = json.load(f)
    as_of = existing.get("as_of", "")
    poll = existing.get("poll", "AP")
    return RankingsStatus(
        fresh=False,
        team_count=len(existing.get("teams", [])),
        as_of=as_of,
        message=(
            f"WARNING: rankings could not be updated ({reason}). "
            f"Using the previous {poll} rankings from {as_of[:10] or 'an unknown date'}."
        ),
        poll=poll,
    )
