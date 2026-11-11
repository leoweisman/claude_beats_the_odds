"""Tests for the Self-Improving lessons and case cards. Claude is mocked."""

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from src.claude_runner import ClaudeRun
from src.data_models import PickReview
from src.pick_logger import log_pick
from src.review_log import save_review
from src.self_improving import lessons as L
from tests.test_pick_logger import make_pick

DRAFT = Path(__file__).resolve().parents[1] / "data" / "self_improving" / "drafts" / "week5_lessons_and_case_cards.md"

SEED_CARD = "### Auburn at Georgia — Auburn +10.5 (FanDuel −110), 1u, high\n- **Verdict:** variance — sound bet."
SEED_LESSONS = "**1. Seed lesson.** (1 of 1)\nText."


@pytest.fixture
def seeded(tmp_path):
    """A lessons folder with one seed card and Week 6 lessons, plus an empty Self-Improving database."""
    folder = tmp_path / "lessons"
    seed = make_pick(pick_id="seed-pick")
    L.save_cards({"seed-pick": {"week": 5, "source": L.SEED_SOURCE, "card": SEED_CARD}}, folder)
    week6 = L.compose(6, 2026, SEED_LESSONS, L.load_cards(folder), ["seed-pick"])
    L.save_week(week6, SEED_LESSONS, "seed", ["control-week-5:seed-pick"], folder)
    return folder, tmp_path / "si.db", seed


def own_pick(db, week=6, pick_id="own-1"):
    pick = make_pick(pick_id=pick_id, week=week, game_id=f"g-{pick_id}", selection="Georgia Bulldogs -3.5",
                     selection_side="home", line=-3.5, clv_pct_same_book=0.02, clv_pct_consensus=0.01)
    log_pick(pick, db_path=db, picks_dir=db.parent / "picks")
    save_review(PickReview(pick_id=pick_id, sport="ncaaf", season=2026, week=week, result="win",
                           verdict="variance", confidence="high", summary="Sound."), db)
    return pick


def builder_answer(ids, total):
    cards = "\n".join(f"CARD: {i}\n### A at B — Georgia -3.5 (FanDuel -110), 1u, high\n- **Verdict:** variance\nEND_CARD" for i in ids)
    return cards + f"\nLESSONS\n**1. New lesson.** (2 of {total})\nText.\nEND_LESSONS\n"


def test_week6_seed_matches_the_approved_draft(tmp_path):
    if not DRAFT.exists():
        pytest.skip("approved draft not present")
    picks = [make_pick(pick_id=f"p{i}", selection=s, bet_type="total" if s.startswith(("Over", "Under")) else "spread")
             for i, s in enumerate(["Under 55.5", "UCF Knights +11.5", "Under 51.0", "Under 54.5", "Iowa Hawkeyes +14.5",
                                    "Miami Hurricanes -15.5", "Washington Huskies +9.5", "Under 62.5", "Over 56.5"])]
    seeded = L.seed_from_draft(DRAFT, picks, 6, 2026, tmp_path)
    assert len(seeded.card_ids) == 9
    assert seeded.lessons.startswith("These come from reviews of past picks by an earlier version of this process (9 picks so far).")
    assert "**1. A gap between one rating and the market is a question, not an edge.** (4 of 9)" in seeded.lessons
    assert "## Notes for you" not in seeded.cards and "Notes for you" not in seeded.lessons


def test_missing_week_falls_back_to_the_newest_earlier_week_with_a_note(seeded):
    folder, _, _ = seeded
    loaded = L.load_lessons(8, 2026, folder)
    assert "Week 6's are in use" in loaded.note
    assert SEED_CARD in loaded.cards


def test_no_new_reviews_carries_last_week_over_without_claude(seeded):
    folder, db, _ = seeded
    with patch("src.self_improving.lessons.run_claude") as claude:
        report = L.rebuild_lessons(7, 2026, db_path=db, directory=folder)
    claude.assert_not_called()
    assert report.method == "carried over"
    assert L.load_lessons(7, 2026, folder).card_ids == ["seed-pick"]


