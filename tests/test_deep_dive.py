"""
Tests for the deep-dive checks. Claude itself is mocked — no sessions are started.
"""

from datetime import datetime, timezone
from unittest.mock import patch

from src.claude_runner import ClaudeRun
from src.deep_dive import run_deep_dive
from tests.test_pick_parser import GAMES, _block

GAME = GAMES[0]            # Auburn Tigers at Georgia Bulldogs, kickoff 2026-10-03 19:30 UTC
BEFORE_KICKOFF = datetime(2026, 10, 2, 0, 0, tzinfo=timezone.utc)
AFTER_KICKOFF = datetime(2026, 10, 3, 20, 0, tzinfo=timezone.utc)

PASS_BLOCK = "\n---\nGAME: Auburn Tigers at Georgia Bulldogs\nBET_TYPE: total\nPASS: Fair number.\n---\n"


def claude(text: str = "", searches: int = 9, fetches: int = 12, ok: bool = True, error: str = "") -> ClaudeRun:
    return ClaudeRun(ok=ok, text=text, error=error, searches=searches, fetches=fetches,
                     num_turns=22, model="claude-opus-5-5")


def dive(*runs: ClaudeRun, now=BEFORE_KICKOFF, tmp_path=None, **kw):
    """Run a deep dive where each headless attempt returns the next ClaudeRun given."""
    with patch("src.deep_dive.run_claude", side_effect=list(runs)) as mocked:
        result = run_deep_dive(GAME, week=5, season=2026, save_dir=tmp_path, now=now, **kw)
    return result, mocked


class TestScanLabel:
    def test_label_is_recorded_on_every_pick_and_pass(self, tmp_path):
        for flag in (True, False):
            result, _ = dive(claude(_block() + PASS_BLOCK), tmp_path=tmp_path, scan_flagged=flag)
            assert result.scan_flagged is flag
            assert [p.scan_flagged for p in result.picks] == [flag]
            assert [p["scan_flagged"] for p in result.passes] == [flag]

    def test_label_is_blank_when_there_was_no_scan(self, tmp_path):
        result, _ = dive(claude(_block() + PASS_BLOCK), tmp_path=tmp_path)
        assert result.picks[0].scan_flagged is None
        assert result.passes[0]["scan_flagged"] is None

    def test_the_deep_dive_is_not_told_what_the_scan_flagged(self, tmp_path):
        """So the label can't influence the analysis it is meant to be compared with."""
        _, mocked = dive(claude(PASS_BLOCK), tmp_path=tmp_path, scan_flagged=True)
        prompt = mocked.call_args.args[0].lower()
        assert "flagged" not in prompt
        assert "this game was not pre-selected" in prompt


def test_good_deep_dive_returns_checked_picks_and_passes(tmp_path):
    result, _ = dive(claude(_block() + PASS_BLOCK), tmp_path=tmp_path)
    assert result.rejected == []
    assert len(result.picks) == 1 and len(result.passes) == 1
    pick = result.picks[0]
    assert pick.game_id == "evt_auburn_georgia"
    assert pick.model_version == "claude-opus-5-5"
    assert pick.pull_timing == "standard"
    assert result.research_summary == "9 searches, 12 page fetches, 22 turns"


def test_no_research_is_retried_once_with_a_reminder(tmp_path):
    lazy = claude(_block(), searches=0, fetches=0)
    result, mocked = dive(lazy, claude(_block()), tmp_path=tmp_path)

    assert mocked.call_count == 2
    assert "MUST search the web" in mocked.call_args_list[1].args[0]
    assert "MUST search the web" not in mocked.call_args_list[0].args[0]
    assert result.attempts == 2
    assert len(result.picks) == 1 and result.rejected == []


def test_no_research_twice_discards_the_picks_and_flags_it(tmp_path):
    lazy = claude(_block(), searches=0, fetches=0)
    result, mocked = dive(lazy, lazy, tmp_path=tmp_path)

    assert mocked.call_count == 2
    assert result.picks == []
    assert len(result.rejected) == 1
    assert "did NO web research" in result.rejected[0]
    assert "Auburn Tigers at Georgia Bulldogs" in result.rejected[0]


def test_one_search_counts_as_research(tmp_path):
    result, mocked = dive(claude(_block(), searches=1, fetches=0), tmp_path=tmp_path)
    assert mocked.call_count == 1
    assert len(result.picks) == 1


