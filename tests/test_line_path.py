"""Tests for the line path (odds checkpoints through the week). No API calls are made."""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from src import line_path as lp
from src.game_filter import EASTERN
from src.pick_logger import log_pick
from src.results_job import build_post_mortem_email
from tests.test_pick_logger import make_pick

CONFIG = {"season": {"week_0_start": "2026-08-29"}, "odds_api": {"bookmakers": ["fanduel", "draftkings"]}}
HOME, AWAY = "Georgia Bulldogs", "Auburn Tigers"
KICKOFF = datetime(2026, 10, 17, 19, 30, tzinfo=timezone.utc)          # Week 7's Saturday


def et(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 10, day, hour, minute, tzinfo=EASTERN)


def book(key, market, home, away):
    return {"key": key, "title": key, "markets": [{"key": market, "outcomes": [
        {"name": HOME, "point": home[0], "price": home[1]},
        {"name": AWAY, "point": away[0], "price": away[1]},
    ]}]}


def game(*books, game_id="evt_georgia_auburn"):
    return {"id": game_id, "home_team": HOME, "away_team": AWAY, "commence_time": KICKOFF.isoformat(),
            "bookmakers": list(books)}


def board(away_line=10.5, away_price=-110, pinnacle=(-105, -105)):
    return [game(book("fanduel", "spreads", (-away_line, -110), (away_line, away_price)),
                 book("draftkings", "spreads", (-away_line, -110), (away_line, -110)),
                 book("pinnacle", "spreads", (-away_line, pinnacle[0]), (away_line, pinnacle[1])))]


class FakeClient:
    def __init__(self, live=None, historical=None, alternates=None):
        self.live, self.historical, self.alternates = live or board(), historical or board(), alternates or {}
        self.calls = []
        self.credits_remaining = 100

    def fetch_odds(self, sport, bookmakers=None, save_snapshot=True):
        self.calls.append(("live", sorted(bookmakers)))
        assert save_snapshot is False
        return self.live

    def fetch_event_odds(self, sport, event_id, markets, bookmakers=None):
        self.calls.append(("live-alt", event_id, markets))
        return self.alternates.get(event_id)

    def fetch_historical_odds(self, sport, when, bookmakers=None, save_snapshot=True):
        self.calls.append(("historical", when))
        return {"timestamp": when.astimezone(timezone.utc).isoformat(), "games": self.historical}

    def fetch_historical_event_odds(self, sport, event_id, when, markets, bookmakers=None, save_snapshot=True):
        self.calls.append(("historical-alt", event_id, markets))
        return {"game": self.alternates.get(event_id)}


@pytest.fixture
def env(tmp_path):
    class Env:
        db = tmp_path / "cfb.db"
        dir = tmp_path / "line_path"

        def pick(self, **kw):
            pick = make_pick(**{"week": 7, "commence_time": KICKOFF, **kw})
            log_pick(pick, self.db, tmp_path / "picks")
            return pick
    return Env()


def test_checkpoint_times_for_a_week(env):
    assert lp.checkpoint_time("sun_noon", 7, 2026, CONFIG) == et(11, 12)
    assert lp.checkpoint_time("mon_9pm", 7, 2026, CONFIG) == et(12, 21)
    assert lp.checkpoint_time("fri_9pm", 7, 2026, CONFIG) == et(16, 21)
    assert lp.checkpoint_time("tue_pull", 7, 2026, CONFIG, [env.db]) == et(13, 23)   # no run recorded: 11 PM
    assert lp.checkpoint_time("thu_pull", 7, 2026, CONFIG, [env.db]) is None        # nothing deferred


def test_the_scheduled_job_only_runs_on_time():
    assert lp.live_label_for(et(14, 21, 30), CONFIG) == (7, "wed_9pm")
    assert lp.live_label_for(et(16, 22, 25), CONFIG) == (7, "fri_9pm")
    assert lp.live_label_for(et(15, 7, 0), CONFIG) is None                   # Mac woke up the next morning
    assert lp.live_label_for(et(13, 21, 30), CONFIG) is None                 # Tuesday: no evening checkpoint


