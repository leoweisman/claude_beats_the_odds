"""
Client for OddsPapi (https://oddspapi.io), used only as a fallback for the
estimated Pinnacle fair price (src/pinnacle_estimate.py): when The-Odds-API's
closing pull has no Pinnacle price for a game at all, OddsPapi's price history
shows Pinnacle's last price before it took the game down, and Circa's closing
line (the operator's choice, Nov 15, 2026).

The key is read from the ODDSPAPI_API_KEY environment variable, which the
scripts load from .env. It is never printed: errors have it removed.

Plan: free (250 requests a month, 5 seconds between historical-odds calls, at
most 3 bookmakers per call). It is needed only for the rare game Pinnacle took
down before kickoff (twice in Weeks 6-11, 2026), and every response is saved
under data/oddspapi/, so a re-run asks for nothing again.
"""

import json
import logging
import os
import re
import time
from pathlib import Path
from typing import Any, Optional

import requests

from src.config_loader import PROJECT_ROOT

logger = logging.getLogger(__name__)

BASE_URL = "https://api.oddspapi.io/v4"
CACHE_DIR = PROJECT_ROOT / "data" / "oddspapi"
NCAAF_TOURNAMENT = 27653          # OddsPapi's "ncaa-regular-season" (American football)
COOLDOWN_SECONDS = 5.5            # documented cooldown between calls, plus a margin


class OddsPapiError(Exception):
    """An OddsPapi request failed. The message never contains the API key."""


class OddsPapiClient:
    """A small OddsPapi client with a response cache and a call counter."""

    def __init__(self, api_key: str | None = None, cache_dir: Path | None = None):
        self.api_key = api_key if api_key is not None else os.environ.get("ODDSPAPI_API_KEY", "")
        self.cache_dir = cache_dir or CACHE_DIR
        self.calls_made = 0
        self._last_call = 0.0

    @property
    def available(self) -> bool:
        return bool(self.api_key)

    def get(self, path: str, **params: Any) -> Any:
        """
        GET an endpoint, returning parsed JSON (cached on disk by path and parameters).

        Raises:
            OddsPapiError: On a missing key, HTTP error, or network failure.
        """
        cache_file = self._cache_file(path, params)
        if cache_file.exists():
            with open(cache_file) as f:
                return json.load(f)
        if not self.api_key:
            raise OddsPapiError("No OddsPapi key: add ODDSPAPI_API_KEY=... to .env.")

        wait = COOLDOWN_SECONDS - (time.monotonic() - self._last_call)
        if wait > 0:
            time.sleep(wait)
        try:
            response = requests.get(f"{BASE_URL}/{path}", params=dict(params, apiKey=self.api_key), timeout=60)
            self._last_call = time.monotonic()
            response.raise_for_status()
        except requests.exceptions.HTTPError as e:
            status = e.response.status_code if e.response is not None else "unknown"
            hint = {401: "The OddsPapi key was rejected — check ODDSPAPI_API_KEY in .env.",
                    404: "OddsPapi has no data for this request.",
                    429: "The OddsPapi request limit has been reached."}.get(status, "")
            body = self._redact(e.response.text[:200]) if e.response is not None else ""
            raise OddsPapiError(f"OddsPapi returned HTTP {status} for {path}. {hint} {body}".strip()) from None
        except requests.exceptions.RequestException as e:
            raise OddsPapiError(f"Could not reach OddsPapi for {path}: {self._redact(str(e))}") from None

        self.calls_made += 1
        try:
            data = response.json()
        except ValueError:
            raise OddsPapiError(f"OddsPapi returned a reply that isn't JSON for {path}.") from None
        try:
            cache_file.parent.mkdir(parents=True, exist_ok=True)
            with open(cache_file, "w") as f:
                json.dump(data, f)
        except OSError as e:
            logger.warning("Could not cache the OddsPapi response: %s", e)
        return data

    # --- The three requests the estimate uses ---

    def fixtures(self, date_from: str, date_to: str) -> list[dict]:
        """College football fixtures between two dates (YYYY-MM-DD, UTC)."""
        return self.get("fixtures", tournamentId=NCAAF_TOURNAMENT, **{"from": date_from, "to": date_to}) or []

    def historical_odds(self, fixture_id: str, bookmakers: str = "pinnacle,circasports") -> dict:
        """Every price change for one fixture at the named books (at most three)."""
        return self.get("historical-odds", fixtureId=fixture_id, bookmakers=bookmakers) or {}

    def markets(self) -> dict[str, dict]:
        """The market catalogue, by market ID (names, handicap, outcome names)."""
        return {str(m["marketId"]): m for m in self.get("markets") or []}

    def _cache_file(self, path: str, params: dict) -> Path:
        key = "_".join(f"{k}-{v}" for k, v in sorted(params.items()))
        name = re.sub(r"[^A-Za-z0-9_.,-]+", "-", f"{path}__{key}" if key else path)
        return self.cache_dir / f"{name}.json"

    def _redact(self, text: str) -> str:
        return text.replace(self.api_key, "<key>") if self.api_key else text