def test_failed_run_is_reported_with_the_reason(tmp_path):
    failed = claude(ok=False, error="Claude hit the turn limit before finishing its analysis")
    result, _ = dive(failed, tmp_path=tmp_path)
    assert result.picks == []
    assert "deep dive failed — Claude hit the turn limit" in result.rejected[0]


def test_pick_on_a_different_game_is_rejected(tmp_path):
    other = _block(game="Georgia Tech at Clemson", selection="Clemson -3.5")
    result, _ = dive(claude(other), tmp_path=tmp_path)
    assert result.picks == []
    assert "does not match" in result.rejected[0]


def test_pick_at_odds_the_book_is_not_offering_is_rejected(tmp_path):
    result, _ = dive(claude(_block(odds="-105")), tmp_path=tmp_path)
    assert result.picks == []
    assert "FanDuel is offering" in result.rejected[0]


def test_game_that_kicked_off_during_the_analysis_gets_no_picks(tmp_path):
    result, _ = dive(claude(_block()), now=AFTER_KICKOFF, tmp_path=tmp_path)
    assert result.picks == []
    assert "kicked off before the analysis finished" in result.rejected[0]


def test_output_with_no_blocks_is_flagged(tmp_path):
    result, _ = dive(claude("I think Georgia wins comfortably."), tmp_path=tmp_path)
    assert result.picks == []
    assert "no pick or pass blocks" in result.rejected[0]


def test_ratings_go_into_the_prompt(tmp_path):
    from src.ratings import Ratings, TeamRating
    ratings = Ratings(available=True, teams={
        "Georgia Bulldogs": TeamRating("Georgia", 1, 30.2, 41.6, 1, 11.8, 1),
        "Auburn Tigers": TeamRating("Auburn", 31, 11.4, 28.7, 53, 17.5, 16),
    })
    with patch("src.deep_dive.run_claude", return_value=claude(PASS_BLOCK)) as mocked:
        run_deep_dive(GAME, 5, 2026, ratings=ratings, save_dir=tmp_path, now=BEFORE_KICKOFF)
    prompt = mocked.call_args.args[0]
    assert "Georgia Bulldogs: SP+ #1, rating +30.2" in prompt
    assert "Ratings-implied spread: Georgia Bulldogs -21.3" in prompt
    assert "Web research is required" in prompt


def test_prompt_says_nothing_about_other_picks_or_weekly_limits(tmp_path):
    """Each deep dive judges its own game; there is no weekly exposure or confidence cap."""
    with patch("src.deep_dive.run_claude", return_value=claude(PASS_BLOCK)) as mocked:
        run_deep_dive(GAME, 5, 2026, save_dir=tmp_path, now=BEFORE_KICKOFF)
    prompt = mocked.call_args.args[0].lower()
    for phrase in ("already made", "exposure", "10-12", "no more than 2", "this week's picks"):
        assert phrase not in prompt
    # The per-pick sizing scale and the 2.0-unit cap are still there
    assert "low = 0.25u, medium = 0.5u, high = 1.0u, very_high = 1.5u" in prompt
    assert "max = 2.0u" in prompt


FAIR = ("\nFAIR_LINE\nFAIR_SPREAD: Georgia Bulldogs -8.5\nFAIR_TOTAL: 46.5\n"
        "FAIR_WIN_PROB: Georgia Bulldogs 74%\nEND_FAIR_LINE\n")


class TestFairLine:
    def test_fair_line_is_recorded(self, tmp_path):
        result, _ = dive(claude(FAIR + _block() + PASS_BLOCK), tmp_path=tmp_path)
        assert (result.fair_line.home_spread, result.fair_line.total) == (-8.5, 46.5)
        assert result.notes == [] and result.rejected == []

    def test_missing_fair_line_is_noted_but_picks_stand(self, tmp_path):
        result, _ = dive(claude(_block() + PASS_BLOCK), tmp_path=tmp_path)
        assert result.fair_line is None
        assert len(result.picks) == 1
        assert "no FAIR_LINE block" in result.notes[0]

    def test_pick_disagreeing_with_its_fair_line_is_noted_not_rejected(self, tmp_path):
        # Fair line Georgia -12.5 means Auburn's fair spread is +12.5, worse than the +10.5 taken
        text = FAIR.replace("-8.5", "-12.5") + _block()
        result, _ = dive(claude(text), tmp_path=tmp_path)
        assert len(result.picks) == 1
        assert any("worse than the +10.5 it took" in n for n in result.notes)

    def test_prompt_asks_for_the_fair_line_after_the_evidence(self, tmp_path):
        _, mocked = dive(claude(PASS_BLOCK), tmp_path=tmp_path)
        prompt = mocked.call_args.args[0]
        assert "FAIR_LINE" in prompt and "END_FAIR_LINE" in prompt
        assert prompt.index("Evidence first") < prompt.index("Set your own fair line") < prompt.index("Published picks last")


