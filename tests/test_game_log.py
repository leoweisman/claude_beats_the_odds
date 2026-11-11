

def test_run_notes_are_added_only(tmp_path):
    """--note on the weekly jobs (Nov 10, 2026): e.g. a start delayed by the operator."""
    import sqlite3
    from src.game_log import log_run_note
    db = tmp_path / "cfb.db"
    log_run_note("ncaaf", 2026, 11, "Delayed from 11 PM to 1 AM ET to add pass reviews to the lessons.", db)
    log_run_note("ncaaf", 2026, 11, "second note", db)
    rows = sqlite3.connect(db).execute("select week, note from run_notes").fetchall()
    assert rows == [(11, "Delayed from 11 PM to 1 AM ET to add pass reviews to the lessons."), (11, "second note")]
