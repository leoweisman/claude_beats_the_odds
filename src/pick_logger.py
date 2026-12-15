"""
Pick logger for the CFB Betting Analysis Agent.

Dual storage system:
  - JSON files: one per week per sport, human-readable
  - SQLite database: queryable, used for performance analysis

All writes are append-only — picks are never overwritten or deleted.
Post-mortem fields (result, closing lines, CLV) are filled in later on
the database row; the JSON file stays as the original record of the pick.
"""

import json
import logging
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from src.exchange_fees import paid_odds_for
from src.config_loader import PROJECT_ROOT
from src.data_models import Pick

logger = logging.getLogger(__name__)

PICKS_DIR = PROJECT_ROOT / "data" / "picks"
DB_PATH = PROJECT_ROOT / "data" / "cfb_agent.db"

# SQL to create the picks table
CREATE_PICKS_TABLE = """
CREATE TABLE IF NOT EXISTS picks (
    pick_id TEXT PRIMARY KEY,
    game_id TEXT NOT NULL,
    sport TEXT NOT NULL,
    week INTEGER NOT NULL,
    season INTEGER NOT NULL,
    home_team TEXT NOT NULL,
    away_team TEXT NOT NULL,
    timestamp TEXT NOT NULL,
    pull_timing TEXT NOT NULL DEFAULT 'standard',
    bet_type TEXT NOT NULL,
    selection TEXT NOT NULL,
    odds INTEGER NOT NULL,
    bookmaker TEXT DEFAULT '',
    unit_size REAL NOT NULL,
    confidence TEXT NOT NULL,
    reasoning TEXT NOT NULL,
    key_factors TEXT NOT NULL DEFAULT '[]',
    data_sources TEXT NOT NULL DEFAULT '[]',
    model_version TEXT DEFAULT 'claude-opus-4-6',
    closing_odds INTEGER,
    result TEXT,
    pnl_units REAL
);
"""

# Columns added after the table was first created. Databases made before
# these existed get them added automatically (existing rows are left blank).
# Format: column name -> SQL type.
ADDED_COLUMNS = {
    "commence_time": "TEXT",
    "selection_side": "TEXT",
    "line": "REAL",
    "bookmaker_key": "TEXT DEFAULT ''",
    "closing_line": "REAL",
    "clv_same_book": "REAL",
    "consensus_closing_line": "REAL",
    "consensus_closing_odds": "REAL",
    "clv_consensus": "REAL",
    "closing_snapshot_time": "TEXT",
    "home_score": "INTEGER",
    "away_score": "INTEGER",
    "graded_at": "TEXT",
    "scan_flagged": "INTEGER",
    "closing_price_at_line": "INTEGER",
    "clv_pct_same_book": "REAL",
    "consensus_price_at_line": "REAL",
    "clv_pct_consensus": "REAL",
    "clv_pct_books": "INTEGER",
    "clv_pct_checked_at": "TEXT",
    "play_to_odds": "INTEGER",
    "effort_level": "TEXT",
    "claude_code_version": "TEXT",
    "pinnacle_price_at_line": "INTEGER",
    "pinnacle_other_price": "INTEGER",
    "pinnacle_fair_probability": "REAL",
    "clv_pct_pinnacle": "REAL",
    "clv_pct_pinnacle_plain": "REAL",
    "pinnacle_checked_at": "TEXT",
}

# Index for common queries
CREATE_INDEXES = """
CREATE INDEX IF NOT EXISTS idx_picks_sport_season_week
    ON picks(sport, season, week);
CREATE INDEX IF NOT EXISTS idx_picks_result
    ON picks(result);
"""

# Columns stored as JSON text rather than plain values
JSON_COLUMNS = ("key_factors", "data_sources")


