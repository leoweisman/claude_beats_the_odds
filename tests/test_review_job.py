"""Tests for after-action reviews. Claude and CFBD are replaced — no network, no Claude."""

from datetime import datetime, timezone

import pytest

from src.claude_runner import ClaudeRun
from src.pick_logger import get_picks, log_pick, update_pick_post_mortem
from src.review_job import build_review_prompt, find_transcript, research_list, run_review_job, write_week_file
from src.review_log import get_reviews, parse_review
from tests.test_exports import game as analyzed_game
from tests.test_pick_logger import make_pick

GOOD = """Analysis of what happened...

---
REVIEW
VERDICT: variance
CONFIDENCE: medium
KEY_EVIDENCE:
- CLV was +6%: the market moved toward the bet
- The result was 0.3 SD from the fair line
WOULD_HAVE_CHANGED: Nothing
PRE_PICK_SOURCES: none
SUMMARY: A sound bet that lost by an ordinary margin.
---
"""


class TestParse:
    def test_good_block(self):
        fields, problems = parse_review(GOOD, "loss")
        assert problems == []
        assert fields["verdict"] == "variance" and fields["confidence"] == "medium"
        assert fields["key_evidence"] == ["CLV was +6%: the market moved toward the bet",
                                          "The result was 0.3 SD from the fair line"]
        assert fields["summary"] == "A sound bet that lost by an ordinary margin."

    def test_missed_information_needs_a_dated_source(self):
        _, problems = parse_review(GOOD.replace("variance", "missed_information"), "loss")
        assert any("PRE_PICK_SOURCES" in p for p in problems)
        sourced = GOOD.replace("variance", "missed_information").replace(
            "PRE_PICK_SOURCES: none", "PRE_PICK_SOURCES: Team injury report, Wed Sep 30 6:00 PM ET")
        assert parse_review(sourced, "loss")[1] == []

    def test_bad_beat_and_lucky_break_must_fit_the_result(self):
        assert any("bad_beat is for losses" in p for p in parse_review(GOOD.replace("variance", "bad_beat"), "win")[1])
        assert any("lucky_break is for wins" in p for p in parse_review(GOOD.replace("variance", "lucky_break"), "loss")[1])
        assert parse_review(GOOD.replace("variance", "lucky_break"), "win")[1] == []

    def test_missing_block_or_unknown_verdict(self):
        assert parse_review("no block here", "loss")[1] == ["there was no REVIEW block"]
        assert any("not one of the listed verdicts" in p for p in parse_review(GOOD.replace("variance", "unlucky"), "loss")[1])


class FakeCFBD:
    available = True
    calls_made = 0

    def games(self, y, w):
        return [{"id": 9, "homeTeam": "Georgia", "awayTeam": "Auburn", "startDate": "2026-10-03T19:30:00.000Z",
                 "completed": True, "homePoints": 31, "awayPoints": 24}]
    def lines(self, y, w): return []
    def weather(self, y, w): return []
    def team_stats(self, y, w): return []
    def box_advanced(self, gid): return {}
    def drives(self, y, w, team): return []
    def win_probability(self, gid): return []


class FakeRunner:
    def __init__(self, *answers):
        self.answers, self.prompts = list(answers), []

    def __call__(self, prompt, **kw):
        self.prompts.append(prompt)
        text = self.answers.pop(0) if self.answers else GOOD
        return ClaudeRun(ok=True, text=text, searches=3, fetches=2, model="claude-opus-5-5",
                         effort=kw.get("effort", ""), claude_code_version="2.1.288")


@pytest.fixture
def env(tmp_path):
    db = tmp_path / "t.db"
    def graded(**kw):
        pick = make_pick(**kw)
        log_pick(pick, db, tmp_path / "picks")
        update_pick_post_mortem(pick.pick_id, db_path=db, result=kw.get("result", "loss"), pnl_units=-1.0,
                                home_score=31, away_score=24, clv_pct_consensus=0.06, clv_pct_same_book=0.05)
        return pick
    def run(runner=None, **kw):
        runner = runner or FakeRunner()
        report = run_review_job({"analysis": {"deep_dive_effort": "xhigh"}}, 2026, cfbd=FakeCFBD(), runner=runner,
                                db_path=db, reviews_dir=tmp_path / "reviews", deep_dives_dir=tmp_path / "dd",
                                save_dir=tmp_path / "sessions", **kw)
        return report, runner
    return type("Env", (), {"db": db, "tmp": tmp_path, "graded": staticmethod(graded), "run": staticmethod(run)})


