"""Tests for the picks email: nothing here sends mail (dry-run / builders only)."""

from datetime import datetime, timezone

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
        assert "Rejected (NOT logged): 1" in body
        # Rejections come right after the summary table, before the game-by-game detail
        assert body.index("PICKS AT A GLANCE") < body.index("REJECTED PICKS") < body.index("GAME BY GAME")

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
                           "sections": sections, "games": games, "deferrals": [], "stage": "main"}

    def test_sessions_are_appended_and_the_latest_wins(self, tmp_path):
        log_session("ncaaf", 5, 2026, PASSES, REJECTED, picks_dir=tmp_path)
        log_session("ncaaf", 5, 2026, PASSES[:1], [], picks_dir=tmp_path)
        session = get_latest_session("ncaaf", 5, 2026, picks_dir=tmp_path)
        assert session["passes"] == PASSES[:1] and session["rejected"] == []

    def test_no_session_recorded_gives_empty_lists(self, tmp_path):
        assert get_latest_session("ncaaf", 9, 2026, picks_dir=tmp_path) == {
            "passes": [], "rejected": [], "notes": [], "sections": [], "games": [],
            "deferrals": [], "stage": "main",
        }

    def test_stage_filter_finds_the_tuesday_session_after_thursday_ran(self, tmp_path):
        from src.pick_logger import get_deep_dive_games
        deferral = {"game": "A at B", "bet_type": "total", "reason": "QB?", "pick_if": "If out: Under 47.5"}
        log_session("ncaaf", 6, 2026, PASSES, [], picks_dir=tmp_path, deferrals=[deferral],
                    games=[{"game": "A at B", "game_id": "g1", "scan_flagged": True, "picks": 0, "passes": 2}])
        log_session("ncaaf", 6, 2026, [], [], picks_dir=tmp_path, stage="followup",
                    games=[{"game": "A at B", "game_id": "g1", "scan_flagged": True, "picks": 1, "passes": 0}])
        assert get_latest_session("ncaaf", 6, 2026, picks_dir=tmp_path)["stage"] == "followup"
        tuesday = get_latest_session("ncaaf", 6, 2026, picks_dir=tmp_path, stage="main")
        assert tuesday["deferrals"] == [deferral]
        # The scan comparison counts the Tuesday deep dives, not Thursday's re-looks
        assert [g["passes"] for g in get_deep_dive_games("ncaaf", 2026, 6, tmp_path)] == [2]


class TestNotesAndSections:
    NOTES = ["SP+ ratings: page last updated Wed Sep 30, 2026 (1 day(s) ago)."]
    SECTIONS = [("Ranked teams this week", ["#1 Texas Longhorns: bye week",
                                           "#2 Georgia Bulldogs: game found in odds"])]

    def test_run_notes_go_to_the_bottom_and_warnings_to_the_top(self):
        notes = self.NOTES + ["WARNING: the scan failed (turn limit), so scan labels are blank for this run."]
        body = _build_text_body([make_pick()], PASSES, "CFB", "Week 5", 2026, [], notes, self.SECTIONS)
        assert body.index("WARNING: the scan failed") < body.index("PICKS AT A GLANCE")
        assert body.index("GAME BY GAME") < body.index("ABOUT THIS RUN") < body.index("page last updated")

    def test_sections_come_after_the_games(self):
        body = _build_text_body([make_pick()], PASSES, "CFB", "Week 5", 2026, [], self.NOTES, self.SECTIONS)
        assert "RANKED TEAMS THIS WEEK" in body
        assert "#1 Texas Longhorns: bye week" in body
        assert body.index("GAME BY GAME") < body.index("RANKED TEAMS THIS WEEK")

    def test_html_email_has_both(self):
        html = _build_html_body([make_pick()], PASSES, "CFB", "Week 5", 2026, [], self.NOTES, self.SECTIONS)
        assert "page last updated" in html and "Ranked teams this week" in html


