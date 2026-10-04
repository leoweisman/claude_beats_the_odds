"""
Tests for the ESPN rankings updater.

The ESPN feed is mocked — these tests never touch the network.
"""

import json
from unittest.mock import MagicMock, patch

import requests

from src.game_filter import find_rank
from src.rankings import update_rankings


def _espn_response(team_count: int = 25, with_cfp: bool = False) -> MagicMock:
    """Build a fake ESPN rankings response."""
    def poll(name, poll_type, count):
        return {
            "name": name,
            "type": poll_type,
            "headline": "2026 NCAA Football Rankings - AP Poll Week 5",
            "date": "2026-09-27T07:00Z",
            "ranks": [
                {"current": i, "team": {"location": f"School {i}", "name": "Mascots"}}
                for i in range(1, count + 1)
            ],
        }

    polls = [poll("AFCA Coaches Poll", "usa", 25), poll("AP Top 25", "ap", team_count)]
    if with_cfp:
        polls.append(poll("Playoff Committee Rankings", "cfp", 25))
    response = MagicMock()
    response.json.return_value = {"rankings": polls}
    return response


def test_successful_update_writes_file_and_dated_copy(tmp_path):
    path, archive = tmp_path / "rankings.json", tmp_path / "archive"
    with patch("src.rankings.requests.get", return_value=_espn_response()):
        status = update_rankings(path, archive)

    assert status.fresh is True
    assert status.team_count == 25
    saved = json.loads(path.read_text())
    assert saved["teams"][0] == {
        "rank": 1, "poll": "AP", "name": "School 1 Mascots",
        "location": "School 1", "mascot": "Mascots",
    }
    assert (archive / "rankings_2026-09-27.json").exists()


def test_ap_poll_is_used_before_the_cfp_rankings_exist(tmp_path):
    with patch("src.rankings.requests.get", return_value=_espn_response()):
        status = update_rankings(tmp_path / "rankings.json", tmp_path / "archive")
    saved = json.loads((tmp_path / "rankings.json").read_text())
    assert status.poll == "AP" and saved["poll"] == "AP"
    assert "AP Top 25" in status.message
    assert {t["poll"] for t in saved["teams"]} == {"AP"}


def test_cfp_rankings_replace_the_ap_poll_once_released(tmp_path):
    response = _espn_response(with_cfp=True)
    # Make the two polls different: the CFP ranks "Playoff 1..25", the AP "School 1..25"
    for entry in response.json.return_value["rankings"][2]["ranks"]:
        entry["team"]["location"] = f"Playoff {entry['current']}"
    with patch("src.rankings.requests.get", return_value=response):
        status = update_rankings(tmp_path / "rankings.json", tmp_path / "archive")

    saved = json.loads((tmp_path / "rankings.json").read_text())
    assert status.poll == "CFP" and status.team_count == 25
    assert "CFP rankings" in status.message
    assert {t["poll"] for t in saved["teams"]} == {"CFP"}          # the AP poll is not mixed in
    assert find_rank("Playoff 3 Mascots", saved["teams"]) == "#3 CFP"
    assert find_rank("School 3 Mascots", saved["teams"]) is None   # AP-only teams are no longer in scope


def test_incomplete_cfp_rankings_fall_back_to_the_ap_poll_with_a_warning(tmp_path):
    response = _espn_response(with_cfp=True)
    response.json.return_value["rankings"][2]["ranks"] = response.json.return_value["rankings"][2]["ranks"][:12]
    with patch("src.rankings.requests.get", return_value=response):
        status = update_rankings(tmp_path / "rankings.json", tmp_path / "archive")
    assert status.poll == "AP"
    assert "WARNING" in status.message and "CFP rankings had 12 teams" in status.message


def test_network_failure_keeps_last_weeks_file(tmp_path):
    path = tmp_path / "rankings.json"
    last_week = {"as_of": "2026-09-20T07:00Z", "teams": ["Georgia Bulldogs"]}
    path.write_text(json.dumps(last_week))

    with patch("src.rankings.requests.get", side_effect=requests.exceptions.ConnectionError("down")):
        status = update_rankings(path, tmp_path / "archive")

    assert status.fresh is False
    assert status.team_count == 1
    assert "2026-09-20" in status.message
    assert json.loads(path.read_text()) == last_week  # untouched


def test_unexpected_feed_contents_keep_last_weeks_file(tmp_path):
    path = tmp_path / "rankings.json"
    path.write_text(json.dumps({"as_of": "2026-09-20T07:00Z", "teams": ["Georgia Bulldogs"]}))

    # Only 12 teams in the AP poll: treat the feed as broken
    with patch("src.rankings.requests.get", return_value=_espn_response(team_count=12)):
        status = update_rankings(path, tmp_path / "archive")

    assert status.fresh is False
    assert json.loads(path.read_text())["teams"] == ["Georgia Bulldogs"]


def test_failure_with_no_earlier_file_says_so(tmp_path):
    with patch("src.rankings.requests.get", side_effect=requests.exceptions.Timeout()):
        status = update_rankings(tmp_path / "rankings.json", tmp_path / "archive")
    assert status.fresh is False
    assert status.team_count == 0
    assert "no earlier rankings file" in status.message


def test_espn_names_that_differ_from_the_odds_api_are_translated(tmp_path):
    """ESPN says "App State"; The-Odds-API says "Appalachian State Mountaineers"."""
    response = _espn_response()
    response.json.return_value["rankings"][1]["ranks"][24]["team"] = {
        "location": "App State", "name": "Mountaineers"
    }
    with patch("src.rankings.requests.get", return_value=response):
        update_rankings(tmp_path / "rankings.json", tmp_path / "archive")

    teams = json.loads((tmp_path / "rankings.json").read_text())["teams"]
    assert teams[24]["name"] == "Appalachian State Mountaineers"
    assert find_rank("Appalachian State Mountaineers", teams) == "#25"
    assert find_rank("West Virginia Mountaineers", teams) is None


class TestPollAge:
    def test_this_weeks_poll_is_fine(self):
        from datetime import datetime, timezone
        from src.rankings import poll_age_warning
        tuesday = datetime(2026, 10, 6, 23, 0, tzinfo=timezone.utc)
        assert poll_age_warning("2026-10-04T07:00Z", "AP", tuesday) == ""            # Sunday's AP poll
        assert poll_age_warning("2026-11-03T07:00Z", "CFP", datetime(2026, 11, 4, 4, 0, tzinfo=timezone.utc)) == ""

    def test_last_weeks_poll_is_flagged(self):
        from datetime import datetime, timezone
        from src.rankings import poll_age_warning
        # The CFP rankings come out Tuesday evening; if the feed still has last Tuesday's, say so
        warning = poll_age_warning("2026-10-27T07:00Z", "CFP", datetime(2026, 11, 4, 4, 0, tzinfo=timezone.utc))
        assert warning.startswith("WARNING: the CFP rankings in use are dated 2026-10-27 (7 days ago)")

    def test_unreadable_date_gives_no_warning(self):
        from src.rankings import poll_age_warning
        assert poll_age_warning("", "AP") == ""