def _get_db_connection(db_path: Path | None = None) -> sqlite3.Connection:
    """
    Get a SQLite connection, creating the database and tables if needed.

    Args:
        db_path: Optional override for database path.

    Returns:
        sqlite3.Connection with row_factory set.
    """
    path = db_path or DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.execute(CREATE_PICKS_TABLE)
    _add_missing_columns(conn)
    conn.executescript(CREATE_INDEXES)
    conn.commit()
    return conn


def _add_missing_columns(conn: sqlite3.Connection) -> None:
    """Add any columns from ADDED_COLUMNS that this database doesn't have yet."""
    existing = {row["name"] for row in conn.execute("PRAGMA table_info(picks)")}
    for column, sql_type in ADDED_COLUMNS.items():
        if column not in existing:
            conn.execute(f"ALTER TABLE picks ADD COLUMN {column} {sql_type}")
            logger.info("Database upgraded: added column picks.%s", column)


def log_pick(
    pick: Pick,
    db_path: Path | None = None,
    picks_dir: Path | None = None,
    allow_duplicate: bool = False,
) -> bool:
    """
    Log a single pick to both JSON and SQLite.

    A pick is skipped as a duplicate if one is already logged for the same
    game, bet type, and pull timing. This makes it safe to re-run a job
    that failed halfway, while still allowing a later on-demand pick on a
    game the weekly run already covered (its pull timing differs).

    Args:
        pick: The Pick to log.
        db_path: Optional override for database path.
        picks_dir: Optional override for the JSON pick log directory.
        allow_duplicate: If True, log the pick even if it looks like a duplicate.

    Returns:
        True if the pick was logged, False if it was skipped as a duplicate.
    """
    if not allow_duplicate:
        existing = find_duplicate(pick, db_path)
        if existing is not None:
            logger.warning(
                "Skipped duplicate pick: %s %s on %s vs %s is already logged as '%s' (%s).",
                pick.pull_timing,
                pick.bet_type,
                pick.away_team,
                pick.home_team,
                existing["selection"],
                existing["pick_id"],
            )
            return False

    _log_pick_json(pick, picks_dir)
    _log_pick_sqlite(pick, db_path)
    logger.info(
        "Logged pick: %s (%s, week %d, %s)",
        pick.selection,
        pick.sport,
        pick.week,
        pick.confidence,
    )
    return True


def log_picks(
    picks: list[Pick],
    db_path: Path | None = None,
    picks_dir: Path | None = None,
) -> list[Pick]:
    """
    Log multiple picks.

    Args:
        picks: List of Pick objects.
        db_path: Optional override for database path.
        picks_dir: Optional override for the JSON pick log directory.

    Returns:
        The picks that were actually logged (duplicates are left out).
    """
    logged = [pick for pick in picks if log_pick(pick, db_path, picks_dir)]
    logger.info(
        "Logged %d of %d picks (%d skipped as duplicates).",
        len(logged),
        len(picks),
        len(picks) - len(logged),
    )
    return logged


def find_duplicate(pick: Pick, db_path: Path | None = None) -> Optional[sqlite3.Row]:
    """
    Look for an already-logged pick on the same game, bet type, and pull timing.

    Args:
        pick: The pick about to be logged.
        db_path: Optional override for database path.

    Returns:
        The existing database row, or None if there isn't one.
    """
    conn = _get_db_connection(db_path)
    try:
        return conn.execute(
            """
            SELECT pick_id, selection FROM picks
            WHERE sport = ? AND season = ? AND game_id = ?
              AND bet_type = ? AND pull_timing = ?
            LIMIT 1
            """,
            (pick.sport, pick.season, pick.game_id, pick.bet_type, pick.pull_timing),
        ).fetchone()
    finally:
        conn.close()


def _session_file(sport: str, week: int, season: int, picks_dir: Path | None) -> Path:
    """Path of the file holding a week's passes and rejected picks."""
    return (picks_dir or PICKS_DIR) / f"{sport}_week_{week}_{season}_sessions.json"


