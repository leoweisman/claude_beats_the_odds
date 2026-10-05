#!/usr/bin/env python3
"""
The CollegeFootballData.com lookup tool for Self-Improving deep dives.

A tiny MCP server (the protocol Claude Code uses for add-on tools), started
by `claude -p` for one deep dive and stopped when it ends. It offers a fixed
menu of read-only lookups for detail the data pack doesn't include: a team's
drives or play-by-play in a past game, per-game advanced stats and havoc,
passing by field location, rushing by direction, a game's box score, and
player season stats and usage.

Safety:
  - Read-only, current season only, completed games only.
  - The CFBD key is read here from the environment / .env; the model never
    sees it, and errors have it removed.
  - A cap on lookups per deep dive (default 15). After that, every call
    returns "limit reached".
  - Every call is logged (tool, arguments, size of the answer) to a JSONL
    file next to the deep dive's transcript.

Run by Claude Code, not by hand:
  python src/self_improving/cfbd_tool.py --season 2026 --cap 15 --log path.jsonl
"""

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT))

from src.arms import SI_CFBD_CACHE_DIR  # noqa: E402
from src.cfbd_client import CFBDClient, CFBDError  # noqa: E402
from src.team_names import match_strength, normalize_name  # noqa: E402

SERVER_NAME = "cfbd"
DEFAULT_CAP = 15
MAX_ANSWER_CHARS = 15000

TEAM = {"type": "string", "description": "Team name, e.g. 'Alabama' or 'Alabama Crimson Tide'"}
WEEK = {"type": "integer", "description": "Week number of a game already played this season"}

TOOLS: list[dict[str, Any]] = [
    {"name": "team_drives", "description": "Every drive (both teams) in one team's game in a given week: "
     "quarter, start and end field position, plays, yards, time, result and score.",
     "inputSchema": {"type": "object", "properties": {"team": TEAM, "week": WEEK}, "required": ["team", "week"]}},
    {"name": "team_plays", "description": "Play-by-play of one team's game in a given week, with down, "
     "distance, field position, play type, yards and EPA. Optionally only plays where this team had the ball.",
     "inputSchema": {"type": "object", "properties": {
         "team": TEAM, "week": WEEK,
         "offense_only": {"type": "boolean", "description": "Only this team's offensive plays (default true)"}},
         "required": ["team", "week"]}},
    {"name": "game_advanced_stats", "description": "A team's advanced stats game by game this season (garbage "
     "time excluded): EPA per play, success rate, explosiveness, standard/passing downs, rushing and passing splits.",
     "inputSchema": {"type": "object", "properties": {"team": TEAM}, "required": ["team"]}},
    {"name": "game_havoc", "description": "A team's havoc rates game by game (made by its defense, allowed by its offense).",
     "inputSchema": {"type": "object", "properties": {"team": TEAM}, "required": ["team"]}},
    {"name": "passing_by_location", "description": "A team's passing this season split by field location "
     "(short/deep x left/middle/right), offense and defense.",
     "inputSchema": {"type": "object", "properties": {"team": TEAM}, "required": ["team"]}},
    {"name": "rushing_by_direction", "description": "A team's rushing this season split by direction "
     "(left/middle/right), offense and defense.",
     "inputSchema": {"type": "object", "properties": {"team": TEAM}, "required": ["team"]}},
    {"name": "game_box_score", "description": "Team box score of one team's game in a given week (both teams).",
     "inputSchema": {"type": "object", "properties": {"team": TEAM, "week": WEEK}, "required": ["team", "week"]}},
    {"name": "player_season_stats", "description": "A team's player statistics this season (passing, rushing, "
     "receiving, defense, kicking), optionally one category.",
     "inputSchema": {"type": "object", "properties": {
         "team": TEAM,
         "category": {"type": "string", "enum": ["passing", "rushing", "receiving", "defensive", "kicking"]}},
         "required": ["team"]}},
    {"name": "player_usage", "description": "A team's players by share of plays (overall, pass, rush, by down), "
     "garbage time excluded.",
     "inputSchema": {"type": "object", "properties": {"team": TEAM}, "required": ["team"]}},
]


class LookupError_(Exception):
    """A lookup the model asked for can't be answered (bad team, no game that week, ...)."""