def test_pick_without_a_play_to_price_is_noted_but_kept(tmp_path):
    result, _ = dive(claude(FAIR + _block(play_to=None)), tmp_path=tmp_path)
    assert len(result.picks) == 1 and result.picks[0].play_to_odds is None
    assert result.notes == ["Auburn Tigers at Georgia Bulldogs: Auburn Tigers +10.5 has no PLAY_TO price."]


def test_prompt_asks_for_a_play_to_price_on_picks():
    from src.analysis_prompts import CFB_DEEP_DIVE
    assert "PLAY_TO:" in CFB_DEEP_DIVE and "never better" in CFB_DEEP_DIVE


from tests.test_pick_parser import DEFER_BLOCK


class TestDeferrals:
    def test_tuesday_run_keeps_a_complete_deferral(self, tmp_path):
        result, mocked = dive(claude(FAIR + _block() + DEFER_BLOCK), tmp_path=tmp_path, allow_defer=True, scan_flagged=True)
        assert len(result.deferrals) == 1 and result.deferrals[0]["bet_type"] == "total"
        assert result.deferrals[0]["scan_flagged"] is True
        assert result.passes == [] and len(result.picks) == 1 and result.notes == []
        assert "DEFER:" in mocked.call_args.args[0] and "Deferring a decision to Thursday" in mocked.call_args.args[0]

    def test_other_runs_cannot_defer_and_the_prompt_does_not_offer_it(self, tmp_path):
        result, mocked = dive(claude(FAIR + DEFER_BLOCK), tmp_path=tmp_path)
        assert result.deferrals == []
        assert result.passes[0]["bet_type"] == "total" and "treated as a pass" in result.passes[0]["reason"]
        assert any("deferring isn't possible in this run" in n for n in result.notes)
        assert "DEFER:" not in mocked.call_args.args[0]

    def test_deferral_without_a_pick_if_is_a_pass(self, tmp_path):
        incomplete = DEFER_BLOCK.replace("PICK_IF: If X sits: Under 47.5, play to -115; if he plays, pass\n", "")
        result, _ = dive(claude(FAIR + incomplete), tmp_path=tmp_path, allow_defer=True)
        assert result.deferrals == [] and len(result.passes) == 1
        assert any("didn't say what it was waiting for and what it would bet" in n for n in result.notes)

    def test_followup_only_decides_the_deferred_bet_types(self, tmp_path):
        # Thursday: only the total was deferred; a spread pick is ignored
        text = FAIR + _block() + _block(bet_type="total", selection="Under 47.5", odds="-115", play_to="-120")
        result, _ = dive(claude(text), tmp_path=tmp_path, only_bet_types={"total"})
        assert [p.bet_type for p in result.picks] == ["total"]
        assert any("bet type that wasn't deferred was ignored" in n for n in result.notes)


def test_effort_is_requested_and_recorded_on_picks(tmp_path):
    run = claude(FAIR + _block())
    run.effort, run.claude_code_version = "xhigh", "2.1.288"
    result, mocked = dive(run, tmp_path=tmp_path)
    assert mocked.call_args.kwargs["effort"] == "xhigh"
    assert (result.picks[0].effort_level, result.picks[0].claude_code_version) == ("xhigh", "2.1.288")


def test_the_exact_prompt_is_saved_next_to_the_transcript(tmp_path):
    _, mocked = dive(claude(PASS_BLOCK), tmp_path=tmp_path, prompt="THE FULL PROMPT")
    saved = list(tmp_path.glob("*_auburn_tigers_at_georgia_bulldogs_prompt.md"))
    assert len(saved) == 1 and saved[0].read_text() == "THE FULL PROMPT"
    assert mocked.call_args.args[0] == "THE FULL PROMPT"          # the prompt itself is unchanged