def test_new_review_gets_a_card_and_the_lessons_are_rewritten(seeded):
    folder, db, _ = seeded
    own_pick(db)
    with patch("src.self_improving.lessons.run_claude",
               return_value=ClaudeRun(ok=True, text=builder_answer(["own-1"], 2))) as claude:
        report = L.rebuild_lessons(7, 2026, db_path=db, directory=folder, save_dir=folder / "s")
    assert report.method == "rebuilt" and report.new_cards == 1
    prompt = claude.call_args.args[0]
    assert SEED_CARD in prompt and "PICK ID: own-1" in prompt and "({n} of 2)" in prompt
    week7 = L.load_lessons(7, 2026, folder)
    assert week7.card_ids == ["seed-pick", "own-1"]
    assert "(9 picks so far" not in week7.lessons and "1 of your own earlier picks" in week7.lessons
    assert "**1. New lesson.** (2 of 2)" in week7.lessons


def test_a_week_already_built_is_kept_when_nothing_new_was_reviewed(seeded):
    """Running the rebuild again (e.g. the scheduled Monday job after a rebuild by hand) keeps the built lessons."""
    folder, db, _ = seeded
    own_pick(db)
    with patch("src.self_improving.lessons.run_claude",
               return_value=ClaudeRun(ok=True, text=builder_answer(["own-1"], 2))):
        first = L.rebuild_lessons(7, 2026, db_path=db, directory=folder, save_dir=folder / "s")
    built = (folder / "ncaaf_2026_week_7.json").read_text()
    with patch("src.self_improving.lessons.run_claude") as claude:
        again = L.rebuild_lessons(7, 2026, db_path=db, directory=folder, save_dir=folder / "s")
    claude.assert_not_called()
    assert first.method == "rebuilt" and again.method == "kept" and "(rebuilt)" in again.message
    assert (folder / "ncaaf_2026_week_7.json").read_text() == built
    assert "**1. New lesson.** (2 of 2)" in L.load_lessons(7, 2026, folder).lessons


def test_reviews_from_the_week_being_built_or_later_are_not_used(seeded):
    folder, db, _ = seeded
    own_pick(db, week=7, pick_id="same-week")
    with patch("src.self_improving.lessons.run_claude") as claude:
        report = L.rebuild_lessons(7, 2026, db_path=db, directory=folder)
    claude.assert_not_called()
    assert report.method == "carried over"


def test_two_bad_answers_fall_back_to_plain_cards_and_last_weeks_lessons(seeded):
    folder, db, _ = seeded
    own_pick(db)
    bad = ClaudeRun(ok=True, text="LESSONS\n**1. No counts here.**\nEND_LESSONS")
    with patch("src.self_improving.lessons.run_claude", side_effect=[bad, bad]) as claude:
        report = L.rebuild_lessons(7, 2026, db_path=db, directory=folder, save_dir=folder / "s")
    assert claude.call_count == 2 and "IMPORTANT" in claude.call_args_list[1].args[0]
    assert report.method == "fallback"
    week7 = L.load_lessons(7, 2026, folder)
    assert "**1. Seed lesson.**" in week7.lessons and "failed" in week7.note
    assert "Georgia Bulldogs -3.5" in week7.cards        # the plain card made from the review


def test_rebuild_reads_only_the_database_it_is_given(seeded):
    """The Self-Improving database: the Control's reviews from Week 6 on must never be used."""
    folder, db, _ = seeded
    with patch("src.self_improving.lessons.get_reviews", return_value={}) as reviews, \
         patch("src.self_improving.lessons.get_picks", return_value=[]) as picks:
        L.rebuild_lessons(7, 2026, db_path=db, directory=folder)
    assert reviews.call_args.kwargs["db_path"] == db
    assert picks.call_args.kwargs["db_path"] == db


def test_builder_output_checks():
    cards, lessons, problems = L.parse_builder_output(builder_answer(["a"], 3), ["a", "b"], 3)
    assert "a" in cards and any("no card" in p for p in problems)
    _, _, problems = L.parse_builder_output(builder_answer(["a"], 5), ["a"], 3)
    assert any("out of 3" in p for p in problems)


