"""Tests for archiving picks. Everything happens in a temporary folder."""

import sqlite3

import pytest

from src.archive import archive_picks, copy_database
from src.pick_logger import find_duplicate, get_picks, log_pick, log_session
from tests.test_pick_logger import make_pick


@pytest.fixture
def env(tmp_path):
    db, picks_dir = tmp_path / "t.db", tmp_path / "picks"
    for i in range(4):
        log_pick(make_pick(game_id=f"evt_{i}"), db, picks_dir)                       # ncaaf week 5
    log_pick(make_pick(game_id="evt_wk6", week=6), db, picks_dir)                    # ncaaf week 6
    log_pick(make_pick(game_id="evt_bb", sport="ncaab", week=0), db, picks_dir)      # basketball
    log_session("ncaaf", 5, 2026, [{"game": "A at B"}], [], picks_dir)
    (picks_dir / "ncaaf_week_5_2026_analysis.md").write_text("analysis text")
    (tmp_path / "results").mkdir()
    (tmp_path / "results" / "ncaaf_week_5_2026_results.json").write_text("{}")
    (tmp_path / "dd" / "ncaaf_week_5_2026").mkdir(parents=True)
    (tmp_path / "dd" / "ncaaf_week_5_2026" / "scan.md").write_text("scan")

    def run(sport="ncaaf", week=5):
        return archive_picks(sport, 2026, week, "test reset", tmp_path / "archive" / "x", db_path=db,
                             picks_dir=picks_dir, results_dir=tmp_path / "results",
                             deep_dives_dir=tmp_path / "dd")

    return type("Env", (), {"db": db, "picks_dir": picks_dir, "tmp": tmp_path, "run": staticmethod(run)})


def _archived_rows(db):
    conn = sqlite3.connect(db); conn.row_factory = sqlite3.Row
    rows = [dict(r) for r in conn.execute("SELECT * FROM picks_archive ORDER BY game_id")]
    conn.close()
    return rows


def test_rows_move_to_the_archive_table_and_nothing_is_lost(env):
    before = {p.pick_id: p.model_dump() for p in get_picks(sport="ncaaf", week=5, db_path=env.db)}
    result = env.run()

    assert result.picks_archived == 4
    assert get_picks(sport="ncaaf", week=5, db_path=env.db) == []
    rows = _archived_rows(env.db)
    assert len(rows) == 4
    assert {r["pick_id"] for r in rows} == set(before)
    assert all(r["archive_reason"] == "test reset" and r["archived_at"] for r in rows)
    # Every original field is preserved
    row = rows[0]
    original = before[row["pick_id"]]
    for name in ("selection", "odds", "unit_size", "bookmaker", "reasoning", "line", "game_id"):
        assert row[name] == original[name]


def test_other_weeks_and_sports_are_untouched(env):
    env.run()
    assert len(get_picks(sport="ncaaf", week=6, db_path=env.db)) == 1
    assert len(get_picks(sport="ncaab", db_path=env.db)) == 1
    assert (env.picks_dir / "ncaaf_week_6_2026.json").exists()
    assert (env.picks_dir / "ncaab_week_0_2026.json").exists()


def test_the_weeks_files_are_moved_not_deleted(env):
    result = env.run()
    names = sorted(str(p.relative_to(result.folder)) for p in result.files_moved)
    assert names == [
        "deep_dives/ncaaf_week_5_2026",
        "picks/ncaaf_week_5_2026.json",
        "picks/ncaaf_week_5_2026_analysis.md",
        "picks/ncaaf_week_5_2026_sessions.json",
        "results/ncaaf_week_5_2026_results.json",
    ]
    assert (result.folder / "picks" / "ncaaf_week_5_2026_analysis.md").read_text() == "analysis text"
    assert (result.folder / "deep_dives" / "ncaaf_week_5_2026" / "scan.md").read_text() == "scan"
    assert not (env.picks_dir / "ncaaf_week_5_2026.json").exists()


def test_the_week_can_be_logged_fresh_afterwards(env):
    again = make_pick(game_id="evt_0")
    assert find_duplicate(again, env.db) is not None       # blocked before archiving
    env.run()
    assert find_duplicate(again, env.db) is None
    assert log_pick(again, env.db, env.picks_dir) is True
    assert len(get_picks(sport="ncaaf", week=5, db_path=env.db)) == 1
    assert len(_archived_rows(env.db)) == 4


def test_archiving_twice_adds_to_the_archive(env):
    env.run()
    env.run(sport="ncaab", week=0)
    rows = _archived_rows(env.db)
    assert len(rows) == 5 and {r["sport"] for r in rows} == {"ncaaf", "ncaab"}


def test_archiving_a_week_with_no_picks_changes_nothing(env):
    result = env.run(week=9)
    assert result.picks_archived == 0 and result.files_moved == []
    assert len(get_picks(db_path=env.db)) == 6


def test_database_copy_is_complete(env):
    copy = copy_database(env.tmp, env.db)
    conn = sqlite3.connect(copy)
    assert conn.execute("SELECT COUNT(*) FROM picks").fetchone()[0] == 6
    conn.close()


def test_analyzed_games_move_with_the_week_so_a_rerun_starts_clean(env):
    from src.game_log import get_analyzed_games, log_analyzed_games
    from tests.test_exports import game
    log_analyzed_games([game(), game(game_id="evt_wk6", week=6)], env.db)

    result = env.run()
    assert result.games_archived == 1
    assert [g.game_id for g in get_analyzed_games(db_path=env.db)] == ["evt_wk6"]
    conn = sqlite3.connect(env.db)
    archived = conn.execute("SELECT game_id, archive_reason FROM games_analyzed_archive").fetchall()
    conn.close()
    assert archived == [("evt_georgia_auburn", "test reset")]
    # A fresh run of the week can now record the game again
    assert log_analyzed_games([game()], env.db) == 1


def test_self_improving_extras_line_path_rows_and_data_packs_move_too(env):
    from src.self_improving.records import save_pick_extras
    pick = get_picks(sport="ncaaf", season=2026, week=5, db_path=env.db)[0]
    save_pick_extras(pick.pick_id, "none — test", "lessons-x", db_path=env.db)
    conn = sqlite3.connect(env.db)
    conn.execute("INSERT INTO si_game_extras (game_id, season, week, pull_timing) "
                 "VALUES ('evt_0', 2026, 5, 'main'), ('evt_wk6', 2026, 6, 'main')")
    conn.execute("CREATE TABLE clv_path (pick_id TEXT, checkpoint TEXT)")
    conn.execute("INSERT INTO clv_path VALUES (?, 'tue_pull')", (pick.pick_id,))
    conn.commit(); conn.close()
    (env.tmp / "packs" / "ncaaf_week_5_2026").mkdir(parents=True)

    archive_picks("ncaaf", 2026, 5, "rerun", env.tmp / "archive" / "x", db_path=env.db, picks_dir=env.picks_dir,
                  results_dir=env.tmp / "results", deep_dives_dir=env.tmp / "dd",
                  extra_dirs=[(env.tmp / "packs", "data_packs")])
    conn = sqlite3.connect(env.db)
    count = lambda t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
    assert (count("si_pick_extras"), count("si_pick_extras_archive")) == (0, 1)
    assert (count("clv_path"), count("clv_path_archive")) == (0, 1)
    assert (count("si_game_extras"), count("si_game_extras_archive")) == (1, 1)      # week 6 stays
    conn.close()
    assert (env.tmp / "archive" / "x" / "data_packs" / "ncaaf_week_5_2026").is_dir()
