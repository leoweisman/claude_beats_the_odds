"""Tests for passes in the lessons: the value-based pass section and the pass cards. Claude is faked."""

import json
from unittest.mock import patch

from src import pass_outcomes as po
from src.claude_runner import ClaudeRun
from src.pass_review import save_pass_review
from src.self_improving import lessons as L
from src.self_improving import pass_lessons as pl
from tests.test_lessons import builder_answer, own_pick, seeded  # noqa: F401 (seeded is a fixture)

VERDICTS = (["market_came_to_lean"] * 4 + ["late_news"] * 3 + ["sound_caution"] * 2 + ["right_pass"] * 6
            + ["missed_value"])


def passes(db, week=6):
    """16 measured, reviewed passes in different games."""
    conn = po._connect(db)
    for i, verdict in enumerate(VERDICTS):
        value = 0.06 - 0.01 * i if verdict in pl.VALUE_LEFT else -0.03
        conn.execute("INSERT INTO pass_outcomes (pass_id, game_id, season, week, pull_timing, bet_type, lean, side, "
                     "lean_size, book, odds, clv_pct_pinnacle) VALUES (?, ?, 2026, ?, 'standard', 'spread', 'lean', "
                     "'Georgia Bulldogs', 0.5, 'novig', -104, ?)", (f"pass:g{i}w{week}:spread:standard", f"g{i}w{week}", week, value))
    conn.commit()
    conn.close()
    for i, verdict in enumerate(VERDICTS):
        if True:
            save_pass_review(dict(pass_id=f"pass:g{i}w{week}:spread:standard", game_id=f"g{i}w{week}", season=2026, week=week,
                                  bet_type="spread", verdict=verdict, confidence="high",
                                  held_back_by="blend toward the market" if i < 2 else "number matched the market",
                                  held_back_detail="x", key_evidence=["e"], would_have_changed="Nothing",
                                  pre_decision_sources="none", release_decided="yes" if verdict == "late_news" else "no",
                                  known_release="", summary="s", flags=[], prompt_version="t", model_version="m",
                                  effort_level="xhigh", claude_code_version="1", research_calls=0,
                                  reviewed_at="2026-11-05T00:00:00+00:00"), db)


def test_stated_ev_reads_the_lean_line_first_and_never_the_ladder_step():
    assert pl.stated_ev("no edge", "52.1% (EV +0.6%)") == 0.6
    assert pl.stated_ev("Under 47.5 is about +0.8% EV; neither clears the 1% EV step.", None) == 0.8
    assert pl.stated_ev("Neither side clears the 1% EV step.", None) is None


def test_the_pass_section_gives_value_and_review_counts(seeded):
    _, db, _ = seeded
    passes(db)
    text = pl.pass_findings(7, 2026, db, db.parent / "picks")
    assert "16 passes in Weeks 6–6" in text and "All leaned passes, at the close:" in text
    assert "market_came_to_lean" in text and "late_news" in text and "3 decided by a release that was due" in text
    assert "blend toward the market: 2" in text
    assert "when decided" not in text                      # the analyst never sees Pinnacle at the decision


def test_eight_balanced_pass_cards_at_the_first_build_then_two_a_week(seeded):
    _, db, _ = seeded
    passes(db)
    chosen = pl.select_pass_cards({}, 7, 2026, db, db.parent / "picks")
    kinds = [r["review"]["verdict"] for r in chosen]
    assert len(chosen) == 8 and len({r["game_id"] for r in chosen}) == 8
    assert kinds.count("market_came_to_lean") == 3 and kinds.count("late_news") == 2
    assert kinds.count("sound_caution") == 2 and kinds[-1] == "missed_value"
    cards = {r["pass_id"]: {"week": 6, "source": pl.PASS_SOURCE, "card": "x"} for r in chosen}
    passes(db, week=7)                                     # a new week (new games): one card each way
    db_rows = [r for r in pl.select_pass_cards(cards, 8, 2026, db, db.parent / "picks") if r["week"] == 7]
    assert len(db_rows) == 2


def test_rebuild_writes_pass_cards_and_counts_them(seeded):
    folder, db, _ = seeded
    own_pick(db)
    passes(db)
    chosen = [r["pass_id"] for r in pl.select_pass_cards({}, 7, 2026, db, db.parent / "picks")]
    total = 2 + len(chosen)
    answer = builder_answer(["own-1"] + chosen, total)
    with patch("src.self_improving.lessons.run_claude", return_value=ClaudeRun(ok=True, text=answer)) as claude:
        report = L.rebuild_lessons(7, 2026, db_path=db, directory=folder, save_dir=folder / "s")
    prompt = claude.call_args.args[0]
    assert report.method == "rebuilt" and "8 pass card(s)" in report.message
    assert all(f"PASS ID: {i}" in prompt for i in chosen)
    week7 = L.load_lessons(7, 2026, folder)
    assert len(week7.card_ids) == total and "8 of your own earlier passes" in week7.lessons
    assert sum(1 for c in L.load_cards(folder).values() if c["source"] == pl.PASS_SOURCE) == 8


def test_pass_cards_carry_over_and_skipped_weeks_are_not_filled_in_later(seeded):
    """Nov 24, 2026: a rebuild dropped pass cards for good, and a week the first build skipped got cards later."""
    folder, db, _ = seeded
    passes(db, week=6)
    passes(db, week=7)
    cards = {"pass:old:w7": {"week": 7, "source": pl.PASS_SOURCE, "card": "x"}}      # pass cards exist from Week 7
    chosen_weeks = {r["week"] for r in pl.select_pass_cards(cards, 9, 2026, db, db.parent / "picks")}
    assert 6 not in chosen_weeks                                                     # Week 6 stays without
    # A pass card that's in cards.json but not in last week's list is carried into the next build
    own_pick(db)
    L.save_cards({**L.load_cards(folder), "pass:kept:w6": {"week": 6, "source": pl.PASS_SOURCE, "card": "### kept"}},
                 folder)
    with patch("src.self_improving.lessons.select_pass_cards", return_value=[], create=True), \
            patch("src.self_improving.pass_lessons.select_pass_cards", return_value=[]):
        answer = builder_answer(["own-1"], len(L.load_cards(folder)))
        with patch("src.self_improving.lessons.run_claude", return_value=ClaudeRun(ok=True, text=answer)) as claude:
            L.rebuild_lessons(7, 2026, db_path=db, directory=folder, save_dir=folder / "s")
    assert "### kept" in claude.call_args.args[0] and "pass:kept:w6" in L.load_lessons(7, 2026, folder).card_ids


def test_named_cards_can_be_retired_with_a_reason(seeded):
    folder, _, _ = seeded
    L.save_cards({**L.load_cards(folder), "pass:orphan": {"week": 6, "source": pl.PASS_SOURCE, "card": "x"}}, folder)
    import pytest
    with pytest.raises(ValueError):
        L.retire_card_ids(["pass:orphan"], "", folder)
    assert L.retire_card_ids(["pass:orphan"], "unintended extra", folder) == ["pass:orphan"]
    assert "pass:orphan" not in L.load_cards(folder)
    retired = json.loads((folder / "cards_retired.json").read_text())
    assert retired[-1]["pick_id"] == "pass:orphan" and retired[-1]["reason"] == "unintended extra"
