"""Tests for promoting an audited review test into the Self-Improving arm (no Claude, temporary folders)."""

import json
import shutil
import time

import pytest

from scripts.si_promote_review_test import promote
from src.data_models import PickReview
from src.pick_logger import log_pick
from src.review_log import get_reviews, save_review
from tests.test_pick_logger import make_pick


def _week(version, method="rebuilt"):
    return {"week": 10, "season": 2026, "version": version, "method": method, "numbered_lessons": "x",
            "card_ids": [], "review_sources": [], "note": ""}


@pytest.fixture
def arm(tmp_path):
    """A real arm (database with one reviewed pick, lessons) and a test copy made after it with a new review."""
    db, lessons = tmp_path / "real" / "cfb_agent.db", tmp_path / "real" / "lessons"
    lessons.mkdir(parents=True)
    pick = make_pick(pick_id="p1", week=6, result="win")
    log_pick(pick, db_path=db, picks_dir=tmp_path / "real" / "picks")
    save_review(PickReview(pick_id="p1", sport="ncaaf", season=2026, week=6, result="win", verdict="variance",
                           prompt_version="cfb-review-old"), db)
    (lessons / "cards.json").write_text(json.dumps({"p1": {"week": 6, "card": "old card"}}))
    (lessons / "cards_retired.json").write_text("[]")
    (lessons / "ncaaf_2026_week_10.json").write_text(json.dumps(_week("lessons-noon")))
    time.sleep(0.05)
    root = tmp_path / "test-root"
    (root / "test" / "lessons").mkdir(parents=True)
    shutil.copy(db, root / "test" / "cfb_agent.db")
    save_review(PickReview(pick_id="p1", sport="ncaaf", season=2026, week=6, result="win", verdict="poor_number",
                           prompt_version="cfb-review-new"), root / "test" / "cfb_agent.db")
    (root / "test" / "lessons" / "cards.json").write_text(json.dumps({"p1": {"week": 6, "card": "new card"}}))
    (root / "test" / "lessons" / "cards_retired.json").write_text(json.dumps([{"pick_id": "p1", "card": "old card"}]))
    (root / "test" / "lessons" / "ncaaf_2026_week_10.json").write_text(json.dumps(_week("lessons-staged")))
    (root / "summary.json").write_text(json.dumps({"prompt_version": "cfb-review-new"}))
    return root, db, lessons


def test_dry_run_changes_nothing(arm):
    root, db, lessons = arm
    lines = promote(root, 10, 2026, "audited", dry_run=True, db_path=db, lessons_dir=lessons,
                    reviews_dir=db.parent / "reviews")
    assert all(line.startswith("(dry run)") for line in lines)
    assert get_reviews(db_path=db)["p1"].verdict == "variance"
    assert json.loads((lessons / "ncaaf_2026_week_10.json").read_text())["version"] == "lessons-noon"


def test_promotion_moves_exactly_the_staged_output_in(arm):
    root, db, lessons = arm
    promote(root, 10, 2026, "audited", db_path=db, lessons_dir=lessons, reviews_dir=db.parent / "reviews")
    assert get_reviews(db_path=db)["p1"].verdict == "poor_number"                  # newest is the staged review
    week = json.loads((lessons / "ncaaf_2026_week_10.json").read_text())
    assert week["version"] == "lessons-staged" and week["rebuild_reason"] == "audited"
    assert (lessons / "superseded" / "ncaaf_2026_week_10_lessons-noon.json").exists()
    assert json.loads((lessons / "cards.json").read_text())["p1"]["card"] == "new card"
    assert json.loads((lessons / "cards_retired.json").read_text())[0]["card"] == "old card"
    # Running it again is refused: the real lessons changed after the test copied them
    with pytest.raises(ValueError, match="changed after the test copied it"):
        promote(root, 10, 2026, "again", db_path=db, lessons_dir=lessons, reviews_dir=db.parent / "reviews")


def test_a_fallback_build_is_never_promoted(arm):
    root, db, lessons = arm
    (root / "test" / "lessons" / "ncaaf_2026_week_10.json").write_text(json.dumps(_week("x", method="fallback")))
    with pytest.raises(ValueError, match="were not rebuilt"):
        promote(root, 10, 2026, "audited", db_path=db, lessons_dir=lessons, reviews_dir=db.parent / "reviews")
