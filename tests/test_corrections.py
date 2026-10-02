"""Tests for audited metadata corrections. Everything happens in a temporary folder."""

import json
import sqlite3

import pytest

from src.corrections import CorrectionError, correct_pick_metadata
from src.pick_logger import get_picks, log_pick
from tests.test_pick_logger import make_pick

REASON = "Model label was taken from the helper model by mistake."


@pytest.fixture
def env(tmp_path):
    db, picks_dir, log = tmp_path / "t.db", tmp_path / "picks", tmp_path / "corrections_log.md"
    wrong = make_pick(game_id="evt_1", model_version="claude-haiku-4-5-20251001")
    right = make_pick(game_id="evt_2", model_version="claude-opus-5-5")
    for pick in (wrong, right):
        log_pick(pick, db, picks_dir)

    def correct(ids, field="model_version", value="claude-opus-5-5", reason=REASON):
        return correct_pick_metadata(ids, field, value, reason, db_path=db, picks_dir=picks_dir, log_path=log)

    return type("Env", (), {"db": db, "picks_dir": picks_dir, "log": log, "wrong": wrong, "right": right,
                            "correct": staticmethod(correct)})


def _audit_rows(db):
    conn = sqlite3.connect(db); conn.row_factory = sqlite3.Row
    rows = [dict(r) for r in conn.execute("SELECT * FROM pick_corrections")]
    conn.close()
    return rows


def test_model_label_is_corrected_and_everything_else_is_untouched(env):
    before = {p.pick_id: p.model_dump() for p in get_picks(db_path=env.db)}
    env.correct([env.wrong.pick_id])
    after = {p.pick_id: p.model_dump() for p in get_picks(db_path=env.db)}

    assert after[env.wrong.pick_id]["model_version"] == "claude-opus-5-5"
    for pick_id in before:
        changed = {k for k in before[pick_id] if before[pick_id][k] != after[pick_id][k]}
        assert changed <= {"model_version"}
    assert after[env.right.pick_id] == before[env.right.pick_id]


def test_correction_is_recorded_in_the_table_the_log_and_the_json_file(env):
    env.correct([env.wrong.pick_id])

    rows = _audit_rows(env.db)
    assert len(rows) == 1
    assert (rows[0]["pick_id"], rows[0]["field"]) == (env.wrong.pick_id, "model_version")
    assert (rows[0]["old_value"], rows[0]["new_value"]) == ("claude-haiku-4-5-20251001", "claude-opus-5-5")
    assert rows[0]["reason"] == REASON and rows[0]["corrected_at"]

    log = env.log.read_text()
    assert REASON in log and env.wrong.pick_id in log
    assert "`claude-haiku-4-5-20251001` → `claude-opus-5-5`" in log

    data = json.loads((env.picks_dir / "ncaaf_week_5_2026.json").read_text())
    by_id = {p["pick_id"]: p for p in data["picks"]}
    assert by_id[env.wrong.pick_id]["model_version"] == "claude-opus-5-5"
    assert data["corrections"][0]["old_value"] == "claude-haiku-4-5-20251001"


@pytest.mark.parametrize("field", ["selection", "selection_side", "line", "odds", "unit_size", "bookmaker",
                                   "timestamp", "pull_timing", "confidence", "bet_type", "result", "pnl_units"])
def test_pick_decision_fields_can_never_be_corrected(env, field):
    with pytest.raises(CorrectionError, match="append-only"):
        env.correct([env.wrong.pick_id], field=field, value="anything")
    assert get_picks(db_path=env.db)[0].model_dump() == env.wrong.model_dump()   # nothing changed
    assert not env.log.exists()                                                   # nothing recorded


def test_a_reason_is_required(env):
    with pytest.raises(CorrectionError, match="reason is required"):
        env.correct([env.wrong.pick_id], reason="   ")


def test_unknown_pick_id_changes_nothing(env):
    with pytest.raises(CorrectionError, match="No logged pick"):
        env.correct([env.wrong.pick_id, "not-a-real-id"])
    assert get_picks(db_path=env.db)[0].model_version == "claude-haiku-4-5-20251001"
    assert not env.log.exists()


def test_pick_that_is_already_right_is_not_recorded_as_a_change(env):
    results = env.correct([env.wrong.pick_id, env.right.pick_id])
    assert [c.changed for c in results] == [True, False]
    assert len(_audit_rows(env.db)) == 1


def test_scan_label_can_be_corrected(env):
    env.correct([env.wrong.pick_id], field="scan_flagged", value=1)
    assert get_picks(db_path=env.db)[0].scan_flagged is True
