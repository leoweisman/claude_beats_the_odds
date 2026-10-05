"""Tests for the Self-Improving arm's Sunday-noon opening line."""

import json
from datetime import datetime, timezone
from unittest.mock import MagicMock

from src.game_filter import EASTERN
from src.self_improving.sunday_lines import (
    buy_missed_sunday_lines,
    load_sunday_snapshot,
    pull_sunday_lines,
    sunday_before,
)


def test_sunday_before_finds_the_weeks_sunday_noon():
    noon = datetime(2026, 10, 4, 12, 0, tzinfo=EASTERN)
    for day in (4, 5, 6, 7, 10):   # Sunday through Saturday of the same week
        assert sunday_before(datetime(2026, 10, day, 23, 0, tzinfo=EASTERN)) == noon
    assert sunday_before(datetime(2026, 10, 11, 9, 0, tzinfo=EASTERN)) == datetime(2026, 10, 11, 12, 0, tzinfo=EASTERN)


def test_live_pull_is_saved_and_read_back(tmp_path):
    client = MagicMock()
    client.fetch_odds.return_value = [{"id": "g1"}]
    now = datetime(2026, 10, 11, 16, 0, tzinfo=timezone.utc)
    pull_sunday_lines(client, 7, 2026, now, tmp_path)
    loaded = load_sunday_snapshot(7, 2026, tmp_path)
    assert loaded["source"] == "live" and loaded["games"] == [{"id": "g1"}]
    assert loaded["as_of"] == now
    assert load_sunday_snapshot(8, 2026, tmp_path) is None


def test_missed_pull_buys_the_noon_snapshot(tmp_path):
    client = MagicMock()
    client.fetch_historical_odds.return_value = {"timestamp": "2026-10-11T15:55:00Z", "games": [{"id": "g2"}]}
    buy_missed_sunday_lines(client, 7, 2026, datetime(2026, 10, 13, 23, 0, tzinfo=EASTERN), tmp_path)
    asked = client.fetch_historical_odds.call_args.args[1]
    assert asked == datetime(2026, 10, 11, 12, 0, tzinfo=EASTERN)
    loaded = load_sunday_snapshot(7, 2026, tmp_path)
    assert loaded["source"] == "historical" and loaded["games"] == [{"id": "g2"}]


def test_old_style_file_with_timestamp_key_is_read(tmp_path):
    (tmp_path / "ncaaf_sunday_2026_week_6_20261004_1200ET.json").write_text(
        json.dumps({"timestamp": "2026-10-04T15:55:36Z", "games": []}))
    loaded = load_sunday_snapshot(6, 2026, tmp_path)
    assert loaded["as_of"] == datetime(2026, 10, 4, 15, 55, 36, tzinfo=timezone.utc)
