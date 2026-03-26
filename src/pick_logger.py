"""
Pick logger for the CFB Betting Analysis Agent.

Dual storage system:
  - JSON files: one per week per sport, human-readable
  - SQLite database: queryable, used for performance analysis

All writes are append-only — picks are never overwritten or deleted.
"""

import json
import logging
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Optional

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

# Index for common queries
CREATE_INDEXES = """
CREATE INDEX IF NOT EXISTS idx_picks_sport_season_week
    ON picks(sport, season, week);
CREATE INDEX IF NOT EXISTS idx_picks_result
    ON picks(result);
"""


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
    conn.executescript(CREATE_INDEXES)
    conn.commit()
    return conn


def log_pick(pick: Pick, db_path: Path | None = None) -> None:
    """
    Log a single pick to both JSON and SQLite.

    Args:
        pick: The Pick to log.
        db_path: Optional override for database path.
    """
    _log_pick_json(pick)
    _log_pick_sqlite(pick, db_path)
    logger.info(
        "Logged pick: %s (%s, week %d, %s)",
        pick.selection,
        pick.sport,
        pick.week,
        pick.confidence,
    )


def log_picks(picks: list[Pick], db_path: Path | None = None) -> None:
    """
    Log multiple picks.

    Args:
        picks: List of Pick objects.
        db_path: Optional override for database path.
    """
    for pick in picks:
        log_pick(pick, db_path)
    logger.info("Logged %d picks total.", len(picks))


def _log_pick_json(pick: Pick) -> None:
    """
    Append a pick to the weekly JSON file.

    File format: data/picks/{sport}_week_{week}_{season}.json
    Each file contains a JSON object with a "picks" list.
    """
    PICKS_DIR.mkdir(parents=True, exist_ok=True)
    filename = f"{pick.sport}_week_{pick.week}_{pick.season}.json"
    filepath = PICKS_DIR / filename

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
    data["last_updated"] = datetime.utcnow().isoformat()

    with open(filepath, "w") as f:
        json.dump(data, f, indent=2, default=str)

    logger.debug("Wrote pick to %s", filepath)


def _log_pick_sqlite(pick: Pick, db_path: Path | None = None) -> None:
    """Insert a pick into the SQLite database."""
    conn = _get_db_connection(db_path)
    try:
        conn.execute(
            """
            INSERT OR IGNORE INTO picks (
                pick_id, game_id, sport, week, season, home_team, away_team,
                timestamp, pull_timing, bet_type, selection, odds, bookmaker,
                unit_size, confidence, reasoning, key_factors, data_sources,
                model_version, closing_odds, result, pnl_units
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                pick.pick_id,
                pick.game_id,
                pick.sport,
                pick.week,
                pick.season,
                pick.home_team,
                pick.away_team,
                pick.timestamp.isoformat(),
                pick.pull_timing,
                pick.bet_type,
                pick.selection,
                pick.odds,
                pick.bookmaker,
                pick.unit_size,
                pick.confidence,
                pick.reasoning,
                json.dumps(pick.key_factors),
                json.dumps(pick.data_sources),
                pick.model_version,
                pick.closing_odds,
                pick.result,
                pick.pnl_units,
            ),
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
        picks = []
        for row in rows:
            picks.append(
                Pick(
                    pick_id=row["pick_id"],
                    game_id=row["game_id"],
                    sport=row["sport"],
                    week=row["week"],
                    season=row["season"],
                    home_team=row["home_team"],
                    away_team=row["away_team"],
                    timestamp=row["timestamp"],
                    pull_timing=row["pull_timing"],
                    bet_type=row["bet_type"],
                    selection=row["selection"],
                    odds=row["odds"],
                    bookmaker=row["bookmaker"],
                    unit_size=row["unit_size"],
                    confidence=row["confidence"],
                    reasoning=row["reasoning"],
                    key_factors=json.loads(row["key_factors"]),
                    data_sources=json.loads(row["data_sources"]),
                    model_version=row["model_version"],
                    closing_odds=row["closing_odds"],
                    result=row["result"],
                    pnl_units=row["pnl_units"],
                )
            )
        return picks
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
        closing_odds: Closing line odds (optional, for CLV).
        db_path: Optional override for database path.
    """
    conn = _get_db_connection(db_path)
    try:
        conn.execute(
            """
            UPDATE picks
            SET result = ?, pnl_units = ?, closing_odds = ?
            WHERE pick_id = ?
            """,
            (result, pnl_units, closing_odds, pick_id),
        )
        conn.commit()
        logger.info("Updated pick %s: result=%s, pnl=%.2f", pick_id, result, pnl_units)
    finally:
        conn.close()