def log_session(
    sport: str,
    week: int,
    season: int,
    passes: list[dict],
    rejected: list[str],
    picks_dir: Path | None = None,
    notes: list[str] | None = None,
    sections: list[tuple[str, list[str]]] | None = None,
    games: list[dict] | None = None,
    deferrals: list[dict] | None = None,
    stage: str = "main",
) -> Path:
    """
    Record an analysis session's passes and rejected picks.

    Picks go to the database; this keeps the rest of the session's outcome
    so the picks email can show what was passed on and — importantly —
    any pick that was rejected and why, instead of it vanishing silently.

    Each call appends one session to data/picks/{sport}_week_{week}_{season}_sessions.json.
    Call it once per session, after the final parse.

    Args:
        sport: Sport alias.
        week: Week number.
        season: Season year.
        passes: Pass dicts from the parser ('game', 'bet_type', 'reason').
        rejected: Error messages from the parser, one per rejected pick.
        picks_dir: Optional override for the pick log directory.
        notes: Short run notes for the top of the email (e.g. how fresh
            the ratings are).
        sections: Extra email sections as (title, lines) pairs (e.g. the
            ranked-team schedule check).
        games: One dict per game that got a deep dive, with 'game',
            'game_id', 'scan_flagged', 'picks', and 'passes'. Kept so reports
            can compare scan-flagged games with the rest.
        deferrals: Decisions the Tuesday run put off to Thursday.
        stage: 'main' (the weekly/Tuesday run or an interactive session) or
            'followup' (the Thursday look at deferred decisions).

    Returns:
        Path of the sessions file.
    """
    filepath = _session_file(sport, week, season, picks_dir)
    filepath.parent.mkdir(parents=True, exist_ok=True)

    if filepath.exists():
        with open(filepath) as f:
            data = json.load(f)
    else:
        data = {"sport": sport, "week": week, "season": season, "sessions": []}

    data["sessions"].append(
        {
            "logged_at": datetime.now(timezone.utc).isoformat(),
            "passes": passes,
            "rejected": rejected,
            "notes": notes or [],
            "sections": [[title, lines] for title, lines in (sections or [])],
            "games": games or [],
            "deferrals": deferrals or [],
            "stage": stage,
        }
    )
    with open(filepath, "w") as f:
        json.dump(data, f, indent=2, default=str)

    logger.info(
        "Recorded session: %d pass(es), %d rejected pick(s) -> %s",
        len(passes),
        len(rejected),
        filepath,
    )
    return filepath


def get_latest_session(
    sport: str,
    week: int,
    season: int,
    picks_dir: Path | None = None,
    stage: Optional[str] = None,
) -> dict:
    """
    Load the most recent session's passes and rejected picks for a week.

    Args:
        stage: Only consider sessions of this stage ('main' or 'followup');
            None means the most recent of any kind. Sessions recorded before
            stages existed count as 'main'.

    Returns:
        Dict with 'passes', 'rejected', 'notes', 'sections', 'games' and
        'deferrals' lists and the 'stage' (lists empty if no session matches).
    """
    empty = {"passes": [], "rejected": [], "notes": [], "sections": [], "games": [],
             "deferrals": [], "stage": stage or "main"}
    filepath = _session_file(sport, week, season, picks_dir)
    if not filepath.exists():
        return empty

    with open(filepath) as f:
        sessions = json.load(f).get("sessions", [])
    if stage is not None:
        sessions = [s for s in sessions if s.get("stage", "main") == stage]
    if not sessions:
        return empty
    latest = sessions[-1]
    return {
        "passes": latest.get("passes", []),
        "rejected": latest.get("rejected", []),
        "notes": latest.get("notes", []),
        "sections": [(title, lines) for title, lines in latest.get("sections", [])],
        "games": latest.get("games", []),
        "deferrals": latest.get("deferrals", []),
        "stage": latest.get("stage", "main"),
    }


