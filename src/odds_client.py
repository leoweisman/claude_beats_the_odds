"""
The-Odds-API client for the CFB Betting Analysis Agent.

Fetches odds data, filters to configured bookmakers, tracks API credit
usage, and saves raw response snapshots to disk.
"""

import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import requests

from src.config_loader import PROJECT_ROOT, get_bookmakers, get_markets, get_sport_key
from src.exchange_fees import _as_time, apply_exchange_fees, screen_prices

logger = logging.getLogger(__name__)

# Where raw API responses are saved
SNAPSHOTS_DIR = PROJECT_ROOT / "data" / "odds_snapshots"
CLOSING_SNAPSHOTS_DIR = SNAPSHOTS_DIR / "closing"
SCORES_DIR = PROJECT_ROOT / "data" / "results"


class OddsAPIError(Exception):
    """
    Raised when a request to The-Odds-API fails.

    The message is safe to print, log, or email: it never contains the
    API key (the raw `requests` errors include the full URL, key and all).
    """


class OddsClient:
    """
    Wrapper around The-Odds-API v4.

    Handles fetching odds, filtering bookmakers, tracking credit usage,
    and saving raw snapshots.
    """

    def __init__(self, config: dict):
        """
        Initialize the odds client.

        Args:
            config: Loaded config dictionary (from config_loader.load_config).
        """
        self.api_key = config["odds_api"]["api_key"]
        self.base_url = config["odds_api"]["base_url"]
        self.region = config["odds_api"].get("bookmaker_regions", "us")
        self.odds_format = config["odds_api"].get("odds_format", "american")
        self.config = config

        # Credit tracking — updated from API response headers
        self.credits_used: Optional[int] = None
        self.credits_remaining: Optional[int] = None

        # Path of the most recent snapshot saved by fetch_odds (None until one is saved)
        self.last_snapshot_path: Optional[Path] = None

    def fetch_odds(
        self,
        sport_alias: str,
        markets: list[str] | None = None,
        bookmakers: list[str] | None = None,
        save_snapshot: bool = True,
        snapshot_dir: Path | None = None,
    ) -> list[dict[str, Any]]:
        """
        Fetch current odds for all available games in the given sport.

        Args:
            sport_alias: Short sport name ('ncaaf', 'ncaab', 'ncaaw').
            markets: Markets to fetch. Defaults to config value (spreads, totals, h2h).
            bookmakers: Bookmaker keys to filter to. Defaults to config value.
            save_snapshot: Whether to save the raw response as a JSON snapshot.
            snapshot_dir: Where to save it (default data/odds_snapshots/; the
                Self-Improving arm keeps its own).

        Returns:
            List of game dicts with odds filtered to only the configured bookmakers.
        """
        sport_key = get_sport_key(self.config, sport_alias)
        markets = markets or get_markets(self.config)
        target_bookmakers = set(bookmakers or get_bookmakers(self.config))

        # The-Odds-API v4 endpoint
        url = f"{self.base_url}/sports/{sport_key}/odds"
        params = {
            "apiKey": self.api_key,
            "markets": ",".join(markets),
            "oddsFormat": self.odds_format,
        }
        params.update(self._book_params(target_bookmakers))

        logger.info(
            "Fetching odds: sport=%s, markets=%s, books=%s",
            sport_key,
            ",".join(markets),
            params.get("bookmakers") or params.get("regions"),
        )

        response = self._get(url, params, what=f"odds for {sport_key}")

        # Update credit tracking from response headers
        self._update_credits(response.headers)

        raw_games = response.json()
        logger.info(
            "Received %d games from API (credits remaining: %s)",
            len(raw_games),
            self.credits_remaining,
        )

        # Filter bookmakers in the response to only include our configured set
        filtered_games = self._filter_bookmakers(raw_games, target_bookmakers)

        # Save snapshot
        if save_snapshot:
            self.last_snapshot_path = self._save_snapshot(sport_alias, filtered_games, snapshot_dir)

        return filtered_games

    def fetch_scores(
        self,
        sport_alias: str,
        days_from: int = 3,
        save_snapshot: bool = True,
    ) -> list[dict[str, Any]]:
        """
        Fetch recent scores/results for completed games.

        Args:
            sport_alias: Short sport name ('ncaaf', 'ncaab', 'ncaaw').
            days_from: How many days back to fetch scores (1-3; the API keeps
                completed games for 3 days only).
            save_snapshot: Whether to save the raw response under data/results/.

        Returns:
            List of game score dicts from the API.
        """
        sport_key = get_sport_key(self.config, sport_alias)
        url = f"{self.base_url}/sports/{sport_key}/scores"
        params = {
            "apiKey": self.api_key,
            "daysFrom": days_from,
        }

        logger.info("Fetching scores: sport=%s, days_from=%d", sport_key, days_from)

        response = self._get(url, params, what=f"scores for {sport_key}")

        self._update_credits(response.headers)
        scores = response.json()

        # Keep the raw pull: scores are only available from the API for 3 days
        if save_snapshot:
            self._save_json(
                SCORES_DIR,
                f"scores_{sport_alias}",
                {"sport": sport_alias, "days_from": days_from, "events": scores},
            )
        return scores

    def fetch_historical_odds(
        self,
        sport_alias: str,
        when: datetime,
        markets: list[str] | None = None,
        event_ids: list[str] | None = None,
        bookmakers: list[str] | None = None,
        save_snapshot: bool = True,
    ) -> dict[str, Any]:
        """
        Fetch odds as they stood at a past moment (paid plans only).

        The API returns the closest snapshot AT OR BEFORE `when`, so asking
        for a game's kickoff time gives its closing lines. Snapshots are
        about 5 minutes apart.

        Cost: 10 credits per market per call (30 for spreads+totals+h2h),
        no matter how many games are returned.

        Args:
            sport_alias: Short sport name ('ncaaf', 'ncaab', 'ncaaw').
            when: The moment to look up (timezone-aware).
            markets: Markets to fetch. Defaults to config value.
            event_ids: If given, only these games are returned.
            bookmakers: Bookmaker keys to keep. Defaults to config value.
            save_snapshot: Whether to save the response under
                data/odds_snapshots/closing/.

        Returns:
            Dict with 'timestamp' (when the snapshot was actually taken),
            'previous_timestamp', 'next_timestamp', and 'games' (filtered
            to the configured bookmakers).
        """
        sport_key = get_sport_key(self.config, sport_alias)
        markets = markets or get_markets(self.config)
        target_bookmakers = set(bookmakers or get_bookmakers(self.config))
        when_text = when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

        url = f"{self.base_url}/historical/sports/{sport_key}/odds"
        params = {
            "apiKey": self.api_key,
            "markets": ",".join(markets),
            "oddsFormat": self.odds_format,
            "date": when_text,
        }
        params.update(self._book_params(target_bookmakers))
        if event_ids:
            params["eventIds"] = ",".join(event_ids)

        logger.info(
            "Fetching historical odds: sport=%s, at=%s, markets=%s",
            sport_key, when_text, ",".join(markets),
        )
        response = self._get(url, params, what=f"historical odds for {sport_key} at {when_text}")
        self._update_credits(response.headers)

        body = response.json()
        result = {
            "sport": sport_alias,
            "requested": when_text,
            "timestamp": body.get("timestamp"),
            "previous_timestamp": body.get("previous_timestamp"),
            "next_timestamp": body.get("next_timestamp"),
            "bookmakers_requested": sorted(target_bookmakers),
            "games": self._filter_bookmakers(body.get("data", []), target_bookmakers,
                                             _as_time(body.get("timestamp")) or when),
        }
        logger.info(
            "Historical snapshot %s: %d games (credits remaining: %s)",
            result["timestamp"], len(result["games"]), self.credits_remaining,
        )

        if save_snapshot:
            self._save_json(
                CLOSING_SNAPSHOTS_DIR,
                f"{sport_alias}_closing_{when.astimezone(timezone.utc).strftime('%Y%m%d_%H%M')}",
                result,
            )
        return result

    def fetch_historical_event_odds(
        self,
        sport_alias: str,
        event_id: str,
        when: datetime,
        markets: list[str],
        bookmakers: list[str] | None = None,
        save_snapshot: bool = True,
    ) -> dict[str, Any]:
        """
        Fetch one game's odds as they stood at a past moment, for any market.

        This per-game endpoint is the only way to get alternate lines
        (alternate_spreads, alternate_totals) from the historical data. Like
        the all-games version it returns the last snapshot at or before
        `when`. Paid plans only; costs 10 credits per market per region.

        Args:
            sport_alias: Short sport name ('ncaaf', ...).
            event_id: The-Odds-API game ID.
            when: The moment to look up (normally kickoff).
            markets: Markets to fetch, e.g. ['alternate_spreads'].
            bookmakers: Bookmaker keys to keep. Defaults to config value.
            save_snapshot: Whether to save the response to data/odds_snapshots/closing/.

        Returns:
            {"requested", "timestamp", "game"} — game is the game's dict
            (bookmakers filtered to the configured ones), or None if the
            response had no data for it.
        """
        sport_key = get_sport_key(self.config, sport_alias)
        target_bookmakers = set(bookmakers or get_bookmakers(self.config))
        when_text = when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

        url = f"{self.base_url}/historical/sports/{sport_key}/events/{event_id}/odds"
        params = {
            "apiKey": self.api_key,
            "markets": ",".join(markets),
            "oddsFormat": self.odds_format,
            "date": when_text,
        }
        params.update(self._book_params(target_bookmakers))
        logger.info(
            "Fetching historical game odds: event=%s, at=%s, markets=%s",
            event_id, when_text, ",".join(markets),
        )
        response = self._get(url, params, what=f"historical {','.join(markets)} for game {event_id} at {when_text}")
        self._update_credits(response.headers)

        body = response.json()
        data = body.get("data") or None
        game = self._filter_bookmakers([data], target_bookmakers,
                                       _as_time(body.get("timestamp")) or when)[0] if data else None
        result = {
            "sport": sport_alias,
            "event_id": event_id,
            "requested": when_text,
            "markets": markets,
            "bookmakers_requested": sorted(target_bookmakers),   # so a later run knows it can reuse this file
            "timestamp": body.get("timestamp"),
            "game": game,
        }
        logger.info(
            "Historical game snapshot %s: %d bookmaker(s) (credits remaining: %s)",
            result["timestamp"], len((game or {}).get("bookmakers", [])), self.credits_remaining,
        )

        if save_snapshot:
            self._save_json(
                CLOSING_SNAPSHOTS_DIR,
                f"{sport_alias}_closing-alt_{event_id}_{when.astimezone(timezone.utc).strftime('%Y%m%d_%H%M')}",
                result,
            )
        return result

    def fetch_event_odds(
        self,
        sport_alias: str,
        event_id: str,
        markets: list[str],
        bookmakers: list[str] | None = None,
    ) -> Optional[dict[str, Any]]:
        """
        Fetch one game's current odds for any market (e.g. alternate lines).

        The live version of fetch_historical_event_odds, used by
        scripts/current_clv.py. Costs 1 credit per market (up to 10 named
        books). Nothing is saved.

        Returns:
            The game's dict (bookmakers filtered, fees added and fake prices
            dropped, as in fetch_odds), or None if the API had no data.
        """
        sport_key = get_sport_key(self.config, sport_alias)
        target_bookmakers = set(bookmakers or get_bookmakers(self.config))
        url = f"{self.base_url}/sports/{sport_key}/events/{event_id}/odds"
        params = {"apiKey": self.api_key, "markets": ",".join(markets), "oddsFormat": self.odds_format}
        params.update(self._book_params(target_bookmakers))
        logger.info("Fetching current game odds: event=%s, markets=%s", event_id, ",".join(markets))
        response = self._get(url, params, what=f"current {','.join(markets)} for game {event_id}")
        self._update_credits(response.headers)
        body = response.json()
        return self._filter_bookmakers([body], target_bookmakers)[0] if body else None

    def _save_json(self, directory: Path, name: str, payload: dict) -> Path:
        """Save a raw API response as a timestamped JSON file."""
        directory.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        filepath = directory / f"{name}_{stamp}.json"
        payload = dict(payload, fetched_at=datetime.now(timezone.utc).isoformat(),
                       credits_remaining=self.credits_remaining)
        with open(filepath, "w") as f:
            json.dump(payload, f, indent=2, default=str)
        logger.info("Saved %s", filepath)
        return filepath

    def get_remaining_credits(self) -> Optional[int]:
        """
        Return the last-known remaining API credits.

        Returns None if no API call has been made yet in this session.
        """
        return self.credits_remaining

    def _get(self, url: str, params: dict, what: str) -> requests.Response:
        """
        Make a GET request and turn any failure into a key-free OddsAPIError.

        Args:
            url: Full endpoint URL.
            params: Query parameters (including the API key).
            what: Short description for error messages, e.g. "odds for ncaaf".

        Returns:
            The successful response.

        Raises:
            OddsAPIError: On timeout, HTTP error, or network failure.
        """
        try:
            response = requests.get(url, params=params, timeout=30)
            response.raise_for_status()
        except requests.exceptions.Timeout:
            message = f"The-Odds-API timed out fetching {what}. Try again in a minute."
        except requests.exceptions.HTTPError as e:
            status = e.response.status_code if e.response is not None else "unknown"
            if status == 401:
                hint = "The API key was rejected or the plan is out of credits. Check api_key in config/config.yaml."
            elif status == 429:
                hint = "Rate limited. Wait a few seconds and try again."
            elif status == 422:
                hint = "The request was invalid: the sport may be out of season or a parameter is wrong."
            else:
                hint = "Unexpected error from the API."
            detail = self._redact(e.response.text[:200]) if e.response is not None else ""
            message = f"The-Odds-API returned HTTP {status} fetching {what}. {hint} {detail}".strip()
        except requests.exceptions.RequestException as e:
            message = f"Network error fetching {what}: {self._redact(str(e))}"
        else:
            return response

        logger.error(message)
        # "from None" drops the original exception, whose text contains the key
        raise OddsAPIError(message) from None

    def _redact(self, text: str) -> str:
        """Remove the API key from a piece of text."""
        return text.replace(self.api_key, "***") if self.api_key else text

    def _update_credits(self, headers: dict) -> None:
        """Parse credit usage from API response headers."""
        used = headers.get("x-requests-used")
        remaining = headers.get("x-requests-remaining")

        if used is not None:
            self.credits_used = int(used)
        if remaining is not None:
            self.credits_remaining = int(remaining)

    def _book_params(self, target_bookmakers: set[str]) -> dict[str, str]:
        """
        Which books to ask the API for. Naming the books (up to 10) costs the
        same as one region and lets us mix regions — Kalshi is in the
        exchange region, the sportsbooks in the US one. More than 10 named
        books would cost extra, so then fall back to the configured region.
        """
        if 0 < len(target_bookmakers) <= 10:
            return {"bookmakers": ",".join(sorted(target_bookmakers))}
        return {"regions": self.region}

    def _filter_bookmakers(
        self, games: list[dict], target_bookmakers: set[str]
    , as_of: Optional[datetime] = None) -> list[dict]:
        """
        Filter each game's bookmakers to only include our configured set,
        with unusable prices dropped and exchange fees added.

        Args:
            games: Raw game list from the API.
            target_bookmakers: Set of bookmaker keys to keep.

        Returns:
            Same game list, but with each game's bookmakers filtered.
        """
        # Track which configured bookmakers actually appear in the data
        found_bookmakers: set[str] = set()

        filtered = []
        for game in games:
            game_copy = dict(game)
            if "bookmakers" in game_copy:
                # Prices that aren't real are dropped, then exchange prices get
                # their fees added (see src/exchange_fees.py)
                game_copy["bookmakers"] = [
                    apply_exchange_fees(screen_prices(bm), as_of)
                    for bm in game_copy["bookmakers"]
                    if bm.get("key") in target_bookmakers
                ]
                for bm in game_copy["bookmakers"]:
                    found_bookmakers.add(bm.get("key", ""))
            filtered.append(game_copy)

        # Log which bookmakers were found and which are missing
        missing = target_bookmakers - found_bookmakers
        if found_bookmakers:
            logger.info("Bookmakers found: %s", ", ".join(sorted(found_bookmakers)))
        if missing:
            logger.info(
                "Bookmakers configured but not in API response (may require paid tier): %s",
                ", ".join(sorted(missing)),
            )

        return filtered

    def _save_snapshot(self, sport_alias: str, games: list[dict], directory: Path | None = None) -> Path:
        """
        Save raw API response data as a timestamped JSON file.

        Args:
            sport_alias: Short sport name for the filename.
            games: Filtered game data to save.
            directory: Folder to save in (default data/odds_snapshots/).

        Returns:
            Path to the saved snapshot file.
        """
        directory = directory or SNAPSHOTS_DIR
        directory.mkdir(parents=True, exist_ok=True)
        timestamp = datetime.utcnow().strftime("%Y%m%d_%H%M%S")
        filename = f"{sport_alias}_{timestamp}.json"
        filepath = directory / filename

        snapshot = {
            "sport": sport_alias,
            "fetched_at": datetime.utcnow().isoformat(),
            "credits_remaining": self.credits_remaining,
            "game_count": len(games),
            "games": games,
        }

        with open(filepath, "w") as f:
            json.dump(snapshot, f, indent=2, default=str)

        logger.info("Saved odds snapshot to %s", filepath)
        return filepath


