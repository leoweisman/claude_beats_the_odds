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


class TestGameMetadata:
    def setup(self, tmp_path):
        from src.game_log import log_analyzed_games
        from tests.test_exports import game
        db = tmp_path / "t.db"
        log_analyzed_games([game(), game(game_id="other"), game(game_id="wk6", week=6)], db)
        return db

    def test_fills_in_a_weeks_games_with_an_audit_trail(self, tmp_path):
        import sqlite3
        from src.corrections import correct_game_metadata
        from src.game_log import get_analyzed_games
        db, log = self.setup(tmp_path), tmp_path / "log.md"
        done = correct_game_metadata("ncaaf", 2026, 5, "effort_level", "default", "added after the fact", db_path=db, log_path=log)
        assert len(done) == 2 and all(c.changed for c in done)
        levels = {g.game_id: g.effort_level for g in get_analyzed_games(db_path=db)}
        assert levels == {"evt_georgia_auburn": "default", "other": "default", "wk6": ""}
        rows = sqlite3.connect(db).execute("SELECT field, old_value, new_value, reason FROM game_corrections").fetchall()
        assert rows[0] == ("effort_level", "", "default", "added after the fact")
        assert "(game `evt_georgia_auburn`)" in log.read_text()

    def test_only_effort_and_version_on_games(self, tmp_path):
        import pytest
        from src.corrections import CorrectionError, correct_game_metadata
        db = self.setup(tmp_path)
        with pytest.raises(CorrectionError, match="can't be changed on analyzed games"):
            correct_game_metadata("ncaaf", 2026, 5, "fair_total", 40, "no", db_path=db)
        with pytest.raises(CorrectionError, match="No analyzed games"):
            correct_game_metadata("ncaaf", 2026, 9, "effort_level", "x", "why", db_path=db)


def test_effort_and_version_are_correctable_pick_metadata():
    from src.corrections import METADATA_FIELDS
    assert {"effort_level", "claude_code_version"} <= set(METADATA_FIELDS)
    assert "odds" not in METADATA_FIELDS and "play_to_odds" not in METADATA_FIELDS


class TestSelfImprovingExtras:
    """PATTERN_CHECK / EST_WIN_PROB are corrected only to what the pick's own write-up says."""

    @pytest.fixture
    def si(self, tmp_path):
        from datetime import datetime, timezone
        from src.self_improving.records import save_pick_extras
        db, dd, log = tmp_path / "si.db", tmp_path / "deep_dives", tmp_path / "corrections_log.md"
        pick = make_pick(bet_type="total", selection="Under 49.5", selection_side="under", line=49.5,
                         timestamp=datetime(2026, 10, 2, 7, 40, tzinfo=timezone.utc))
        log_pick(pick, db, tmp_path / "picks")
        save_pick_extras(pick.pick_id, "ANOTHER GAME'S NOTE", "lessons-x", db, "54.5% (EV +5.0%)")
        folder = dd / "ncaaf_week_5_2026"
        folder.mkdir(parents=True)
        (folder / "20261002_073541_auburn_tigers_at_georgia_bulldogs.md").write_text(
            "analysis\n\n---\nGAME: x\nBET_TYPE: total\nSELECTION: Under 49.5\nEST_WIN_PROB: 52.3% (EV +3.6%)\n"
            "PATTERN_CHECK: Lesson 5/4, my own note\nacross two lines.\nSOURCES: a\n---\n")
        (folder / "20261002_073541_auburn_tigers_at_georgia_bulldogs_prompt.md").write_text("PROMPT")
        return type("SI", (), {"db": db, "dd": dd, "log": log, "pick": pick})

    def _extras(self, db):
        from src.self_improving.records import get_pick_extras
        return get_pick_extras(db)

    def test_both_fields_come_from_the_write_up_and_are_audited(self, si):
        from src.corrections import correct_si_pick_extras
        before = get_picks(db_path=si.db)[0].model_dump()
        for field in ("pattern_check", "est_win_prob"):
            [c] = correct_si_pick_extras([si.pick.pick_id], field, "Pooled across games (bug)", si.db, si.dd, si.log)
            assert c.changed
        extras = self._extras(si.db)[si.pick.pick_id]
        assert extras["pattern_check"] == "Lesson 5/4, my own note across two lines."
        assert extras["est_win_prob"] == "52.3% (EV +3.6%)"
        assert get_picks(db_path=si.db)[0].model_dump() == before                      # the pick is untouched
        audit = _audit_rows(si.db)
        assert [(a["field"], a["old_value"]) for a in audit] == [("pattern_check", "ANOTHER GAME'S NOTE"),
                                                                ("est_win_prob", "54.5% (EV +5.0%)")]
        assert "Pooled across games" in si.log.read_text()

    def test_already_right_is_left_alone(self, si):
        from src.corrections import correct_si_pick_extras
        correct_si_pick_extras([si.pick.pick_id], "est_win_prob", "fix", si.db, si.dd, si.log)
        [again] = correct_si_pick_extras([si.pick.pick_id], "est_win_prob", "fix", si.db, si.dd, si.log)
        assert again.changed is False and len(_audit_rows(si.db)) == 1

    def test_refusals_change_nothing(self, si, tmp_path):
        from src.corrections import correct_si_pick_extras
        with pytest.raises(CorrectionError):
            correct_si_pick_extras([si.pick.pick_id], "odds", "no", si.db, si.dd, si.log)          # not allowed
        with pytest.raises(CorrectionError):
            correct_si_pick_extras([si.pick.pick_id], "est_win_prob", " ", si.db, si.dd, si.log)   # no reason
        with pytest.raises(CorrectionError):
            correct_si_pick_extras([si.pick.pick_id], "est_win_prob", "fix", si.db, tmp_path / "none", si.log)
        assert self._extras(si.db)[si.pick.pick_id]["est_win_prob"] == "54.5% (EV +5.0%)"