class TestScanLabelInEmail:
    def test_picks_and_passes_show_whether_the_scan_flagged_the_game(self):
        passes = [dict(PASSES[0], scan_flagged=True), dict(PASSES[1], scan_flagged=False)]
        body = _build_text_body([make_pick(scan_flagged=False)], passes, "CFB", "Week 5", 2026)
        assert "1u [high] · not flagged by scan" in body
        assert "Pass — Total · scan-flagged: Fair number." in body
        assert "Pass — Spread · not flagged by scan: No edge." in body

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
    assert "Total units: 15.00u" in body          # above the old 10-12 guideline
    assert "Very-high/max picks: 4" in body       # above the old cap of 2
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

    def test_game_heading_has_rankings_and_a_numbers_line(self):
        body = _build_text_body([make_pick()], [], "CFB", "Week 5", 2026, games=[self.record()])
        assert "  #19 Auburn Tigers at #2 Georgia Bulldogs\n  Saturday 3:30 PM ET\n" in body
        assert ("Market: Georgia Bulldogs -10.5, total 47.5 | Fair line: Georgia Bulldogs -8.5, total 46.5, "
                "Georgia Bulldogs 74% to win | SP+: Georgia Bulldogs -14.6") in body
        html = _build_html_body([make_pick()], [], "CFB", "Week 5", 2026, games=[self.record()])
        assert "#19 Auburn Tigers at #2 Georgia Bulldogs" in html and "Fair line: Georgia Bulldogs -8.5" in html

    def test_unranked_team_and_no_fair_line(self):
        record = self.record(away_rank=None, fair_home_spread=None, fair_total=None, fair_home_win_pct=None)
        body = _build_text_body([make_pick()], [], "CFB", "Week 5", 2026, games=[record])
        assert "  Auburn Tigers at #2 Georgia Bulldogs\n" in body
        assert "Fair line: none recorded" in body

    def test_without_a_record_the_game_still_appears(self):
        body = _build_text_body([make_pick()], [], "CFB", "Week 5", 2026)
        assert "  Auburn Tigers at Georgia Bulldogs\n" in body and "Market:" not in body


