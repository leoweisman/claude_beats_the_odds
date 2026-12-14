"""
Postseason (bowls and the College Football Playoff), from the 2026 postseason (the operator's design, Dec 11-13, 2026).

- Every postseason game gets a category from ESPN's schedule: 'cfp' when ESPN's name for it includes "College
  Football Playoff" (this wins: a quarterfinal played as the Rose Bowl is CFP, not a bowl), else 'bowl'.
  Regular-season games are 'championship' (a conference championship), 'army_navy' or 'regular'.
- What a postseason run analyzes (both the Self-Improving arm and the Option B test; the Control is paused):
  every bowl that kicks off within the next 96 hours (4 days, as Tuesday night was to Saturday), and every CFP
  game from its round's run date on (the operator's schedule: first round by hand on Dec 13, quarterfinals the
  night of Dec 20, semifinals Jan 2, title game Jan 16), once both teams are on the odds board. A game is
  analyzed once per arm; one starting within 2 hours is left alone.
- The deep dive gets a short game-type note, and records a few facts for later study (head-coach change,
  announced opt-outs and portal departures, days since each team's last game), stored in the arm's
  `postseason_facts` table. The lessons stay frozen at the regular season's last set (Week 15).

ESPN's postseason schedule is read once per run and saved in data/postseason/ so the categories can be worked
out again later.
"""

import json
import logging
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Optional

from src.config_loader import PROJECT_ROOT
from src.game_filter import EASTERN, team_matches

logger = logging.getLogger(__name__)

POSTSEASON_DIR = PROJECT_ROOT / "data" / "postseason"
HORIZON = timedelta(hours=96)          # bowls: analyzed once they are within 4 days of kickoff
MIN_LEAD = timedelta(hours=2)          # never start a deep dive this close to kickoff
# The CFP rounds' run dates (Eastern): a round's games are analyzed from that night on, once both teams are set
CFP_RUN_DATES = {
    "first round": date(2026, 12, 13),
    "quarterfinal": date(2026, 12, 20),
    "semifinal": date(2027, 1, 2),
    "national championship": date(2027, 1, 16),
}
CFP_MAX_ATTEMPTS = 3                   # a CFP deferral's re-run may be moved twice (the operator's choice)


# ---------------------------------------------------------------------------
# Categories
# ---------------------------------------------------------------------------

def category_of(notes: Iterable[str], game_type: str = "", home: str = "", away: str = "") -> str:
    """'cfp', 'bowl', 'championship', 'army_navy' or 'regular', from ESPN's notes and game type."""
    text = " ".join(notes or []).lower()
    kind = (game_type or "").lower()
    if "college football playoff" in text:
        return "cfp"
    if "bowl" in text or "bowl" in kind:
        return "bowl"
    if "championship" in text or "conference championship" in kind:
        return "championship"
    names = {home.split(" ")[0], away.split(" ")[0]}
    if names == {"Army", "Navy"}:
        return "army_navy"
    return "regular"


def cfp_round(notes: Iterable[str]) -> str:
    """'first round', 'quarterfinal', 'semifinal', 'national championship' or '' for a CFP game's ESPN notes."""
    text = " ".join(notes or []).lower()
    for name in ("first round", "quarterfinal", "semifinal", "national championship"):
        if name in text:
            return name
    return ""


@dataclass
class PostseasonGame:
    """One odds-board game matched to ESPN's postseason schedule."""

    game_id: str
    category: str
    name: str = ""                     # ESPN's name for it, e.g. "Valero Alamo Bowl"
    cfp_round: str = ""
    kickoff: Optional[datetime] = None
    neutral_site: Optional[bool] = None


