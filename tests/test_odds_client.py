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


class TestHistoricalGameOdds:
    def test_per_game_endpoint_with_requested_markets_and_time(self):
        from datetime import datetime, timezone
        client = OddsClient(CONFIG)
        response = MagicMock()
        response.headers = {"x-requests-used": "10", "x-requests-remaining": "19634"}
        response.json.return_value = {
            "timestamp": "2026-10-03T23:25:36Z",
            "data": {
                "id": "evt1",
                "home_team": "USC Trojans",
                "away_team": "Washington Huskies",
                "bookmakers": [
                    {"key": "draftkings", "markets": [{"key": "alternate_spreads", "outcomes": []}]},
                    {"key": "bovada", "markets": []},
                ],
            },
        }
        kickoff = datetime(2026, 10, 3, 23, 30, tzinfo=timezone.utc)
        with patch("src.odds_client.requests.get", return_value=response) as get:
            result = client.fetch_historical_event_odds(
                "ncaaf", "evt1", kickoff, ["alternate_spreads"], save_snapshot=False
            )

        url, params = get.call_args.args[0], get.call_args.kwargs["params"]
        assert url.endswith("/historical/sports/americanfootball_ncaaf/events/evt1/odds")
        assert params["markets"] == "alternate_spreads"
        assert params["date"] == "2026-10-03T23:30:00Z"
        assert result["timestamp"] == "2026-10-03T23:25:36Z"
        assert [b["key"] for b in result["game"]["bookmakers"]] == ["draftkings"]
        assert client.get_remaining_credits() == 19634

    def test_no_data_gives_no_game(self):
        from datetime import datetime, timezone
        client = OddsClient(CONFIG)
        response = MagicMock()
        response.headers = {}
        response.json.return_value = {"timestamp": "2026-10-03T23:25:36Z", "data": None}
        with patch("src.odds_client.requests.get", return_value=response):
            result = client.fetch_historical_event_odds(
                "ncaaf", "evt1", datetime(2026, 10, 3, tzinfo=timezone.utc), ["alternate_totals"],
                save_snapshot=False,
            )
        assert result["game"] is None


class TestBookSelection:
    def test_books_are_named_in_the_request_not_a_region(self):
        client = OddsClient(CONFIG)
        response = MagicMock()
        response.headers = {}
        response.json.return_value = []
        with patch("src.odds_client.requests.get", return_value=response) as get:
            client.fetch_odds("ncaaf", save_snapshot=False)
        params = get.call_args.kwargs["params"]
        assert params["bookmakers"] == "draftkings,fanduel"
        assert "regions" not in params

    def test_more_than_ten_books_fall_back_to_the_region(self):
        client = OddsClient(CONFIG)
        assert client._book_params({f"book{i}" for i in range(11)}) == {"regions": "us"}

    def test_kalshi_prices_come_back_after_fee(self):
        config = {"odds_api": dict(CONFIG["odds_api"], bookmakers=["fanduel", "kalshi"])}
        client = OddsClient(config)
        response = MagicMock()
        response.headers = {}
        response.json.return_value = [{
            "id": "evt1", "home_team": "Alabama Crimson Tide", "away_team": "Georgia Bulldogs",
            "bookmakers": [
                {"key": "fanduel", "title": "FanDuel", "markets": [
                    {"key": "spreads", "outcomes": [{"name": "Georgia Bulldogs", "price": -115, "point": 1.5}]}]},
                {"key": "kalshi", "title": "Kalshi", "markets": [
                    {"key": "spreads", "outcomes": [{"name": "Georgia Bulldogs", "price": -104, "point": 1.5},
                                                    {"name": "Alabama Crimson Tide", "price": 100, "point": -1.5}]}]},
            ],
        }]
        with patch("src.odds_client.requests.get", return_value=response):
            games = client.fetch_odds("ncaaf", save_snapshot=False)
        fanduel, kalshi = games[0]["bookmakers"]
        assert fanduel["markets"][0]["outcomes"][0]["price"] == -115
        outcome = kalshi["markets"][0]["outcomes"][0]
        assert outcome["price"] == -112 and outcome["quoted_price"] == -104
        assert kalshi["fee_adjusted"]

    def test_no_offer_placeholders_never_reach_the_odds(self):
        config = {"odds_api": dict(CONFIG["odds_api"], bookmakers=["fanduel", "kalshi"])}
        client = OddsClient(config)
        response = MagicMock()
        response.headers = {}
        response.json.return_value = [{
            "id": "evt1", "home_team": "Notre Dame Fighting Irish", "away_team": "Stanford Cardinal",
            "bookmakers": [{"key": "kalshi", "title": "Kalshi", "markets": [
                {"key": "h2h", "outcomes": [{"name": "Stanford Cardinal", "price": 9900},
                                            {"name": "Notre Dame Fighting Irish", "price": -100000}]},
                {"key": "spreads", "outcomes": [{"name": "Stanford Cardinal", "price": -104, "point": 37.5},
                                                {"name": "Notre Dame Fighting Irish", "price": 100, "point": -37.5}]}]}],
        }]
        with patch("src.odds_client.requests.get", return_value=response):
            kalshi = client.fetch_odds("ncaaf", save_snapshot=False)[0]["bookmakers"][0]
        assert [m["key"] for m in kalshi["markets"]] == ["spreads"]
        assert kalshi["dropped_markets"][0]["market"] == "h2h"
