"""
The analyzed-games log: one row for every game that got a deep dive.

Picks say what was bet; this table says what each game looked like when
it was analyzed — rankings, SP+ ratings, conferences, the market, the deep
dive's own fair line — for every analyzed game, including the ones that
were passed on. The results job later adds the closing lines and the
final score. Season reports and the CSV export join picks to this table
by (game_id, pull_timing) to break CLV down by category.

Rules, matching the picks log:
  - A row is written once, when the game is analyzed. Re-running the same
    week doesn't replace it (the first analysis stands, like the picks).
  - Only the closing and result fields can be filled in afterwards, and
    only by the results job.
"""

import logging
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from src.data_models import AnalyzedGame
from src.pick_logger import _get_db_connection

logger = logging.getLogger(__name__)

TABLE = "games_analyzed"

# SQLite type for each kind of field
_SQL_TYPES = {int: "INTEGER", float: "REAL", bool: "INTEGER", str: "TEXT", datetime: "TEXT"}

# The only fields that may change after a row is written
RESULT_COLUMNS = {
    "closing_snapshot_time", "closing_home_spread", "closing_total",
    "closing_home_ml", "closing_away_ml", "home_score", "away_score",
}

KEY_COLUMNS = ("game_id", "sport", "season", "pull_timing")


def _column_types() -> dict[str, str]:
    """Column name -> SQLite type, read from the AnalyzedGame model."""
    columns = {}
    for name, info in AnalyzedGame.model_fields.items():
        annotation = info.annotation
        base = next((t for t in getattr(annotation, "__args__", (annotation,)) if t is not type(None)), str)
        columns[name] = _SQL_TYPES.get(base, "TEXT")
    return columns


def _connect(db_path: Path | None = None) -> sqlite3.Connection:
    """Open the database, creating or upgrading the analyzed-games table if needed."""
    conn = _get_db_connection(db_path)
    columns = _column_types()
    definitions = ", ".join(f"{name} {sql_type}" for name, sql_type in columns.items())
    conn.execute(
        f"CREATE TABLE IF NOT EXISTS {TABLE} ({definitions}, PRIMARY KEY ({', '.join(KEY_COLUMNS)}))"
    )
    existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({TABLE})")}
    for name, sql_type in columns.items():
        if name not in existing:
            conn.execute(f"ALTER TABLE {TABLE} ADD COLUMN {name} {sql_type}")
            logger.info("Database upgraded: added column %s.%s", TABLE, name)
    conn.commit()
    return conn


def log_analyzed_games(games: list[AnalyzedGame], db_path: Path | None = None) -> int:
    """
    Record analyzed games. A game already recorded for the same run type is left as it was.

    Returns:
        How many new rows were written.
    """
    if not games:
        return 0
    conn = _connect(db_path)
    written = 0
    try:
        for game in games:
            row = game.model_dump(mode="json")
            columns = ", ".join(row)
            placeholders = ", ".join(f":{name}" for name in row)
            cursor = conn.execute(f"INSERT OR IGNORE INTO {TABLE} ({columns}) VALUES ({placeholders})", row)
            written += cursor.rowcount
        conn.commit()
    finally:
        conn.close()
    logger.info("Recorded %d analyzed game(s) (%d already recorded).", written, len(games) - written)
    return written


def get_analyzed_games(
    sport: Optional[str] = None,
    season: Optional[int] = None,
    week: Optional[int] = None,
    db_path: Path | None = None,
) -> list[AnalyzedGame]:
    """Load analyzed games, optionally filtered, in kickoff order."""
    conn = _connect(db_path)
    try:
        query, params = f"SELECT * FROM {TABLE} WHERE 1=1", []
        for column, value in (("sport", sport), ("season", season), ("week", week)):
            if value is not None:
                query += f" AND {column} = ?"
                params.append(value)
        rows = conn.execute(query + " ORDER BY commence_time, home_team", params).fetchall()
    finally:
        conn.close()
    return [AnalyzedGame(**dict(row)) for row in rows]


def log_run_note(sport: str, season: int, week: int, note: str, db_path: Path | None = None) -> None:
    """
    Record a note about a weekly run in the arm's run_notes table, e.g. a start
    delayed by the operator (--note on the weekly jobs; added Nov 10, 2026).
    Notes are only ever added, never changed.
    """
    conn = _connect(db_path)
    try:
        conn.execute("CREATE TABLE IF NOT EXISTS run_notes (sport TEXT, season INTEGER, week INTEGER, note TEXT, "
                     "logged_at TEXT)")
        conn.execute("INSERT INTO run_notes VALUES (?, ?, ?, ?, ?)",
                     (sport, season, week, note, datetime.now(timezone.utc).isoformat()))
        conn.commit()
    finally:
        conn.close()


def update_game_results(game: AnalyzedGame, db_path: Path | None = None, **fields) -> None:
    """
    Fill in a game's closing lines and final score.

    Raises:
        ValueError: If a field isn't one of the closing/result fields.
    """
    not_allowed = set(fields) - RESULT_COLUMNS
    if not_allowed:
        raise ValueError(f"Not closing/result fields, so they can't be changed: {sorted(not_allowed)}")
    if not fields:
        return
    values = {name: v.isoformat() if isinstance(v, datetime) else v for name, v in fields.items()}
    assignments = ", ".join(f"{name} = :{name}" for name in values)
    where = " AND ".join(f"{name} = :key_{name}" for name in KEY_COLUMNS)
    keys = {f"key_{name}": getattr(game, name) for name in KEY_COLUMNS}
    conn = _connect(db_path)
    try:
        conn.execute(f"UPDATE {TABLE} SET {assignments} WHERE {where}", {**values, **keys})
        conn.commit()
    finally:
        conn.close()
