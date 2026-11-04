"""
Client for the CollegeFootballData.com (CFBD) API.

Used by the after-action reviewer for what happened in each game: box
scores, advanced stats (EPA, success rate, havoc), drives, play-by-play
win probability, actual weather at kickoff, and opening/closing lines from
several books. (Grading still uses The-Odds-API scores.)

The key is read from the CFBD_API_KEY environment variable, which the
scripts load from .env. It is never printed: errors have it removed.

Plan: Tier 1 (5,000 calls a month, includes weather). Week-level requests
(games, lines, weather, team stats) cover a whole week in one call, so a
week of reviews uses roughly 5 calls plus 2 per game. Every response is
saved under data/cfbd/ so a re-run doesn't need to fetch it again.
"""

import json
import logging
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import requests

from src.config_loader import PROJECT_ROOT

logger = logging.getLogger(__name__)

BASE_URL = "https://api.collegefootballdata.com"
CACHE_DIR = PROJECT_ROOT / "data" / "cfbd"


class CFBDError(Exception):
    """A CFBD request failed. The message never contains the API key."""


class CFBDClient:
    """A small CFBD client with a response cache and a call counter."""

    def __init__(self, api_key: str | None = None, cache_dir: Path | None = None):
        self.api_key = api_key if api_key is not None else os.environ.get("CFBD_API_KEY", "")
        self.cache_dir = cache_dir or CACHE_DIR
        self.calls_made = 0
        self.calls_remaining: Optional[int] = None

    @property
    def available(self) -> bool:
        return bool(self.api_key)

    def get(self, path: str, use_cache: bool = True, **params: Any) -> Any:
        """
        GET an endpoint, returning parsed JSON.

        Responses are cached on disk by path and parameters; pass
        use_cache=False for data that may still change (e.g. a game not yet final).

        Raises:
            CFBDError: On a missing key, HTTP error, or network failure.
        """
        cache_file = self._cache_file(path, params)
        if use_cache and cache_file.exists():
            with open(cache_file) as f:
                return json.load(f)
        if not self.api_key:
            raise CFBDError("No CFBD API key: add CFBD_API_KEY=... to .env (see .env.example).")

        try:
            response = requests.get(
                BASE_URL + path,
                params=params,
                headers={"Authorization": f"Bearer {self.api_key}", "Accept": "application/json"},
                timeout=60,
            )
            response.raise_for_status()
        except requests.exceptions.HTTPError as e:
            status = e.response.status_code if e.response is not None else "unknown"
            hint = {401: "The CFBD key was rejected — check CFBD_API_KEY in .env.",
                    403: "This endpoint isn't included in the CFBD plan.",
                    429: "The CFBD monthly call limit has been reached."}.get(status, "")
            body = self._redact(e.response.text[:200]) if e.response is not None else ""
            raise CFBDError(f"CFBD returned HTTP {status} for {path}. {hint} {body}".strip()) from None
        except requests.exceptions.RequestException as e:
            raise CFBDError(f"Could not reach CFBD for {path}: {self._redact(str(e))}") from None

        self.calls_made += 1
        remaining = response.headers.get("x-calllimit-remaining")
        if remaining and remaining.isdigit():
            self.calls_remaining = int(remaining)
        try:
            data = response.json()
        except ValueError:
            # Seen Nov 3, 2026: an empty or non-JSON reply to /games/{id}/preview, which used to stop a whole run
            raise CFBDError(f"CFBD returned a reply that isn't JSON for {path} "
                            f"({self._redact(response.text[:120])!r}).") from None
        try:
            cache_file.parent.mkdir(parents=True, exist_ok=True)
            with open(cache_file, "w") as f:
                json.dump(data, f)
        except OSError as e:
            logger.warning("Could not cache the CFBD response: %s", e)
        return data

    # --- Week-level requests (one call covers every game that week) ---

    def games(self, year: int, week: int) -> list[dict]:
        return self.get("/games", year=year, week=week, seasonType="regular")

    def lines(self, year: int, week: int) -> list[dict]:
        return self.get("/lines", year=year, week=week, seasonType="regular")

    def weather(self, year: int, week: int) -> list[dict]:
        return self.get("/games/weather", year=year, week=week, seasonType="regular")

    def team_stats(self, year: int, week: int) -> list[dict]:
        return self.get("/games/teams", year=year, week=week, seasonType="regular")

    # --- Per-game requests ---

    def box_advanced(self, game_id: int) -> dict:
        return self.get("/game/box/advanced", id=game_id)

    def drives(self, year: int, week: int, team: str) -> list[dict]:
        return self.get("/drives", year=year, week=week, team=team, seasonType="regular")

    def win_probability(self, game_id: int) -> list[dict]:
        return self.get("/metrics/wp", gameId=game_id)

    def _cache_file(self, path: str, params: dict) -> Path:
        name = re.sub(r"[^A-Za-z0-9]+", "_", path).strip("_")
        parts = "_".join(f"{k}-{params[k]}" for k in sorted(params))
        return self.cache_dir / f"{name}__{re.sub(r'[^A-Za-z0-9.-]+', '-', parts)}.json"

    def _redact(self, text: str) -> str:
        return text.replace(self.api_key, "<key>") if self.api_key else text
