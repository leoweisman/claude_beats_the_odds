"""Tests for the picks email: nothing here sends mail (dry-run / builders only)."""

from src.notifier import _build_html_body, _build_text_body, send_picks_email
from src.pick_logger import get_latest_session, log_session
from tests.test_pick_logger import make_pick

PASSES = [
    {"game": "Auburn Tigers at Georgia Bulldogs", "bet_type": "total",
     "reason": "Fair number.", "game_id": "evt_georgia_auburn"},
    {"game": "UCF Knights at Houston Cougars", "bet_type": "spread",
     "reason": "No edge.", "game_id": "evt_ucf_houston"},
]
REJECTED = [
    "Auburn Tigers at Georgia Bulldogs (spread): FanDuel is offering "
    "Auburn Tigers +10.5 (-110), not Auburn Tigers +11.5 (-110)",
]


class TestRejectedPicksInEmail:
    def test_text_email_lists_each_rejection_with_its_reason(self):
        body = _build_text_body([make_pick()], PASSES, "CFB", "Week 5", 2026, REJECTED)
        assert "REJECTED PICKS — not logged" in body
        assert REJECTED[0] in body
        assert "Rejected picks (NOT logged): 1" in body
        # Rejections come before the picks so they can't be missed
        assert body.index("REJECTED PICKS") < body.index("PICKS\n")

    def test_html_email_lists_each_rejection_with_its_reason(self):
        html = _build_html_body([make_pick()], PASSES, "CFB", "Week 5", 2026, REJECTED)
        assert "Rejected picks — not logged (1)" in html
        assert "not Auburn Tigers +11.5 (-110)" in html

    def test_no_rejected_section_when_nothing_was_rejected(self):
        body = _build_text_body([make_pick()], PASSES, "CFB", "Week 5", 2026, [])
        assert "REJECTED" not in body
        assert "Rejected" not in _build_html_body([make_pick()], PASSES, "CFB", "Week 5", 2026)

    def test_rejections_are_shown_even_with_no_picks(self, capsys):
        send_picks_email([], PASSES, sport="ncaaf", week=5, season=2026,
                         dry_run=True, rejected=REJECTED)
        out = capsys.readouterr().out
        assert "(1 rejected)" in out          # flagged in the subject line
        assert REJECTED[0] in out


def test_a_game_with_a_pick_and_a_pass_is_counted_once():
    # One pick on Auburn/Georgia, a pass on the same game, a pass on another game
    body = _build_text_body([make_pick()], PASSES, "CFB", "Week 5", 2026)
    assert "Games analyzed: 2" in body


class TestSessionLog:
    def test_latest_session_round_trips(self, tmp_path):
        notes = ["SP+ ratings: page last updated Wed Sep 30, 2026 (1 day(s) ago)."]
        sections = [("Ranked teams this week", ["#1 Texas Longhorns: bye week"])]
        games = [{"game": "Auburn Tigers at Georgia Bulldogs", "game_id": "evt_georgia_auburn",
                  "scan_flagged": True, "picks": 1, "passes": 2}]
        log_session("ncaaf", 5, 2026, PASSES, REJECTED, picks_dir=tmp_path, notes=notes,
                    sections=sections, games=games)
        session = get_latest_session("ncaaf", 5, 2026, picks_dir=tmp_path)
        assert session == {"passes": PASSES, "rejected": REJECTED, "notes": notes,
                           "sections": sections, "games": games}

    def test_sessions_are_appended_and_the_latest_wins(self, tmp_path):
        log_session("ncaaf", 5, 2026, PASSES, REJECTED, picks_dir=tmp_path)
        log_session("ncaaf", 5, 2026, PASSES[:1], [], picks_dir=tmp_path)
        session = get_latest_session("ncaaf", 5, 2026, picks_dir=tmp_path)
        assert session["passes"] == PASSES[:1] and session["rejected"] == []

    def test_no_session_recorded_gives_empty_lists(self, tmp_path):
        assert get_latest_session("ncaaf", 9, 2026, picks_dir=tmp_path) == {
            "passes": [], "rejected": [], "notes": [], "sections": [], "games": []
        }


class TestNotesAndSections:
    NOTES = ["SP+ ratings: page last updated Wed Sep 30, 2026 (1 day(s) ago)."]
    SECTIONS = [("Ranked teams this week", ["#1 Texas Longhorns: bye week",
                                           "#2 Georgia Bulldogs: game found in odds"])]

    def test_ratings_date_is_near_the_top_of_the_text_email(self):
        body = _build_text_body([make_pick()], PASSES, "CFB", "Week 5", 2026, [], self.NOTES, self.SECTIONS)
        assert self.NOTES[0] in body
        assert body.index("page last updated") < body.index("PICKS\n")

    def test_sections_come_after_the_picks(self):
        body = _build_text_body([make_pick()], PASSES, "CFB", "Week 5", 2026, [], self.NOTES, self.SECTIONS)
        assert "RANKED TEAMS THIS WEEK" in body
        assert "#1 Texas Longhorns: bye week" in body
        assert body.index("PICKS\n") < body.index("RANKED TEAMS THIS WEEK")

    def test_html_email_has_both(self):
        html = _build_html_body([make_pick()], PASSES, "CFB", "Week 5", 2026, [], self.NOTES, self.SECTIONS)
        assert "page last updated" in html and "Ranked teams this week" in html


