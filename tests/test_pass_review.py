"""Tests for the pass reviews (one session per game, a verdict per pass). Claude and CFBD are faked."""

import json
from datetime import datetime, timezone

from src import pass_outcomes as po
from src import pass_review as pr
from src.claude_runner import ClaudeRun
from src.game_log import log_analyzed_games
from tests.test_pass_outcomes import FakeClient, board, env, record  # noqa: F401 (env is a fixture)


def block(bet_type, verdict="right_pass", **kw):
    fields = {"CONFIDENCE": "medium", "HELD_BACK_BY": "blend toward the market",
              "HELD_BACK_DETAIL": "It gave the market 80%.", "WOULD_HAVE_CHANGED": "Nothing",
              "PRE_DECISION_SOURCES": "none", "RELEASE_DECIDED": "no", "RELEASE": "none", "SUMMARY": "A fine pass."}
    fields.update(kw)
    body = "\n".join(f"{k}: {v}" for k, v in fields.items())
    return f"---\nPASS_REVIEW\nBET_TYPE: {bet_type}\nVERDICT: {verdict}\n{body}\nKEY_EVIDENCE:\n- one\n- two\n---\n"


def test_parsing_checks_every_pass_has_a_valid_block():
    fields, problems = pr.parse_pass_reviews(block("spread") + block("total", "missed_value"), ["spread", "total"])
    assert not problems and fields["total"]["verdict"] == "missed_value" and fields["spread"]["key_evidence"] == ["one", "two"]
    _, problems = pr.parse_pass_reviews(block("spread"), ["spread", "moneyline"])
    assert problems == ["no PASS_REVIEW block for the moneyline"]
    _, problems = pr.parse_pass_reviews(block("spread", "missed_information"), ["spread"])
    assert problems == ["spread: missed_information needs PRE_DECISION_SOURCES"]
    _, problems = pr.parse_pass_reviews(block("spread", "variance"), ["spread"])
    assert "not one of the listed verdicts" in problems[0]


def test_late_value_is_split_and_a_known_release_is_recorded():
    """Nov 4-5, 2026: market_came_to_lean (no news) is told apart from late_news; RELEASE_DECIDED is yes or no."""
    fields, problems = pr.parse_pass_reviews(block("spread", "market_came_to_lean") +
                                             block("total", "late_news", RELEASE_DECIDED="yes", RELEASE="Big Ten report, Wed 8 PM"),
                                             ["spread", "total"])
    assert not problems and fields["total"]["known_release"] == "Big Ten report, Wed 8 PM"
    assert fields["total"]["release_decided"] == "yes" and fields["spread"]["release_decided"] == "no"
    _, problems = pr.parse_pass_reviews(block("spread", RELEASE_DECIDED="maybe"), ["spread"])
    assert problems == ["spread: RELEASE_DECIDED must be yes or no"]
    assert "late_value" not in pr.PASS_VERDICTS and "late_value" not in pr.CFB_PASS_REVIEW
    _, problems = pr.parse_pass_reviews(block("spread", "late_value"), ["spread"])
    assert "not one of the listed verdicts" in problems[0]


def test_prompt_rules_match_the_pick_reviews_and_option_a():
    text = " ".join(pr.CFB_PASS_REVIEW.split())
    assert "**The analysis never sees Pinnacle.**" in text
    assert "never a check against Pinnacle or another price it wasn't shown" in text
    assert "half a point of movement toward the lean often doesn't cover the price" in text
    assert pr.pass_review_prompt_version().startswith("cfb-pass-review-")


class Runner:
    def __init__(self, *answers):
        self.answers, self.prompts = list(answers), []

    def __call__(self, prompt, **kw):
        self.prompts.append(prompt)
        return ClaudeRun(ok=True, text=self.answers.pop(0))


class NoCFBD:
    available = False
    calls_made = 0


def _measured(env):
    log_analyzed_games([record(home_score=31, away_score=17)], env.db)
    env.checkpoint()
    env.close(board(pinnacle=(-115, -105)))
    po.close_passes(FakeClient(env.closing), env.config, 7, 2026, env.db, env.dir, env.closing,
                    now=datetime(2026, 10, 19, tzinfo=timezone.utc))
    po.update_pass_path(7, 2026, env.config, env.db, env.dir)