def test_every_graded_pick_is_reviewed_once(env):
    env.graded(result="loss")
    env.graded(game_id="g2", result="win")
    log_pick(make_pick(game_id="g3"), env.db, env.tmp / "picks")          # not graded: skipped
    report, runner = env.run()
    assert len(report.reviews) == 2 and len(runner.prompts) == 2
    stored = get_reviews(db_path=env.db)
    assert {r.verdict for r in stored.values()} == {"variance"}
    assert all(r.effort_level == "xhigh" and r.claude_code_version == "2.1.288" for r in stored.values())
    assert all(r.prompt_version.startswith("cfb-review-") for r in stored.values())

    again, runner2 = env.run()
    assert again.nothing_to_do is True and runner2.prompts == []           # nothing waiting: no Claude


def test_pushes_are_reviewed_too(env):
    env.graded(result="push")
    report, _ = env.run()
    assert len(report.reviews) == 1 and report.reviews[0].result == "push"


def test_a_broken_block_gets_one_retry_then_unclear(env):
    env.graded()
    report, runner = env.run(runner=FakeRunner("no block", "still no block"))
    assert len(runner.prompts) == 2 and "could not be accepted" in runner.prompts[1]
    review = report.reviews[0]
    assert review.verdict == "unclear" and review.flags and "no REVIEW block" in review.flags[0]


def test_retry_that_fixes_it_is_accepted(env):
    env.graded()
    report, _ = env.run(runner=FakeRunner("no block", GOOD))
    assert report.reviews[0].verdict == "variance" and not any("rejected" in f for f in report.reviews[0].flags)


def test_rerun_adds_a_newer_review_and_keeps_the_old_one(env):
    pick = env.graded()
    env.run()
    env.run(runner=FakeRunner(GOOD.replace("variance", "misjudged")), rerun=True)
    assert get_reviews(db_path=env.db)[pick.pick_id].verdict == "misjudged"
    import sqlite3
    assert sqlite3.connect(env.db).execute("SELECT COUNT(*) FROM pick_reviews").fetchone()[0] == 2


def test_prompt_has_the_rules_the_facts_and_the_cfbd_summary(env):
    env.graded()
    _, runner = env.run()
    prompt = runner.prompts[0]
    assert "Judge the decision, not the outcome" in prompt
    assert "published BEFORE" in prompt
    assert "**At its own book: +5.0%.**" in prompt and "**Against the median of books: +6.0%.**" in prompt
    assert "**Against Pinnacle's fair price: NM.**" in prompt                 # no Pinnacle number recorded
    assert "Auburn at Georgia" in prompt and "FINAL SCORE" in prompt          # CFBD game facts
    assert "the full write-up wasn't found" in prompt                         # no transcript in this test


def test_transcript_found_by_game_and_time(tmp_path):
    pick = make_pick(timestamp=datetime(2026, 10, 2, 7, 37, tzinfo=timezone.utc))
    folder = tmp_path / "ncaaf_week_5_2026"
    folder.mkdir()
    (folder / "20261002_073541_auburn_tigers_at_georgia_bulldogs.md").write_text("write-up")
    (folder / "20261002_073541_auburn_tigers_at_georgia_bulldogs_attempt1.jsonl").write_text(
        '{"type":"assistant","message":{"content":[{"type":"tool_use","name":"WebSearch","input":{"query":"Auburn injuries"}},'
        '{"type":"tool_use","name":"WebFetch","input":{"url":"https://example.com/a"}}]}}\n')
    (folder / "20261003_090000_auburn_tigers_at_georgia_bulldogs.md").write_text("later session")   # after the pick
    text, stream = find_transcript(pick, tmp_path)
    assert text.read_text() == "write-up"
    assert research_list(stream) == "1. Search: Auburn injuries\n2. Read: https://example.com/a"


