"""
Tests for the pick logger: storage, database upgrades, and duplicate handling.

Every test writes to a temporary folder — never to the real data/ directory.
"""

import json
import sqlite3
from datetime import datetime, timezone

from src.data_models import Pick
from src.pick_logger import (
    CREATE_PICKS_TABLE,
    get_picks,
    log_pick,
    log_picks,
    update_pick_result,
)


def make_pick(**overrides) -> Pick:
    """Build a realistic football pick; pass keyword arguments to change fields."""
    fields = dict(
        game_id="evt_georgia_auburn",
        sport="ncaaf",
        week=5,
        season=2026,
        home_team="Georgia Bulldogs",
        away_team="Auburn Tigers",
        commence_time=datetime(2026, 10, 3, 19, 30, tzinfo=timezone.utc),
        bet_type="spread",
        selection="Auburn Tigers +10.5",
        selection_side="away",
        line=10.5,
        odds=-110,
        bookmaker="FanDuel",
        bookmaker_key="fanduel",
        unit_size=1.0,
        confidence="high",
        reasoning="Test reasoning.",
        key_factors=["factor one", "factor two"],
        data_sources=["espn.com"],
        model_version="claude-test-model",
    )
    fields.update(overrides)
    return Pick(**fields)


def test_pick_round_trips_through_database(tmp_path):
    db, picks_dir = tmp_path / "test.db", tmp_path / "picks"
    pick = make_pick()

    assert log_pick(pick, db, picks_dir) is True
    loaded = get_picks(sport="ncaaf", season=2026, week=5, db_path=db)

    assert len(loaded) == 1
    assert loaded[0].model_dump() == pick.model_dump()


def test_every_pick_field_is_stored(tmp_path):
    """Guards against adding a field to Pick but forgetting the database column."""
    db = tmp_path / "test.db"
    log_pick(make_pick(), db, tmp_path / "picks")

    conn = sqlite3.connect(db)
    columns = {row[1] for row in conn.execute("PRAGMA table_info(picks)")}
    conn.close()

    stored = {name for name, f in Pick.model_fields.items() if not f.exclude}     # paid_odds is never stored
    assert stored <= columns


def test_json_log_is_written(tmp_path):
    picks_dir = tmp_path / "picks"
    log_pick(make_pick(), tmp_path / "test.db", picks_dir)

    data = json.loads((picks_dir / "ncaaf_week_5_2026.json").read_text())
    assert data["picks"][0]["game_id"] == "evt_georgia_auburn"
    assert data["picks"][0]["line"] == 10.5
    assert data["picks"][0]["commence_time"].startswith("2026-10-03T19:30")


def test_old_database_is_upgraded_and_old_rows_still_load(tmp_path):
    """A database created before the new columns existed must keep working."""
    db = tmp_path / "old.db"
    conn = sqlite3.connect(db)
    conn.execute(CREATE_PICKS_TABLE)  # the original schema, without added columns
    conn.execute(
        """
        INSERT INTO picks (pick_id, game_id, sport, week, season, home_team, away_team,
                           timestamp, bet_type, selection, odds, bookmaker, unit_size,
                           confidence, reasoning)
        VALUES ('old-1', 'manual_Duke_St_Johns', 'ncaab', 0, 2026, 'Duke Blue Devils',
                'St. John''s Red Storm', '2026-03-27T19:11:18Z', 'spread',
                'St. John''s Red Storm +6.5', -105, 'FanDuel', 0.5, 'medium', 'Old pick.')
        """
    )
    conn.commit()
    conn.close()

    old_picks = get_picks(db_path=db)

    assert len(old_picks) == 1
    assert old_picks[0].selection == "St. John's Red Storm +6.5"
    assert old_picks[0].line is None
    assert old_picks[0].commence_time is None
    assert old_picks[0].bookmaker_key == ""
    assert old_picks[0].model_version == "claude-opus-4-6"

    # New-style picks can be logged alongside the old row
    assert log_pick(make_pick(), db, tmp_path / "picks") is True
    assert len(get_picks(db_path=db)) == 2


class TestDuplicates:
    def test_same_game_bet_type_and_timing_is_skipped(self, tmp_path):
        db, picks_dir = tmp_path / "test.db", tmp_path / "picks"
        assert log_pick(make_pick(), db, picks_dir) is True
        # A re-run produces a new pick_id but the same game and bet type
        assert log_pick(make_pick(), db, picks_dir) is False

        assert len(get_picks(db_path=db)) == 1
        data = json.loads((picks_dir / "ncaaf_week_5_2026.json").read_text())
        assert len(data["picks"]) == 1

    def test_different_bet_type_on_same_game_is_logged(self, tmp_path):
        db, picks_dir = tmp_path / "test.db", tmp_path / "picks"
        log_pick(make_pick(), db, picks_dir)
        total = make_pick(bet_type="total", selection="Under 47.5", selection_side="under", line=47.5)
        assert log_pick(total, db, picks_dir) is True

    def test_on_demand_pick_on_same_game_is_logged(self, tmp_path):
        """A later single-game analysis must not be blocked by the weekly run."""
        db, picks_dir = tmp_path / "test.db", tmp_path / "picks"
        log_pick(make_pick(), db, picks_dir)
        assert log_pick(make_pick(pull_timing="on_demand"), db, picks_dir) is True

    def test_allow_duplicate_overrides_the_check(self, tmp_path):
        db, picks_dir = tmp_path / "test.db", tmp_path / "picks"
        log_pick(make_pick(), db, picks_dir)
        assert log_pick(make_pick(), db, picks_dir, allow_duplicate=True) is True

    def test_log_picks_returns_only_what_was_logged(self, tmp_path):
        db, picks_dir = tmp_path / "test.db", tmp_path / "picks"
        first, repeat = make_pick(), make_pick()
        logged = log_picks([first, repeat], db, picks_dir)
        assert [p.pick_id for p in logged] == [first.pick_id]


class TestUpdateResult:
    def test_scoring_keeps_closing_odds_already_stored(self, tmp_path):
        db = tmp_path / "test.db"
        pick = make_pick()
        log_pick(pick, db, tmp_path / "picks")

        update_pick_result(pick.pick_id, "win", 0.9091, closing_odds=-120, db_path=db)
        # Scoring again without closing odds must not blank them out
        update_pick_result(pick.pick_id, "win", 0.9091, db_path=db)

        loaded = get_picks(db_path=db)[0]
        assert loaded.closing_odds == -120
        assert loaded.result == "win"


def test_scan_flag_label_round_trips_as_true_false_or_blank(tmp_path):
    db, picks_dir = tmp_path / "test.db", tmp_path / "picks"
    for i, flag in enumerate((True, False, None)):
        log_pick(make_pick(game_id=f"evt_{i}", scan_flagged=flag), db, picks_dir)
    stored = {p.game_id: p.scan_flagged for p in get_picks(db_path=db)}
    assert stored == {"evt_0": True, "evt_1": False, "evt_2": None}
