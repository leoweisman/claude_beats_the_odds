"""
The CollegeFootballData.com data pack for a Self-Improving deep dive.

One plain-text pack per game, the same layout every week, with both teams
side by side and every stat ranked among FBS teams (#1 = best; for a
defense, #1 = the best defense). Contents (agreed with the operator,
October 2026):

  1. Power ratings: SP+, FPI, CORE, SRS, Elo, talent composite, with what
     the SP+ numbers mean and this season's SP+ national averages.
  2. Opponent-adjusted efficiency (CFBD's adjusted EPA), offense vs. defense.
  3. Season efficiency we add up ourselves from per-game stats: FBS opponents
     only, garbage time excluded (CFBD's own season totals include FCS games).
     Drive-based figures (points per scoring opportunity, field position,
     pace) also count FBS games only, but include garbage time.
  3b. Scoring with every point counted (FBS games, garbage time and overtime
     included): points scored and allowed, game totals, offensive drives,
     points per drive, and points not scored by the offense (defense, returns,
     safeties). Tested on Week 9, 2026 games and live from Week 10 (the
     operator's choice), after the analysts' own totals ran about 1-2 points
     under the market.
  4. Pace and style.
  5. Game log: each game's score, closing spread and total, and the margin
     against each. FCS opponents are listed and marked.
  6. Quarterback game log and key players (usage and efficiency).
  7. Kicking and special teams.
  8. Weather forecast: the National Weather Service's hourly forecast at the
     stadium (nws_weather.py), or CFBD's forecast when the NWS has none.
  9. When each team's official availability reports are due (availability.py).

The line movement section (Sunday → Tuesday → Thursday) is built from our
own odds pulls in line_movement.py, not from CFBD.

All the data for a week is fetched once by PackBuilder and shared by every
game's pack. Past weeks' data is cached; anything that can still change
(season totals, ratings, the most recent week, forecasts) is fetched fresh.
"""

import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from src.arms import SI_DATA_PACKS_DIR
from src.cfbd_client import CFBDClient, CFBDError
from src.game_facts import _names_match, find_cfbd_game
from src.game_filter import EASTERN
from src.self_improving.availability import report_schedule
from src.self_improving.nws_weather import NWSClient, NWSError, format_forecast

logger = logging.getLogger(__name__)

PREFERRED_LINE_PROVIDERS = ("DraftKings", "Bovada")

# CFBD venues listed as domes that are open-air (checked October 2026)
OPEN_AIR_VENUES = {11589, 5403}   # Hinchliffe Stadium; Orlando City Stadium (Inter&Co Stadium)


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def _get(data: Any, path: str) -> Optional[float]:
    """Read a dotted path ('passingPlays.ppa') from nested dicts; None if missing."""
    for part in path.split("."):
        if not isinstance(data, dict) or part not in data:
            return None
        data = data[part]
    return data if isinstance(data, (int, float)) and not isinstance(data, bool) else None


def rank_values(values: dict[str, Optional[float]], higher_is_better: bool) -> dict[str, int]:
    """Rank teams by a value (1 = best). Ties share the better rank. Missing values get no rank."""
    present = {team: v for team, v in values.items() if v is not None}
    ordered = sorted(present.values(), reverse=higher_is_better)
    first_position = {}
    for position, value in enumerate(ordered, start=1):
        first_position.setdefault(value, position)
    return {team: first_position[v] for team, v in present.items()}


def _fmt(value: Optional[float], style: str) -> str:
    if value is None:
        return "n/a"
    if style == "pct":
        return f"{value * 100:.1f}%"
    if style == "int":
        return f"{value:.0f}"
    if style == "1":
        return f"{value:.1f}"
    if style == "2":
        return f"{value:.2f}"
    return f"{value:.3f}"


def _table(header: list[str], rows: list[list[str]]) -> str:
    widths = [max(len(r[i]) for r in [header] + rows) for i in range(len(header))]
    lines = ["  ".join(h.ljust(w) for h, w in zip(header, widths)).rstrip()]
    lines += ["  ".join(c.ljust(w) for c, w in zip(row, widths)).rstrip() for row in rows]
    return "\n".join(lines)


def _parse_time(value: Any) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


# ---------------------------------------------------------------------------
# Metric definitions: (label, path, format, higher is better for the offense)
# ---------------------------------------------------------------------------

# Opponent-adjusted (CFBD /wepa/team/season). Offense path, defense path.
ADJUSTED_METRICS = [
    ("EPA per play", "epa.total", "epaAllowed.total", "3"),
    ("Passing EPA per play", "epa.passing", "epaAllowed.passing", "3"),
    ("Rushing EPA per play", "epa.rushing", "epaAllowed.rushing", "3"),
    ("Success rate", "successRate.total", "successRateAllowed.total", "pct"),
    ("Standard-downs success", "successRate.standardDowns", "successRateAllowed.standardDowns", "pct"),
    ("Passing-downs success", "successRate.passingDowns", "successRateAllowed.passingDowns", "pct"),
    ("Line yards per rush", "rushing.lineYards", "rushingAllowed.lineYards", "2"),
    ("Explosiveness", "explosiveness", "explosivenessAllowed", "2"),
]

# Our own season figures from per-game advanced stats (FBS opponents, no garbage time).
# (label, path inside the game's offense/defense dict, format, higher is better for the offense)
RAW_METRICS = [
    ("EPA per play", "ppa", "3", True),
    ("Success rate", "successRate", "pct", True),
    ("Explosiveness", "explosiveness", "2", True),
    ("Standard-downs success", "standardDowns.successRate", "pct", True),
    ("Passing-downs success", "passingDowns.successRate", "pct", True),
    ("Rushing EPA per play", "rushingPlays.ppa", "3", True),
    ("Rushing success rate", "rushingPlays.successRate", "pct", True),
    ("Passing EPA per play", "passingPlays.ppa", "3", True),
    ("Passing success rate", "passingPlays.successRate", "pct", True),
    ("Line yards per rush", "lineYards", "2", True),
    ("Stuff rate (runs stopped at or behind the line)", "stuffRate", "pct", False),
    ("Power success (short-yardage runs)", "powerSuccess", "pct", True),
]


