"""
Reading and storing what only the Self-Improving deep dives produce.

  - MARKET_READ block (once per game): the score the market implies, how the
    line moved, and the likeliest reason.
  - PATTERN_CHECK line (on each pick): which lesson the pick resembles and
    why this case differs.
  - EST_WIN_PROB line (on each pick, from prompt si-deep-dive-b8a98059 on): the
    estimated chance the bet wins and its EV, which sets its size on the ladder.
  - Per-game run details: which data pack and lessons version it saw, and
    how many CFBD lookups it made.
  - OWN_SPREAD and OWN_TOTAL (in the FAIR_LINE block, from Week 9, 2026 on):
    the analyst's own numbers before blending toward the market, so the
    blend can be judged against the close.

These go in two side tables in the Self-Improving database only
(si_game_extras, si_pick_extras), so the shared picks and games tables, and
the Control's database, are untouched. Rows are written once, like picks.
"""

import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from src.arms import SELF_IMPROVING
from src.team_names import pick_side


@dataclass
class MarketRead:
    implied_score: str = ""
    movement: str = ""
    likely_reason: str = ""


def parse_market_read(text: str) -> Optional[MarketRead]:
    """The MARKET_READ ... END_MARKET_READ block, or None if there isn't one."""
    block = re.search(r"^\s*\**MARKET_READ\**\s*$(.*?)(?:^\s*\**END_MARKET_READ\**\s*$|\Z)",
                      text, flags=re.MULTILINE | re.DOTALL)
    if not block:
        return None

    def field(name: str) -> str:
        match = re.search(rf"^\s*\**{name}\**:\s*(.+?)\s*$", block.group(1), flags=re.MULTILINE)
        return match.group(1).strip() if match else ""

    read = MarketRead(field("IMPLIED_SCORE"), field("MOVEMENT"), field("LIKELY_REASON"))
    return read if (read.implied_score or read.movement or read.likely_reason) else None


def parse_pick_lines(text: str, field: str) -> dict[tuple[str, str], str]:
    """
    One field's text (e.g. PATTERN_CHECK, EST_WIN_PROB) for each pick block, keyed by
    (BET_TYPE lowercased, SELECTION). The field may run on to the next field.
    """
    found: dict[tuple[str, str], str] = {}
    for block in re.split(r"\n---\s*\n", text):
        if not re.search(r"^SELECTION:", block, re.MULTILINE):
            continue
        bet = re.search(r"^BET_TYPE:\s*(.+?)\s*$", block, re.MULTILINE)
        selection = re.search(r"^SELECTION:\s*(.+?)\s*$", block, re.MULTILINE)
        value = re.search(rf"^{field}:\s*(.+?)(?=\n[A-Z_]+:|\Z)", block, re.MULTILINE | re.DOTALL)
        if bet and selection and value:
            found[(bet.group(1).lower(), selection.group(1))] = " ".join(value.group(1).split())
    return found


def parse_own_numbers(text: str, home_team: str, away_team: str) -> tuple[Optional[float], Optional[float]]:
    """
    The analyst's own spread (turned to the home team's side) and total before
    blending, from OWN_SPREAD / OWN_TOTAL in the FAIR_LINE block. None where a
    line is missing or unreadable.
    """
    block = re.search(r"^\s*\**FAIR_LINE\**\s*$(.*?)(?:^\s*\**END_FAIR_LINE\**\s*$|\Z)", text,
                      flags=re.MULTILINE | re.DOTALL)
    if not block:
        return None, None

    def field(name: str) -> str:
        match = re.search(rf"^\s*{name}:\s*(.+?)\s*$", block.group(1), flags=re.MULTILINE)
        return re.sub(r"[−–]\s*(?=\d)", "-", match.group(1)).strip().strip("*").strip() if match else ""

    spread = None
    match = re.match(r"^(.*?)\s*(?:([+-]?\d+(?:\.\d+)?)|(pk|pick'?em|even))$", field("OWN_SPREAD"), flags=re.IGNORECASE)
    if match:
        if match.group(3):
            spread = 0.0
        else:
            side = pick_side(match.group(1), home_team, away_team) if match.group(1) else None
            number = float(match.group(2))
            spread = 0.0 if number == 0 else (number if side == "home" else -number if side == "away" else None)
    total = None
    match = re.search(r"\d+(?:\.\d+)?", field("OWN_TOTAL"))
    if match and float(match.group(0)) > 0:
        total = float(match.group(0))
    return spread, total