def match_postseason(games: list[dict[str, Any]], espn_games: list[dict[str, Any]]) -> dict[str, PostseasonGame]:
    """Each odds-board game that is a bowl or CFP game on ESPN's schedule (both teams, kickoff within a day)."""
    out: dict[str, PostseasonGame] = {}
    for g in games:
        home, away = g.get("home_team", ""), g.get("away_team", "")
        try:
            kickoff = datetime.fromisoformat(str(g.get("commence_time", "")).replace("Z", "+00:00"))
        except ValueError:
            continue
        for e in espn_games:
            if not isinstance(e.get("kickoff"), datetime) or abs(e["kickoff"] - kickoff) > timedelta(days=1):
                continue
            same = ((team_matches(e["home"], home) and team_matches(e["away"], away))
                    or (team_matches(e["home"], away) and team_matches(e["away"], home)))
            if not same:
                continue
            cat = category_of(e.get("notes", []), e.get("game_type", ""), home, away)
            if cat in ("cfp", "bowl"):
                notes = e.get("notes", [])
                out[g.get("id")] = PostseasonGame(g.get("id"), cat, notes[0] if notes else "", cfp_round(notes)
                                                  if cat == "cfp" else "", kickoff, e.get("neutral_site"))
            break
    return out


# ---------------------------------------------------------------------------
# ESPN's postseason schedule (read once per run, saved for later)
# ---------------------------------------------------------------------------

def postseason_schedule(now: datetime, days: int = 45, fetch_day=None, save_dir: Path | None = None) -> list[dict[str, Any]]:
    """
    ESPN's FBS games from today through `days` ahead (the postseason), each with its notes and game type.
    Saved to data/postseason/<season-ish>_schedule_<date>.json. Raises if ESPN can't be read.
    """
    if fetch_day is None:
        from src.schedule_check import fetch_espn_day_kept as fetch_day
    start = now.astimezone(EASTERN).date()
    games: list[dict[str, Any]] = []
    for i in range(days + 1):
        games += fetch_day(start + timedelta(days=i))
    if save_dir is not False:
        folder = save_dir or POSTSEASON_DIR
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"espn_schedule_{start:%Y%m%d}.json").write_text(json.dumps(games, default=str, indent=1))
    return games


# ---------------------------------------------------------------------------
# What a run analyzes
# ---------------------------------------------------------------------------

@dataclass
class Selection:
    games: list[dict[str, Any]] = field(default_factory=list)          # odds-board games to analyze, kickoff order
    info: dict[str, PostseasonGame] = field(default_factory=dict)      # by game id (every matched game)
    waiting: list[str] = field(default_factory=list)                   # notes: games left for a later run, and why


def select_games(board: list[dict[str, Any]], espn_games: list[dict[str, Any]], now: datetime,
                 analyzed: set[str], horizon: timedelta = HORIZON, cfp_dates: dict[str, date] | None = None,
                 include_cfp_now: bool = False) -> Selection:
    """
    The postseason games a run should analyze now: bowls kicking off within `horizon`, CFP games whose round's
    run date has come (or all set CFP games with include_cfp_now), none analyzed yet by this arm, none within
    MIN_LEAD of kickoff.
    """
    cfp_dates = cfp_dates or CFP_RUN_DATES
    info = match_postseason(board, espn_games)
    sel = Selection(info=info)
    today = now.astimezone(EASTERN).date()
    for g in sorted(board, key=lambda x: x.get("commence_time", "")):
        p = info.get(g.get("id"))
        if p is None or p.kickoff is None or g.get("id") in analyzed:
            continue
        label = f"{g.get('away_team')} at {g.get('home_team')} ({p.name or p.category})"
        if p.kickoff - now < MIN_LEAD:
            if p.kickoff > now:
                sel.waiting.append(f"{label}: kicks off within {MIN_LEAD.seconds // 3600} hours, so it was left alone.")
            continue
        if p.category == "bowl":
            if p.kickoff - now <= horizon:
                sel.games.append(g)
        else:
            run_date = cfp_dates.get(p.cfp_round)
            if include_cfp_now or (run_date is not None and today >= run_date):
                sel.games.append(g)
            else:
                sel.waiting.append(f"{label}: CFP {p.cfp_round or 'game'}, analyzed from "
                                   f"{run_date:%a %b %-d}." if run_date else f"{label}: CFP game with no run date set.")
    return sel


# ---------------------------------------------------------------------------
# What the deep dive is told, and the facts it records
# ---------------------------------------------------------------------------