class TestSummaryTable:
    """The 'picks at a glance' table at the top of the picks email."""

    GEORGIA = dict(game_id="evt_ga", home_team="Alabama Crimson Tide", away_team="Georgia Bulldogs",
                   selection="Alabama Crimson Tide +2.5", selection_side="home", line=2.5,
                   commence_time=datetime(2026, 10, 10, 23, 30, tzinfo=timezone.utc),    # Sat 7:30 PM ET
                   bookmaker="DraftKings", bookmaker_key="draftkings", odds=-110, play_to_odds=-117,
                   unit_size=0.5)
    IOWA = dict(game_id="evt_iowa", home_team="Washington Huskies", away_team="Iowa Hawkeyes",
                bet_type="total", selection="Under 41.5", selection_side="under", line=41.5,
                commence_time=datetime(2026, 10, 10, 1, 0, tzinfo=timezone.utc),       # Fri 9:00 PM ET
                bookmaker="FanDuel", bookmaker_key="fanduel", odds=-105, unit_size=0.25)

    def records(self):
        from src.data_models import AnalyzedGame
        return [
            AnalyzedGame(game_id="evt_ga", sport="ncaaf", season=2026, week=6, home_team="Alabama Crimson Tide",
                         away_team="Georgia Bulldogs", home_rank=7, away_rank=2,
                         commence_time=self.GEORGIA["commence_time"]),
            AnalyzedGame(game_id="evt_iowa", sport="ncaaf", season=2026, week=6, home_team="Washington Huskies",
                         away_team="Iowa Hawkeyes", away_rank=14, commence_time=self.IOWA["commence_time"]),
            AnalyzedGame(game_id="evt_pass", sport="ncaaf", season=2026, week=6, home_team="BYU Cougars",
                         away_team="Iowa State Cyclones", home_rank=10,
                         commence_time=datetime(2026, 10, 10, 2, 15, tzinfo=timezone.utc)),  # Fri 10:15 PM ET
        ]

    def body(self, html=False):
        picks = [make_pick(**self.GEORGIA), make_pick(**self.IOWA)]
        passes = [{"game": "Iowa State Cyclones at BYU Cougars", "game_id": "evt_pass", "bet_type": "spread",
                   "reason": "No edge."}]
        build = _build_html_body if html else _build_text_body
        return build(picks, passes, "CFB", "Week 6", 2026, games=self.records())

    def test_rows_in_kickoff_order_with_short_names_and_play_to(self):
        body = self.body()
        table = body[body.index("PICKS AT A GLANCE"):body.index("GAME BY GAME")]
        assert "Kickoff" in table and "Play to" in table
        friday = table.index("Friday 9:00 PM ET")
        saturday = table.index("Saturday 7:30 PM ET")
        assert friday < saturday                                     # earliest first
        assert "#14 Iowa @ Washington" in table and "Under 41.5" in table
        assert "#2 Georgia @ #7 Alabama" in table and "Alabama +2.5" in table
        georgia_row = next(line for line in table.splitlines() if "Georgia" in line)
        assert "DraftKings" in georgia_row and "-110" in georgia_row and "-117" in georgia_row and "0.5u" in georgia_row
        iowa_row = next(line for line in table.splitlines() if "Iowa @" in line)
        assert "—" in iowa_row                                       # no play-to price recorded

    def test_every_analyzed_game_follows_in_kickoff_order_with_its_passes(self):
        body = self.body()
        detail = body[body.index("GAME BY GAME"):]
        iowa = detail.index("#14 Iowa Hawkeyes at Washington Huskies")
        byu = detail.index("Iowa State Cyclones at #10 BYU Cougars")
        georgia = detail.index("#2 Georgia Bulldogs at #7 Alabama Crimson Tide")
        assert iowa < byu < georgia
        assert detail.index("Pass — Spread: No edge.") > byu             # the pass sits under its own game
        assert "DraftKings (-110), play to -117 — 0.5u" in detail

    def test_html_has_the_table(self):
        html = self.body(html=True)
        assert html.index("Picks at a glance") < html.index("Game by game")
        assert "<th" in html and "#2 Georgia @ #7 Alabama" in html and "-117" in html

    def test_neutral_site_uses_vs(self):
        from src.game_context import short_matchup
        assert short_matchup("Texas Longhorns", "Oklahoma Sooners", 1, None, neutral=True) == "#1 Texas vs Oklahoma"

    def test_no_picks_week(self):
        body = _build_text_body([], [{"game": "A at B", "bet_type": "spread", "reason": "No edge."}],
                                "CFB", "Week 6", 2026)
        assert "No picks this week." in body and "Pass — Spread: No edge." in body


class TestDeferralsInEmail:
    DEFERRAL = {"game": "Auburn Tigers at Georgia Bulldogs", "game_id": "evt_georgia_auburn", "bet_type": "total",
                "reason": "Is Georgia's QB playing?", "waiting_for": "Wednesday's practice report",
                "pick_if": "If he sits: Under 47.5, play to -115; otherwise pass"}

    def test_text_shows_count_list_and_line_under_the_game(self):
        body = _build_text_body([make_pick()], [], "CFB", "Week 6", 2026, deferrals=[self.DEFERRAL])
        assert "Deferred to Thursday: 1" in body
        assert body.index("PICKS AT A GLANCE") < body.index("DEFERRED TO THURSDAY") < body.index("GAME BY GAME")
        assert ("Auburn Tigers at Georgia Bulldogs (Total) — waiting for: Wednesday's practice report. "
                "Would bet: If he sits: Under 47.5, play to -115; otherwise pass") in body
        assert "    Deferred — Total: Is Georgia's QB playing? Waiting for: Wednesday's practice report." in body
        assert "Games analyzed: 1" in body

    def test_html_has_the_deferred_box(self):
        html = _build_html_body([], [], "CFB", "Week 6", 2026, deferrals=[self.DEFERRAL])
        assert "Deferred to Thursday (1)" in html and "Deferred — Total" in html

    def test_followup_subject(self, capsys):
        send_picks_email([make_pick()], [], sport="ncaaf", week=6, season=2026, dry_run=True,
                         subject_suffix=" — Thursday follow-up")
        assert "Subject: [CFB] Agent Picks — Week 6, 2026 — Thursday follow-up" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# Sending: a temporary failure is tried again (Nov 16, 2026: Gmail's 421 at 2:15 AM)