# ---------------------------------------------------------------------------
# Aggregation (pure functions, tested without the API)
# ---------------------------------------------------------------------------

def fbs_game_ids(games: list[dict], fbs: set[str]) -> set[int]:
    """Ids of completed games between two FBS teams."""
    return {
        g["id"] for g in games
        if g.get("completed") and g.get("homeTeam") in fbs and g.get("awayTeam") in fbs
    }


def aggregate_efficiency(game_stats: list[dict], keep: set[int]) -> dict[str, dict[str, dict[str, float]]]:
    """
    Season efficiency per team from per-game advanced stats, weighted by plays.

    Returns {team: {'offense': {path: value}, 'defense': {path: value}, 'games': n}}
    using only games in `keep`.
    """
    sums: dict[str, dict[str, dict[str, list[float]]]] = {}
    counts: dict[str, int] = {}
    for row in game_stats:
        if row.get("gameId") not in keep:
            continue
        team = row.get("team", "")
        counts[team] = counts.get(team, 0) + 1
        for side in ("offense", "defense"):
            stats = row.get(side) or {}
            plays = _get(stats, "plays") or 0
            if not plays:
                continue
            bucket = sums.setdefault(team, {}).setdefault(side, {})
            for _, path, _, _ in RAW_METRICS:
                value = _get(stats, path)
                if value is not None:
                    total, weight = bucket.get(path, [0.0, 0.0])
                    bucket[path] = [total + value * plays, weight + plays]
            total, weight = bucket.get("plays", [0.0, 0.0])
            bucket["plays"] = [total + plays, weight + 1]
    result: dict[str, dict[str, Any]] = {}
    for team, sides in sums.items():
        result[team] = {"games": counts.get(team, 0)}
        for side, bucket in sides.items():
            result[team][side] = {
                path: (total if path == "plays" else total / weight) if weight else None
                for path, (total, weight) in bucket.items()
            }
    return result


def aggregate_havoc(havoc_rows: list[dict], keep: set[int]) -> dict[str, dict[str, Optional[float]]]:
    """Havoc rate per team, FBS games only: 'made' (by its defense) and 'allowed' (by its offense)."""
    totals: dict[str, dict[str, list[float]]] = {}
    for row in havoc_rows:
        if row.get("gameId") not in keep:
            continue
        team = totals.setdefault(row.get("team", ""), {"made": [0, 0], "allowed": [0, 0]})
        for side, key in (("defense", "made"), ("offense", "allowed")):
            events = _get(row, f"{side}.totalHavocEvents") or 0
            plays = _get(row, f"{side}.totalPlays") or 0
            team[key][0] += events
            team[key][1] += plays
    return {t: {k: (e / p if p else None) for k, (e, p) in v.items()} for t, v in totals.items()}


def drive_points(drives: list[dict]) -> list[int]:
    """
    Points the offense scored on each drive, in the same order as `drives`.

    CFBD's start and end scores are wrong on about 2% of drives, in both
    directions: a touchdown drive "starting" at 0 when the team already had 16,
    a drive marked TD whose score never changed (sometimes a real touchdown with
    a stale score, sometimes not a touchdown at all), a start score that already
    includes the drive's own points, or an end score far too high. So each drive
    is read four ways: its own score change, its result, the change to where the
    same offense's next drive starts, and the change from where its previous
    drive ended. A value "fits" the result when it is 6-8 for a touchdown, 3 for
    a field goal, and 0 otherwise. In order:
      1. the score change, if it fits (for a touchdown, unless the next-drive
         change also fits and differs: the next drive's start is the better
         check of a touchdown's extra point or two-point try);
      2. the next-drive change, if it fits;
      3. the previous-drive change, if it fits;
      4. a touchdown whose score moved by neither the next drive nor since the
         previous one counts 0 (not really a touchdown);
      5. otherwise a touchdown is 7, a field goal 3, and anything else 0.
    A drive with no recorded result counts its score change, never below 0.
    Checked against the final scores of every 2026 FBS game through Week 8
    (Oct 29): 7 team-games 1-3 points over the final, 1 more than 14 short.
    """

    def fits(result: Any, value: Optional[int]) -> bool:
        if value is None:
            return False
        if result == "TD":
            return 6 <= value <= 8
        if result == "FG":
            return value == 3
        return value == 0

    points = [0] * len(drives)
    by_offense: dict[tuple, list[int]] = {}
    for i, d in enumerate(drives):
        by_offense.setdefault((d.get("gameId"), d.get("offense")), []).append(i)
    for indexes in by_offense.values():
        indexes.sort(key=lambda i: (drives[i].get("driveNumber") is None, drives[i].get("driveNumber") or 0, i))
        previous_end = 0      # the highest end score of this offense's earlier drives
        for n, i in enumerate(indexes):
            d = drives[i]
            start = d.get("startOffenseScore") or 0
            end = d.get("endOffenseScore") or 0
            change = end - start
            result = d.get("driveResult")
            if result is None:
                points[i] = max(change, 0)
                previous_end = max(previous_end, end)
                continue
            following = drives[indexes[n + 1]] if n + 1 < len(indexes) else None
            to_next = (following.get("startOffenseScore") or 0) - start if following else None
            from_previous = end - previous_end
            next_disagrees = result == "TD" and fits(result, to_next) and to_next != change
            if fits(result, change) and not next_disagrees:
                points[i] = change
            elif fits(result, to_next):
                points[i] = to_next
            elif fits(result, from_previous):
                points[i] = from_previous
            elif result == "TD" and to_next == 0 and from_previous <= 0:
                points[i] = 0       # marked TD, but the score didn't move at all
            else:
                points[i] = {"TD": 7, "FG": 3}.get(result, 0)
            previous_end = max(previous_end, end)
    return points


