"""Tests for the CFBD client and the reviewer's game facts. No network."""

from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest
import requests

from src.cfbd_client import CFBDClient, CFBDError
from src.game_facts import find_cfbd_game, game_summary, result_surprise
from tests.test_exports import game as analyzed_game
from tests.test_pick_logger import make_pick

KEY = "secret-cfbd-key-123"


class TestClient:
    def test_caches_responses_and_counts_calls(self, tmp_path):
        client = CFBDClient(KEY, cache_dir=tmp_path)
        response = MagicMock(headers={"x-calllimit-remaining": "4990"})
        response.json.return_value = [{"id": 1}]
        with patch("src.cfbd_client.requests.get", return_value=response) as get:
            assert client.games(2026, 5) == [{"id": 1}]
            assert client.games(2026, 5) == [{"id": 1}]          # second time from the cache
        assert get.call_count == 1 and client.calls_made == 1 and client.calls_remaining == 4990
        assert get.call_args.kwargs["headers"]["Authorization"] == f"Bearer {KEY}"

    def test_errors_never_contain_the_key(self, tmp_path):
        client = CFBDClient(KEY, cache_dir=tmp_path)
        response = MagicMock(status_code=401, text=f"bad key {KEY}")
        response.raise_for_status.side_effect = requests.exceptions.HTTPError(response=response)
        with patch("src.cfbd_client.requests.get", return_value=response):
            with pytest.raises(CFBDError) as err:
                client.games(2026, 5)
        assert KEY not in str(err.value) and "401" in str(err.value) and "rejected" in str(err.value)

    def test_a_reply_that_isnt_json_is_a_cfbd_error_and_the_preview_is_skipped(self, tmp_path):
        """Nov 3, 2026: an empty /preview reply stopped a whole run; now the pack is built without it."""
        from src.self_improving.data_pack import fetch_preview
        client = CFBDClient(KEY, cache_dir=tmp_path)
        response = MagicMock(headers={}, text="")
        response.json.side_effect = requests.exceptions.JSONDecodeError("Expecting value", "", 0)
        with patch("src.cfbd_client.requests.get", return_value=response):
            with pytest.raises(CFBDError, match="isn't JSON"):
                client.games(2026, 5)
            assert fetch_preview(client, 401) is None
        assert not list(tmp_path.glob("**/*.json"))                  # nothing cached

    def test_missing_key_is_explained(self, tmp_path):
        with pytest.raises(CFBDError, match="CFBD_API_KEY"):
            CFBDClient("", cache_dir=tmp_path).games(2026, 5)


GAMES = [
    {"id": 1, "homeTeam": "Iowa", "awayTeam": "Ohio State", "startDate": "2026-10-03T19:30:00.000Z",
     "homePoints": 14, "awayPoints": 31, "homeLineScores": [6, 0, 0, 8], "awayLineScores": [10, 7, 7, 7]},
    {"id": 2, "homeTeam": "LSU", "awayTeam": "McNeese", "startDate": "2026-10-03T23:45:00.000Z"},
    {"id": 3, "homeTeam": "Miami (OH)", "awayTeam": "Toledo", "startDate": "2026-10-03T16:00:00.000Z"},
    {"id": 4, "homeTeam": "Clemson", "awayTeam": "Miami", "startDate": "2026-10-03T23:30:00.000Z"},
    {"id": 5, "homeTeam": "Massachusetts", "awayTeam": "Buffalo", "startDate": "2026-10-03T19:00:00.000Z"},
]