# ---------------------------------------------------------------------------

EMAIL_CONFIG = {"notifications": {"email": {"enabled": True, "sender_email": "a@example.com",
                                            "recipient_emails": ["b@example.com"], "smtp_server": "smtp.example.com",
                                            "smtp_port": 587, "sender_password": "x"}}}


def fake_smtp(failures, quit_error=None):
    """An SMTP class whose first sends raise the given errors, then succeed (`quit_error`: QUIT's reply fails)."""
    sent = []

    class FakeSMTP:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def starttls(self):
            pass

        def login(self, *args):
            pass

        def sendmail(self, sender, recipients, message):
            if failures:
                raise failures.pop(0)
            sent.append(message)

        def quit(self):
            if quit_error is not None:
                raise quit_error

        def close(self):
            pass

    return FakeSMTP, sent


def test_a_temporary_gmail_failure_is_tried_again(monkeypatch):
    import smtplib
    from src import notifier
    smtp, sent = fake_smtp([smtplib.SMTPResponseException(421, b"4.3.0 Temporary System Problem"),
                            smtplib.SMTPServerDisconnected("dropped")])
    waits = []
    monkeypatch.setattr(notifier.smtplib, "SMTP", smtp)
    monkeypatch.setattr(notifier.time, "sleep", waits.append)
    assert notifier.send_email("s", "body", None, EMAIL_CONFIG) is True
    assert len(sent) == 1 and waits == [60, 120]


def test_a_permanent_failure_is_not_tried_again(monkeypatch):
    import smtplib
    import pytest
    from src import notifier
    smtp, sent = fake_smtp([smtplib.SMTPResponseException(550, b"5.7.1 rejected")])
    waits = []
    monkeypatch.setattr(notifier.smtplib, "SMTP", smtp)
    monkeypatch.setattr(notifier.time, "sleep", waits.append)
    with pytest.raises(smtplib.SMTPResponseException):
        notifier.send_email("s", "body", None, EMAIL_CONFIG)
    assert waits == [] and sent == []


def test_it_gives_up_after_the_last_wait(monkeypatch):
    import smtplib
    import pytest
    from src import notifier
    smtp, sent = fake_smtp([smtplib.SMTPResponseException(421, b"busy") for _ in range(4)])
    waits = []
    monkeypatch.setattr(notifier.smtplib, "SMTP", smtp)
    monkeypatch.setattr(notifier.time, "sleep", waits.append)
    with pytest.raises(smtplib.SMTPResponseException):
        notifier.send_email("s", "body", None, EMAIL_CONFIG)
    assert waits == list(notifier.RETRY_WAITS) and sent == []


def test_an_email_the_server_accepted_is_never_sent_again(monkeypatch):
    """Nov 24, 2026: a 421 to QUIT after the message went through used to send it again, up to four times."""
    import smtplib
    from src import notifier
    smtp, sent = fake_smtp([], quit_error=smtplib.SMTPResponseException(421, b"closing"))
    waits = []
    monkeypatch.setattr(notifier.smtplib, "SMTP", smtp)
    monkeypatch.setattr(notifier.time, "sleep", waits.append)
    assert notifier.send_email("s", "body", None, EMAIL_CONFIG) is True
    assert len(sent) == 1 and waits == []


def test_smtp_errors_without_a_code_are_not_retried(monkeypatch):
    import smtplib
    import pytest
    from src import notifier
    smtp, sent = fake_smtp([smtplib.SMTPRecipientsRefused({"b@example.com": (550, b"no such user")})])
    waits = []
    monkeypatch.setattr(notifier.smtplib, "SMTP", smtp)
    monkeypatch.setattr(notifier.time, "sleep", waits.append)
    with pytest.raises(smtplib.SMTPRecipientsRefused):
        notifier.send_email("s", "body", None, EMAIL_CONFIG)
    assert waits == []
    assert notifier._temporary(ConnectionRefusedError()) is True and notifier._temporary(TimeoutError()) is True