def test_live_checkpoint_includes_pinnacle_and_is_taken_once(env):
    env.pick()
    client = FakeClient()
    message = lp.take_live_checkpoint(client, CONFIG, 7, 2026, "wed_9pm", [env.db], et(14, 21), env.dir)
    assert "taken live" in message
    assert client.calls == [("live", ["draftkings", "fanduel", "pinnacle"])]   # line unmoved: no alternates
    saved = json.loads(lp.checkpoint_path(7, 2026, "wed_9pm", env.dir).read_text())
    assert saved["source"] == "live" and "pinnacle" in saved["bookmakers_requested"]
    assert "already taken" in lp.take_live_checkpoint(client, CONFIG, 7, 2026, "wed_9pm", [env.db], directory=env.dir)
    assert len(client.calls) == 1


def test_live_checkpoint_pulls_alternates_for_a_moved_line(env):
    env.pick()                                                                # Auburn +10.5
    alts = {"evt_georgia_auburn": game(book("fanduel", "alternate_spreads", (-10.5, -130), (10.5, 110)),
                                       book("pinnacle", "alternate_spreads", (-10.5, -125), (10.5, 115)))}
    client = FakeClient(live=board(away_line=9.5), alternates=alts)
    lp.take_live_checkpoint(client, CONFIG, 7, 2026, "thu_9pm", [env.db], et(15, 21), env.dir)
    assert client.calls[1] == ("live-alt", "evt_georgia_auburn", ["alternate_spreads"])
    [row] = lp.path_rows([make_pick(week=7, commence_time=KICKOFF)],
                         {"thu_9pm": lp.load_checkpoint(7, 2026, "thu_9pm", env.dir)}, CONFIG)
    assert row.price_at_book == 110 and row.clv_pct_pinnacle is not None


def test_a_failed_alternates_request_keeps_the_checkpoint_and_is_bought_later(env):
    """Wed Nov 4, 2026: an HTTP 502 on one game's alternate lines used to lose the whole live checkpoint."""
    from src.odds_client import OddsAPIError
    env.pick()                                                                # Auburn +10.5; the line moves to 9.5
    alts = {"evt_georgia_auburn": game(book("pinnacle", "alternate_spreads", (-10.5, -125), (10.5, 115)))}

    class Flaky(FakeClient):
        def fetch_event_odds(self, sport, event_id, markets, bookmakers=None):
            self.calls.append(("live-alt", event_id, markets))
            raise OddsAPIError("The-Odds-API returned HTTP 502 ... Internal Server Error")
    client = Flaky(live=board(away_line=9.5), historical=board(away_line=9.5), alternates=alts)
    message = lp.take_live_checkpoint(client, CONFIG, 7, 2026, "wed_9pm", [env.db], et(14, 21), env.dir)
    assert "taken live" in message and "1 game(s)' alternate lines failed" in message
    saved = lp.load_checkpoint(7, 2026, "wed_9pm", env.dir)
    assert saved is not None and saved["games"]                               # the board is kept
    assert "evt_georgia_auburn" not in saved["alt_markets"]                    # not marked as pulled
    # The results job's fill buys the missing lines afterwards (only that checkpoint's, nothing else twice)
    lp.fill_week(client, CONFIG, 7, 2026, [env.db], now=et(16, 12), directory=env.dir)
    assert "alternate_spreads" in lp.load_checkpoint(7, 2026, "wed_9pm", env.dir)["alt_markets"]["evt_georgia_auburn"]


