"""
National Weather Service forecast for a Self-Improving data pack (the
operator's choice, October 2026).

The pack's weather section comes from the NWS's own hourly forecast at the
stadium (api.weather.gov — free, no key; it asks only that each request
names who is calling), so every deep dive starts from the same official
forecast instead of whichever weather site a web search lands on. CFBD's
forecast is the fallback when the NWS has none (a game outside the US, an
outage, a kickoff beyond its 7-day range).

Three requests per stadium: /points (the stadium's forecast grid), the
hourly forecast (temperature, wind, rain chance, short forecast) and the
raw grid data (gusts and forecast rain amount, which the hourly forecast
leaves out). Stadium locations and roofs come from CFBD's venue list.
"""

import logging
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import requests

from src.game_filter import EASTERN

logger = logging.getLogger(__name__)

API = "https://api.weather.gov"
USER_AGENT = "claude_beats_the_odds CFB research (github.com/leoweisman/claude_beats_the_odds)"
WINDOW_HOURS = 4          # kickoff hour plus the next three: roughly the whole game
KMH_PER_MPH = 1.609344
MM_PER_INCH = 25.4


class NWSError(Exception):
    """The NWS forecast could not be retrieved or read."""


@dataclass
class ForecastHour:
    start: datetime
    temperature_f: Optional[float]
    wind_mph: str                     # as the NWS gives it, e.g. "14 mph" or "10 to 15 mph"
    wind_direction: str
    gust_mph: Optional[float]
    rain_chance: Optional[int]        # percent
    short_forecast: str


@dataclass
class KickoffForecast:
    venue: str
    issued: Optional[datetime]
    hours: list[ForecastHour] = field(default_factory=list)
    rain_inches: Optional[float] = None   # forecast amount over the window


class NWSClient:
    """A small api.weather.gov client: a few retries, and each stadium's grid looked up once."""

    def __init__(self, session: Any = None, user_agent: str = USER_AGENT, retries: int = 2, pause: float = 2.0):
        self.session = session or requests.Session()
        self.headers = {"User-Agent": user_agent, "Accept": "application/geo+json"}
        self.retries = retries
        self.pause = pause
        self._points: dict[tuple[float, float], dict] = {}

    def _get(self, url: str) -> dict:
        problem = ""
        for attempt in range(self.retries + 1):
            try:
                response = self.session.get(url, headers=self.headers, timeout=20)
                if response.status_code == 200:
                    return response.json()
                problem = f"HTTP {response.status_code}"
                if response.status_code < 500:
                    break                          # a 4xx won't fix itself
            except (requests.RequestException, ValueError) as e:
                problem = str(e)
            if attempt < self.retries:
                time.sleep(self.pause * (attempt + 1))
        raise NWSError(f"{url}: {problem}")

    def grid(self, lat: float, lon: float) -> dict:
        key = (round(lat, 4), round(lon, 4))
        if key not in self._points:
            self._points[key] = self._get(f"{API}/points/{key[0]},{key[1]}").get("properties") or {}
        return self._points[key]

    def kickoff_forecast(self, lat: float, lon: float, kickoff: datetime, venue: str = "") -> KickoffForecast:
        """The hourly forecast from the kickoff hour through the next three hours."""
        grid = self.grid(lat, lon)
        if not grid.get("forecastHourly") or not grid.get("forecastGridData"):
            raise NWSError("no forecast grid for this location")
        hourly = self._get(grid["forecastHourly"]).get("properties") or {}
        raw = self._get(grid["forecastGridData"]).get("properties") or {}
        return parse_forecast(hourly, raw, kickoff, venue)


# ---------------------------------------------------------------------------
# Reading the NWS responses (pure functions, tested without the network)
# ---------------------------------------------------------------------------

def _time(text: Optional[str]) -> Optional[datetime]:
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None


def _duration(text: str) -> timedelta:
    """An ISO 8601 duration as the NWS writes them ('PT1H', 'PT6H', 'P1DT6H')."""
    m = re.fullmatch(r"P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?)?", text or "")
    if not m:
        return timedelta(hours=1)
    days, hours, minutes = (int(x) if x else 0 for x in m.groups())
    return timedelta(days=days, hours=hours, minutes=minutes)


