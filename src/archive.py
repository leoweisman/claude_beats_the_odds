"""
Archive picks without deleting them.

Used to clear a week (or a whole sport) out of the live picks table so it
can be run fresh, while keeping everything that was there:

  - The pick rows are MOVED from the `picks` table to a `picks_archive`
    table in the same database, stamped with when and why. The week's
    analyzed-game rows move the same way, to `games_analyzed_archive`.
  - The week's files (pick log, session record, analysis text, results,
    deep-dive transcripts) are MOVED to a dated folder under data/archive/.
  - A full copy of the database, taken before anything changes, is kept
    in that same folder.

Nothing is deleted. Archived picks no longer appear in reports, the
results job, or the duplicate check.
"""

import logging
import shutil
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from src.config_loader import PROJECT_ROOT
from src.game_log import TABLE as GAMES_TABLE
from src.game_log import _connect
from src.pick_logger import DB_PATH, PICKS_DIR

logger = logging.getLogger(__name__)

ARCHIVE_DIR = PROJECT_ROOT / "data" / "archive"
RESULTS_DIR = PROJECT_ROOT / "data" / "results"
DEEP_DIVES_DIR = PROJECT_ROOT / "data" / "deep_dives"


@dataclass
class ArchiveResult:
    """What an archive operation moved."""

    picks_archived: int = 0
    games_archived: int = 0
    files_moved: list[Path] = field(default_factory=list)
    folder: Path | None = None
    database_copy: Path | None = None


def archive_picks(
    sport: str,
    season: int,
    week: int,
    reason: str,
    folder: Path,
    db_path: Path | None = None,
    picks_dir: Path | None = None,
    results_dir: Path | None = None,
    deep_dives_dir: Path | None = None,
    extra_dirs: list[tuple[Path, str]] | None = None,
) -> ArchiveResult:
    """
    Move one week's picks and files into the archive.

    Args:
        sport: Sport alias.
        season: Season year.
        week: Week number.
        reason: Why they're being archived (stored with each row).
        folder: The dated archive folder to move files into.
        db_path: Optional override for the database path.
        picks_dir: Optional override for data/picks/.
        results_dir: Optional override for data/results/.
        deep_dives_dir: Optional override for data/deep_dives/.
        extra_dirs: More (folder, archive subfolder) pairs whose files or
            folders for the week move too (the Self-Improving data packs).

    The pick's line-path rows (`clv_path`) and, in the Self-Improving
    database, its `si_pick_extras` and the week's `si_game_extras` rows move
    to `<table>_archive` in the same transaction, where those tables exist.

    Returns:
        ArchiveResult.

    Raises:
        RuntimeError: If the rows copied don't match the rows removed
            (nothing is changed in that case).
    """
    result = ArchiveResult(folder=folder)
    where = "sport = ? AND season = ? AND week = ?"
    params = (sport, season, week)

    conn = _connect(db_path)   # opens the database with both tables in place
    try:
        archived_at = datetime.now(timezone.utc).isoformat()
        # One transaction: either every row is copied AND removed, or nothing changes
        with conn:
            tables = {row["name"] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            by_pick = f"pick_id IN (SELECT pick_id FROM picks WHERE {where})"
            for table in ("clv_path", "si_pick_extras"):       # before the picks they point to move
                if table in tables:
                    _move_rows(conn, table, f"{table}_archive", by_pick, params, archived_at, reason)
            if "si_game_extras" in tables:
                _move_rows(conn, "si_game_extras", "si_game_extras_archive", "season = ? AND week = ?",
                           (season, week), archived_at, reason)
            result.picks_archived = _move_rows(conn, "picks", "picks_archive", where, params, archived_at, reason)
            result.games_archived = _move_rows(
                conn, GAMES_TABLE, f"{GAMES_TABLE}_archive", where, params, archived_at, reason
            )
    finally:
        conn.close()

    # Move the week's files
    prefix = f"{sport}_week_{week}_{season}"
    moves = [
        (picks_dir or PICKS_DIR, f"{prefix}*", "picks"),
        (results_dir or RESULTS_DIR, f"{prefix}*", "results"),
        (deep_dives_dir or DEEP_DIVES_DIR, prefix, "deep_dives"),
    ] + [(directory, prefix, subfolder) for directory, subfolder in (extra_dirs or [])]
    for source_dir, pattern, subfolder in moves:
        if not source_dir.exists():
            continue
        for path in sorted(source_dir.glob(pattern)):
            target = folder / subfolder / path.name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(path), str(target))
            result.files_moved.append(target)

    logger.info(
        "Archived %d pick(s), %d analyzed game(s) and %d file(s) for %s week %d, %d -> %s",
        result.picks_archived, result.games_archived, len(result.files_moved), sport, week, season, folder,
    )
    return result


def _move_rows(
    conn: sqlite3.Connection,
    table: str,
    archive_table: str,
    where: str,
    params: tuple,
    archived_at: str,
    reason: str,
) -> int:
    """
    Copy matching rows to the archive table, then remove them from the live table.

    Raises:
        RuntimeError: If the counts don't match (the caller's transaction is rolled back).
    """
    columns = [row["name"] for row in conn.execute(f"PRAGMA table_info({table})")]
    _ensure_archive_table(conn, archive_table, columns)
    column_list = ", ".join(columns)
    expected = conn.execute(f"SELECT COUNT(*) FROM {table} WHERE {where}", params).fetchone()[0]
    copied = conn.execute(
        f"INSERT INTO {archive_table} ({column_list}, archived_at, archive_reason) "
        f"SELECT {column_list}, ?, ? FROM {table} WHERE {where}",
        (archived_at, reason, *params),
    ).rowcount
    removed = conn.execute(f"DELETE FROM {table} WHERE {where}", params).rowcount
    if not (copied == removed == expected):
        raise RuntimeError(
            f"Archive check failed for {table}: expected {expected}, copied {copied}, "
            f"removed {removed}. Nothing was changed."
        )
    return copied


def _ensure_archive_table(conn: sqlite3.Connection, archive_table: str, columns: list[str]) -> None:
    """Create an archive table, or add any live-table columns it doesn't have yet."""
    conn.execute(
        f"CREATE TABLE IF NOT EXISTS {archive_table} (archived_at TEXT NOT NULL, archive_reason TEXT NOT NULL)"
    )
    existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({archive_table})")}
    for column in columns:
        if column not in existing:
            conn.execute(f"ALTER TABLE {archive_table} ADD COLUMN {column}")


def new_archive_folder(label: str, archive_dir: Path | None = None) -> Path:
    """Create a dated folder under data/archive/, e.g. 2026-10-02_reset-before-first-run."""
    stamp = datetime.now().strftime("%Y-%m-%d")
    folder = (archive_dir or ARCHIVE_DIR) / f"{stamp}_{label}"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def copy_database(folder: Path, db_path: Path | None = None) -> Path | None:
    """Keep a full copy of the database, as it is right now, in the archive folder."""
    source_path = db_path or DB_PATH
    if not source_path.exists():
        return None
    target_path = folder / f"{source_path.stem}_before_archive.db"
    source, target = sqlite3.connect(str(source_path)), sqlite3.connect(str(target_path))
    try:
        source.backup(target)
    finally:
        target.close()
        source.close()
    return target_path