def test_week_file_is_readable(env):
    env.graded()
    env.run()
    path = write_week_file("ncaaf", 2026, 5, env.db, env.tmp / "reviews")
    text = path.read_text()
    assert path.name == "ncaaf_week_5_2026.md"
    assert "**Verdict:** **variance**" in text and "A sound bet that lost by an ordinary margin." in text
    assert "1 pick(s) reviewed." in text


def test_season_report_section_and_csv_columns(env):
    import csv
    from src.breakdown import review_lines
    from src.exports import write_exports
    env.graded(result="loss")
    env.graded(game_id="g2", result="win")
    env.run()
    picks = get_picks(db_path=env.db)
    text = "\n".join(review_lines(picks, get_reviews(db_path=env.db)))
    assert "2 of 2 pick(s) reviewed" in text and "| All | 2 | 2 |" in text and "| Result: win | 1 | 1 |" in text
    picks_csv, _ = write_exports("ncaaf", 2026, db_path=env.db, out_dir=env.tmp / "exports")
    rows = list(csv.DictReader(open(picks_csv)))
    assert {r["review_verdict"] for r in rows} == {"variance"}


def test_pinnacle_reaches_the_review_only_as_its_ev_figure(env):
    """The reviewer sees Pinnacle's fair CLV % but never Pinnacle's prices or line."""
    pick = env.graded()
    update_pick_post_mortem(pick.pick_id, db_path=env.db, clv_pct_pinnacle=0.149, pinnacle_price_at_line=-187,
                            pinnacle_other_price=+163, pinnacle_fair_probability=0.6321)
    _, runner = env.run()
    prompt = runner.prompts[0]
    assert "**Against Pinnacle's fair price: +14.9%.**" in prompt
    assert "-187" not in prompt and "+163" not in prompt and "0.6321" not in prompt and "63.2" not in prompt


def test_reviewer_and_lessons_builder_are_told_the_analyst_never_sees_pinnacle():
    """From cfb-review-1dbe43b5 (Option A, the operator's choice, Nov 3, 2026): advice must be something the analyst could see."""
    from src.analysis_prompts import CFB_REVIEW
    from src.self_improving.lessons import BUILDER_PROMPT
    review = " ".join(CFB_REVIEW.split())
    assert "**The analysis never sees Pinnacle.**" in review
    assert "never a check against Pinnacle or another price it wasn't shown" in review
    builder = " ".join(BUILDER_PROMPT.split())
    assert "The analyst never sees Pinnacle (it isn't available in New York)" in builder


def test_variance_means_sound_at_the_close():
    """The operator's choice, Dec 2, 2026: a bet that closed clearly below break-even isn't variance."""
    from src.analysis_prompts import CFB_REVIEW
    text = " ".join(CFB_REVIEW.split())
    assert '"Sound" in **variance** and **bad_beat** means sound at the close' in text
    assert "worse than about −1%" in text
    assert "Nor is it a **lucky_break** if it won" in text and "The −1% is a guide, not a cutoff" in text


def test_other_games_re_run_checkpoints_are_plain_checkpoints():
    from datetime import datetime, timezone
    from src.data_models import Pick
    from src.review_job import line_path_text
    kick = datetime(2026, 11, 28, 20, 30, tzinfo=timezone.utc)
    pick = Pick(sport="ncaaf", week=13, season=2026, game_id="g1", home_team="Georgia Bulldogs",
                away_team="Georgia Tech Yellow Jackets", commence_time=kick, bet_type="spread",
                selection="Georgia Bulldogs -35.5", line=-35.5, odds=-102, bookmaker="novig", unit_size=0.25, reasoning="x",
                confidence="low", pull_timing="standard")
    game = {"id": "g1", "home_team": "Georgia Bulldogs", "away_team": "Georgia Tech Yellow Jackets", "bookmakers": []}
    cps = {"tue_pull": {"as_of": datetime(2026, 11, 25, 5, tzinfo=timezone.utc), "games": [game]},
           "rerun_20261128T1401": {"as_of": datetime(2026, 11, 28, 19, 1, tzinfo=timezone.utc), "games": [game]}}
    text = line_path_text(pick, {"odds_api": {"bookmakers": ["novig"]}}, {}, cps)
    assert "Checkpoint Sat 2:01p" in text and "Re-run" not in text.split("A row named")[0]
    assert "Nothing was decided on this bet then" in text
