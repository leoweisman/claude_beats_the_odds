"""Tests for the game filter: ranked-team matching, overrides, and time windows."""

from datetime import datetime, timezone

from src.game_filter import (
    filter_by_window,
    filter_games,
    find_rank,
    unmatched_ranked_teams,
)


def game(away: str, home: str, kickoff: str = "2026-10-03T19:30:00Z") -> dict:
    return {"id": f"{away}@{home}", "away_team": away, "home_team": home, "commence_time": kickoff}


def ranked(rank: int, location: str, mascot: str, poll: str = "AP") -> dict:
    return {"rank": rank, "poll": poll, "name": f"{location} {mascot}",
            "location": location, "mascot": mascot}


RANKINGS = [
    ranked(1, "Texas", "Longhorns"),
    ranked(2, "Georgia", "Bulldogs"),
    ranked(4, "Miami", "Hurricanes"),
    ranked(9, "Ole Miss", "Rebels"),
]


class TestFindRank:
    def test_poll_name_matches_full_api_name(self):
        assert find_rank("Georgia Bulldogs", RANKINGS) == "#2"

    def test_texas_does_not_match_other_texas_schools(self):
        assert find_rank("Texas Longhorns", RANKINGS) == "#1"
        assert find_rank("Texas Tech Red Raiders", RANKINGS) is None
        assert find_rank("Texas A&M Aggies", RANKINGS) is None
        assert find_rank("Texas State Bobcats", RANKINGS) is None

    def test_georgia_does_not_match_georgia_tech_or_other_bulldogs(self):
        assert find_rank("Georgia Tech Yellow Jackets", RANKINGS) is None
        assert find_rank("Mississippi State Bulldogs", RANKINGS) is None

    def test_miami_does_not_match_miami_ohio(self):
        assert find_rank("Miami Hurricanes", RANKINGS) == "#4"
        assert find_rank("Miami (OH) RedHawks", RANKINGS) is None

    def test_punctuation_and_accents_are_ignored(self):
        rankings = [ranked(20, "San José State", "Spartans"), ranked(21, "Hawai'i", "Rainbow Warriors")]
        assert find_rank("San Jose State Spartans", rankings) == "#20"
        assert find_rank("Hawaii Rainbow Warriors", rankings) == "#21"

    def test_cfp_ranking_takes_priority_over_ap(self):
        rankings = RANKINGS + [ranked(5, "Georgia", "Bulldogs", poll="CFP")]
        assert find_rank("Georgia Bulldogs", rankings) == "#5 CFP"

    def test_hand_entered_full_name(self):
        assert find_rank("Boise State Broncos", ["Boise State Broncos"]) == "ranked"
        # A hand-entered short name must be the full API name to match
        assert find_rank("Boise State Broncos", ["Boise State"]) is None


class TestFilterGames:
    GAMES = [
        game("Vanderbilt Commodores", "Georgia Bulldogs"),
        game("Texas Tech Red Raiders", "Houston Cougars"),
        game("Memphis Tigers", "Tulane Green Wave"),
        game("Florida Gators", "Texas Longhorns"),
    ]

    def test_ranked_team_games_are_in_scope_after_week_3(self):
        in_scope = filter_games(self.GAMES, sport="ncaaf", week=5, rankings=RANKINGS)
        assert [g["home_team"] for g in in_scope] == ["Georgia Bulldogs", "Texas Longhorns"]

    def test_manual_override_accepts_a_short_name(self):
        in_scope = filter_games(
            self.GAMES, sport="ncaaf", week=5, rankings=RANKINGS, manual_overrides=["Memphis"]
        )
        assert game("Memphis Tigers", "Tulane Green Wave") in in_scope

    def test_early_season_is_ranked_teams_only_by_default(self):
        """The Power-4 rule is off unless config turns it on."""
        for config in (None, {}, {"analysis": {}}, {"analysis": {"early_season_expanded_scope": False}}):
            in_scope = filter_games(self.GAMES, sport="ncaaf", week=2, rankings=RANKINGS, config=config)
            assert [g["home_team"] for g in in_scope] == ["Georgia Bulldogs", "Texas Longhorns"]

    def test_power_4_rule_can_be_turned_on_in_config_for_weeks_0_to_3(self):
        config = {"analysis": {"early_season_expanded_scope": True}}
        homes = [g["home_team"] for g in filter_games(self.GAMES, sport="ncaaf", week=2, rankings=[], config=config)]
        assert "Houston Cougars" in homes          # Texas Tech and Houston are Power-4 teams
        assert "Tulane Green Wave" not in homes

        # ...and even when on, it stops after week 3
        later = filter_games(self.GAMES, sport="ncaaf", week=4, rankings=RANKINGS, config=config)
        assert [g["home_team"] for g in later] == ["Georgia Bulldogs", "Texas Longhorns"]

    def test_a_game_needs_only_one_ranked_team(self):
        games = [game("Vanderbilt Commodores", "Georgia Bulldogs"),     # ranked home team
                 game("Texas Longhorns", "Rice Owls"),                  # ranked away team
                 game("Georgia Bulldogs", "Texas Longhorns"),           # both ranked
                 game("Rice Owls", "Tulane Green Wave")]                # neither
        in_scope = filter_games(games, sport="ncaaf", week=9, rankings=RANKINGS)
        assert in_scope == games[:3]

    def test_basketball_passes_everything_through(self):
        assert filter_games(self.GAMES, sport="ncaab", rankings=[]) == self.GAMES

    def test_unmatched_ranked_teams_lists_byes(self):
        assert unmatched_ranked_teams(RANKINGS, self.GAMES) == ["Miami Hurricanes", "Ole Miss Rebels"]