class TestScanLabelInEmail:
    def test_picks_and_passes_show_whether_the_scan_flagged_the_game(self):
        passes = [dict(PASSES[0], scan_flagged=True), dict(PASSES[1], scan_flagged=False)]
        body = _build_text_body([make_pick(scan_flagged=False)], passes, "CFB", "Week 5", 2026)
        assert "1.0u [high] · not flagged by scan" in body
        assert "Auburn Tigers at Georgia Bulldogs (total) · scan-flagged: Fair number." in body
        assert "UCF Knights at Houston Cougars (spread) · not flagged by scan: No edge." in body

    def test_no_tag_when_there_was_no_scan(self):
        body = _build_text_body([make_pick()], PASSES, "CFB", "Week 5", 2026)
        assert "scan" not in body.lower()

    def test_unmatched_scan_flags_are_their_own_section_and_not_counted_as_rejected(self, capsys):
        sections = [("Scan flags that matched no in-scope game", ["'Alabama at LSU' — no single in-scope game matches this name."])]
        send_picks_email([make_pick()], PASSES, sport="ncaaf", week=5, season=2026,
                         dry_run=True, rejected=[], sections=sections)
        out = capsys.readouterr().out
        assert "Subject: [CFB] Agent Picks — Week 5, 2026\n" in out     # no "(N rejected)"
        assert "REJECTED PICKS" not in out
        assert "SCAN FLAGS THAT MATCHED NO IN-SCOPE GAME" in out
        assert "Alabama at LSU" in out


def test_units_and_high_confidence_count_are_shown_without_any_warning():
    picks = [make_pick(unit_size=2.0, confidence="max"), make_pick(unit_size=1.5, confidence="very_high"),
             make_pick(unit_size=1.5, confidence="very_high"), make_pick(unit_size=2.0, confidence="max")] + \
            [make_pick(unit_size=1.0, confidence="high") for _ in range(8)]
    body = _build_text_body(picks, [], "CFB", "Week 5", 2026)
    assert "Total units wagered: 15.00u" in body          # above the old 10-12 guideline
    assert "Very-high/max confidence picks: 4" in body    # above the old cap of 2
    assert "warning" not in body.lower() and "exceed" not in body.lower() and "limit" not in body.lower()
    assert "Very-high/max picks:</strong> 4" in _build_html_body(picks, [], "CFB", "Week 5", 2026)


class TestRankingsAndFairLineOnPicks:
    def record(self, **kw):
        from src.data_models import AnalyzedGame
        fields = dict(game_id="evt_georgia_auburn", sport="ncaaf", season=2026, week=5,
                      home_team="Georgia Bulldogs", away_team="Auburn Tigers", home_rank=2, away_rank=19,
                      market_home_spread=-10.5, market_total=47.5, fair_home_spread=-8.5, fair_total=46.5,
                      fair_home_win_pct=74.0, sp_implied_home_spread=-14.6)
        fields.update(kw)
        return AnalyzedGame(**fields)

    def test_pick_heading_has_rankings_and_a_numbers_line(self):
        body = _build_text_body([make_pick()], [], "CFB", "Week 5", 2026, games=[self.record()])
        assert "1. #19 Auburn Tigers at #2 Georgia Bulldogs" in body
        assert ("Market: Georgia Bulldogs -10.5, total 47.5 | Fair line: Georgia Bulldogs -8.5, total 46.5, "
                "Georgia Bulldogs 74% to win | SP+: Georgia Bulldogs -14.6") in body
        html = _build_html_body([make_pick()], [], "CFB", "Week 5", 2026, games=[self.record()])
        assert "#19 Auburn Tigers at #2 Georgia Bulldogs" in html and "Fair line: Georgia Bulldogs -8.5" in html

    def test_unranked_team_and_no_fair_line(self):
        record = self.record(away_rank=None, fair_home_spread=None, fair_total=None, fair_home_win_pct=None)
        body = _build_text_body([make_pick()], [], "CFB", "Week 5", 2026, games=[record])
        assert "1. Auburn Tigers at #2 Georgia Bulldogs" in body
        assert "Fair line: none recorded" in body

    def test_without_a_record_the_old_heading_is_used(self):
        body = _build_text_body([make_pick()], [], "CFB", "Week 5", 2026)
        assert "1. Auburn Tigers vs. Georgia Bulldogs" in body and "Market:" not in body

    def test_on_demand_pick_does_not_borrow_the_weekly_record(self):
        body = _build_text_body([make_pick(pull_timing="on_demand")], [], "CFB", "Week 5", 2026, games=[self.record()])
        assert "Market:" not in body
