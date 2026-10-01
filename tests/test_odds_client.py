"""
Tests for the odds client's error handling.

API calls are mocked — these tests never touch the network or spend credits.
"""

from unittest.mock import MagicMock, patch

import pytest
import requests

from src.odds_client import OddsAPIError, OddsClient

FAKE_KEY = "abc123secretkey"

CONFIG = {
    "odds_api": {
        "api_key": FAKE_KEY,
        "base_url": "https://api.the-odds-api.com/v4",
        "sports": {"ncaaf": "americanfootball_ncaaf"},
        "markets": ["spreads", "totals", "h2h"],
        "bookmakers": ["fanduel", "draftkings"],
    }
}


def _http_error_response(status: int, body: str) -> MagicMock:
    """Build a fake response whose raise_for_status() fails like requests does."""
    response = MagicMock()
    response.status_code = status
    response.text = body
    # requests puts the full URL (including the key) in the error text
    response.raise_for_status.side_effect = requests.exceptions.HTTPError(
        f"{status} Client Error for url: https://api.the-odds-api.com/v4/x?apiKey={FAKE_KEY}",
        response=response,
    )
    return response


class TestKeyNeverLeaks:
    """The API key must not appear in any error the client raises."""

    def test_http_error_message_has_no_key(self):
        client = OddsClient(CONFIG)
        response = _http_error_response(401, f'{{"message": "bad key {FAKE_KEY}"}}')
        with patch("src.odds_client.requests.get", return_value=response):
            with pytest.raises(OddsAPIError) as err:
                client.fetch_odds("ncaaf", save_snapshot=False)
        assert FAKE_KEY not in str(err.value)
        assert "401" in str(err.value)

    def test_network_error_message_has_no_key(self):
        client = OddsClient(CONFIG)
        boom = requests.exceptions.ConnectionError(
            f"Max retries exceeded with url: /v4/x?apiKey={FAKE_KEY}"
        )
        with patch("src.odds_client.requests.get", side_effect=boom):
            with pytest.raises(OddsAPIError) as err:
                client.fetch_scores("ncaaf")
        assert FAKE_KEY not in str(err.value)

    def test_original_exception_is_not_chained(self):
        """A traceback must not show the original error (it contains the key)."""
        client = OddsClient(CONFIG)
        response = _http_error_response(500, "server error")
        with patch("src.odds_client.requests.get", return_value=response):
            with pytest.raises(OddsAPIError) as err:
                client.fetch_odds("ncaaf", save_snapshot=False)
        assert err.value.__cause__ is None
        assert err.value.__suppress_context__ is True

    def test_timeout_raises_clean_error(self):
        client = OddsClient(CONFIG)
        with patch("src.odds_client.requests.get", side_effect=requests.exceptions.Timeout()):
            with pytest.raises(OddsAPIError, match="timed out"):
                client.fetch_odds("ncaaf", save_snapshot=False)


class TestSuccessfulFetch:
    def test_filters_to_configured_books_and_tracks_credits(self):
        client = OddsClient(CONFIG)
        response = MagicMock()
        response.headers = {"x-requests-used": "13", "x-requests-remaining": "19987"}
        response.json.return_value = [
            {
                "id": "evt1",
                "home_team": "Georgia Bulldogs",
                "away_team": "Auburn Tigers",
                "bookmakers": [
                    {"key": "fanduel", "title": "FanDuel", "markets": []},
                    {"key": "bovada", "title": "Bovada", "markets": []},
                ],
            }
        ]
        with patch("src.odds_client.requests.get", return_value=response):
            games = client.fetch_odds("ncaaf", save_snapshot=False)
        assert [b["key"] for b in games[0]["bookmakers"]] == ["fanduel"]
        assert client.get_remaining_credits() == 19987
