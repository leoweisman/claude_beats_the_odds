"""
This week's opening line for the Self-Improving arm: odds at Sunday 12:00 PM ET.

Noon Sunday is after the previous week's games and before the AP poll comes
out, so movement from here to the Tuesday analysis is this week's movement.
(The operator's choice, October 2026. CFBD's opening lines are not used:
they have no timestamps and may be weeks old.)

  - The scheduled Sunday job pulls current odds (3 credits).
  - If that pull was missed, the same moment can be bought afterwards from
    the historical endpoint (30 credits). The Tuesday run does this by
    itself when no Sunday snapshot exists.
"""

import json
import re
import logging
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

from src.exchange_fees import fee_adjust_games, screen_prices
from src.arms import SI_SUNDAY_SNAPSHOTS_DIR
from src.game_filter import EASTERN
from src.odds_client import OddsClient

logger = logging.getLogger(__name__)

SPORT = "ncaaf"
SUNDAY_TIME = time(12, 0)   # Eastern


def sunday_before(week_saturday_or_any_day: datetime) -> datetime:
    """
    Noon Eastern on the Sunday that starts the football week containing this moment.

    The football week runs Sunday to Saturday: for any day from Sunday to
    Saturday, the answer is that week's Sunday at 12:00 PM ET.
    """
    local = week_saturday_or_any_day.astimezone(EASTERN)
    sunday = local.date() - timedelta(days=(local.weekday() + 1) % 7)   # Monday=0 ... Sunday=6
    return datetime.combine(sunday, SUNDAY_TIME, tzinfo=EASTERN)


def snapshot_path(week: int, season: int, as_of: datetime, directory: Path | None = None) -> Path:
    stamp = as_of.astimezone(EASTERN).strftime("%Y%m%d_%H%M")
    return (directory or SI_SUNDAY_SNAPSHOTS_DIR) / f"{SPORT}_sunday_{season}_week_{week}_{stamp}ET.json"


def save_sunday_snapshot(
    games: list[dict[str, Any]], week: int, season: int, as_of: datetime, source: str,
    directory: Path | None = None,
) -> Path:
    """Write a Sunday snapshot. `as_of` is when the odds were taken (timezone-aware)."""
    path = snapshot_path(week, season, as_of, directory)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "sport": SPORT,
        "week": week,
        "season": season,
        "as_of": as_of.astimezone(timezone.utc).isoformat(),
        "source": source,   # 'live' (scheduled pull) or 'historical' (bought afterwards)
        "games": games,
    }
    path.write_text(json.dumps(payload, indent=2, default=str))
    logger.info("Saved Sunday snapshot (%s, %d games) to %s", source, len(games), path)
    return path


def load_sunday_snapshot(week: int, season: int, directory: Path | None = None) -> Optional[dict[str, Any]]:
    """
    The week's Sunday snapshot, or None if there isn't one.

    Returns a dict with 'as_of' (a datetime), 'source' and 'games'. If more
    than one file exists for the week, the one closest to noon is used.
    """
    directory = directory or SI_SUNDAY_SNAPSHOTS_DIR
    best: Optional[dict[str, Any]] = None
    for path in sorted(directory.glob(f"{SPORT}_sunday_{season}_week_{week}_*.json")):
        try:
            data = json.loads(path.read_text())
            # Week 6's file was saved before this module existed: its time is under 'timestamp'
            as_of = datetime.fromisoformat(str(data.get("as_of") or data.get("timestamp")).replace("Z", "+00:00"))
        except (OSError, ValueError, TypeError) as e:
            logger.warning("Unreadable Sunday snapshot %s: %s", path.name, e)
            continue
        # Files saved before unusable prices were screened out get screened here
        games = [dict(g, bookmakers=[screen_prices(b) for b in g["bookmakers"]]) if "bookmakers" in g else g
                 for g in data.get("games", [])]
        games = fee_adjust_games(games, as_of)          # Novig's fee, for files saved before the Dec 15 fix
        candidate = {"as_of": as_of, "source": data.get("source", "historical"), "games": games, "path": path}
        noon = sunday_before(as_of)
        if best is None or abs(as_of - noon) < abs(best["as_of"] - sunday_before(best["as_of"])):
            best = candidate
    return best


def load_latest_sunday_snapshot(season: int, now: datetime, directory: Path | None = None) -> Optional[dict[str, Any]]:
    """
    The most recent Sunday snapshot taken by `now`, whatever its week (postseason runs, from Week 16, 2026,
    analyze games up to four days out, so a game's own week may not have had its Sunday pull yet).
    """
    directory = directory or SI_SUNDAY_SNAPSHOTS_DIR
    weeks = sorted({int(m.group(1)) for p in directory.glob(f"{SPORT}_sunday_{season}_week_*_*.json")
                    if (m := re.search(r"_week_(\d+)_", p.name))}, reverse=True)
    for week in weeks:
        snap = load_sunday_snapshot(week, season, directory)
        if snap is not None and snap["as_of"] <= now:
            return snap
    return None


def pull_sunday_lines(
    client: OddsClient, week: int, season: int, now: datetime | None = None, directory: Path | None = None,
) -> Path:
    """The scheduled Sunday pull: current odds, saved as this week's opening line (3 credits)."""
    now = now or datetime.now(timezone.utc)
    games = client.fetch_odds(SPORT, save_snapshot=False)
    return save_sunday_snapshot(games, week, season, now, "live", directory)


def buy_missed_sunday_lines(
    client: OddsClient, week: int, season: int, any_day_in_week: datetime, directory: Path | None = None,
) -> Path:
    """Buy the Sunday-noon odds afterwards from the historical endpoint (30 credits)."""
    noon = sunday_before(any_day_in_week)
    result = client.fetch_historical_odds(SPORT, noon, save_snapshot=False)
    taken = datetime.fromisoformat(str(result.get("timestamp") or noon.isoformat()).replace("Z", "+00:00"))
    return save_sunday_snapshot(result.get("games", []), week, season, taken, "historical", directory)