def drive_score_check(games: list[dict], drives: list[dict], keep: set[int]) -> dict[str, Any]:
    """
    Checks the drive points against final scores, FBS games in `keep` with
    drive records: for each team-game, the final score minus the points on its
    own offensive drives (drive_points). Below 0 is impossible (the drives
    "scored" more than the team did); more than 14 is possible (defensive and
    return touchdowns) but rare, so worth a look. Shown in the picks email's run
    notes only, never in the pack (the operator's choice, October 2026).
    """
    by_team_game: dict[tuple, int] = {}
    for d, points in zip(drives, drive_points(drives)):
        if d.get("gameId") in keep:
            key = (d.get("gameId"), d.get("offense"))
            by_team_game[key] = by_team_game.get(key, 0) + points
    drive_games = {g for g, _ in by_team_game}
    over: list[tuple[str, int]] = []
    short: list[tuple[str, int]] = []
    count = 0
    for g in games:
        if g.get("id") not in drive_games or g.get("homePoints") is None or g.get("awayPoints") is None:
            continue
        for team, final in ((g.get("homeTeam"), g["homePoints"]), (g.get("awayTeam"), g["awayPoints"])):
            count += 1
            gap = final - by_team_game.get((g["id"], team), 0)
            label = f"{team} wk {g.get('week')}"
            if gap < 0:
                over.append((label, -gap))
            elif gap > 14:
                short.append((label, gap))
    return {"team_games": count, "over": over, "short": short}


def drive_check_note(check: dict[str, Any]) -> str:
    """One line for the picks email's run notes."""
    over, short = check["over"], check["short"]
    text = (f"Drive-score check (CFBD drive records vs final scores, {check['team_games']} FBS team-games): "
            f"drive points exceed the final score in {len(over)}")
    if over:
        text += f" (by up to {max(x for _, x in over)} pts)"
    text += f"; more than 14 points short of it in {len(short)}"
    if short:
        text += " (" + ", ".join(f"{t} by {x}" for t, x in short[:5]) + ("…" if len(short) > 5 else "") + ")"
    return text + ". Sections 3 and 3b use these drive points."


def aggregate_drives(drives: list[dict], keep: set[int]) -> dict[str, dict[str, Optional[float]]]:
    """
    Drive-based figures per team, FBS games only (garbage time included):
    points per scoring opportunity (drives reaching the opponent's 40) for the
    offense and allowed by the defense, average starting field position
    (yards from own goal), seconds per offensive play, and plays per game.
    """
    acc: dict[str, dict[str, float]] = {}

    def team(name: str) -> dict[str, float]:
        return acc.setdefault(name, {"opp": 0, "opp_pts": 0, "opp_allowed": 0, "opp_pts_allowed": 0,
                                     "start": 0, "drives": 0, "seconds": 0, "plays": 0, "games": 0})

    seen_games: dict[str, set] = {}
    for d, points in zip(drives, drive_points(drives)):
        if d.get("gameId") not in keep:
            continue
        offense, defense = d.get("offense", ""), d.get("defense", "")
        o, df = team(offense), team(defense)
        seen_games.setdefault(offense, set()).add(d.get("gameId"))
        # 0 yards to goal (a touchdown) is a real value, so check for None rather than falsy
        spots = [v for v in (d.get("startYardsToGoal"), d.get("endYardsToGoal")) if v is not None]
        reached_40 = bool(spots) and min(spots) <= 40
        if reached_40:
            o["opp"] += 1
            o["opp_pts"] += points
            df["opp_allowed"] += 1
            df["opp_pts_allowed"] += points
        if d.get("startYardsToGoal") is not None:
            o["start"] += 100 - d["startYardsToGoal"]
            o["drives"] += 1
        elapsed = d.get("elapsed") or {}
        o["seconds"] += (elapsed.get("minutes") or 0) * 60 + (elapsed.get("seconds") or 0)
        o["plays"] += d.get("plays") or 0
    out = {}
    for name, a in acc.items():
        games = len(seen_games.get(name, ())) or None
        out[name] = {
            "ppo": a["opp_pts"] / a["opp"] if a["opp"] else None,
            "ppo_allowed": a["opp_pts_allowed"] / a["opp_allowed"] if a["opp_allowed"] else None,
            "start": a["start"] / a["drives"] if a["drives"] else None,
            "seconds_per_play": a["seconds"] / a["plays"] if a["plays"] else None,
            "plays_per_game": a["plays"] / games if games else None,
        }
    return out


def aggregate_scoring(games: list[dict], drives: list[dict], keep: set[int]) -> dict[str, dict[str, Optional[float]]]:
    """
    Scoring per team with every point counted (FBS games in `keep`, garbage
    time and overtime included): points scored and allowed per game, the game
    total, offensive drives per game, points per offensive drive (for and
    against), and points per game the offense didn't score (defensive and
    return touchdowns, safeties), worked out as final points minus the points
    on the team's own offensive drives.
    """
    drive_games = {d.get("gameId") for d in drives if d.get("gameId") in keep}
    acc: dict[str, dict[str, float]] = {}

    def team(name: str) -> dict[str, float]:
        return acc.setdefault(name, {"games": 0, "pts": 0, "allowed": 0, "drives": 0, "drive_pts": 0,
                                     "drives_against": 0, "drive_pts_against": 0, "drive_games": 0})

    for g in games:
        if g.get("id") not in drive_games or g.get("homePoints") is None or g.get("awayPoints") is None:
            continue
        for us, them, points, allowed in ((g.get("homeTeam"), g.get("awayTeam"), g["homePoints"], g["awayPoints"]),
                                          (g.get("awayTeam"), g.get("homeTeam"), g["awayPoints"], g["homePoints"])):
            t = team(us)
            t["games"] += 1
            t["pts"] += points
            t["allowed"] += allowed
    for d, points in zip(drives, drive_points(drives)):
        if d.get("gameId") not in drive_games:
            continue
        o, df = team(d.get("offense", "")), team(d.get("defense", ""))
        o["drives"] += 1
        o["drive_pts"] += points
        df["drives_against"] += 1
        df["drive_pts_against"] += points
    out = {}
    for name, a in acc.items():
        n = a["games"]
        if not n:
            continue
        out[name] = {
            "pts_pg": a["pts"] / n, "allowed_pg": a["allowed"] / n, "total_pg": (a["pts"] + a["allowed"]) / n,
            "drives_pg": a["drives"] / n,
            "ppd": a["drive_pts"] / a["drives"] if a["drives"] else None,
            "ppd_allowed": a["drive_pts_against"] / a["drives_against"] if a["drives_against"] else None,
            "nonoffense_pg": (a["pts"] - a["drive_pts"]) / n,
            "games": n,
        }
    return out