def test_fill_buys_missing_past_checkpoints_only(env):
    env.pick()
    client = FakeClient(historical=board(away_line=9.5),
                        alternates={"evt_georgia_auburn": game(book("pinnacle", "alternate_spreads",
                                                                    (-10.5, -125), (10.5, 115)))})
    estimate = lp.fill_week(client, CONFIG, 7, 2026, [env.db], now=et(14, 12), estimate=True, directory=env.dir)
    assert client.calls == [] and estimate.boards_bought == 4                 # Sun noon, Sun 9p, Mon 9p, Tue
    assert estimate.estimated_credits == 4 * 30 + 4 * 10

    report = lp.fill_week(client, CONFIG, 7, 2026, [env.db], now=et(14, 12), directory=env.dir)
    assert [c[0] for c in client.calls].count("historical") == 4
    assert [c[0] for c in client.calls].count("historical-alt") == 4          # once per checkpoint, not again
    assert report.estimated_credits == 4 * 30 + 4 * 10
    calls = len(client.calls)
    assert lp.fill_week(client, CONFIG, 7, 2026, [env.db], now=et(14, 12), directory=env.dir).boards_bought == 0
    assert len(client.calls) == calls                                         # nothing bought twice


def test_checkpoints_after_kickoff_are_skipped(env):
    env.pick(game_id="friday_game", commence_time=et(16, 19))
    client = FakeClient()
    lp.fill_week(client, CONFIG, 7, 2026, [env.db], now=et(19, 3), directory=env.dir)
    bought = {c[1] for c in client.calls if c[0] == "historical"}
    assert lp.checkpoint_time("fri_9pm", 7, 2026, CONFIG) not in bought
    assert lp.checkpoint_time("thu_9pm", 7, 2026, CONFIG) in bought


def test_path_rows_table_and_storage(env):
    pick = env.pick(odds=-110)
    checkpoints = {
        "sun_noon": lp._new_checkpoint(7, 2026, "sun_noon", et(11, 12), "live", board(pinnacle=(-115, 105)), []),
        "tue_pull": lp._new_checkpoint(7, 2026, "tue_pull", et(13, 23), "live", board(), []),
        "fri_9pm": lp._new_checkpoint(7, 2026, "fri_9pm", et(16, 21), "live", board(pinnacle=(105, -115)), []),
    }
    rows = lp.path_rows([pick], checkpoints, CONFIG)
    assert [r.checkpoint for r in rows] == ["sun_noon", "tue_pull", "fri_9pm"]
    by = {r.checkpoint: r for r in rows}
    assert by["tue_pull"].clv_pct_same_book == 0.0 and round(by["tue_pull"].clv_pct_pinnacle, 3) == -0.045
    assert by["sun_noon"].clv_pct_pinnacle < by["tue_pull"].clv_pct_pinnacle < by["fri_9pm"].clv_pct_pinnacle   # market came to us

    lp.store_rows(rows, env.db)
    lp.store_rows(rows, env.db)                                                # re-working replaces, no duplicates
    paths = lp.get_path(env.db)
    assert set(paths[pick.pick_id]) == {"sun_noon", "tue_pull", "fri_9pm"}
    table = "\n".join(lp.path_table([pick], paths))
    assert "-4.5%*" in table and "Average (by units)" in table
    assert any("at the pick -4.5%" in line for line in lp.split_lines([pick], paths))


def test_screen_bets_find_ny_prices_beating_pinnacle_fair(env, tmp_path):
    from src.data_models import AnalyzedGame
    from src.game_log import log_analyzed_games
    log_analyzed_games([AnalyzedGame(game_id="evt_georgia_auburn", sport="ncaaf", week=7, season=2026,
                                     home_team=HOME, away_team=AWAY, commence_time=KICKOFF,
                                     home_score=20, away_score=17)], env.db)
    tue = board(away_price=+105)                                               # FanDuel +105 vs a fair 50%
    lp.save_checkpoint(lp._new_checkpoint(7, 2026, "tue_pull", et(13, 23), "live", tue, []), env.dir)
    closing = tmp_path / "closing"
    closing.mkdir()
    (closing / "ncaaf_closing_20261017_1930_x.json").write_text(json.dumps(
        {"bookmakers_requested": ["fanduel", "draftkings", "pinnacle"], "games": board(pinnacle=(-110, 100))}))
    bets = lp.screen_bets(7, 2026, CONFIG, env.db, env.dir, closing)
    assert len(bets) == 1
    bet = bets[0]
    assert bet.selection == "Auburn Tigers +10.5" and bet.book == "fanduel" and bet.ev_at_pull > 0
    assert bet.clv_pct_pinnacle is not None and bet.result == "win" and bet.pnl == pytest.approx(1.05)
    summary = " ".join(lp.screen_summary(bets))
    assert "1 bet(s)" in summary and "1-0-0" in summary