def test_the_approved_seed_week_is_never_rebuilt(seeded):
    folder, db, _ = seeded
    own_pick(db, week=5, pick_id="early")
    with patch("src.self_improving.lessons.run_claude") as claude:
        report = L.rebuild_lessons(6, 2026, db_path=db, directory=folder)
    claude.assert_not_called()
    assert report.method == "kept" and L.load_lessons(6, 2026, folder).card_ids == ["seed-pick"]


def test_cards_carry_pinnacle_only_as_its_ev_figure():
    """Case cards show CLV % at the book / median / Pinnacle fair, and never a Pinnacle price."""
    pick = make_pick(pick_id="pin-1", clv_pct_same_book=0.148, clv_pct_consensus=0.144, clv_pct_pinnacle=0.149,
                     pinnacle_price_at_line=-187, pinnacle_other_price=163)
    review = PickReview(pick_id="pin-1", sport="ncaaf", season=2026, week=7, result="loss", verdict="bad_beat",
                        confidence="medium", summary="Sound bet.", key_evidence=["Close moved a point our way."])
    card, material = L.mechanical_card(pick, review), L.review_material(pick, review)
    assert "+14.8% / +14.4% / +14.9%" in card and "+14.8% / +14.4% / +14.9%" in material
    assert "-187" not in card + material and "163" not in card + material
    assert "Pinnacle fair" in L.CARDS_INTRO and "Never write Pinnacle's" in L.BUILDER_PROMPT


def test_retired_cards_are_archived_and_written_again_from_the_newest_review(seeded):
    folder, db, _ = seeded
    own_pick(db)
    with patch("src.self_improving.lessons.run_claude",
               return_value=ClaudeRun(ok=True, text=builder_answer(["own-1"], 2))):
        L.rebuild_lessons(7, 2026, db_path=db, directory=folder, save_dir=folder / "s")
    old_card = L.load_cards(folder)["own-1"]["card"]
    save_review(PickReview(pick_id="own-1", sport="ncaaf", season=2026, week=6, result="win",
                           verdict="poor_number", confidence="medium", summary="Rerun."), db)

    assert L.retire_cards(6, "re-reviewed under the new prompt", folder) == ["own-1"]
    assert "own-1" not in L.load_cards(folder) and "seed-pick" in L.load_cards(folder)
    [archived] = json.loads((folder / "cards_retired.json").read_text())
    assert archived["card"] == old_card and archived["reason"] == "re-reviewed under the new prompt"

    with patch("src.self_improving.lessons.run_claude",
               return_value=ClaudeRun(ok=True, text=builder_answer(["own-1"], 2))) as claude:
        report = L.rebuild_lessons(8, 2026, db_path=db, directory=folder, save_dir=folder / "s")
    assert report.new_cards == 1 and "Verdict: poor_number" in claude.call_args.args[0]
    assert L.load_lessons(8, 2026, folder).card_ids == ["seed-pick", "own-1"]


def test_seed_cards_are_never_retired(seeded):
    folder, _, _ = seeded
    with pytest.raises(ValueError, match="seed"):
        L.retire_cards(5, "no", folder)
    with pytest.raises(ValueError, match="reason"):
        L.retire_cards(6, " ", folder)
    assert "seed-pick" in L.load_cards(folder)


def test_lessons_are_framed_both_ways_and_the_builder_asks_for_balance():
    assert "both what has gone wrong and what has worked" in L.LESSONS_TAIL
    assert "at least two lessons describe what the picks with closing-line support did well" in L.BUILDER_PROMPT
    assert "never tell them to treat any book or exchange they can see as the fair price" in L.BUILDER_PROMPT


def _flat(text: str) -> str:
    """The prompt with its line wrapping removed, so wording checks don't depend on it."""
    return " ".join(text.split())


def test_si_prompt_makes_the_ladder_binding():
    from src.self_improving.prompts import SI_DEEP_DIVE
    assert "never pass a bet whose stated EV clears 1%" in _flat(SI_DEEP_DIVE) and "Adjust once" in SI_DEEP_DIVE