def closing_line(line_row: Optional[dict]) -> Optional[dict]:
    """The preferred provider's closing line for a game (DraftKings, else Bovada, else the first)."""
    if not line_row or not line_row.get("lines"):
        return None
    by_provider = {l.get("provider"): l for l in line_row["lines"]}
    for provider in PREFERRED_LINE_PROVIDERS:
        if provider in by_provider:
            return by_provider[provider]
    return line_row["lines"][0]


def game_log_rows(team: str, games: list[dict], lines_by_game: dict[int, dict],
                  sp_ranks: dict[str, int], fbs: set[str]) -> list[list[str]]:
    """One row per completed game for a team: opponent, score, closing spread and total, results against each."""
    rows = []
    for g in sorted(games, key=lambda g: (g.get("week") or 0, g.get("startDate") or "")):
        if not g.get("completed") or team not in (g.get("homeTeam"), g.get("awayTeam")):
            continue
        home = g.get("homeTeam") == team
        opponent = g.get("awayTeam") if home else g.get("homeTeam")
        us = g.get("homePoints") if home else g.get("awayPoints")
        them = g.get("awayPoints") if home else g.get("homePoints")
        where = "N" if g.get("neutralSite") else ("H" if home else "A")
        level = f"SP+ #{sp_ranks[opponent]}" if opponent in sp_ranks else ("FCS" if opponent not in fbs else "FBS")
        result = "" if us is None or them is None else f"{'W' if us > them else 'L' if us < them else 'T'} {us}-{them}"
        spread_text = total_text = "n/a"
        line = closing_line(lines_by_game.get(g["id"]))
        if line and us is not None and them is not None:
            spread = line.get("spread")
            if spread is not None:
                ours = spread if home else -spread
                margin = (us - them) + ours
                verdict = "push" if margin == 0 else (f"covered by {margin:g}" if margin > 0 else f"missed by {-margin:g}")
                spread_text = f"{ours:+g} ({verdict})"
            total = line.get("overUnder")
            if total is not None:
                diff = (us + them) - total
                total_text = f"{total:g} ({'push' if diff == 0 else ('over' if diff > 0 else 'under')} by {abs(diff):g})" \
                    if diff else f"{total:g} (push)"
        rows.append([f"Wk {g.get('week')}", where, f"{opponent} ({level})", result or "n/a", spread_text, total_text])
    return rows


def qb_game_log(team: str, passing_weeks: dict[int, list[dict]]) -> list[str]:
    """Each week's passers for a team (anyone with 5+ attempts, or the leader), e.g. 'Wk 3: Name 18/24, 245 yds, 2 TD, 0 INT'."""
    lines = []
    for week in sorted(passing_weeks):
        for game in passing_weeks[week]:
            for side in game.get("teams", []):
                if side.get("team") != team:
                    continue
                stats: dict[str, dict[str, str]] = {}
                for category in side.get("categories", []):
                    if category.get("name") != "passing":
                        continue
                    for kind in category.get("types", []):
                        for athlete in kind.get("athletes", []):
                            stats.setdefault(athlete.get("name", "?"), {})[kind.get("name")] = athlete.get("stat", "")
                passers = []
                for name, s in stats.items():
                    try:
                        attempts = int(str(s.get("C/ATT", "0/0")).split("/")[1])
                    except (IndexError, ValueError):
                        attempts = 0
                    passers.append((attempts, name, s))
                passers.sort(reverse=True)
                shown = [p for i, p in enumerate(passers) if i == 0 or p[0] >= 5]
                text = "; ".join(
                    f"{name} {s.get('C/ATT', '?')}, {s.get('YDS', '?')} yds, {s.get('TD', '?')} TD, {s.get('INT', '?')} INT"
                    for _, name, s in shown if name != " TEAM"
                )
                if text:
                    lines.append(f"Wk {week}: {text}")
    return lines


# ---------------------------------------------------------------------------
# The builder
# ---------------------------------------------------------------------------

@dataclass
class DataPack:
    """One game's pack."""

    text: str
    cfbd_game_id: Optional[int] = None
    home_school: str = ""
    away_school: str = ""
    problems: list[str] = field(default_factory=list)
    path: Optional[Path] = None