def test_extra_sections_appear_in_the_results_email():
    from src.results_job import EmailSection, EmailTable
    pick = make_pick(week=7, result="win")
    section = EmailSection("Line path — CLV through the week", [
        "EV vs Pinnacle's fair price.",
        EmailTable(["Pick", "Tue", "Close"], [["Auburn +10.5", "-4.5%*", "+1.0%"]],
                   total=["Average (by units)", "-4.5%", "+1.0%"], highlight="*", subtitles=["Auburn @ Georgia"]),
        [("Bets", "3"), ("Record (1u each)", "2-1-0, +0.90u")],
    ])
    subject, text, html = build_post_mortem_email([pick], [pick], [], "ncaaf", 7, 2026, final=False,
                                                  extra_sections=[section])
    assert "LINE PATH — CLV THROUGH THE WEEK" in text and "-4.5%*" in text and "Record (1u each):" in text
    assert "Line path — CLV through the week" in html and "<pre" not in html      # a real table, not raw text
    assert "Auburn +10.5 (Auburn @ Georgia)" in text and "Auburn @ Georgia</div>" in html
    assert "font-weight:700;'>-4.5%*</td>" in html and "Average (by units)" in html and "2-1-0, +0.90u" in html


def test_followup_will_run_only_with_a_pending_deferral(tmp_path, monkeypatch):
    from src.arms import ARMS
    from src.pick_logger import log_session
    picks_dirs = {key: tmp_path / key for key in ARMS}
    monkeypatch.setattr(type(ARMS["control"]), "picks_dir", property(lambda arm: picks_dirs[arm.key]))
    assert lp.followup_will_run(7, 2026) is False
    log_session("ncaaf", 7, 2026, [], [], picks_dirs["self_improving"], stage="main",
                deferrals=[{"game": "x", "bet_type": "total"}])
    assert lp.followup_will_run(7, 2026) is True


def test_deep_dive_code_never_reads_the_line_path():
    """Pinnacle is in the line-path pulls, so nothing the analysts' prompts are built from may read them."""
    root = Path(__file__).parent.parent / "src"
    # review_job.py reads it since Oct 27, 2026 (the operator's choice), through line_path_text,
    # which leaves Pinnacle out (test_review_line_path_never_shows_pinnacle)
    deep_dive_modules = [root / "deep_dive.py", root / "analysis_prompts.py", root / "weekly_job.py",
                         root / "followup_job.py", *sorted((root / "self_improving").glob("*.py"))]
    for module in deep_dive_modules:
        text = module.read_text()
        assert "line_path" not in text and "LINE_PATH" not in text, f"{module.name} reads the line path"


def _review_checkpoint(as_of, our_total=43.5, our_price=-110):
    """One game: two of our books on the total, and Pinnacle with prices and a line that must never show."""
    def book(key, point, over, under):
        return {"key": key, "markets": [{"key": "totals", "outcomes": [
            {"name": "Over", "point": point, "price": over}, {"name": "Under", "point": point, "price": under}]}]}
    game = {"id": "evt_georgia_auburn", "home_team": "Georgia Bulldogs", "away_team": "Auburn Tigers",
            "bookmakers": [book("fanduel", our_total, -110, our_price), book("draftkings", our_total, -112, -108),
                           book("pinnacle", 47.25, -137, +123)]}
    return {"as_of": as_of, "source": "live", "games": [game], "alternates": {}, "alt_markets": {}}