class CFBDTool:
    """The lookups themselves. Each returns plain text."""

    def __init__(self, cfbd: CFBDClient, season: int):
        self.cfbd = cfbd
        self.season = season
        self._schools: Optional[list[str]] = None
        self._games: dict[str, list[dict]] = {}

    # --- helpers ---

    def school(self, text: str) -> str:
        """Resolve a team name to CFBD's school name (FBS teams), refusing ambiguous names."""
        if self._schools is None:
            self._schools = [t.get("school", "") for t in self.cfbd.get("/teams/fbs", year=self.season)]
        scored = [(max(match_strength(text, s), match_strength(s, text)), s) for s in self._schools]
        best = max((score for score, _ in scored), default=0)
        exact = [s for s in self._schools if normalize_name(s) == normalize_name(text)]
        if exact:
            return exact[0]
        matches = [s for score, s in scored if score == best and score >= 2]
        # "Miami (OH) RedHawks" starts with both "Miami" and "Miami (OH)": the longer school name is meant
        longest = max((len(normalize_name(s)) for s in matches), default=0)
        if len([s for s in matches if len(normalize_name(s)) == longest]) == 1:
            matches = [s for s in matches if len(normalize_name(s)) == longest]
        if len(matches) != 1:
            raise LookupError_(f"'{text}' doesn't name exactly one FBS team"
                               + (f" (could be: {', '.join(matches[:5])})" if matches else "") + ".")
        return matches[0]

    def team_games(self, school: str) -> list[dict]:
        if school not in self._games:
            self._games[school] = self.cfbd.get("/games", year=self.season, team=school, seasonType="regular",
                                                use_cache=False)
        return self._games[school]

    def game_in_week(self, school: str, week: int) -> dict:
        for game in self.team_games(school):
            if game.get("week") == week:
                if not game.get("completed"):
                    raise LookupError_(f"{school}'s week {week} game hasn't been played yet.")
                return game
        raise LookupError_(f"{school} has no game in week {week} this season.")

    @staticmethod
    def _heading(game: dict) -> str:
        return (f"Week {game.get('week')}: {game.get('awayTeam')} {game.get('awayPoints')} at "
                f"{game.get('homeTeam')} {game.get('homePoints')}")

    # --- lookups ---

    def team_drives(self, team: str, week: int) -> str:
        school = self.school(team)
        game = self.game_in_week(school, int(week))
        drives = [d for d in self.cfbd.get("/drives", year=self.season, week=int(week), team=school,
                                           seasonType="regular") if d.get("gameId") == game.get("id")]
        lines = [self._heading(game), "Offense | Q | Start (yds to goal) | End (yds to goal) | Plays | Yards | Time | Result | Score after (offense-defense)"]
        for d in sorted(drives, key=lambda d: d.get("driveNumber") or 0):
            e = d.get("elapsed") or {}
            lines.append(
                f"{d.get('offense')} | Q{d.get('startPeriod')} | {d.get('startYardsToGoal')} | {d.get('endYardsToGoal')} | "
                f"{d.get('plays')} | {d.get('yards')} | {e.get('minutes', 0)}:{(e.get('seconds') or 0):02d} | "
                f"{d.get('driveResult')} | {d.get('endOffenseScore')}-{d.get('endDefenseScore')}"
            )
        return "\n".join(lines)

    def team_plays(self, team: str, week: int, offense_only: bool = True) -> str:
        school = self.school(team)
        game = self.game_in_week(school, int(week))
        plays = [p for p in self.cfbd.get("/plays", year=self.season, week=int(week), team=school,
                                          seasonType="regular") if p.get("gameId") == game.get("id")]
        if offense_only:
            plays = [p for p in plays if p.get("offense") == school]
        lines = [self._heading(game) + (f" ({school} on offense)" if offense_only else ""),
                 "Q clock | offense | down&dist | yds to goal | play type | yards | EPA | description"]
        for p in sorted(plays, key=lambda p: (p.get("driveNumber") or 0, p.get("playNumber") or 0)):
            clock = p.get("clock") or {}
            ppa = p.get("ppa")
            lines.append(
                f"Q{p.get('period')} {clock.get('minutes', 0)}:{(clock.get('seconds') or 0):02d} | {p.get('offense')} | "
                f"{p.get('down')}&{p.get('distance')} | {p.get('yardsToGoal')} | {p.get('playType')} | "
                f"{p.get('yardsGained')} | {'' if ppa is None else f'{ppa:.2f}'} | {(p.get('playText') or '')[:90]}"
            )
        return "\n".join(lines)

    def game_advanced_stats(self, team: str) -> str:
        school = self.school(team)
        rows = self.cfbd.get("/stats/game/advanced", year=self.season, team=school, excludeGarbageTime="true",
                             seasonType="regular", use_cache=False)
        lines = [f"{school} advanced stats by game (garbage time excluded). Offense / defense allowed."]
        for r in sorted(rows, key=lambda r: r.get("week") or 0):
            o, d = r.get("offense") or {}, r.get("defense") or {}

            def f(side: dict, path: str, pct: bool = False) -> str:
                value: Any = side
                for part in path.split("."):
                    value = value.get(part) if isinstance(value, dict) else None
                return "n/a" if value is None else (f"{value * 100:.0f}%" if pct else f"{value:.2f}")
            lines.append(
                f"Wk {r.get('week')} vs {r.get('opponent')}: plays {o.get('plays')}/{d.get('plays')}; "
                f"EPA/play {f(o, 'ppa')}/{f(d, 'ppa')}; success {f(o, 'successRate', True)}/{f(d, 'successRate', True)}; "
                f"explosiveness {f(o, 'explosiveness')}/{f(d, 'explosiveness')}; "
                f"rush EPA {f(o, 'rushingPlays.ppa')}/{f(d, 'rushingPlays.ppa')}; pass EPA {f(o, 'passingPlays.ppa')}/{f(d, 'passingPlays.ppa')}; "
                f"standard-downs success {f(o, 'standardDowns.successRate', True)}/{f(d, 'standardDowns.successRate', True)}; "
                f"passing-downs success {f(o, 'passingDowns.successRate', True)}/{f(d, 'passingDowns.successRate', True)}; "
                f"line yards {f(o, 'lineYards')}/{f(d, 'lineYards')}"
            )
        return "\n".join(lines)

    def game_havoc(self, team: str) -> str:
        school = self.school(team)
        rows = self.cfbd.get("/stats/game/havoc", year=self.season, team=school, seasonType="regular", use_cache=False)
        lines = [f"{school} havoc by game: made by defense (front seven / DBs), allowed by offense."]
        for r in sorted(rows, key=lambda r: r.get("week") or 0):
            d, o = r.get("defense") or {}, r.get("offense") or {}
            pct = lambda v: "n/a" if v is None else f"{v * 100:.1f}%"
            lines.append(f"Wk {r.get('week')} vs {r.get('opponent')}: made {pct(d.get('havocRate'))} "
                         f"({pct(d.get('frontSevenHavocRate'))} / {pct(d.get('dbHavocRate'))}), "
                         f"allowed {pct(o.get('havocRate'))}")
        return "\n".join(lines)

    def _split(self, path: str, team: str, group: str, label: str) -> str:
        school = self.school(team)
        rows = self.cfbd.get(path, year=self.season, team=school, seasonType="regular", use_cache=False)
        if not rows:
            return f"No {label} data for {school}."
        row = rows[0]
        lines = [f"{school} {label} this season."]
        for side in ("offense", "defense"):
            splits = (row.get(side) or {}).get(group) or {}
            lines.append(f"{side.title()}:")
            for name, s in splits.items():
                parts = [f"{k} {v}" for k, v in s.items() if not isinstance(v, (dict, list)) and v is not None]
                lines.append(f"  {name}: " + ", ".join(parts))
        return "\n".join(lines)

    def passing_by_location(self, team: str) -> str:
        return self._split("/passing/teams/season", team, "locations", "passing by field location")

    def rushing_by_direction(self, team: str) -> str:
        return self._split("/rushing/teams/season", team, "directions", "rushing by direction")

    def game_box_score(self, team: str, week: int) -> str:
        school = self.school(team)
        game = self.game_in_week(school, int(week))
        rows = self.cfbd.get("/games/teams", year=self.season, week=int(week), team=school, seasonType="regular")
        lines = [self._heading(game)]
        for row in rows:
            if row.get("id") != game.get("id"):
                continue
            for side in row.get("teams", []):
                stats = ", ".join(f"{s.get('category')} {s.get('stat')}" for s in side.get("stats", []))
                lines.append(f"{side.get('team')}: {stats}")
        return "\n".join(lines)

    def player_season_stats(self, team: str, category: str = "") -> str:
        school = self.school(team)
        params: dict[str, Any] = {"year": self.season, "team": school, "seasonType": "regular", "use_cache": False}
        if category:
            params["category"] = category
        rows = self.cfbd.get("/stats/player/season", **params)
        players: dict[tuple[str, str], list[str]] = {}
        for r in rows:
            players.setdefault((r.get("player", "?"), r.get("category", "")), []).append(f"{r.get('statType')} {r.get('stat')}")
        lines = [f"{school} player stats this season" + (f" ({category})" if category else "") + ":"]
        lines += [f"{name} [{cat}]: " + ", ".join(stats) for (name, cat), stats in sorted(players.items(), key=lambda x: (x[0][1], x[0][0]))]
        return "\n".join(lines)

    def player_usage(self, team: str) -> str:
        school = self.school(team)
        rows = self.cfbd.get("/player/usage", year=self.season, team=school, excludeGarbageTime="true", use_cache=False)
        rows = sorted(rows, key=lambda r: -((r.get("usage") or {}).get("overall") or 0))
        lines = [f"{school} player usage (share of plays, garbage time excluded):"]
        for r in rows:
            u = r.get("usage") or {}
            pct = lambda v: "n/a" if v is None else f"{v * 100:.1f}%"
            lines.append(f"{r.get('name')} ({r.get('position')}): overall {pct(u.get('overall'))}, pass {pct(u.get('pass'))}, "
                         f"rush {pct(u.get('rush'))}, 3rd down {pct(u.get('thirdDown'))}, passing downs {pct(u.get('passingDowns'))}")
        return "\n".join(lines)


