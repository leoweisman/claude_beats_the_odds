"""
Tests for reading the SP+ ratings table.

The page is mocked with HTML shaped like the real one — no network.
"""

from datetime import timedelta
from unittest.mock import MagicMock, patch

import pytest
import requests

from src.ratings import (
    load_name_map,
    load_ratings,
    parse_ratings_page,
    ratings_note_for_game,
)

# (name on the page, record, rating, offense, offense rank, defense, defense rank)
REAL_ROWS = [
    ("Georgia", "4-0", 30.2, 41.6, 1, 11.8, 1),
    ("Ohio State", "3-1", 28.8, 41.6, 1, 12.7, 2),
    ("Iowa", "4-0", 14.8, 29.0, 51, 14.5, 10),
    ("Boise State", "3-1", 7.6, 32.4, 29, 24.8, 56),
    ("Utah State", "1-3", -9.3, 18.2, 121, 27.1, 78),
    ("San José State", "2-2", -6.0, 22.0, 100, 28.0, 90),
]


def _row(rank, name, record, rating, off, off_rank, deff, def_rank) -> str:
    """One table row with the same nesting as the real page."""
    return f"""
    <tr wire:key="sp-rating-{rank}" data-flux-row>
      <td data-flux-cell><div><span> {rank}. </span>
        <a href="https://cfbupdate.com/organizations/x"><span><img alt="{name}"></span>
        <div><span>{name}</span> <span> ({record}) </span></div></a></div></td>
      <td data-flux-cell><div><span> {rating} </span></div></td>
      <td data-flux-cell><div><span> {off} </span> <span> ({off_rank}) </span></div></td>
      <td data-flux-cell><div><span> {deff} </span> <span> ({def_rank}) </span></div></td>
      <td data-flux-cell><div><span> 0.1 </span> <span> (50) </span></div></td>
    </tr>"""


def make_page(updated: str = "Last updated 18 hours ago", filler: int = 110) -> str:
    """Build a ratings page: the real rows above plus filler teams."""
    rows = [_row(i, *r) for i, r in enumerate(REAL_ROWS, 1)]
    rows += [
        _row(i, f"Filler {i}", "2-2", 0.0, 25.0, 60, 25.0, 60)
        for i in range(len(REAL_ROWS) + 1, len(REAL_ROWS) + filler + 1)
    ]
    header = "<tr><th><div>Team</div></th><th><div>SP+ Rating</div></th></tr>"
    return f"<html><div><span> {updated} </span></div><table>{header}{''.join(rows)}</table></html>"


NAME_MAP = {
    "Georgia": "Georgia Bulldogs",
    "Ohio State": "Ohio State Buckeyes",
    "Iowa": "Iowa Hawkeyes",
    "Boise State": "Boise State Broncos",
    "Utah State": "Utah State Aggies",
}


def _load(page: str, **kw):
    response = MagicMock()
    response.text = page
    with patch("src.ratings.requests.get", return_value=response):
        return load_ratings(name_map=NAME_MAP, save=False, **kw)


class TestParsePage:
    def test_reads_every_row_including_low_ranked_teams(self):
        rows, _ = parse_ratings_page(make_page())
        by_name = {r.sp_name: r for r in rows}
        assert len(rows) == len(REAL_ROWS) + 110

        utah_state = by_name["Utah State"]   # the row a page summary once dropped
        assert (utah_state.rank, utah_state.rating, utah_state.record) == (5, -9.3, "1-3")
        assert (utah_state.offense, utah_state.offense_rank) == (18.2, 121)
        assert (utah_state.defense, utah_state.defense_rank) == (27.1, 78)

    def test_boise_state_and_utah_state_are_not_confused(self):
        rows, _ = parse_ratings_page(make_page())
        by_name = {r.sp_name: r for r in rows}
        assert by_name["Boise State"].rating == 7.6
        assert by_name["Utah State"].rating == -9.3

    @pytest.mark.parametrize("text,expected", [
        ("Last updated 18 hours ago", timedelta(hours=18)),
        ("Last updated 1 hour ago", timedelta(hours=1)),
        ("Last updated 3 days ago", timedelta(days=3)),
        ("Last updated a day ago", timedelta(days=1)),
        ("Last updated 2 weeks ago", timedelta(days=14)),
        ("Last updated 45 minutes ago", timedelta(minutes=45)),
        ("no update note here", None),
    ])
    def test_page_age(self, text, expected):
        _, age = parse_ratings_page(make_page(updated=text))
        assert age == expected

    def test_too_few_rows_means_the_layout_changed(self):
        with pytest.raises(ValueError, match="layout may have changed"):
            parse_ratings_page(make_page(filler=10))