def test_review_line_path_shows_our_books_at_each_checkpoint_before_kickoff():
    from datetime import datetime, timezone
    from src.review_job import line_path_text
    kickoff = datetime(2026, 10, 3, 19, 30, tzinfo=timezone.utc)
    pick = make_pick(bet_type="total", selection="Under 43.5", selection_side="under", line=43.5,
                     commence_time=kickoff, clv_pct_same_book=0.012, closing_odds=-115)
    checkpoints = {"sun_noon": _review_checkpoint(datetime(2026, 9, 27, 16, 0, tzinfo=timezone.utc), our_total=45.5),
                   "tue_pull": _review_checkpoint(datetime(2026, 9, 30, 3, 0, tzinfo=timezone.utc)),
                   "fri_9pm": _review_checkpoint(datetime(2026, 10, 4, 1, 0, tzinfo=timezone.utc))}   # after kickoff
    rows = {"tue_pull": lp.PathRow(pick.pick_id, "tue_pull", checkpoints["tue_pull"]["as_of"], "live",
                                   price_at_book=-110, clv_pct_same_book=0.0, consensus_price=-109.0,
                                   clv_pct_consensus=0.004, books=2, clv_pct_pinnacle=-0.021)}
    text = line_path_text(pick, {"odds_api": {"bookmakers": ["fanduel", "draftkings", "pinnacle"]}}, rows, checkpoints)
    assert "| Sun noon | Sunday Sep 27, 12:00 PM | 45.5 | n/a | n/a | n/a | n/a | NM |" in text   # no stored row
    assert "| Tue (pick made) | Tuesday Sep 29, 11:00 PM | 43.5 | -110 | +0.0% | -109 | +0.4% | -2.1% |" in text
    assert "Fri 9p" not in text                       # after kickoff
    assert "| Close | Saturday Oct 3, 3:30 PM | n/a | — | +1.2% | — | n/a | NM |" in text   # no Pinnacle close
    assert "-115" not in text                          # closing price at the main line, not the bet's line


def test_review_line_path_never_shows_pinnacle():
    """
    Pinnacle's prices and lines are in the checkpoint files; none may reach a review prompt.
    From Nov 1, 2026 (the operator's choice) the bet's EV against Pinnacle's fair price at each
    checkpoint is shown, an EV figure like the closing Pinnacle number; nothing else of Pinnacle's.
    """
    from datetime import datetime, timezone
    from src.review_job import build_review_prompt, line_path_text
    pick = make_pick(bet_type="total", selection="Under 43.5", selection_side="under", line=43.5,
                     result="win", pnl_units=0.9)
    checkpoints = {"tue_pull": _review_checkpoint(datetime(2026, 9, 30, 3, 0, tzinfo=timezone.utc))}
    rows = {"tue_pull": lp.PathRow(pick.pick_id, "tue_pull", checkpoints["tue_pull"]["as_of"], "live",
                                   price_at_book=-110, pinnacle_price=-137, pinnacle_other=123, clv_pct_pinnacle=0.0777)}
    config = {"odds_api": {"bookmakers": ["fanduel", "draftkings", "pinnacle"]}}
    text = line_path_text(pick, config, rows, checkpoints)
    prompt = build_review_prompt(pick, None, "facts", "analysis", "research", text)
    for leak in ("-137", "+123", "123", "47.25", "47.2", "7.77"):
        assert leak not in text, leak
    assert "| +7.8% |" in text                          # the EV figure, and only that
    mentions = [line for line in text.splitlines() if "pinnacle" in line.lower()]
    assert len(mentions) == 2 and "EV vs Pinnacle fair |" in mentions[0]   # the column heading and its note
    assert mentions[1].startswith("EV vs Pinnacle fair is the bet's price as made against Pinnacle's fair price")
    assert text in prompt and "## How the line moved through the week" in prompt


def test_from_week_10_only_the_controls_deferrals_need_the_thursday_checkpoint(tmp_path, monkeypatch):
    from src.arms import ARMS
    from src.pick_logger import log_session
    picks_dirs = {key: tmp_path / key for key in ARMS}
    monkeypatch.setattr(type(ARMS["control"]), "picks_dir", property(lambda arm: picks_dirs[arm.key]))
    log_session("ncaaf", 10, 2026, [], [], picks_dirs["self_improving"], stage="main",
                deferrals=[{"game": "x", "bet_type": "total"}])
    assert lp.followup_will_run(10, 2026) is False                    # the SI re-run takes its own checkpoint
    log_session("ncaaf", 10, 2026, [], [], picks_dirs["control"], stage="main",
                deferrals=[{"game": "x", "bet_type": "total"}])
    assert lp.followup_will_run(10, 2026) is True


