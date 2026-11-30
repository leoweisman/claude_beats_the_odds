"""Conference championships and Army–Navy are in scope whatever the rankings (the operator's choice, Nov 29, 2026)."""

from datetime import datetime, timezone

from src.game_filter import filter_games, special_scope

KICK = "2026-12-05T17:00:00Z"
KICK_DT = datetime(2026, 12, 5, 17, 0, tzinfo=timezone.utc)


def odds(gid, home, away, when=KICK):
    return {"id": gid, "home_team": home, "away_team": away, "commence_time": when, "bookmakers": []}


def espn(home, away, notes=(), game_type="STD", when=KICK_DT):
    team = lambda loc, mascot: {"name": f"{loc} {mascot}", "location": loc, "mascot": mascot}
    return {"home": team(*home), "away": team(*away), "kickoff": when, "notes": list(notes), "game_type": game_type}


GAMES = [
    odds("mac", "Buffalo Bulls", "Toledo Rockets"),
    odds("acc", "Miami Hurricanes", "Wake Forest Demon Deacons"),
    odds("navy", "Navy Midshipmen", "Army Black Knights", "2026-12-12T20:00:00Z"),
    odds("plain", "Kent State Golden Flashes", "Ohio Bobcats"),
    odds("bowl", "Jackson State Tigers", "Howard Bison", "2026-12-12T17:00:00Z"),
]
ESPN = [
    # ESPN lists neutral-site games either way round; this one has the teams swapped
    espn(("Toledo", "Rockets"), ("Buffalo", "Bulls"), ["MAC Championship"], "Conference Championship"),
    espn(("Wake Forest", "Demon Deacons"), ("Miami", "Hurricanes"), ["ACC Championship"], "STD"),
    espn(("Kent State", "Golden Flashes"), ("Ohio", "Bobcats")),
    espn(("Jackson State", "Tigers"), ("Howard", "Bison"), ["Cricket Celebration Bowl"], "Bowl Game",
         datetime(2026, 12, 12, 17, 0, tzinfo=timezone.utc)),
]


def test_championships_and_army_navy_are_in_scope_whatever_the_rankings():
    always = special_scope(GAMES, ESPN)
    assert always == {"mac": "MAC Championship", "acc": "ACC Championship", "navy": "Army–Navy"}
    kept = {g["id"] for g in filter_games(GAMES, rankings=[], always_in=always)}
    assert kept == {"mac", "acc", "navy"}             # no ranked team in any of them; the bowl and the plain game stay out


def test_without_espn_only_army_navy_can_be_recognised():
    assert special_scope(GAMES, None) == {"navy": "Army–Navy"}


def test_a_game_a_day_away_from_espns_kickoff_is_not_matched():
    late = [odds("mac", "Buffalo Bulls", "Toledo Rockets", "2026-12-07T17:00:00Z")]
    assert special_scope(late, ESPN) == {}


def test_ranked_games_are_unchanged():
    ranked = [{"name": "Kent State Golden Flashes", "location": "Kent State", "mascot": "Golden Flashes", "rank": 25}]
    assert {g["id"] for g in filter_games(GAMES, rankings=ranked)} == {"plain"}
