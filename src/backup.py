"""
Dated backups of the picks database.

The data/ folder is not in git, so the database of picks exists only
on this computer. The results job calls backup_database() on every run
to keep a few recent dated copies in data/backups/.

Note: the copies live on the same disk as the original. They protect
against a bad write or a mistake, not against losing the computer —
Time Machine or a cloud-synced folder covers that.
"""

import logging
import sqlite3
from datetime import date
from pathlib import Path
from typing import Optional

from src.config_loader import PROJECT_ROOT
from src.pick_logger import DB_PATH

logger = logging.getLogger(__name__)

BACKUP_DIR = PROJECT_ROOT / "data" / "backups"

# How many dated copies to keep (the results job runs four nights a week,
# so 8 copies is about two weeks of history)
DEFAULT_KEEP = 8


def backup_database(
    db_path: Path | None = None,
    backup_dir: Path | None = None,
    keep: int = DEFAULT_KEEP,
    today: date | None = None,
) -> Optional[Path]:
    """
    Copy the picks database to a dated file and remove the oldest copies.

    One copy is kept per day: running twice on the same day replaces
    that day's copy. Only the backup copies are ever removed — the live
    database is never touched.

    Args:
        db_path: Database to back up. Defaults to data/cfb_agent.db.
        backup_dir: Folder for the copies. Defaults to data/backups/.
        keep: How many dated copies to keep.
        today: The date to stamp the copy with (defaults to today; tests pass a fixed date).

    Returns:
        Path of the new backup, or None if there is no database yet.
    """
    source_path = db_path or DB_PATH
    directory = backup_dir or BACKUP_DIR
    if not source_path.exists():
        logger.warning("No database at %s — nothing to back up.", source_path)
        return None

    directory.mkdir(parents=True, exist_ok=True)
    stamp = (today or date.today()).isoformat()
    target_path = directory / f"{source_path.stem}_{stamp}.db"

    # SQLite's own backup makes a consistent copy even if the database is in use
    source = sqlite3.connect(str(source_path))
    target = sqlite3.connect(str(target_path))
    try:
        source.backup(target)
    finally:
        target.close()
        source.close()
    logger.info("Backed up database to %s", target_path)

    # Dated names sort oldest-first, so everything before the last `keep` goes
    backups = sorted(directory.glob(f"{source_path.stem}_????-??-??.db"))
    for old_backup in backups[:-keep] if keep > 0 else []:
        old_backup.unlink()
        logger.info("Removed old backup %s", old_backup.name)

    return target_path