def test_totals_are_sized_both_ways():
    from src.self_improving.prompts import SI_DEEP_DIVE
    prompt = _flat(SI_DEEP_DIVE)
    assert '"Over 47.5", "Under 47.5"' in prompt                      # no one-sided format example
    assert "push scoring up as carefully as what would push it down" in prompt
    assert "late-game scoring is in your number, in either direction" in prompt
    assert "can run low" not in prompt                                # no lean toward overs
    assert "on either side of the ball" in prompt
    assert "each defense against offenses like this one" in prompt
    assert "lean heavily to one side of the total" in L.BUILDER_PROMPT


def test_si_prompt_counts_every_point_in_the_total():
    # The operator's change, October 2026, after the Week 9 test run's own projections sat
    # about 1.3 points under the market
    from src.self_improving.prompts import SI_DEEP_DIVE
    prompt = _flat(SI_DEEP_DIVE)
    assert "overtime, defensive and return touchdowns" in prompt
    assert "don't set aside a high-scoring game as a fluke unless you set aside low-scoring flukes" in prompt
    assert "not only the better defenses it has faced" in prompt


def test_si_prompt_blends_toward_the_market_once():
    # The operator's change, October 2026, after the Week 9 test run made 1 pick in 18 games
    from src.self_improving.prompts import SI_DEEP_DIVE
    prompt = _flat(SI_DEEP_DIVE)
    assert "Write down your own number first, before any blending" in prompt
    assert "there is no standard weight" in prompt
    assert "your blend in step 4 is that adjustment" in prompt
    assert "Treat movement as evidence to weigh, not as a verdict" in prompt
    assert "a better price at a low-margin book or exchange is part of the edge" in prompt
    assert "the closer your estimate should sit to the market's" not in prompt


def test_si_prompt_names_the_nws_forecast_as_primary():
    from src.self_improving.prompts import SI_DEEP_DIVE
    assert "National Weather Service's hourly forecast for the stadium" in SI_DEEP_DIVE
    assert "Treat it as your primary forecast" in SI_DEEP_DIVE


def test_si_prompt_confirms_the_starting_qb_and_report_timing():
    from src.self_improving.prompts import SI_DEEP_DIVE
    assert "Confirm each team's expected starting quarterback from a current source" in SI_DEEP_DIVE
    assert "A benching may be described as an injury" in SI_DEEP_DIVE
    assert "The pack lists when each team's official availability reports are due" in SI_DEEP_DIVE


def analyzed(db, week=6, timing="standard", **fields):
    from src.data_models import AnalyzedGame
    from src.game_log import log_analyzed_games
    base = dict(game_id="g1", sport="ncaaf", season=2026, week=week, pull_timing=timing,
                home_team="Georgia Bulldogs", away_team="Auburn Tigers", commence_time="2026-10-10T19:30:00Z",
                market_home_spread=-7.0, fair_home_spread=-8.0, closing_home_spread=-9.0, spread_decision="pass",
                market_total=50.0, fair_total=49.0, closing_total=51.0, total_decision="pick: Under 50")
    log_analyzed_games([AnalyzedGame(**{**base, **fields})], db_path=db)


def test_market_outcomes_count_passes_toward_and_away_from_the_fair_line(seeded):
    _, db, _ = seeded
    analyzed(db)
    text = L.market_outcomes(7, 2026, db)
    assert "spread (passed): market Georgia Bulldogs -7, fair -8, close -9 — moved 2 toward the fair line, past it" in text
    assert "total (picked): market 50, fair 49, close 51 — moved 1 away from the fair line" in text
    assert "Spread passes: 1. Of the 1 where the fair line differed from the market, the close moved toward it in 1" in text
    assert "Pinnacle" not in text
    assert L.market_outcomes(6, 2026, db).startswith("No analyzed games")     # only earlier weeks


def test_a_deferred_bet_counts_with_its_thursday_decision(seeded):
    _, db, _ = seeded
    analyzed(db, spread_decision="defer")
    analyzed(db, timing="followup", market_home_spread=-7.5, spread_decision="pass", total_decision="")
    spreads = [b for b in L.decided_bets(7, 2026, db) if b.bet_type == "spread"]
    assert len(spreads) == 1 and spreads[0].market == -7.5 and spreads[0].decision == "pass"