class PackBuilder:
    """Fetches a week's CFBD data once, then builds a pack for each game."""

    def __init__(self, cfbd: CFBDClient, season: int, week: int, now: datetime | None = None,
                 nws: Optional[NWSClient] = None, postseason: bool = False):
        """
        postseason: a bowl or CFP run (from the 2026 postseason): also fetch CFBD's postseason games and their
        weather, so the game can be found (CFBD lists them under seasonType 'postseason'), and add each team's
        postseason results so far and days since its last game. The season statistics stay the regular season's.
        """
        self.postseason = postseason
        self.post_games: list[dict] = []
        self.cfbd = cfbd
        self.nws = nws if nws is not None else NWSClient()
        self.season = season
        self.week = week
        self.now = now or datetime.now(timezone.utc)
        self.problems: list[str] = []
        self._loaded = False

    # --- fetching ---

    def _fetch(self, label: str, fn: Callable[[], Any], default: Any) -> Any:
        try:
            return fn()
        except CFBDError as e:
            self.problems.append(f"{label}: not available ({e})")
            logger.warning("CFBD %s failed: %s", label, e)
            return default

    def load(self) -> None:
        """Fetch every week-level and season-level dataset (about 15-20 calls)."""
        if self._loaded:
            return
        c, y = self.cfbd, self.season
        fresh = {"use_cache": False}
        self.fbs = {t.get("school") for t in self._fetch("FBS team list", lambda: c.get("/teams/fbs", year=y), [])}
        self.games = self._fetch("games", lambda: c.get("/games", seasonType="regular", year=y, **fresh), [])
        self.lines = {row["id"]: row for row in self._fetch(
            "betting lines", lambda: c.get("/lines", seasonType="regular", year=y, **fresh), [])}
        self.game_stats = self._fetch("per-game advanced stats", lambda: c.get(
            "/stats/game/advanced", seasonType="regular", year=y, excludeGarbageTime="true", **fresh), [])
        self.havoc_rows = self._fetch("per-game havoc", lambda: c.get(
            "/stats/game/havoc", seasonType="regular", year=y, **fresh), [])
        self.sp = self._fetch("SP+", lambda: c.get("/ratings/sp", year=y, **fresh), [])
        self.fpi = self._fetch("FPI", lambda: c.get("/ratings/fpi", year=y, **fresh), [])
        self.core = self._fetch("CORE", lambda: c.get("/ratings/core", year=y, **fresh), [])
        self.srs = self._fetch("SRS", lambda: c.get("/ratings/srs", year=y, **fresh), [])
        self.elo = self._fetch("Elo", lambda: c.get("/ratings/elo", year=y, week=self.week, **fresh), [])
        self.talent = self._fetch("talent composite", lambda: c.get("/talent", year=y), [])
        self.adjusted = self._fetch("opponent-adjusted efficiency", lambda: c.get("/wepa/team/season", year=y, **fresh), [])
        self.kicking = self._fetch("kicking", lambda: c.get("/wepa/players/kicking", year=y, **fresh), [])
        self.season_stats = self._fetch("season stats", lambda: c.get("/stats/season", year=y, **fresh), [])
        self.weather = {row.get("id"): row for row in self._fetch("weather forecast", lambda: c.get(
            "/games/weather", seasonType="regular", year=y, week=self.week, **fresh), [])}
        if self.postseason:
            self.post_games = self._fetch("postseason games", lambda: c.get(
                "/games", seasonType="postseason", year=y, **fresh), [])
            self.weather.update({row.get("id"): row for row in self._fetch("postseason weather forecast", lambda: c.get(
                "/games/weather", seasonType="postseason", year=y, **fresh), [])})
            if not self.elo:              # the week asked for is past the regular season: the latest ratings
                self.elo = self._fetch("Elo", lambda: c.get("/ratings/elo", year=y, **fresh), [])
        # Stadium locations and roofs, for the NWS forecast (rarely changes: cached)
        self.venues = {row.get("id"): row for row in self._fetch("venues", lambda: c.get("/venues"), [])}

        completed_weeks = sorted({g.get("week") for g in self.games if g.get("completed") and g.get("week") is not None})
        latest = max(completed_weeks) if completed_weeks else None
        self.passing: dict[int, list[dict]] = {}
        drives: list[dict] = []
        for wk in completed_weeks:
            if wk >= self.week:
                continue
            cache = {"use_cache": wk != latest}   # the latest week may still be revised: fetch it fresh
            self.passing[wk] = self._fetch(f"week {wk} passing", lambda wk=wk, cache=cache: c.get(
                "/games/players", seasonType="regular", year=y, week=wk, category="passing", **cache), [])
            drives += self._fetch(f"week {wk} drives", lambda wk=wk, cache=cache: c.get(
                "/drives", seasonType="regular", year=y, week=wk, **cache), [])

        # Derived tables
        keep = fbs_game_ids(self.games, self.fbs)
        self.efficiency = aggregate_efficiency(self.game_stats, keep)
        self.havoc = aggregate_havoc(self.havoc_rows, keep)
        self.drive_stats = aggregate_drives(drives, keep)
        self.scoring = aggregate_scoring(self.games, drives, keep)
        self.drive_check = drive_score_check(self.games, drives, keep)
        averages = next((r for r in self.sp if r.get("team") == "nationalAverages"), {})
        self.sp_averages = (_get(averages, "offense.rating"), _get(averages, "defense.rating"))
        self._build_ranks()
        self._loaded = True

    def _only_fbs(self, values: dict[str, Optional[float]]) -> dict[str, Optional[float]]:
        return {t: v for t, v in values.items() if t in self.fbs}

    def _build_ranks(self) -> None:
        """Rank every metric among FBS teams."""
        self.rank: dict[str, dict[str, int]] = {}
        self.value: dict[str, dict[str, Optional[float]]] = {}

        def add(key: str, values: dict[str, Optional[float]], higher_is_better: bool) -> None:
            values = self._only_fbs(values)
            self.value[key] = values
            self.rank[key] = rank_values(values, higher_is_better)

        add("sp", {r["team"]: r.get("rating") for r in self.sp}, True)
        add("sp_off", {r["team"]: _get(r, "offense.rating") for r in self.sp}, True)
        add("sp_def", {r["team"]: _get(r, "defense.rating") for r in self.sp}, False)
        add("fpi", {r["team"]: r.get("fpi") for r in self.fpi}, True)
        add("fpi_off", {r["team"]: _get(r, "efficiencies.offense") for r in self.fpi}, True)
        add("fpi_def", {r["team"]: _get(r, "efficiencies.defense") for r in self.fpi}, True)
        add("fpi_st", {r["team"]: _get(r, "efficiencies.specialTeams") for r in self.fpi}, True)
        add("core", {r["team"]: r.get("overall") for r in self.core}, True)
        add("core_off", {r["team"]: r.get("offense") for r in self.core}, True)
        add("core_def", {r["team"]: r.get("defense") for r in self.core}, False)
        add("srs", {r["team"]: r.get("rating") for r in self.srs}, True)
        add("elo", {r["team"]: r.get("elo") for r in self.elo}, True)
        add("talent", {r["team"]: r.get("talent") for r in self.talent}, True)
        for label, off_path, def_path, _ in ADJUSTED_METRICS:
            add(f"adj_off:{label}", {r["team"]: _get(r, off_path) for r in self.adjusted}, True)
            # Allowed stats: lower is better, except stuff-type stats (none here)
            add(f"adj_def:{label}", {r["team"]: _get(r, def_path) for r in self.adjusted}, False)
        for label, path, _, higher in RAW_METRICS:
            add(f"raw_off:{label}", {t: (s.get("offense") or {}).get(path) for t, s in self.efficiency.items()}, higher)
            add(f"raw_def:{label}", {t: (s.get("defense") or {}).get(path) for t, s in self.efficiency.items()}, not higher)
        add("havoc_made", {t: h.get("made") for t, h in self.havoc.items()}, True)
        add("havoc_allowed", {t: h.get("allowed") for t, h in self.havoc.items()}, False)
        add("ppo", {t: d.get("ppo") for t, d in self.drive_stats.items()}, True)
        add("ppo_allowed", {t: d.get("ppo_allowed") for t, d in self.drive_stats.items()}, False)
        add("start", {t: d.get("start") for t, d in self.drive_stats.items()}, True)
        add("sec_per_play", {t: d.get("seconds_per_play") for t, d in self.drive_stats.items()}, False)
        add("plays_pg", {t: d.get("plays_per_game") for t, d in self.drive_stats.items()}, True)
        scoring = getattr(self, "scoring", {})
        for key, higher in (("pts_pg", True), ("allowed_pg", False), ("total_pg", True), ("drives_pg", True),
                            ("ppd", True), ("ppd_allowed", False), ("nonoffense_pg", True)):
            add(key, {t: s.get(key) for t, s in scoring.items()}, higher)
        stat = {}
        for row in self.season_stats:
            stat.setdefault(row.get("team"), {})[row.get("statName")] = row.get("statValue")
        self.raw_stats = stat
        add("run_rate", {t: (s.get("rushingAttempts") / (s.get("rushingAttempts") + s.get("passAttempts")))
                         if s.get("rushingAttempts") and s.get("passAttempts") else None for t, s in stat.items()}, True)
        best_kicker: dict[str, tuple[float, str, int]] = {}
        for row in self.kicking:
            paar = row.get("paar")
            if paar is not None and (row.get("team") not in best_kicker or (row.get("attempts") or 0) > best_kicker[row["team"]][2]):
                best_kicker[row["team"]] = (paar, row.get("athleteName", "?"), row.get("attempts") or 0)
        self.kickers = best_kicker
        add("kicker_paar", {t: k[0] for t, k in best_kicker.items()}, True)

    # --- one game ---

    def _cell(self, key: str, team: str, style: str) -> str:
        value = self.value.get(key, {}).get(team)
        rank = self.rank.get(key, {}).get(team)
        return _fmt(value, style) + (f" (#{rank})" if rank else "")

    def build(self, odds_game: dict[str, Any], preview: Optional[dict] = None) -> DataPack:
        """Build the pack for one game from the odds data."""
        self.load()
        kickoff = _parse_time(odds_game.get("commence_time"))
        odds_home, odds_away = odds_game.get("home_team", ""), odds_game.get("away_team", "")
        week_games = [g for g in self.games if g.get("week") == self.week]
        cfbd_game = find_cfbd_game(odds_home, odds_away, kickoff, week_games) or \
            find_cfbd_game(odds_home, odds_away, kickoff, self.games)
        if self.postseason:
            cfbd_game = find_cfbd_game(odds_home, odds_away, kickoff, self.post_games) or cfbd_game
        problems = list(self.problems)
        if cfbd_game is None:
            return DataPack(text=f"(No CollegeFootballData.com match was found for {odds_away} at {odds_home}, "
                                 f"so there is no data pack for this game. Use web research for team statistics.)",
                            problems=problems + ["no CFBD game match"])

        # Orient CFBD schools to the odds data's home/away (neutral sites may be listed either way)
        if _names_match(cfbd_game.get("homeTeam", ""), odds_home):
            home, away = cfbd_game.get("homeTeam", ""), cfbd_game.get("awayTeam", "")
        else:
            home, away = cfbd_game.get("awayTeam", ""), cfbd_game.get("homeTeam", "")

        built = self.now.astimezone(EASTERN)
        out = [
            f"CFBD data pack: {odds_away} at {odds_home}",
            f"Built {built.strftime('%a %b %d')} {built.strftime('%I:%M %p').lstrip('0')} ET. "
            f"Ranks are among {len(self.fbs)} FBS teams: #1 is best (for a defense, #1 is the best defense).",
        ]
        if home not in self.fbs or away not in self.fbs:
            out.append("Note: " + " and ".join(t for t in (away, home) if t not in self.fbs) +
                       " is not an FBS team, so it has no FBS ranks and fewer stats.")

        out += ["", "== 1. Power ratings ==", self._ratings_table(away, home)]
        out += ["", "== 2. Opponent-adjusted efficiency (CFBD adjusted EPA, all games) ==",
                self._matchup_table(away, home, "adj"), "", self._matchup_table(home, away, "adj")]
        out += ["", "== 3. Season efficiency: FBS opponents only, garbage time excluded ==",
                self._raw_games_note(away, home),
                self._matchup_table(away, home, "raw"), "", self._matchup_table(home, away, "raw"),
                "", self._drive_table(away, home)]
        out += ["", "== 3b. Scoring: every point counted (FBS games, garbage time and overtime included) ==",
                self._scoring_table(away, home)]
        out += ["", "== 4. Pace and style ==", self._pace_table(away, home)]
        for team in (away, home):
            rows = game_log_rows(team, self.games, self.lines, self.rank.get("sp", {}), self.fbs)
            out += ["", f"== 5. Game log: {team} (closing line from CFBD: DraftKings, else Bovada; "
                        f"spread is {team}'s number) ==",
                    _table(["Week", "H/A", "Opponent", "Result", "Closing spread", "Closing total"], rows)
                    if rows else "No completed games."]
        out += ["", "== 6. Quarterbacks and key players =="]
        for team in (away, home):
            qb = qb_game_log(team, self.passing)
            out += [f"{team} passers by week (5+ attempts, or the leader):"] + ([f"  {l}" for l in qb] or ["  n/a"])
        out += self._key_players(preview, away, home)
        out += ["", "== 7. Kicking and special teams ==", self._kicking_table(away, home)]
        weather, weather_problem = self._weather_section(cfbd_game, kickoff)
        if weather_problem:
            problems.append(weather_problem)
        out += ["", "== 8. Weather forecast ==", weather]
        if self.postseason:
            out += ["", "== Postseason: results so far and time off =="]
            for team in (away, home):
                done = [g for g in self.post_games if g.get("completed") and team in (g.get("homeTeam"), g.get("awayTeam"))
                        and (_parse_time(g.get("startDate")) or kickoff) < (kickoff or self.now)]
                results = []
                for g in sorted(done, key=lambda g: g.get("startDate") or ""):
                    mine, theirs = ("home", "away") if g.get("homeTeam") == team else ("away", "home")
                    opp = g.get(f"{theirs}Team")
                    a, b = g.get(f"{mine}Points"), g.get(f"{theirs}Points")
                    wl = "W" if (a or 0) > (b or 0) else "L"
                    results.append(f"{wl} {a}-{b} vs {opp}" + (f" ({g.get('notes')})" if g.get("notes") else ""))
                days = self.days_off(team, kickoff)
                out.append(f"{team}: " + ("; ".join(results) if results else "no postseason games yet")
                           + (f". {days} days since its last game." if days is not None else "."))
        out += ["", "== 9. Official availability reports (when they are due) ==",
                report_schedule(cfbd_game.get("homeConference") or "", cfbd_game.get("conferenceGame"),
                                kickoff, self.now)]
        return DataPack(text="\n".join(out), cfbd_game_id=cfbd_game.get("id"), home_school=home,
                        away_school=away, problems=problems)

    def last_game(self, team: str, before: Optional[datetime]) -> Optional[datetime]:
        """When a CFBD school last played (regular season or postseason) before `before`."""
        times = [_parse_time(g.get("startDate")) for g in list(self.games) + list(self.post_games)
                 if g.get("completed") and team in (g.get("homeTeam"), g.get("awayTeam"))]
        times = [x for x in times if x is not None and (before is None or x < before)]
        return max(times) if times else None

    def days_off(self, team: str, kickoff: Optional[datetime]) -> Optional[int]:
        last = self.last_game(team, kickoff)
        return None if last is None or kickoff is None else max(0, (kickoff - last).days)

    def _ratings_table(self, away: str, home: str) -> str:
        rows = [
            ["SP+ overall", "sp", "1"], ["SP+ offense", "sp_off", "1"], ["SP+ defense (points allowed vs avg)", "sp_def", "1"],
            ["FPI", "fpi", "1"], ["FPI offense efficiency", "fpi_off", "1"], ["FPI defense efficiency", "fpi_def", "1"],
            ["CORE overall", "core", "2"], ["CORE offense", "core_off", "2"], ["CORE defense (lower is better)", "core_def", "2"],
            ["SRS", "srs", "1"], ["Elo", "elo", "int"], ["247 talent composite", "talent", "1"],
        ]
        table = _table(["Rating", away, home], [[label, self._cell(k, away, s), self._cell(k, home, s)] for label, k, s in rows])
        return table + "\n" + self._sp_note()

    def _sp_note(self) -> str:
        """
        What the SP+ ratings mean, with this season's national averages from
        CFBD's nationalAverages row (added Oct 31, 2026, the operator's choice,
        after the analysts were found assuming 27-28.5 points a team).
        """
        offense, defense = getattr(self, "sp_averages", (None, None))
        text = ("SP+: offense = points per game it would be expected to score against an average FBS defense; "
                "defense = points per game it would be expected to allow to an average FBS offense (lower is better); "
                "overall = offense - defense + special teams. Per game, with no adjustment for pace.")
        if offense is not None and defense is not None:
            return text + f" This season's national averages (CFBD): offense {offense:.1f}, defense {defense:.1f}."
        return text + " CFBD gave no national averages this time."

    def _matchup_table(self, offense: str, defense: str, kind: str) -> str:
        metrics = [(m[0], m[3]) for m in ADJUSTED_METRICS] if kind == "adj" else [(m[0], m[2]) for m in RAW_METRICS]
        rows = [[label, self._cell(f"{kind}_off:{label}", offense, style), self._cell(f"{kind}_def:{label}", defense, style)]
                for label, style in metrics]
        if kind == "raw":
            rows.append(["Havoc rate (tackles for loss, sacks, takeaways, deflections)",
                         self._cell("havoc_allowed", offense, "pct") + " allowed",
                         self._cell("havoc_made", defense, "pct") + " made"])
        return f"When {offense} has the ball:\n" + _table(
            ["Measure", f"{offense} offense", f"{defense} defense allows"], rows)

    def _raw_games_note(self, away: str, home: str) -> str:
        parts = [f"{t}: {self.efficiency.get(t, {}).get('games', 0)} FBS game(s)" for t in (away, home)]
        return "Games counted — " + "; ".join(parts) + "."

    def _drive_table(self, away: str, home: str) -> str:
        rows = [
            ["Points per scoring opportunity (drive reaching opp. 40)", "ppo", "2"],
            ["Points per opportunity allowed", "ppo_allowed", "2"],
            ["Average drive start (yards from own goal)", "start", "1"],
        ]
        return "Drives (FBS games, garbage time included):\n" + _table(
            ["Measure", away, home], [[label, self._cell(k, away, s), self._cell(k, home, s)] for label, k, s in rows])

    def _scoring_table(self, away: str, home: str) -> str:
        rows = [
            ["Points scored per game", "pts_pg", "1"],
            ["Points allowed per game", "allowed_pg", "1"],
            ["Game total per game, both teams (#1 = highest)", "total_pg", "1"],
            ["Offensive drives per game (#1 = most)", "drives_pg", "1"],
            ["Points per offensive drive", "ppd", "2"],
            ["Points per drive allowed", "ppd_allowed", "2"],
            ["Points not scored by the offense, per game (defense, returns, safeties)", "nonoffense_pg", "1"],
        ]
        games = [f"{t}: {getattr(self, 'scoring', {}).get(t, {}).get('games', 0)} FBS game(s)" for t in (away, home)]
        return ("Unlike section 3, these count every point, as the total does. Games counted — " + "; ".join(games)
                + ".\n" + _table(["Measure", away, home],
                                 [[label, self._cell(k, away, s), self._cell(k, home, s)] for label, k, s in rows]))

    def _pace_table(self, away: str, home: str) -> str:
        rows = [
            ["Seconds per offensive play (#1 = fastest)", "sec_per_play", "1"],
            ["Offensive plays per game (FBS games)", "plays_pg", "1"],
            ["Run rate (share of rushes, all games)", "run_rate", "pct"],
        ]
        return _table(["Measure", away, home], [[label, self._cell(k, away, s), self._cell(k, home, s)] for label, k, s in rows])

    def _kicking_table(self, away: str, home: str) -> str:
        def kicker(team: str) -> str:
            k = self.kickers.get(team)
            return f"{k[1]}: {self._cell('kicker_paar', team, '1')} pts above replacement, {k[2]} att" if k else "n/a"
        return _table(["Measure", away, home], [
            ["Main kicker", kicker(away), kicker(home)],
            ["FPI special teams efficiency", self._cell("fpi_st", away, "1"), self._cell("fpi_st", home, "1")],
        ])

    def _key_players(self, preview: Optional[dict], away: str, home: str) -> list[str]:
        if not preview or preview.get("availability") != "pregame":
            return ["Key players: not available (CFBD preview missing)."]
        out = []
        analysis = preview.get("analysis") or {}
        for side, team in (("away", away), ("home", home)):
            if (analysis.get(side) or {}).get("teamId") is None:
                continue
            players = ((analysis.get(side) or {}).get("keyPlayers") or {})
            # The preview's sides follow CFBD's home/away; match by name in case a neutral site is flipped
            out.append(f"{self._preview_team_name(preview, side) or team} key players (share of plays, EPA per play):")
            for group, label, count in (("passing", "Passing", 2), ("rushing", "Rushing", 3), ("receiving", "Receiving", 4)):
                data = (players.get(group) or {}).get("data") or []
                items = [f"{p.get('name')} ({p.get('position')}) usage {_fmt(p.get('usage'), 'pct')}, "
                         f"EPA {_fmt(p.get('averagePPA'), '2')}" for p in data[:count]]
                out.append(f"  {label}: " + ("; ".join(items) if items else "n/a"))
        return out

    @staticmethod
    def _preview_team_name(preview: dict, side: str) -> str:
        return (((preview.get("game") or {}).get(f"{side}Team") or {}).get("name")) or ""

    def _weather_section(self, cfbd_game: dict, kickoff: Optional[datetime]) -> tuple[str, Optional[str]]:
        """The NWS hourly forecast at the stadium; CFBD's forecast if the NWS has none (with the reason)."""
        venue = getattr(self, "venues", {}).get(cfbd_game.get("venueId")) or {}
        name = venue.get("name") or cfbd_game.get("venue") or ""
        roof = venue.get("dome") and venue.get("id") not in OPEN_AIR_VENUES
        if roof or (self.weather.get(cfbd_game.get("id")) or {}).get("gameIndoors"):
            return (f"Indoors: {name or 'the stadium'} has a roof, so weather should not matter "
                    f"(unless a retractable roof is open).", None)
        if venue.get("latitude") is None or venue.get("longitude") is None:
            reason = "no stadium location"
        elif (venue.get("countryCode") or "US") != "US":
            reason = "the game is outside the US"
        elif kickoff is None:
            reason = "no kickoff time"
        else:
            try:
                return format_forecast(self.nws.kickoff_forecast(
                    venue["latitude"], venue["longitude"], kickoff, name)), None
            except NWSError as e:
                reason = str(e)
                logger.warning("NWS forecast for %s failed: %s", name, e)
        return (f"(National Weather Service forecast not available: {reason}.) " + self._weather_text(cfbd_game),
                f"NWS forecast: {reason}")

    def _weather_text(self, cfbd_game: dict) -> str:
        w = self.weather.get(cfbd_game.get("id"))
        if not w:
            return "No forecast available."
        if w.get("gameIndoors"):
            return "Indoors."
        parts = [
            f"temperature {_fmt(w.get('temperature'), '1')}°F",
            f"wind {_fmt(w.get('windSpeed'), '1')} mph",
            f"precipitation {_fmt(w.get('precipitation'), '2')} in",
            f"humidity {_fmt(w.get('humidity'), 'int')}%",
        ]
        if w.get("weatherCondition"):
            parts.append(str(w["weatherCondition"]))
        return "Forecast for kickoff (from CFBD when this pack was built): " + ", ".join(parts) + \
            ". Check for an updated forecast."


def fetch_preview(cfbd: CFBDClient, game_id: Optional[int]) -> Optional[dict]:
    """The CFBD pregame preview for one game (key players), or None."""
    if not game_id:
        return None
    try:
        return cfbd.get(f"/games/{game_id}/preview", use_cache=False)
    except CFBDError as e:
        logger.warning("CFBD preview for game %s failed: %s", game_id, e)
        return None


def save_pack(pack: DataPack, label: str, week: int, season: int, stage: str = "main",
              directory: Path | None = None) -> Path:
    """Keep the exact pack each deep dive saw (CFBD's preview disappears once the game is played)."""
    folder = (directory or SI_DATA_PACKS_DIR) / f"ncaaf_week_{week}_{season}"
    folder.mkdir(parents=True, exist_ok=True)
    slug = re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    path = folder / f"{stamp}_{stage}_{slug}.md"
    path.write_text(pack.text)
    pack.path = path
    return path