def has_session(sport: str, week: int, season: int, stage: str, picks_dir: Path | None = None) -> bool:
    """Has a session of this stage ('main' or 'followup') been recorded for the week?"""
    filepath = _session_file(sport, week, season, picks_dir)
    if not filepath.exists():
        return False
    with open(filepath) as f:
        return any(s.get("stage", "main") == stage for s in json.load(f).get("sessions", []))


def get_deep_dive_games(
    sport: str,
    season: int,
    week: int | None = None,
    picks_dir: Path | None = None,
) -> list[dict]:
    """
    List every game that got a deep dive in the weekly runs, across a season or one week.

    Uses the most recent main (weekly) session recorded for each week; the
    Thursday follow-up only re-looks at a few of those games, so it is skipped.

    Returns:
        Game dicts ('game', 'game_id', 'scan_flagged', 'picks', 'passes'),
        each with its 'week' added.
    """
    directory = picks_dir or PICKS_DIR
    games: list[dict] = []
    for filepath in sorted(directory.glob(f"{sport}_week_*_{season}_sessions.json")):
        with open(filepath) as f:
            data = json.load(f)
        if week is not None and data.get("week") != week:
            continue
        sessions = [s for s in data.get("sessions", []) if s.get("stage", "main") == "main"]
        if sessions:
            games += [dict(game, week=data.get("week")) for game in sessions[-1].get("games", [])]
    return games


def _log_pick_json(pick: Pick, picks_dir: Path | None = None) -> None:
    """
    Append a pick to the weekly JSON file.

    File format: data/picks/{sport}_week_{week}_{season}.json
    Each file contains a JSON object with a "picks" list.
    """
    directory = picks_dir or PICKS_DIR
    directory.mkdir(parents=True, exist_ok=True)
    filename = f"{pick.sport}_week_{pick.week}_{pick.season}.json"
    filepath = directory / filename

    # Load existing picks or start fresh
    if filepath.exists():
        with open(filepath) as f:
            data = json.load(f)
    else:
        data = {
            "sport": pick.sport,
            "week": pick.week,
            "season": pick.season,
            "picks": [],
        }

    # Append the new pick
    pick_dict = pick.model_dump(mode="json")
    data["picks"].append(pick_dict)
    data["last_updated"] = datetime.now(timezone.utc).isoformat()

    with open(filepath, "w") as f:
        json.dump(data, f, indent=2, default=str)

    logger.debug("Wrote pick to %s", filepath)


def _pick_to_row(pick: Pick) -> dict:
    """Convert a Pick into a dict of database column -> value."""
    row = pick.model_dump(mode="json")
    for column in JSON_COLUMNS:
        row[column] = json.dumps(row[column])
    return row


def _row_to_pick(row: sqlite3.Row) -> Pick:
    """Convert a database row back into a Pick."""
    data = {key: row[key] for key in row.keys() if key in Pick.model_fields}
    for column in JSON_COLUMNS:
        data[column] = json.loads(data[column])
    # Rows logged before bookmaker_key existed have NULL there
    if data.get("bookmaker_key") is None:
        data["bookmaker_key"] = ""
    pick = Pick(**data)
    pick.paid_odds = paid_odds_for(pick.bookmaker_key, pick.odds, pick.timestamp)
    return pick


def _log_pick_sqlite(pick: Pick, db_path: Path | None = None) -> None:
    """Insert a pick into the SQLite database."""
    row = _pick_to_row(pick)
    columns = ", ".join(row.keys())
    placeholders = ", ".join(f":{name}" for name in row.keys())

    conn = _get_db_connection(db_path)
    try:
        conn.execute(
            f"INSERT OR IGNORE INTO picks ({columns}) VALUES ({placeholders})",
            row,
        )
        conn.commit()
    finally:
        conn.close()