def test_builder_gets_the_market_outcomes_and_the_new_rules(seeded):
    folder, db, _ = seeded
    own_pick(db)
    analyzed(db)
    with patch("src.self_improving.lessons.run_claude",
               return_value=ClaudeRun(ok=True, text=builder_answer(["own-1"], 2))) as claude:
        L.rebuild_lessons(7, 2026, db_path=db, directory=folder, save_dir=folder / "s")
    prompt = " ".join(claude.call_args.args[0].split())
    # From Nov 10, 2026 the passes are judged by value at the close and their reviews, not points of movement
    assert "## How the passes did, and what their reviews found" in prompt
    assert "Judge passes by that value, not by direction" in prompt
    assert "Auburn Tigers at Georgia Bulldogs, spread (passed)" not in prompt
    assert "Never set a number for how far to blend toward the market" in prompt
    assert "A habit becomes advice only when the record supports it" in prompt


def test_rebuild_again_supersedes_the_old_file_and_keeps_it_on_failure(seeded):
    folder, db, _ = seeded
    own_pick(db)
    with patch("src.self_improving.lessons.run_claude",
               return_value=ClaudeRun(ok=True, text=builder_answer(["own-1"], 2))):
        L.rebuild_lessons(7, 2026, db_path=db, directory=folder, save_dir=folder / "s")
    old = L.load_lessons(7, 2026, folder).version
    bad = ClaudeRun(ok=True, text="nothing usable")
    with patch("src.self_improving.lessons.run_claude", side_effect=[bad, bad]):
        report = L.rebuild_lessons(7, 2026, db_path=db, directory=folder, save_dir=folder / "s", rebuild_reason="test")
    assert report.method == "failed" and L.load_lessons(7, 2026, folder).version == old
    again = "LESSONS\n**1. Rewritten lesson.** (2 of 2)\nText.\nEND_LESSONS\n"
    with patch("src.self_improving.lessons.run_claude", return_value=ClaudeRun(ok=True, text=again)) as claude:
        report = L.rebuild_lessons(7, 2026, db_path=db, directory=folder, save_dir=folder / "s", rebuild_reason="test")
    assert "None: every reviewed pick and pass already has a card." in claude.call_args.args[0]
    assert report.method == "rebuilt again"
    assert (folder / "superseded" / f"ncaaf_2026_week_7_{old}.json").exists()
    saved = json.loads((folder / "ncaaf_2026_week_7.json").read_text())
    assert saved["rebuild_reason"] == "test" and "Rewritten lesson" in saved["numbered_lessons"]
    assert L.load_lessons(7, 2026, folder).card_ids == ["seed-pick", "own-1"]


def test_a_builder_answer_continued_after_the_output_limit_is_read_whole(seeded):
    folder, db, _ = seeded
    own_pick(db)
    whole = builder_answer(["own-1"], 2)
    cut = whole.index("LESSONS")
    run = ClaudeRun(ok=True, text=whole[cut + 3:], all_text=whole)
    with patch("src.self_improving.lessons.run_claude", return_value=run) as claude:
        report = L.rebuild_lessons(7, 2026, db_path=db, directory=folder, save_dir=folder / "s")
    assert claude.call_count == 1 and report.method == "rebuilt"


def test_si_prompt_opens_with_the_line_as_a_benchmark():
    from src.self_improving.prompts import SI_DEEP_DIVE
    text = _flat(SI_DEEP_DIVE)
    assert "the line is a strong estimate and your benchmark" in text
    assert "make your own estimate from specific evidence and compare it with the price on offer" in text
    assert "starting assumption is that the line is roughly right" not in text


def test_only_each_lessons_own_count_is_checked():
    """Lesson text may quote other "(n of m)" figures (Nov 10, 2026: "(17 of 57 positive)" was taken for a count)."""
    text = ("LESSONS\n**1. A lesson.** (2 of 3)\nPasses closed positive (17 of 57) and picks (5 of 9).\n"
            "**2. Another.** (1 of 3)\nText.\nEND_LESSONS\n")
    _, lessons, problems = L.parse_builder_output(text, [], 3)
    assert not problems and "(17 of 57)" in lessons
    _, _, problems = L.parse_builder_output(text.replace("(1 of 3)", "(1 of 4)"), [], 3)
    assert problems == ["lesson counts must be out of 3"]