def test_a_rerun_pick_is_measured_from_its_own_checkpoint(env):
    tuesday_pick = env.pick(odds=-110)
    rerun_pick = env.pick(odds=-110, game_id="evt_georgia_auburn", bet_type="total", selection="Over 50.5",
                          selection_side="over", line=50.5, pull_timing="rerun_20261015T2015")
    label = "rerun_20261015T2015"
    assert lp.pick_moment(rerun_pick) == label and lp.pick_moment(tuesday_pick) == "tue_pull"
    assert lp.checkpoint_name(label) == "Re-run Thu 8:15p"
    assert lp.checkpoint_time(label, 7, 2026, CONFIG, [env.db]) == et(15, 20, 15)     # no record: the label's time
    lp.save_checkpoint(lp._new_checkpoint(7, 2026, "tue_pull", et(13, 23), "live", board(), []), env.dir)
    lp.save_checkpoint(lp._new_checkpoint(7, 2026, label, et(15, 20, 15), "live", board(), []), env.dir)
    assert lp.week_labels(7, 2026, [env.db], env.dir)[-1] == label
    lp.update_arm(7, 2026, CONFIG, env.db, env.dir)
    paths = lp.get_path(env.db)
    assert set(paths[tuesday_pick.pick_id]) == {"tue_pull", label}
    header, cells, _ = lp.path_cells([tuesday_pick, rerun_pick], paths)
    assert header[-2:] == ["Re-run", "Close"]
    rows = {c[0]: c for c in cells}
    assert rows[lp.short_selection(rerun_pick)[:24]][-2].endswith("*")       # its own moment, starred
    assert rows[lp.short_selection(tuesday_pick)[:24]][-2] == "·"            # not a re-run pick
    assert any("Re-run" in line for line in lp.season_lines([tuesday_pick, rerun_pick], 2026, CONFIG, env.db))


def test_rerun_boards_carry_only_our_books():
    """A re-run sees the week's earlier checkpoints, but never a Pinnacle price or line."""
    import tempfile
    directory = Path(tempfile.mkdtemp())
    pinnacle_only = (-133, 121)
    for label, when in (("tue_pull", et(13, 23)), ("wed_9pm", et(14, 21)), ("thu_9pm", et(15, 21)),
                        ("rerun_20261016T1000", et(16, 10))):
        lp.save_checkpoint(lp._new_checkpoint(7, 2026, label, when, "live", board(pinnacle=pinnacle_only), []),
                           directory)
    boards = lp.our_books_boards(7, 2026, CONFIG, before=et(16, 10), db_paths=[], directory=directory)
    assert [(name, when) for name, when, _ in boards] == [("Wed 9p", et(14, 21)), ("Thu 9p", et(15, 21))]
    text = json.dumps([games for _, _, games in boards])
    assert "pinnacle" not in text.lower() and "-133" not in text and "121" not in text
    assert "fanduel" in text and "draftkings" in text


# ---------------------------------------------------------------------------
# Nov 24, 2026 (API audit): alternates for every game live, Sunday/Monday 9 PM live, no double Thursday pull
# ---------------------------------------------------------------------------

def test_sunday_and_monday_9pm_are_scheduled_checkpoints_for_the_coming_week():
    assert lp.live_label_for(et(11, 21, 5), CONFIG) == (7, "sun_9pm")        # Sunday Oct 11 -> Week 7 (Sat Oct 17)
    assert lp.live_label_for(et(12, 22, 0), CONFIG) == (7, "mon_9pm")
    assert lp.live_label_for(et(12, 22, 31), CONFIG) is None                  # more than 90 minutes late