def _intervals(raw: dict, name: str) -> list[tuple[datetime, datetime, Optional[float]]]:
    """A grid layer's (start, end, value) intervals."""
    out = []
    for item in (raw.get(name) or {}).get("values") or []:
        start_text, _, length = (item.get("validTime") or "").partition("/")
        start = _time(start_text)
        if start is not None:
            out.append((start, start + _duration(length), item.get("value")))
    return out


def _value_at(intervals: list[tuple[datetime, datetime, Optional[float]]], moment: datetime) -> Optional[float]:
    for start, end, value in intervals:
        if start <= moment < end:
            return value
    return None


def _amount_over(intervals: list[tuple[datetime, datetime, Optional[float]]], start: datetime, end: datetime) -> Optional[float]:
    """Total of an accumulating layer over [start, end), each interval prorated by its overlap."""
    total, covered = 0.0, False
    for a, b, value in intervals:
        overlap = (min(b, end) - max(a, start)).total_seconds()
        if overlap > 0 and value is not None and b > a:
            total += value * overlap / (b - a).total_seconds()
            covered = True
    return total if covered else None


def parse_forecast(hourly: dict, raw: dict, kickoff: datetime, venue: str = "") -> KickoffForecast:
    """
    The kickoff window from the hourly forecast and the raw grid data.

    Raises:
        NWSError: if the forecast doesn't reach the kickoff (more than about a week out).
    """
    first = kickoff.replace(minute=0, second=0, microsecond=0)
    last = first + timedelta(hours=WINDOW_HOURS)
    gusts = _intervals(raw, "windGust")
    hours = []
    for period in hourly.get("periods") or []:
        start = _time(period.get("startTime"))
        if start is None or not first <= start < last:
            continue
        gust_kmh = _value_at(gusts, start)
        temperature = period.get("temperature")
        if isinstance(temperature, (int, float)) and period.get("temperatureUnit") == "C":
            temperature = temperature * 9 / 5 + 32
        hours.append(ForecastHour(
            start=start,
            temperature_f=temperature,
            wind_mph=str(period.get("windSpeed") or "n/a"),
            wind_direction=str(period.get("windDirection") or ""),
            gust_mph=gust_kmh / KMH_PER_MPH if gust_kmh is not None else None,
            rain_chance=(period.get("probabilityOfPrecipitation") or {}).get("value"),
            short_forecast=str(period.get("shortForecast") or ""),
        ))
    if not hours:
        raise NWSError("the hourly forecast does not reach this kickoff yet")
    rain_mm = _amount_over(_intervals(raw, "quantitativePrecipitation"), first, last)
    return KickoffForecast(
        venue=venue,
        issued=_time(hourly.get("updateTime") or hourly.get("generatedAt")),
        hours=hours,
        rain_inches=rain_mm / MM_PER_INCH if rain_mm is not None else None,
    )


def _clock(moment: datetime) -> str:
    local = moment.astimezone(EASTERN)
    return local.strftime("%I:%M %p").lstrip("0")


def format_forecast(forecast: KickoffForecast) -> str:
    """The pack's weather section text."""
    issued = forecast.issued.astimezone(EASTERN) if forecast.issued else None
    when = f"{issued.strftime('%a %b %d')} {_clock(issued)} ET" if issued else "time not given"
    where = f" at {forecast.venue}" if forecast.venue else ""
    rows = [["Time (ET)", "Temp", "Wind", "Gusts", "Rain chance", "Forecast"]]
    for h in forecast.hours:
        rows.append([
            _clock(h.start),
            f"{h.temperature_f:.0f}°F" if h.temperature_f is not None else "n/a",
            f"{h.wind_mph} {h.wind_direction}".strip(),
            f"{h.gust_mph:.0f} mph" if h.gust_mph is not None else "n/a",
            f"{h.rain_chance}%" if h.rain_chance is not None else "n/a",
            h.short_forecast,
        ])
    widths = [max(len(r[i]) for r in rows) for i in range(len(rows[0]))]
    table = "\n".join("  ".join(cell.ljust(widths[i]) for i, cell in enumerate(r)).rstrip() for r in rows)
    lines = [f"National Weather Service hourly forecast{where} (issued {when}), kickoff hour and the next three:",
             table]
    if forecast.rain_inches is not None:
        lines.append(f"Forecast rain over those four hours: {forecast.rain_inches:.2f} in.")
    return "\n".join(lines)