def test_one_session_reviews_every_pass_in_a_game(env, tmp_path):
    _measured(env)
    runner = Runner(block("spread", "missed_value") + block("total") + block("moneyline", "sound_caution"))
    report = pr.run_pass_review_job(env.config, 2026, [7], cfbd=NoCFBD(), db_path=env.db, deep_dives_dir=env.dives,
                                    picks_dir=tmp_path / "picks", reviews_dir=tmp_path / "reviews",
                                    save_dir=tmp_path / "s", line_path_dir=env.dir, runner=runner)
    assert len(runner.prompts) == 1 and report.games == 1 and len(report.reviews) == 3
    prompt = runner.prompts[0]
    assert "### Spread" in prompt and "Stand-in bet: Georgia Bulldogs -10.5 at novig -104" in prompt
    assert "Its fair line matched the market: no lean" in prompt                       # the total
    for leak in ("-380", "+380", "-115"):                          # Pinnacle's own prices in the fixtures
        assert leak not in prompt, leak
    stored = pr.get_pass_reviews(2026, 7, env.db)
    assert {r["bet_type"]: r["verdict"] for r in stored.values()} == {
        "spread": "missed_value", "total": "right_pass", "moneyline": "sound_caution"}
    assert all(r["prompt_version"] == pr.pass_review_prompt_version() for r in stored.values())
    assert (tmp_path / "reviews" / "ncaaf_week_7_2026_passes.md").exists()
    # Already reviewed: nothing to do the second time
    again = pr.run_pass_review_job(env.config, 2026, [7], cfbd=NoCFBD(), db_path=env.db, deep_dives_dir=env.dives,
                                   picks_dir=tmp_path / "picks", reviews_dir=tmp_path / "reviews",
                                   save_dir=tmp_path / "s", line_path_dir=env.dir, runner=Runner())
    assert again.nothing_to_do


def test_a_bad_answer_is_retried_then_left_unclear(env, tmp_path):
    _measured(env)
    runner = Runner(block("spread"), block("spread"))                   # total and moneyline missing twice
    pr.run_pass_review_job(env.config, 2026, [7], cfbd=NoCFBD(), db_path=env.db, deep_dives_dir=env.dives,
                           picks_dir=tmp_path / "picks", reviews_dir=tmp_path / "reviews", save_dir=tmp_path / "s",
                           line_path_dir=env.dir, runner=runner)
    assert len(runner.prompts) == 2 and "IMPORTANT" in runner.prompts[1]
    stored = {r["bet_type"]: r for r in pr.get_pass_reviews(2026, 7, env.db).values()}
    assert stored["spread"]["verdict"] == "right_pass"
    assert stored["total"]["verdict"] == "unclear" and stored["total"]["flags"]


def test_an_unlisted_held_back_reason_is_counted_as_other():
    fields, problems = pr.parse_pass_reviews(block("spread", HELD_BACK_BY="the vibes were off"), ["spread"])
    assert not problems and fields["spread"]["held_back_by"] == "other"
    assert fields["spread"]["held_back_detail"].startswith("(the vibes were off)")


def test_a_pass_left_unclear_is_reviewed_again_next_run(env, tmp_path):
    _measured(env)
    first = Runner(block("spread"), block("spread"))                       # total and moneyline unclear
    kw = dict(cfbd=NoCFBD(), db_path=env.db, deep_dives_dir=env.dives, picks_dir=tmp_path / "picks",
              reviews_dir=tmp_path / "reviews", save_dir=tmp_path / "s", line_path_dir=env.dir)
    pr.run_pass_review_job(env.config, 2026, [7], runner=first, **kw)
    second = Runner(block("total") + block("moneyline", "sound_caution"))       # only the unclear ones are asked again
    pr.run_pass_review_job(env.config, 2026, [7], runner=second, **kw)
    assert len(second.prompts) == 1
    stored = {r["bet_type"]: r["verdict"] for r in pr.get_pass_reviews(2026, 7, env.db).values()}
    assert stored == {"spread": "right_pass", "total": "right_pass", "moneyline": "sound_caution"}