def get_picks(
    sport: Optional[str] = None,
    season: Optional[int] = None,
    week: Optional[int] = None,
    result: Optional[str] = None,
    db_path: Path | None = None,
) -> list[Pick]:
    """
    Query historical picks from the database.

    All parameters are optional filters. Passing None means "no filter"
    on that field.

    Args:
        sport: Filter by sport ('ncaaf', 'ncaab', 'ncaaw').
        season: Filter by season year.
        week: Filter by week number.
        result: Filter by result ('win', 'loss', 'push', or None for unscored).
        db_path: Optional override for database path.

    Returns:
        List of Pick objects matching the filters.
    """
    conn = _get_db_connection(db_path)
    try:
        query = "SELECT * FROM picks WHERE 1=1"
        params: list = []

        if sport is not None:
            query += " AND sport = ?"
            params.append(sport)
        if season is not None:
            query += " AND season = ?"
            params.append(season)
        if week is not None:
            query += " AND week = ?"
            params.append(week)
        if result is not None:
            query += " AND result = ?"
            params.append(result)

        query += " ORDER BY timestamp ASC"

        rows = conn.execute(query, params).fetchall()
        return [_row_to_pick(row) for row in rows]
    finally:
        conn.close()


# The only columns that may change after a pick is logged
POST_MORTEM_COLUMNS = {
    "result", "pnl_units", "home_score", "away_score", "graded_at",
    "closing_line", "closing_odds", "clv_same_book",
    "consensus_closing_line", "consensus_closing_odds", "clv_consensus",
    "closing_snapshot_time",
    "closing_price_at_line", "clv_pct_same_book", "consensus_price_at_line",
    "clv_pct_consensus", "clv_pct_books", "clv_pct_checked_at",
    "pinnacle_price_at_line", "pinnacle_other_price", "pinnacle_fair_probability",
    "clv_pct_pinnacle", "clv_pct_pinnacle_plain", "pinnacle_checked_at",
}


def update_pick_post_mortem(pick_id: str, db_path: Path | None = None, **fields) -> None:
    """
    Fill in a pick's post-mortem fields (result, score, closing lines, CLV).

    Only post-mortem columns can be changed — the pick itself (selection,
    odds, units, reasoning, timestamp) is never altered.

    Args:
        pick_id: The pick's UUID.
        db_path: Optional override for database path.
        **fields: Column name -> new value, e.g. result="win", pnl_units=0.9091.

    Raises:
        ValueError: If a field isn't a post-mortem column.
    """
    not_allowed = set(fields) - POST_MORTEM_COLUMNS
    if not_allowed:
        raise ValueError(f"Not post-mortem fields, so they can't be changed: {sorted(not_allowed)}")
    if not fields:
        return

    values = {
        name: value.isoformat() if isinstance(value, datetime) else value
        for name, value in fields.items()
    }
    assignments = ", ".join(f"{name} = :{name}" for name in values)
    conn = _get_db_connection(db_path)
    try:
        conn.execute(f"UPDATE picks SET {assignments} WHERE pick_id = :pick_id", {**values, "pick_id": pick_id})
        conn.commit()
    finally:
        conn.close()


def update_pick_result(
    pick_id: str,
    result: str,
    pnl_units: float,
    closing_odds: Optional[int] = None,
    db_path: Path | None = None,
) -> None:
    """
    Update a pick with its post-mortem result.

    Args:
        pick_id: The pick's UUID.
        result: 'win', 'loss', or 'push'.
        pnl_units: Profit/loss in units.
        closing_odds: Closing line odds (optional, for CLV). If omitted, any
            closing odds already stored on the pick are kept.
        db_path: Optional override for database path.
    """
    conn = _get_db_connection(db_path)
    try:
        # COALESCE keeps the stored closing odds when none are passed in
        conn.execute(
            """
            UPDATE picks
            SET result = ?, pnl_units = ?, closing_odds = COALESCE(?, closing_odds)
            WHERE pick_id = ?
            """,
            (result, pnl_units, closing_odds, pick_id),
        )
        conn.commit()
        logger.info("Updated pick %s: result=%s, pnl=%.2f", pick_id, result, pnl_units)
    finally:
        conn.close()