def game_type_note(p: PostseasonGame, kickoff: Optional[datetime], now: datetime) -> str:
    """The prompt's game-type note (the operator's approved wording, Dec 13, 2026)."""
    days = max(0.0, ((kickoff or now) - now).total_seconds() / 86400)
    lead = f"about {days:.0f} day{'s' if round(days) != 1 else ''} before kickoff"
    if p.category == "cfp":
        rnd = p.cfp_round.title() if p.cfp_round else "game"
        named = p.name.split(" at the ", 1)[1] if " at the " in p.name else ""      # e.g. "Rose Bowl Game ..."
        return (f"Game type: College Football Playoff, {rnd}" + (f", at the {named}" if named else "") + f". "
                f"This analysis runs {lead}.")
    return (f"Game type: non-playoff bowl" + (f" ({p.name})" if p.name else "") + f". This analysis runs {lead}. "
            "Rosters can change before bowls (opt-outs, transfer portal, coaching changes); confirm availability "
            "from current sources.")


FACTS_FIELDS = ("HEAD_COACH_CHANGE", "OPT_OUTS")


def parse_facts(text: str) -> dict[str, str]:
    """The POSTSEASON_FACTS block's fields from a write-up ({} if it has none)."""
    m = re.search(r"POSTSEASON_FACTS\s*\n(.*?)\n\s*END_POSTSEASON_FACTS", text or "", re.S)
    if not m:
        return {}
    out = {}
    for name in FACTS_FIELDS:
        f = re.search(rf"^\s*(?:[-*•]\s+)?\**{name}\**\s*:\s*(.+?)\s*$", m.group(1), re.M)
        if f:
            out[name.lower()] = f.group(1).strip()
    return out


def layoff_days(team_last_game: dict[str, datetime], team: str, kickoff: Optional[datetime]) -> Optional[int]:
    last = team_last_game.get(team)
    return None if last is None or kickoff is None else max(0, (kickoff - last).days)


CREATE_FACTS = """
CREATE TABLE IF NOT EXISTS postseason_facts (
    game_id TEXT, season INTEGER, week INTEGER, pull_timing TEXT, category TEXT, game_name TEXT, cfp_round TEXT,
    home_team TEXT, away_team TEXT, head_coach_change TEXT, opt_outs TEXT,
    home_layoff_days INTEGER, away_layoff_days INTEGER, recorded_at TEXT,
    PRIMARY KEY (game_id, pull_timing)
)"""


def save_facts(row: dict[str, Any], db_path: Path) -> None:
    """Record one game's postseason facts (written once per run, like the game record)."""
    with sqlite3.connect(db_path) as conn:
        conn.execute(CREATE_FACTS)
        conn.execute(f"INSERT OR IGNORE INTO postseason_facts ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
                     list(row.values()))


def get_facts(db_path: Path, season: Optional[int] = None) -> list[dict[str, Any]]:
    if not Path(db_path).exists():
        return []
    with sqlite3.connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='postseason_facts'").fetchone():
            return []
        q = "SELECT * FROM postseason_facts" + (" WHERE season = ?" if season else "")
        return [dict(r) for r in conn.execute(q, (season,) if season else ())]


def postseason_label(now: datetime) -> str:
    """A postseason run's checkpoint and pull-timing label, e.g. 'pre_20261213T2300' (Eastern, to the minute)."""
    return "pre_" + now.astimezone(EASTERN).strftime("%Y%m%dT%H%M")


@dataclass
class PostseasonRun:
    """What a postseason run needs beyond the weekly job's settings (scripts/postseason_job.py builds it)."""

    label: str                                     # its checkpoint and pull timing, e.g. 'pre_20261213T2300'
    espn_games: list[dict[str, Any]]               # ESPN's schedule for the postseason (postseason_schedule)
    analyzed: set[str]                             # game ids this arm has already analyzed
    lessons_week: int = 15                         # the frozen lessons (the operator's choice, Dec 11, 2026)
    include_cfp_now: bool = False
    horizon: timedelta = HORIZON
    cfp_dates: dict[str, date] = field(default_factory=lambda: dict(CFP_RUN_DATES))

    def select(self, board: list[dict[str, Any]], now: datetime) -> Selection:
        return select_games(board, self.espn_games, now, self.analyzed, self.horizon, self.cfp_dates,
                            self.include_cfp_now)


def run_timing_text(kickoff: Optional[datetime], now: datetime) -> str:
    days = max(0.0, ((kickoff or now) - now).total_seconds() / 86400)
    return f"about {days:.0f} day{'s' if round(days) != 1 else ''} before kickoff"
