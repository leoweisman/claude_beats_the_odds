"""Tests for the NWS forecast in the Self-Improving data pack. No network calls are made."""

from datetime import datetime, timezone

import pytest

from src.self_improving.data_pack import PackBuilder
from src.self_improving.nws_weather import NWSClient, NWSError, format_forecast, parse_forecast

KICKOFF = datetime(2026, 10, 24, 16, 0, tzinfo=timezone.utc)          # noon ET


def hourly(hours=range(14, 22)):
    return {"updateTime": "2026-10-22T16:02:26+00:00", "periods": [
        {"startTime": f"2026-10-24T{h:02d}:00:00+00:00", "temperature": 80, "temperatureUnit": "F",
         "windSpeed": f"{h - 2} mph", "windDirection": "NE", "probabilityOfPrecipitation": {"value": 47 if h < 18 else 61},
         "shortForecast": "Chance Showers And Thunderstorms"} for h in hours]}


RAW = {
    "windGust": {"values": [{"validTime": "2026-10-24T15:00:00+00:00/PT2H", "value": 35.4},     # 22 mph
                            {"validTime": "2026-10-24T17:00:00+00:00/PT3H", "value": 46.7}]},   # 29 mph
    "quantitativePrecipitation": {"values": [{"validTime": "2026-10-24T12:00:00+00:00/PT6H", "value": 3.0},
                                             {"validTime": "2026-10-24T18:00:00+00:00/PT6H", "value": 6.0}]},
}


def test_kickoff_window_gusts_and_rain_amount():
    f = parse_forecast(hourly(), RAW, KICKOFF.replace(minute=30), "Hard Rock Stadium")
    assert [h.start.hour for h in f.hours] == [16, 17, 18, 19]          # kickoff hour and the next three
    assert round(f.hours[0].gust_mph) == 22 and round(f.hours[1].gust_mph) == 29
    assert f.hours[2].rain_chance == 61
    # 2 of the first 6-hour block's hours (1 mm) + 2 of the second's (2 mm) = 3 mm
    assert round(f.rain_inches, 3) == round(3 / 25.4, 3)
    text = format_forecast(f)
    assert "Hard Rock Stadium (issued Thu Oct 22 12:02 PM ET)" in text
    assert "12:00 PM" in text and "14 mph NE" in text and "22 mph" in text and "0.12 in" in text


def test_kickoff_beyond_the_forecast_is_an_error():
    with pytest.raises(NWSError):
        parse_forecast(hourly(range(0, 5)), RAW, KICKOFF)


class FakeResponse:
    def __init__(self, status, body):
        self.status_code, self.body = status, body

    def json(self):
        return self.body


class FakeSession:
    def __init__(self, responses):
        self.responses, self.urls, self.headers = list(responses), [], None

    def get(self, url, headers=None, timeout=None):
        self.urls.append(url)
        self.headers = headers
        return self.responses.pop(0)


def test_client_names_itself_retries_server_errors_and_reuses_the_grid():
    points = {"properties": {"forecastHourly": "https://x/hourly", "forecastGridData": "https://x/grid"}}
    session = FakeSession([FakeResponse(503, {}), FakeResponse(200, points), FakeResponse(200, {"properties": hourly()}),
                           FakeResponse(200, {"properties": RAW}), FakeResponse(200, {"properties": hourly()}),
                           FakeResponse(200, {"properties": RAW})])
    client = NWSClient(session=session, pause=0)
    client.kickoff_forecast(25.958, -80.239, KICKOFF)
    client.kickoff_forecast(25.958, -80.239, KICKOFF)
    assert "github.com" in session.headers["User-Agent"]
    assert sum("/points/" in u for u in session.urls) == 2              # one failed try, then cached


def test_client_gives_up_on_a_client_error():
    session = FakeSession([FakeResponse(404, {})])
    with pytest.raises(NWSError, match="HTTP 404"):
        NWSClient(session=session, pause=0).grid(1.0, 2.0)
    assert len(session.urls) == 1


class FakeNWS:
    def __init__(self, error=None):
        self.error = error

    def kickoff_forecast(self, lat, lon, kickoff, venue=""):
        if self.error:
            raise NWSError(self.error)
        return parse_forecast(hourly(), RAW, kickoff, venue)


def builder(nws, venues):
    b = PackBuilder(cfbd=None, season=2026, week=8, nws=nws)
    b.weather = {7: {"id": 7, "temperature": 79.0, "windSpeed": 13.8, "precipitation": 0.0, "humidity": 70}}
    b.venues = {v["id"]: v for v in venues}
    return b


OPEN = {"id": 1, "name": "Hard Rock Stadium", "latitude": 25.958, "longitude": -80.239, "countryCode": "US", "dome": False}


def test_pack_uses_the_nws_forecast():
    text, problem = builder(FakeNWS(), [OPEN])._weather_section({"id": 7, "venueId": 1}, KICKOFF)
    assert text.startswith("National Weather Service hourly forecast at Hard Rock Stadium") and problem is None


def test_pack_falls_back_to_cfbd_and_says_why():
    text, problem = builder(FakeNWS("HTTP 500"), [OPEN])._weather_section({"id": 7, "venueId": 1}, KICKOFF)
    assert text.startswith("(National Weather Service forecast not available: HTTP 500.)")
    assert "from CFBD" in text and "wind 13.8 mph" in text and problem == "NWS forecast: HTTP 500"
    abroad = dict(OPEN, countryCode="IE")
    text, _ = builder(FakeNWS(), [abroad])._weather_section({"id": 7, "venueId": 1}, KICKOFF)
    assert "outside the US" in text


def test_roofs_and_the_open_air_corrections():
    dome = dict(OPEN, id=2, name="Ford Field", dome=True)
    text, problem = builder(FakeNWS(), [dome])._weather_section({"id": 7, "venueId": 2}, KICKOFF)
    assert text.startswith("Indoors: Ford Field has a roof") and problem is None
    hinchliffe = dict(OPEN, id=11589, name="Hinchliffe Stadium", dome=True)      # CFBD lists it as a dome; it isn't
    text, _ = builder(FakeNWS(), [hinchliffe])._weather_section({"id": 7, "venueId": 11589}, KICKOFF)
    assert text.startswith("National Weather Service hourly forecast")