def parse_pattern_checks(text: str) -> dict[tuple[str, str], str]:
    """PATTERN_CHECK text for each pick block, keyed by (BET_TYPE lowercased, SELECTION)."""
    return parse_pick_lines(text, "PATTERN_CHECK")


SCHEMA = """
CREATE TABLE IF NOT EXISTS si_game_extras (
    game_id TEXT NOT NULL,
    season INTEGER NOT NULL,
    week INTEGER NOT NULL,
    pull_timing TEXT NOT NULL,
    market_implied_score TEXT,
    market_movement TEXT,
    market_likely_reason TEXT,
    data_pack_path TEXT,
    lessons_version TEXT,
    cfbd_lookups INTEGER,
    recorded_at TEXT,
    PRIMARY KEY (game_id, season, pull_timing)
);
CREATE TABLE IF NOT EXISTS si_pick_extras (
    pick_id TEXT PRIMARY KEY,
    pattern_check TEXT,
    lessons_version TEXT,
    est_win_prob TEXT
);
"""
# Columns added after the tables were first made: (table, column, type)
ADDED_COLUMNS = [("si_pick_extras", "est_win_prob", "TEXT"),
                 ("si_game_extras", "own_home_spread", "REAL"), ("si_game_extras", "own_total", "REAL")]


def _connect(db_path: Path | None) -> sqlite3.Connection:
    path = db_path or SELF_IMPROVING.db_path
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    for table, column, kind in ADDED_COLUMNS:
        if column not in {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")
    return conn


def save_game_extras(
    game_id: str, season: int, week: int, pull_timing: str, market: Optional[MarketRead],
    data_pack_path: str, lessons_version: str, cfbd_lookups: int, recorded_at: str,
    db_path: Path | None = None, own_home_spread: Optional[float] = None, own_total: Optional[float] = None,
) -> None:
    """Record one analyzed game's extras (written once; a repeat is ignored)."""
    market = market or MarketRead()
    with _connect(db_path) as conn:
        conn.execute(
            "INSERT OR IGNORE INTO si_game_extras (game_id, season, week, pull_timing, market_implied_score, "
            "market_movement, market_likely_reason, data_pack_path, lessons_version, cfbd_lookups, recorded_at, "
            "own_home_spread, own_total) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (game_id, season, week, pull_timing, market.implied_score, market.movement, market.likely_reason,
             data_pack_path, lessons_version, cfbd_lookups, recorded_at, own_home_spread, own_total),
        )


def save_pick_extras(pick_id: str, pattern_check: str, lessons_version: str, db_path: Path | None = None,
                     est_win_prob: str = "") -> None:
    with _connect(db_path) as conn:
        conn.execute("INSERT OR IGNORE INTO si_pick_extras (pick_id, pattern_check, lessons_version, est_win_prob) "
                     "VALUES (?,?,?,?)", (pick_id, pattern_check, lessons_version, est_win_prob))


def get_game_extras(season: int, week: int | None = None, db_path: Path | None = None) -> list[dict]:
    with _connect(db_path) as conn:
        query, args = "SELECT * FROM si_game_extras WHERE season = ?", [season]
        if week is not None:
            query, args = query + " AND week = ?", args + [week]
        return [dict(row) for row in conn.execute(query, args)]


def get_pick_extras(db_path: Path | None = None) -> dict[str, dict]:
    with _connect(db_path) as conn:
        return {row["pick_id"]: dict(row) for row in conn.execute("SELECT * FROM si_pick_extras")}
