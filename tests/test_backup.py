"""Tests for dated database backups. Everything happens in a temporary folder."""

import sqlite3
from datetime import date, timedelta

from src.backup import backup_database


def _make_db(path, rows: int = 3):
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE picks (pick_id TEXT)")
    conn.executemany("INSERT INTO picks VALUES (?)", [(f"pick-{i}",) for i in range(rows)])
    conn.commit()
    conn.close()


def _row_count(path) -> int:
    conn = sqlite3.connect(path)
    count = conn.execute("SELECT COUNT(*) FROM picks").fetchone()[0]
    conn.close()
    return count


def test_backup_is_a_dated_copy_with_the_same_rows(tmp_path):
    db = tmp_path / "cfb_agent.db"
    _make_db(db, rows=11)

    backup = backup_database(db, tmp_path / "backups", today=date(2026, 10, 4))

    assert backup.name == "cfb_agent_2026-10-04.db"
    assert _row_count(backup) == 11
    assert _row_count(db) == 11  # original untouched


def test_only_the_newest_copies_are_kept(tmp_path):
    db, backups = tmp_path / "cfb_agent.db", tmp_path / "backups"
    _make_db(db)

    start = date(2026, 10, 1)
    for day in range(10):
        backup_database(db, backups, keep=8, today=start + timedelta(days=day))

    names = sorted(p.name for p in backups.iterdir())
    assert len(names) == 8
    assert names[0] == "cfb_agent_2026-10-03.db"   # the two oldest were removed
    assert names[-1] == "cfb_agent_2026-10-10.db"
    assert db.exists()


def test_same_day_backup_replaces_that_days_copy(tmp_path):
    db, backups = tmp_path / "cfb_agent.db", tmp_path / "backups"
    _make_db(db, rows=3)
    backup_database(db, backups, today=date(2026, 10, 4))

    conn = sqlite3.connect(db)
    conn.execute("INSERT INTO picks VALUES ('pick-new')")
    conn.commit()
    conn.close()
    backup = backup_database(db, backups, today=date(2026, 10, 4))

    assert len(list(backups.iterdir())) == 1
    assert _row_count(backup) == 4


def test_other_files_in_the_backup_folder_are_left_alone(tmp_path):
    db, backups = tmp_path / "cfb_agent.db", tmp_path / "backups"
    _make_db(db)
    backups.mkdir()
    (backups / "notes.txt").write_text("keep me")
    (backups / "cfb_agent.backup-manual.db").write_text("keep me too")

    for day in range(1, 4):
        backup_database(db, backups, keep=1, today=date(2026, 10, day))

    assert (backups / "notes.txt").exists()
    assert (backups / "cfb_agent.backup-manual.db").exists()
    assert (backups / "cfb_agent_2026-10-03.db").exists()
    assert not (backups / "cfb_agent_2026-10-01.db").exists()


def test_no_database_means_no_backup(tmp_path):
    assert backup_database(tmp_path / "missing.db", tmp_path / "backups") is None