def test_both_alternate_markets_are_pulled_live_for_the_games_given(env):
    env.pick()                                                     # Auburn +10.5; the board below has moved to 13.5
    client = FakeClient(live=board(away_line=13.5))
    lp.take_live_checkpoint(client, CONFIG, 7, 2026, "wed_9pm", [env.db], et(14, 21), env.dir,
                            games={"evt_georgia_auburn", "evt_not_on_the_board"})
    alt_calls = [c for c in client.calls if c[0] == "live-alt"]
    assert ("live-alt", "evt_georgia_auburn", ["alternate_spreads"]) in alt_calls          # the pick's own need
    assert ("live-alt", "evt_georgia_auburn", ["alternate_totals"]) in alt_calls           # the rest of the game
    assert not any(c[1] == "evt_not_on_the_board" for c in alt_calls)
    saved = lp.load_checkpoint(7, 2026, "wed_9pm", env.dir)
    assert sorted(saved["alt_markets"]["evt_georgia_auburn"]) == ["alternate_spreads", "alternate_totals"]
    # The results job then has nothing left to buy for that game at that checkpoint
    later = FakeClient(historical=board(away_line=13.5))
    report = lp.fill_week(later, CONFIG, 7, 2026, [env.db], now=et(18, 2), directory=env.dir)
    assert not any(m.startswith("wed_9pm:") for m in report.messages), report.messages


def test_a_game_already_kicked_off_gets_no_alternates(env):
    client = FakeClient()
    after = KICKOFF + timedelta(minutes=5)
    lp.take_live_checkpoint(client, CONFIG, 7, 2026, "fri_9pm", [env.db], after, env.dir,
                            games=lambda games: [g["id"] for g in games])
    assert [c for c in client.calls if c[0] == "live-alt"] == []


def test_a_checkpoint_taken_within_two_minutes_of_another_is_copied_not_pulled_again(env):
    env.pick()
    client = FakeClient()
    lp.take_live_checkpoint(client, CONFIG, 7, 2026, "thu_pull", [env.db], et(15, 21, 0), env.dir)
    calls = len(client.calls)
    message = lp.take_live_checkpoint(client, CONFIG, 7, 2026, "thu_9pm", [env.db], et(15, 21, 1), env.dir)
    assert "copied from thu_pull" in message and len(client.calls) == calls
    copy = lp.load_checkpoint(7, 2026, "thu_9pm", env.dir)
    assert copy["as_of"] == et(15, 21, 0) and copy["copied_from"] == "thu_pull"
    lp.take_live_checkpoint(client, CONFIG, 7, 2026, "fri_9pm", [env.db], et(16, 21), env.dir)
    assert len(client.calls) == calls + 1                                     # a day later: pulled as usual


def test_rerun_boards_never_carry_pinnacle_from_the_alternates_either():
    """Alternates are now pulled for every game at a re-run checkpoint; none may reach a re-run deep dive."""
    import tempfile
    directory = Path(tempfile.mkdtemp())
    data = lp._new_checkpoint(7, 2026, "wed_9pm", et(14, 21), "live", board(), [])
    data["alternates"]["evt_georgia_auburn"] = [game(book("pinnacle", "alternate_spreads", (-11.5, -177), (11.5, 155)))]
    lp.save_checkpoint(data, directory)
    boards = lp.our_books_boards(7, 2026, CONFIG, before=et(16, 10), db_paths=[], directory=directory)
    text = json.dumps([games for _, _, games in boards])
    assert "pinnacle" not in text.lower() and "-177" not in text and "155" not in text


def test_predicted_scope_uses_saved_and_fresh_rankings_without_saving(monkeypatch, tmp_path):
    from src import game_filter, rankings
    saved = []
    monkeypatch.setattr(game_filter, "load_rankings", lambda path=None: [{"name": HOME, "rank": 3}])
    monkeypatch.setattr(rankings, "fetch_espn_rankings", lambda: (_ for _ in ()).throw(ValueError("offline")))
    monkeypatch.setattr(rankings, "update_rankings", lambda *a, **k: saved.append(1))
    games = board() + [game(game_id="evt_unranked")]
    games[1]["home_team"], games[1]["away_team"] = "Kent State Golden Flashes", "Akron Zips"
    scope = lp.predicted_scope(games, {**CONFIG, "analysis": {}}, 7, et(13, 23))
    assert scope == {"evt_georgia_auburn"} and saved == []