class TestFootballWindow:
    # Thursday Oct 1, 2026, 8:00 PM Eastern = Friday 00:00 UTC
    THURSDAY_8PM = datetime(2026, 10, 2, 0, 0, tzinfo=timezone.utc)

    def _ids(self, games, now):
        return [g["home_team"] for g in filter_by_window(games, "ncaaf", now=now)]

    def test_covers_friday_through_sunday_but_not_next_week(self):
        games = [
            game("A", "Friday night", "2026-10-02T23:00:00Z"),
            game("A", "Saturday noon", "2026-10-03T16:00:00Z"),
            game("A", "Saturday late", "2026-10-04T02:30:00Z"),   # 10:30 PM ET Saturday
            game("A", "Sunday", "2026-10-04T23:00:00Z"),
            game("A", "Next Tuesday", "2026-10-06T23:30:00Z"),
            game("A", "Next Saturday", "2026-10-10T16:00:00Z"),
        ]
        assert self._ids(games, self.THURSDAY_8PM) == [
            "Friday night", "Saturday noon", "Saturday late", "Sunday"
        ]

    def test_games_that_have_kicked_off_are_excluded(self):
        games = [
            game("A", "Started 30 minutes ago", "2026-10-01T23:30:00Z"),
            game("A", "Kicking off right now", "2026-10-02T00:00:00Z"),
            game("A", "Starts in an hour", "2026-10-02T01:00:00Z"),
        ]
        assert self._ids(games, self.THURSDAY_8PM) == ["Starts in an hour"]

    def test_saturday_run_still_ends_this_weekend(self):
        saturday_morning = datetime(2026, 10, 3, 14, 0, tzinfo=timezone.utc)
        games = [
            game("A", "Today", "2026-10-03T19:30:00Z"),
            game("A", "Next Saturday", "2026-10-10T16:00:00Z"),
        ]
        assert self._ids(games, saturday_morning) == ["Today"]

    def test_run_early_in_the_week_covers_through_sunday(self):
        tuesday = datetime(2026, 10, 6, 15, 0, tzinfo=timezone.utc)
        games = [
            game("A", "Tuesday night", "2026-10-06T23:30:00Z"),
            game("A", "Saturday", "2026-10-10T16:00:00Z"),
            game("A", "Following Saturday", "2026-10-17T16:00:00Z"),
        ]
        assert self._ids(games, tuesday) == ["Tuesday night", "Saturday"]

    def test_game_with_unreadable_time_is_skipped(self):
        assert filter_by_window([game("A", "B", "not a time")], "ncaaf", now=self.THURSDAY_8PM) == []


def test_basketball_window_keeps_tonight_and_tomorrow():
    now = datetime(2026, 3, 27, 18, 0, tzinfo=timezone.utc)
    games = [
        game("A", "Tipped 2 hours ago", "2026-03-27T16:00:00Z"),
        game("A", "Tomorrow", "2026-03-28T22:00:00Z"),
        game("A", "In 3 days", "2026-03-30T22:00:00Z"),
    ]
    kept = [g["home_team"] for g in filter_by_window(games, "ncaab", now=now)]
    assert kept == ["Tipped 2 hours ago", "Tomorrow"]
