"""Tests for the after-action review email. No email is really sent."""

import json

from src.review_email import send_review_emails
from src.review_log import get_reviews
from src.results_job import mark_post_mortem_sent
from tests.test_review_job import GOOD, FakeRunner, env  # noqa: F401 (env is a fixture)


class FakeSender:
    def __init__(self):
        self.sent = []

    def __call__(self, subject, text, html, config):
        self.sent.append((subject, text, html))
        return True


def _send(env, sender, **kw):
    return send_review_emails({}, 2026, arm_label="Self-Improving", db_path=env.db,
                              results_dir=env.tmp / "results", sender=sender, **kw)


def _week6(env, **kw):
    return env.graded(week=6, **kw)


def test_sent_once_after_the_results_email(env):
    _week6(env, result="loss")
    _week6(env, game_id="g2", result="win")
    env.run()
    sender = FakeSender()

    held = _send(env, sender)
    assert sender.sent == [] and "held until that week's results email" in held[0]

    mark_post_mortem_sent("ncaaf", 6, 2026, {}, env.tmp / "results")
    messages = _send(env, sender)
    assert len(sender.sent) == 1 and "review email sent" in messages[0]
    subject, text, html = sender.sent[0]
    assert subject.startswith("[CFB Self-Improving] Reviews — Week 6, 2026: 2 pick(s) — 2 variance")
    assert "A sound bet that lost by an ordinary margin." in text and "CLV was +6%" in text
    assert "+5.0% at its book / +6.0% vs median" in text
    assert "<b>variance</b>" in html

    assert _send(env, sender) == [] and len(sender.sent) == 1        # nothing twice
    marker = json.loads((env.tmp / "results" / "ncaaf_week_6_2026_reviews_emailed.json").read_text())
    assert len(marker["sends"][0]["reviews"]) == 2


def test_a_later_review_goes_in_its_own_email(env):
    _week6(env)
    env.run()
    mark_post_mortem_sent("ncaaf", 6, 2026, {}, env.tmp / "results")
    sender = FakeSender()
    _send(env, sender)
    _week6(env, game_id="g2", result="win")                      # graded late (Monday)
    env.run()
    _send(env, sender)
    assert len(sender.sent) == 2
    assert sender.sent[1][0].startswith("[CFB Self-Improving] Reviews (more) — Week 6, 2026: 1 pick(s)")


def test_a_rerun_review_is_emailed_again(env):
    pick = _week6(env)
    env.run()
    mark_post_mortem_sent("ncaaf", 6, 2026, {}, env.tmp / "results")
    sender = FakeSender()
    _send(env, sender)
    env.run(runner=FakeRunner(GOOD.replace("variance", "misjudged")), rerun=True)
    assert get_reviews(db_path=env.db)[pick.pick_id].verdict == "misjudged"
    _send(env, sender)
    assert len(sender.sent) == 2 and "1 misjudged" in sender.sent[1][0]


def test_rereviews_can_be_marked_as_such_with_the_earlier_verdict(env):
    pick = _week6(env)
    env.run()
    mark_post_mortem_sent("ncaaf", 6, 2026, {}, env.tmp / "results")
    sender = FakeSender()
    _send(env, sender)
    env.run(runner=FakeRunner(GOOD.replace("variance", "misjudged")), rerun=True)
    _send(env, sender, rerun_note="Reviewed again under a new review prompt.")
    subject, text, html = sender.sent[1]
    assert subject.startswith("[CFB Self-Improving] Re-reviews — Week 6, 2026: 1 pick(s) — 1 misjudged")
    assert "RE-REVIEW: Reviewed again under a new review prompt. Verdicts changed on 1 of 1 pick(s) this week." in text
    assert "Earlier review (cfb-review-" in text and ": variance (" in text and "— changed" in text
    assert "<b>Re-review.</b> Reviewed again under a new review prompt." in html and "— changed" in html
    assert "earlier review(s) this week were in an earlier email" not in html
    assert "Re-review" not in sender.sent[0][0] + sender.sent[0][1] + sender.sent[0][2]   # normal emails unchanged