class TestMatching:
    def test_school_names_match_full_names(self):
        assert find_cfbd_game("Iowa Hawkeyes", "Ohio State Buckeyes", None, GAMES)["id"] == 1
        assert find_cfbd_game("LSU Tigers", "McNeese State Cowboys", None, GAMES)["id"] == 2
        assert find_cfbd_game("UMass Minutemen", "Buffalo Bulls", None, GAMES)["id"] == 5

    def test_miami_is_not_confused_with_miami_ohio(self):
        assert find_cfbd_game("Clemson Tigers", "Miami Hurricanes", None, GAMES)["id"] == 4

    def test_teams_listed_the_other_way_round(self):
        assert find_cfbd_game("Ohio State Buckeyes", "Iowa Hawkeyes", None, GAMES)["id"] == 1

    def test_no_match(self):
        assert find_cfbd_game("Texas Longhorns", "Oklahoma Sooners", None, GAMES) is None


class TestSurprise:
    def scored(self, **kw):
        return make_pick(home_score=14, away_score=31, **kw)

    def test_spread_against_the_fair_line(self):
        # Took Iowa (home) +14.5; fair line Ohio State -12 (home +12); Iowa lost by 17
        pick = self.scored(home_team="Iowa Hawkeyes", away_team="Ohio State Buckeyes",
                           selection="Iowa Hawkeyes +14.5", selection_side="home", line=14.5)
        s = result_surprise(pick, analyzed_game(fair_home_spread=12.0))
        assert (s["basis"], s["expected"], s["actual"], s["difference"]) == ("fair line", -12.0, -17, -5.0)
        assert s["sd"] == round(-5 / 15.5, 2)
        assert "expected Iowa Hawkeyes to lose by 12; they lost by 17" in s["text"]

    def test_falls_back_to_the_closing_line_without_a_fair_line(self):
        pick = self.scored(selection="Auburn Tigers +10.5", selection_side="away", line=10.5)
        s = result_surprise(pick, analyzed_game(fair_home_spread=None, closing_home_spread=-9.5))
        assert s["basis"] == "closing line" and s["expected"] == -9.5 and s["actual"] == 17

    def test_totals(self):
        under = self.scored(bet_type="total", selection="Under 47.5", selection_side="under", line=47.5)
        s = result_surprise(under, analyzed_game(fair_total=44.0))
        assert s["actual"] == 45 and s["difference"] == -1.0 and "1 more" in s["text"]

    def test_nothing_to_compare(self):
        assert result_surprise(make_pick(), analyzed_game())["sd"] is None          # no final score
        assert result_surprise(self.scored(), None)["sd"] is None


def test_summary_sections():
    box = {"teams": {"ppa": [{"team": "Iowa", "overall": {"total": -0.2}}, {"team": "Ohio State", "overall": {"total": 0.2}}]}}
    lines = [{"id": 1, "lines": [{"provider": "DraftKings", "spreadOpen": 14, "spread": 14.5,
                                   "overUnderOpen": 44.5, "overUnder": 46.5, "homeMoneyline": 500, "awayMoneyline": -700}]}]
    weather = [{"id": 1, "gameIndoors": False, "weatherCondition": "Clear", "temperature": 71.8, "windSpeed": 7.5,
                "precipitation": 0, "humidity": 34}]
    drives = [{"gameId": 1, "driveNumber": 1, "startPeriod": 1, "startTime": {"minutes": 15, "seconds": 0},
               "offense": "Iowa", "plays": 2, "yards": -11, "driveResult": "FUMBLE"}]
    wp = [{"homeWinProbability": 0.5, "playText": "kick", "homeScore": 0, "awayScore": 0},
          {"homeWinProbability": 0.3, "playText": "TD pass", "homeScore": 0, "awayScore": 7}]
    text = game_summary(GAMES[0], lines, weather, None, box, drives, wp)
    assert "Halftime: Ohio State 17, Iowa 6; after three quarters: Ohio State 24, Iowa 6" in text
    assert "DraftKings: spread 14 -> 14.5; total 44.5 -> 46.5" in text
    assert "Clear, 72°F, wind 7.5 mph" in text
    assert "EPA per play: 0.20 / -0.20" in text
    assert "Q1 15:00 Iowa: 2 plays, -11 yds -> FUMBLE" in text
    assert "50% -> 30% (score Ohio State 7, Iowa 0): TD pass" in text