class TestLoadRatings:
    def test_teams_are_keyed_by_odds_api_name(self):
        ratings = _load(make_page())
        assert ratings.available is True
        assert ratings.get("Utah State Aggies").rating == -9.3
        assert ratings.get("Georgia Bulldogs").rank == 1
        assert ratings.get("Georgia Tech Yellow Jackets") is None

    def test_page_update_time_is_worked_out_from_its_age(self):
        ratings = _load(make_page(updated="Last updated 18 hours ago"))
        assert ratings.fetched_at - ratings.page_updated == timedelta(hours=18)
        assert "page last updated" in ratings.update_note()

    def test_old_ratings_are_marked_stale(self):
        ratings = _load(make_page(updated="Last updated 2 weeks ago"))
        assert "STALE" in ratings.update_note()

    def test_missing_update_note_is_reported(self):
        ratings = _load(make_page(updated=""))
        assert ratings.page_updated is None
        assert "did not show when it was last updated" in ratings.update_note()

    def test_names_missing_from_the_table_are_listed(self):
        ratings = _load(make_page())
        assert "San José State" in ratings.unmapped
        assert "San José State" in ratings.message

    def test_implied_spread(self):
        ratings = _load(make_page())
        # Boise State 7.6 vs Utah State -9.3 = 16.9, plus 2.5 at home = Boise -19.4
        assert ratings.implied_home_spread("Boise State Broncos", "Utah State Aggies") == -19.4
        # Ohio State 28.8 vs Iowa 14.8 = 14.0, minus 2.5 on the road: Iowa +11.5
        assert ratings.implied_home_spread("Iowa Hawkeyes", "Ohio State Buckeyes") == 11.5
        assert ratings.implied_home_spread("Iowa Hawkeyes", "Nobody") is None


class TestFallback:
    def test_network_failure_gives_unavailable_ratings_not_an_error(self):
        with patch("src.ratings.requests.get", side_effect=requests.exceptions.ConnectionError("down")):
            ratings = load_ratings(name_map=NAME_MAP, save=False)
        assert ratings.available is False
        assert "used no power ratings" in ratings.message
        assert ratings.get("Georgia Bulldogs") is None

    def test_changed_layout_gives_unavailable_ratings(self):
        ratings = _load("<html><p>We redesigned the site!</p></html>")
        assert ratings.available is False
        assert "layout may have changed" in ratings.message

    def test_no_ratings_means_no_note_in_the_prompt(self):
        ratings = _load("<html></html>")
        assert ratings_note_for_game(ratings, "Iowa Hawkeyes", "Ohio State Buckeyes") == ""


class TestPromptNote:
    def test_note_has_both_teams_the_spread_and_the_update_date(self):
        note = ratings_note_for_game(_load(make_page()), "Iowa Hawkeyes", "Ohio State Buckeyes")
        assert "Ohio State Buckeyes: SP+ #2, rating +28.8, offense 41.6 (1st), defense 12.7 (2nd)" in note
        assert "Iowa Hawkeyes: SP+ #3, rating +14.8, offense 29.0 (51st), defense 14.5 (10th)" in note
        assert "Ratings-implied spread: Iowa Hawkeyes +11.5" in note
        assert "page last updated" in note

    def test_a_team_without_a_rating_is_named(self):
        note = ratings_note_for_game(_load(make_page()), "Georgia Bulldogs", "McNeese State Cowboys")
        assert "McNeese State Cowboys: no SP+ rating available" in note
        assert "Ratings-implied spread" not in note


def test_committed_name_table_is_well_formed():
    names = load_name_map()
    assert len(names) > 130
    assert names["Utah State"] == "Utah State Aggies"
    assert names["Miami"] == "Miami Hurricanes"
    assert names["Miami (OH)"] == "Miami (OH) RedHawks"
    assert names["App State"] == "Appalachian State Mountaineers"
    # No two page names may point at the same odds-API team
    assert len(set(names.values())) == len(names)


def test_saved_copy_loads_back(tmp_path):
    import json
    from src.ratings import load_saved_ratings
    path = tmp_path / "sp_plus_2026-10-02.json"
    path.write_text(json.dumps({
        "fetched_at": "2026-10-02T07:34:00+00:00", "page_updated": "2026-09-30T12:00:00+00:00",
        "teams": {"Georgia Bulldogs": {"sp_name": "Georgia", "rank": 3, "rating": 24.1, "offense": 38.0,
                                       "offense_rank": 10, "defense": 13.9, "defense_rank": 4, "record": "4-0"}},
    }))
    ratings = load_saved_ratings(path)
    assert ratings.available and ratings.get("Georgia Bulldogs").rating == 24.1
    assert ratings.page_updated.day == 30
    assert load_saved_ratings(tmp_path / "missing.json").available is False