class Server:
    """Minimal MCP server over stdio (newline-delimited JSON-RPC 2.0)."""

    def __init__(self, tool: CFBDTool, cap: int, log_path: Optional[Path]):
        self.tool = tool
        self.cap = cap
        self.used = 0
        self.log_path = log_path

    def _log(self, entry: dict) -> None:
        if not self.log_path:
            return
        try:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.log_path, "a") as f:
                f.write(json.dumps({"time": datetime.now(timezone.utc).isoformat(), **entry}) + "\n")
        except OSError:
            pass

    def call(self, name: str, arguments: dict) -> tuple[str, bool]:
        """Run one lookup. Returns (text, is_error)."""
        handlers: dict[str, Callable[..., str]] = {t["name"]: getattr(self.tool, t["name"]) for t in TOOLS}
        if name not in handlers:
            return f"Unknown lookup '{name}'.", True
        if self.used >= self.cap:
            self._log({"tool": name, "arguments": arguments, "refused": "limit reached"})
            return f"Lookup limit reached ({self.cap} per analysis). Continue with what you have and web research.", True
        self.used += 1
        before = self.tool.cfbd.calls_made
        try:
            text = handlers[name](**arguments)
            error = False
        except LookupError_ as e:
            text, error = str(e), True
        except CFBDError as e:
            text, error = f"CollegeFootballData.com could not answer: {e}", True
        except TypeError as e:
            text, error = f"Bad arguments for {name}: {e}", True
        if len(text) > MAX_ANSWER_CHARS:
            text = text[:MAX_ANSWER_CHARS] + "\n... (cut off; ask for something narrower)"
        self._log({"tool": name, "arguments": arguments, "error": error, "chars": len(text),
                   "api_calls": self.tool.cfbd.calls_made - before, "lookup_number": self.used})
        return text, error

    def handle(self, message: dict) -> Optional[dict]:
        method, msg_id = message.get("method"), message.get("id")
        if msg_id is None:
            return None   # a notification (e.g. notifications/initialized): no reply
        if method == "initialize":
            version = (message.get("params") or {}).get("protocolVersion", "2025-06-18")
            result: Any = {"protocolVersion": version, "capabilities": {"tools": {}},
                           "serverInfo": {"name": SERVER_NAME, "version": "1.0"}}
        elif method == "tools/list":
            result = {"tools": TOOLS}
        elif method == "tools/call":
            params = message.get("params") or {}
            text, is_error = self.call(params.get("name", ""), params.get("arguments") or {})
            result = {"content": [{"type": "text", "text": text}], "isError": is_error}
        elif method == "ping":
            result = {}
        else:
            return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": -32601, "message": f"Method not found: {method}"}}
        return {"jsonrpc": "2.0", "id": msg_id, "result": result}

    def serve(self, stdin=sys.stdin, stdout=sys.stdout) -> None:
        for line in stdin:
            line = line.strip()
            if not line:
                continue
            try:
                message = json.loads(line)
            except ValueError:
                continue
            reply = self.handle(message)
            if reply is not None:
                stdout.write(json.dumps(reply) + "\n")
                stdout.flush()


def mcp_config(season: int, cap: int, log_path: Path) -> dict:
    """The --mcp-config JSON that starts this server for one deep dive."""
    return {"mcpServers": {SERVER_NAME: {
        "type": "stdio",
        "command": sys.executable,
        "args": [str(Path(__file__).resolve()), "--season", str(season), "--cap", str(cap), "--log", str(log_path)],
    }}}


def main() -> None:
    parser = argparse.ArgumentParser(description="CFBD lookup tool (MCP server) for Self-Improving deep dives.")
    parser.add_argument("--season", type=int, required=True)
    parser.add_argument("--cap", type=int, default=DEFAULT_CAP)
    parser.add_argument("--log", default="")
    args = parser.parse_args()

    from scripts.weekly_job import load_env_file   # the key comes from .env, never from the model
    load_env_file()
    tool = CFBDTool(CFBDClient(cache_dir=SI_CFBD_CACHE_DIR), args.season)
    Server(tool, args.cap, Path(args.log) if args.log else None).serve()


if __name__ == "__main__":
    main()