def test_a_failed_attempt_is_not_shown_as_the_earlier_review(env):
    from tests.test_review_job import FakeRunner
    pick = _week6(env)
    env.run()
    env.run(runner=FakeRunner("no review block here"), rerun=True)          # failed twice: stored as unclear
    env.run(runner=FakeRunner(GOOD.replace("variance", "misjudged")), rerun=True)
    from src.review_log import get_previous_reviews
    assert get_previous_reviews(db_path=env.db)[pick.pick_id].verdict == "variance"


def test_weeks_before_week_6_2026_are_never_emailed(env):
    env.graded()                                                 # make_pick's default week (5)
    env.run()
    mark_post_mortem_sent("ncaaf", 5, 2026, {}, env.tmp / "results")
    sender = FakeSender()
    assert _send(env, sender) == [] and sender.sent == []


def test_dry_run_prints_and_records_nothing(env, capsys):
    _week6(env)
    env.run()
    mark_post_mortem_sent("ncaaf", 6, 2026, {}, env.tmp / "results")
    sender = FakeSender()
    messages = _send(env, sender, dry_run=True)
    assert sender.sent == [] and "dry run" in messages[0]
    assert "Subject: [CFB Self-Improving] Reviews" in capsys.readouterr().out
    assert not (env.tmp / "results" / "ncaaf_week_6_2026_reviews_emailed.json").exists()


def test_email_turned_off_records_nothing(env):
    _week6(env)
    env.run()
    mark_post_mortem_sent("ncaaf", 6, 2026, {}, env.tmp / "results")
    messages = _send(env, lambda *a: False)
    assert "turned off" in messages[0]
    assert not (env.tmp / "results" / "ncaaf_week_6_2026_reviews_emailed.json").exists()


def test_glance_table_uses_short_names_and_names_the_game_for_totals():
    from src.review_email import _glance_pick
    from tests.test_pick_logger import make_pick
    spread = make_pick(selection="Auburn Tigers +10.5")                  # Auburn at Georgia
    total = make_pick(bet_type="total", selection="Under 47.5", selection_side="under", line=47.5)
    assert _glance_pick(spread) == "Auburn +10.5"
    assert _glance_pick(total) == "Auburn/Georgia Under 47.5"


def test_week_and_season_rows_and_result_colors():
    from src.data_models import PickReview
    from src.review_email import build_review_email
    from tests.test_pick_logger import make_pick
    win = make_pick(pick_id="w", week=7, result="win", pnl_units=0.91, clv_pct_same_book=0.04,
                    clv_pct_consensus=0.02, clv_pct_pinnacle=0.01, unit_size=1.0)
    loss = make_pick(pick_id="l", week=7, game_id="g2", result="loss", pnl_units=-0.25, clv_pct_same_book=-0.04,
                     clv_pct_consensus=0.0, clv_pct_pinnacle=None, unit_size=0.25)
    earlier = make_pick(pick_id="e", week=6, game_id="g3", result="loss", pnl_units=-1.0, clv_pct_same_book=0.0,
                        clv_pct_consensus=0.0, clv_pct_pinnacle=0.0, unit_size=1.0)
    review = PickReview(pick_id="w", sport="ncaaf", season=2026, week=7, result="win", verdict="variance")
    _, text, html = build_review_email("ncaaf", 2026, 7, [review], {"w": win, "l": loss}, [],
                                       season_picks=[win, loss, earlier])
    assert "Week 7 (2 picks) — 1-1-0 (+0.66u) — CLV +2.4% / +1.6% / +1.0% (1/2)" in text   # unit-weighted
    assert "Season to date (3 picks) — 1-2-0 (-0.34u)" in text
    assert "color:#2e7d32" in html and "Season to date (3 picks)" in html
    assert "CFB After-Action Reviews — Week 7, 2026" in text and "<h2 style=\"margin:0 0 4px 0;\">CFB After-Action Reviews</h2>" in html


def test_final_column_is_the_picked_side_margin_or_the_total():
    from src.review_email import _final_text
    from tests.test_pick_logger import make_pick
    away = make_pick(selection_side="away", away_score=19, home_score=15)          # Auburn (away) +10.5
    assert _final_text(away) == "won by 4"
    assert _final_text(make_pick(selection_side="home", away_score=19, home_score=15)) == "lost by 4"
    total = make_pick(bet_type="total", selection="Under 47.5", selection_side="under", line=47.5,
                      away_score=10, home_score=26)
    assert _final_text(total) == "36 total" and _final_text(make_pick()) == ""