def format_odds_display(games: list[dict], sport: str = "ncaaf") -> str:
    """
    Format game odds into a clean, readable CLI display.

    Args:
        games: List of game dicts (filtered, from fetch_odds).
        sport: Sport alias for display header.

    Returns:
        Formatted string ready to print.
    """
    if not games:
        return f"No games found for {sport}."

    lines = []
    lines.append(f"\n{'='*70}")
    lines.append(f"  CURRENT ODDS — {sport.upper()}  ({len(games)} games)")
    lines.append(f"{'='*70}")

    for game in games:
        home = game.get("home_team", "???")
        away = game.get("away_team", "???")
        commence = game.get("commence_time", "")
        lines.append(f"\n  {away} @ {home}")

        if commence:
            try:
                dt = datetime.fromisoformat(commence.replace("Z", "+00:00"))
                lines.append(f"  Kickoff: {dt.strftime('%a %b %d, %I:%M %p UTC')}")
            except (ValueError, AttributeError):
                lines.append(f"  Kickoff: {commence}")

        bookmakers = game.get("bookmakers", [])
        if not bookmakers:
            lines.append("  (no odds available from configured bookmakers)")
            continue

        # Display odds by market type
        for bm in bookmakers:
            bm_name = bm.get("title", bm.get("key", "???"))
            for market in bm.get("markets", []):
                market_key = market.get("key", "")
                outcomes = market.get("outcomes", [])

                if market_key == "spreads":
                    for o in outcomes:
                        name = o.get("name", "")
                        point = o.get("point", "")
                        price = o.get("price", "")
                        sign = "+" if isinstance(point, (int, float)) and point > 0 else ""
                        lines.append(
                            f"    {bm_name:12s} | Spread: {name} {sign}{point} ({price:+d})"
                        )

                elif market_key == "totals":
                    for o in outcomes:
                        name = o.get("name", "")  # Over / Under
                        point = o.get("point", "")
                        price = o.get("price", "")
                        lines.append(
                            f"    {bm_name:12s} | Total:  {name} {point} ({price:+d})"
                        )

                elif market_key == "h2h":
                    for o in outcomes:
                        name = o.get("name", "")
                        price = o.get("price", "")
                        lines.append(
                            f"    {bm_name:12s} | ML:     {name} ({price:+d})"
                        )

    lines.append(f"\n{'='*70}\n")
    return "\n".join(lines)
