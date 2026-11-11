"""
Lessons and case cards for the Self-Improving deep dives.

What the deep dives may learn from (agreed with the operator, October 2026):
  - the reviews of the Control's Week 5, 2026 picks (the seed: the lessons
    list and case cards the operator approved), and
  - every review of the Self-Improving arm's OWN earlier picks.
Never the Control's reviews from Week 6 on, and the Control never sees any
of this.

Storage (data/self_improving/lessons/):
  - cards.json: one case card per reviewed pick, written once and then kept
    word for word ({pick_id: {"week", "source", "card"}}). The one exception:
    when a week's reviews are re-run under a new review prompt, the operator
    may retire that week's cards (`retire_cards`), and the next rebuild writes
    them again from the newest reviews. Retired cards are moved to
    cards_retired.json, never deleted. The seed cards are never retired.
  - ncaaf_2026_week_N.json: the lessons list the Week N deep dives see, with
    the card ids in use, how it was built, and a version tag.

The weekly rebuild (Monday noon, after the Sunday and Monday reviews) adds
cards for newly reviewed picks and rewrites the lessons list from all the
cards, with counts, and with how the market closed on every bet the arm
analyzed, picks and passes (so caution is judged by the passes it caused too).
It uses one headless Claude session with no data beyond the cards, reviews and
the arm's own analyzed-game records. If that fails twice, simple cards are made straight
from the reviews and last week's lessons list is kept, with a note.
"""

import hashlib
import json
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from src.arms import SELF_IMPROVING, SI_LESSONS_DIR
from src.claude_runner import DEFAULT_DEEP_DIVE_EFFORT, DEFAULT_MODEL, run_claude
from src.data_models import AnalyzedGame, Pick, PickReview
from src.game_log import get_analyzed_games
from src.grading import format_clv_pct
from src.pick_logger import get_picks
from src.review_log import get_reviews
from src.self_improving.reruns import is_rerun
from src.team_names import match_strength

logger = logging.getLogger(__name__)

SPORT = "ncaaf"
SEED_SOURCE = "control-week-5"     # the operator-approved Week 5 cards
OWN_SOURCE = "self-improving"
PASS_SOURCE = "pass"               # pass cards (src/self_improving/pass_lessons.py), from Nov 10, 2026

CARDS_INTRO = (
    "One card per reviewed pick. \"Verdict\" is the reviewer's judgment of the decision, not the outcome. "
    "CLV % is the pick's price against the closing price at the same line: at its book / median across books / "
    "Pinnacle fair — the last is the bet's estimated expected value against Pinnacle's closing price with its "
    "margin removed (0 = break-even; NM = no Pinnacle price). Week 5 cards show only the first two. "
    "Cards marked PASS are bets you passed on: their value is what a bet on your lean would have been worth at the close."
)
LESSONS_TAIL = (
    "They describe patterns from past picks, both what has gone wrong and what has worked, to check your "
    "reasoning against. They are not rules, and they come from a small sample; no lesson tells you which side "
    "to take in this game."
)


@dataclass
class LessonSet:
    """What one week's deep dives see."""

    week: int
    season: int
    lessons: str            # the full lessons section body (intro + numbered lessons)
    cards: str              # the full case cards section body (intro + cards)
    version: str
    card_ids: list[str] = field(default_factory=list)
    note: str = ""          # e.g. a fallback was used


def _cards_path(directory: Path | None) -> Path:
    return (directory or SI_LESSONS_DIR) / "cards.json"


def _week_path(week: int, season: int, directory: Path | None) -> Path:
    return (directory or SI_LESSONS_DIR) / f"{SPORT}_{season}_week_{week}.json"


def load_cards(directory: Path | None = None) -> dict[str, dict]:
    path = _cards_path(directory)
    return json.loads(path.read_text()) if path.exists() else {}


def save_cards(cards: dict[str, dict], directory: Path | None = None) -> None:
    path = _cards_path(directory)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cards, indent=2))


def retire_cards(week: int, reason: str, directory: Path | None = None) -> list[str]:
    """
    Take a week's own cards out of use so the next rebuild writes them again
    from the newest reviews (after that week's reviews were re-run under a new
    review prompt; only with the operator's OK). The cards are moved to
    cards_retired.json with the time and reason, never deleted. Seed cards
    are refused. Returns the retired pick ids.
    """
    if not reason.strip():
        raise ValueError("A reason is required to retire cards.")
    cards = load_cards(directory)
    ids = [i for i, c in cards.items() if c.get("week") == week]
    if any(cards[i].get("source") == SEED_SOURCE for i in ids):
        raise ValueError(f"Week {week} holds the operator-approved seed cards, which are never retired.")
    if not ids:
        return []
    path = (directory or SI_LESSONS_DIR) / "cards_retired.json"
    retired = json.loads(path.read_text()) if path.exists() else []
    stamp = datetime.now(timezone.utc).isoformat()
    retired += [{"pick_id": i, **cards[i], "retired_at": stamp, "reason": reason.strip()} for i in ids]
    path.write_text(json.dumps(retired, indent=2))      # saved before the cards are removed
    save_cards({i: c for i, c in cards.items() if i not in ids}, directory)
    return ids


def lessons_intro(cards: dict[str, dict], card_ids: list[str]) -> str:
    seed = sum(1 for i in card_ids if cards.get(i, {}).get("source") == SEED_SOURCE)
    passes = sum(1 for i in card_ids if cards.get(i, {}).get("source") == PASS_SOURCE)
    own = len(card_ids) - seed - passes
    if passes:
        return (f"These come from reviews of past picks and passes ({len(card_ids)} so far: {seed} by an earlier "
                f"version of this process, {own} of your own earlier picks, {passes} of your own earlier passes). "
                f"{LESSONS_TAIL}")
    if own == 0:
        where = f"by an earlier version of this process ({seed} picks so far)"
    else:
        where = f"({len(card_ids)} so far: {seed} by an earlier version of this process, {own} of your own earlier picks)"
    return f"These come from reviews of past picks {where}. {LESSONS_TAIL}"


def _version(lessons: str, cards_text: str) -> str:
    return "lessons-" + hashlib.sha256((lessons + cards_text).encode()).hexdigest()[:8]


def compose(week: int, season: int, numbered_lessons: str, cards: dict[str, dict], card_ids: list[str],
            note: str = "") -> LessonSet:
    lessons_text = lessons_intro(cards, card_ids) + "\n\n" + numbered_lessons.strip()
    ordered = sorted(card_ids, key=lambda i: (cards[i].get("week", 0), card_ids.index(i)))
    cards_text = CARDS_INTRO + "\n\n" + "\n\n".join(cards[i]["card"].strip() for i in ordered)
    return LessonSet(week, season, lessons_text, cards_text, _version(lessons_text, cards_text), ordered, note)


def save_week(lesson_set: LessonSet, numbered_lessons: str, method: str, sources: list[str],
              directory: Path | None = None, rebuild_reason: str = "") -> Path:
    path = _week_path(lesson_set.week, lesson_set.season, directory)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "week": lesson_set.week, "season": lesson_set.season, "version": lesson_set.version,
        "built_at": datetime.now(timezone.utc).isoformat(), "method": method,
        "numbered_lessons": numbered_lessons.strip(), "card_ids": lesson_set.card_ids,
        "review_sources": sources, "note": lesson_set.note,
        **({"rebuild_reason": rebuild_reason} if rebuild_reason else {}),
    }, indent=2))
    return path


def load_lessons(week: int, season: int, directory: Path | None = None) -> Optional[LessonSet]:
    """
    The lessons for a week's deep dives. If that week's file is missing (the
    Monday rebuild didn't run), the newest earlier week's is used, with a note.
    """
    directory = directory or SI_LESSONS_DIR
    cards = load_cards(directory)
    for wk in range(week, -1, -1):
        path = _week_path(wk, season, directory)
        if not path.exists():
            continue
        data = json.loads(path.read_text())
        ids = [i for i in data.get("card_ids", []) if i in cards]
        note = data.get("note", "")
        if wk != week:
            note = (note + " " if note else "") + f"No lessons were built for Week {week}; Week {wk}'s are in use."
        lesson_set = compose(week, season, data.get("numbered_lessons", ""), cards, ids, note)
        lesson_set.version = data.get("version", lesson_set.version) if wk == week else lesson_set.version
        return lesson_set
    return None


# ---------------------------------------------------------------------------
# Seeding from the approved Week 5 draft
# ---------------------------------------------------------------------------

def _heading_matches(heading: str, pick: Pick) -> bool:
    """Does a card heading ('### UCF at Houston — UCF +11.5 (Fanatics −110), ...') name this pick?"""
    match = re.search(r"— (.+?) \(", heading.replace("−", "-"))
    if not match:
        return False
    written = match.group(1).strip()
    if pick.bet_type == "total":
        return written.lower() == pick.selection.lower()
    team, _, number = written.rpartition(" ")
    pick_team, _, pick_number = pick.selection.rpartition(" ")
    return number == pick_number and match_strength(team, pick_team) >= 2


def seed_from_draft(draft_path: Path, picks: list[Pick], week: int, season: int,
                    directory: Path | None = None) -> LessonSet:
    """
    Store the operator-approved Week 5 lessons and cards, word for word, as the
    starting point (used once, for Week 6).

    Each card is matched to its pick by the selection in its heading.
    """
    draft = draft_path.read_text()
    lessons_part = draft.split("## Lessons from past reviews", 1)[1].split("## Case cards", 1)[0]
    # Keep only the numbered lessons (the intro paragraph is generated, so it can name the sources)
    start = re.search(r"^\*\*1\.", lessons_part, re.MULTILINE)
    numbered = lessons_part[start.start():].strip().rstrip("-").strip() if start else lessons_part.strip()

    cards_part = draft.split("## Case cards", 1)[1].split("## Notes for you", 1)[0].strip().rstrip("-").strip()
    blocks = re.split(r"(?=^### )", cards_part, flags=re.MULTILINE)
    cards = load_cards(directory)
    card_ids = []
    for block in blocks:
        if not block.startswith("### "):
            continue
        heading = block.split("\n", 1)[0]
        matches = [p for p in picks if _heading_matches(heading, p)]
        if len(matches) != 1:
            raise ValueError(f"Could not match this card to exactly one pick: {heading}")
        pick = matches[0]
        cards[pick.pick_id] = {"week": pick.week, "source": SEED_SOURCE, "card": block.strip()}
        card_ids.append(pick.pick_id)
    save_cards(cards, directory)
    lesson_set = compose(week, season, numbered, cards, card_ids)
    save_week(lesson_set, numbered, "seed (operator-approved Week 5 draft)",
              [f"{SEED_SOURCE}:{i}" for i in card_ids], directory)
    return lesson_set


# ---------------------------------------------------------------------------
# The weekly rebuild
# ---------------------------------------------------------------------------

BUILDER_PROMPT = """\
You maintain the lessons list and case cards that a college football betting analyst reads before \
making picks. They come from after-action reviews of earlier picks. Your output is shown to the \
analyst word for word, so write plainly and precisely.

## Task 1 — write a case card for each NEW reviewed pick and pass below

Use exactly the format of the existing cards. Do not mention the result (win, loss, push) or the \
final score of that pick's game; the verdict and CLV carry the judgment. Never write Pinnacle's \
prices or lines in a card or lesson; use only the Pinnacle fair CLV % given. The analyst never sees \
Pinnacle (it isn't available in New York), so "What would have changed the decision" and every lesson \
must name something the analyst can see or find; if a review says checking Pinnacle or another sharp \
price would have changed it, restate that as what the analyst could see (for example, that the edge \
came only from one low-margin book). Facts about other games \
(for example a team's earlier scores) are fine when the review relies on them. Reasoning: 3-4 \
sentences. Review finding: the review's main point in 2-4 sentences.

A PASS card describes a bet the analyst passed on. Use this format for it (the id is the PASS ID given):

CARD: <pass id>
### <Away> at <Home> — PASS on the <bet type> (leaned <side>, or "no lean")
- **Its reason:** ...
- **Pass verdict:** <verdict> — <plain meaning> (<review confidence> confidence).
- **What held it back:** ...
- **Review finding:** ...
- **What would have changed the decision:** ...
- **Value of the lean (Pinnacle fair):** <at the close, or "no lean">
END_CARD

Format for each new pick card:

CARD: <pick id>
### <Away> at <Home> — <selection> (<book> <odds>), <units>u, <confidence>
- **Key factors:** ...
- **Reasoning:** ...
- **Verdict:** <verdict> — <plain meaning> (<review confidence> confidence).
- **Review finding:** ...
- **What would have changed the decision:** ...
- **CLV %:** <book> / <median> / <Pinnacle fair>
END_CARD

## Task 2 — rewrite the lessons list from ALL the cards (existing and new)

Rewrite the list from scratch, keeping wording from last week's list where it is still right. \
4 to 8 numbered lessons. Each lesson: a bold one-line title, then the count in the form \
"({{n}} of {total})" where {total} is the number of cards, then 2-5 sentences naming the cards it \
comes from by game. Lessons are patterns to check reasoning against, not rules. Keep the list balanced: at least two lessons describe what the picks with closing-line support did \
well, as patterns worth repeating, held to the same standard of counts and named cards as the cautions. \
A cautionary lesson names the cases where the same setup worked as well as where it failed, with counts \
both ways, so it never reads as one-sided when the record is mixed. When the examples behind a lesson, \
or the list as a whole, lean heavily to one side of the total (mostly unders or mostly overs), say so, \
with the count each way and how each side has done against the close, so a run of picks on one side \
is never read as evidence that side is better. Judge price quality by the Pinnacle \
fair CLV % on the cards; the analyst cannot see Pinnacle, so never tell them to treat any book or \
exchange they can see as the fair price. Never tell the analyst which side to take. Merge lessons that \
say the same thing; drop one that no card supports any more.

Passes are evidence too, and they are most of what the analyst decides. The last section below shows \
what a bet on each earlier pass's lean would have been worth at the close against Pinnacle's fair price, \
next to the picks' own closing value, and what the pass reviews found (each pass's verdict and what held \
it back). Judge passes by that value, not by direction: the close moving toward the analysis's number \
is not by itself evidence that a pass cost value, because half a point often doesn't cover the price. \
Any lesson that recommends caution (passing, shrinking toward the market, waiting for news) must give \
the pass numbers next to the picks' (value at the close, and the pass-review verdicts with counts), and \
any lesson about passes must be balanced the same way as the others: where passing was right, and where \
it left value. A habit becomes advice only when \
the record supports it: the picks or passes that followed it closed better than those that didn't, \
with counts both ways. If the record doesn't show that, describe it as a habit that hasn't yet shown \
an effect. Never set a number for how far to blend toward the market, nor any other fixed weight, cut \
or threshold beyond the sizing ladder the analyst already has; the analyst chooses the blend for each \
game, so describe what past analyses did, not a standard to follow.

Format:

LESSONS
**1. Title.** ({{n}} of {total})
Text...

**2. ...**
END_LESSONS

## Last week's lessons list

{previous_lessons}

## Existing case cards

{existing_cards}

## New reviewed picks and passes (write a card for each)

{new_material}

## How the passes did, and what their reviews found

{market_outcomes}
"""

VERDICT_MEANINGS = {
    "variance": "sound bet", "bad_beat": "sound bet, outcome decided by a fluke",
    "lucky_break": "questionable bet, outcome decided by a fluke", "news_after_pick": "news after the pick",
    "missed_information": "missed information", "misjudged": "had the information, weighed it wrongly",
    "poor_number": "reasonable read, poor number", "unclear": "the review could not reach a verdict",
}


def _pinnacle(pick: Pick) -> str:
    """Pinnacle fair CLV % (the bet's estimated EV; never Pinnacle's prices or line)."""
    return "NM" if pick.clv_pct_pinnacle is None else format_clv_pct(pick.clv_pct_pinnacle)


def review_material(pick: Pick, review: PickReview) -> str:
    """What the builder gets for one new reviewed pick."""
    return "\n".join([
        f"PICK ID: {pick.pick_id}",
        f"Game: {pick.away_team} at {pick.home_team} (Week {pick.week})",
        f"Pick: {pick.selection} ({pick.bet_type}) at {pick.bookmaker} {pick.odds:+d}, {pick.unit_size}u, {pick.confidence}",
        "Key factors: " + " | ".join(pick.key_factors or []),
        f"Reasoning: {pick.reasoning}",
        f"Verdict: {review.verdict} ({review.confidence} confidence)",
        "Key evidence: " + " | ".join(review.key_evidence or []),
        f"What would have changed the decision: {review.would_have_changed}",
        f"Review summary: {review.summary}",
        f"CLV % (book / median / Pinnacle fair): {format_clv_pct(pick.clv_pct_same_book)} / "
        f"{format_clv_pct(pick.clv_pct_consensus)} / {_pinnacle(pick)}",
    ])


def mechanical_card(pick: Pick, review: PickReview) -> str:
    """A plain card made straight from the review (fallback when the builder fails)."""
    sentences = re.split(r"(?<=[.!?])\s+", (pick.reasoning or "").strip())
    return "\n".join([
        f"### {pick.away_team} at {pick.home_team} — {pick.selection} ({pick.bookmaker} {pick.odds:+d}), "
        f"{pick.unit_size:g}u, {pick.confidence}",
        "- **Key factors:** " + "; ".join(pick.key_factors or []),
        "- **Reasoning:** " + " ".join(sentences[:4]),
        f"- **Verdict:** {review.verdict} — {VERDICT_MEANINGS.get(review.verdict, review.verdict)} "
        f"({review.confidence or 'unknown'} confidence).",
        "- **Review finding:** " + "; ".join(review.key_evidence or [review.summary]),
        f"- **What would have changed the decision:** {review.would_have_changed or 'Nothing'}",
        f"- **CLV %:** {format_clv_pct(pick.clv_pct_same_book)} / {format_clv_pct(pick.clv_pct_consensus)} / "
        f"{_pinnacle(pick)}",
    ])


def parse_builder_output(text: str, new_ids: list[str], total: int) -> tuple[dict[str, str], str, list[str]]:
    """Read CARD and LESSONS blocks. Returns (cards by id, numbered lessons, problems)."""
    problems = []
    cards = {}
    for match in re.finditer(r"^CARD:\s*(\S+)\s*$(.*?)^END_CARD\s*$", text, re.MULTILINE | re.DOTALL):
        cards[match.group(1)] = match.group(2).strip()
    missing = [i for i in new_ids if i not in cards or not cards[i].startswith("### ")]
    if missing:
        problems.append(f"no card for {len(missing)} new pick(s): {', '.join(m[:8] for m in missing)}")
    lessons_match = re.search(r"^LESSONS\s*$(.*?)^END_LESSONS\s*$", text, re.MULTILINE | re.DOTALL)
    lessons = lessons_match.group(1).strip() if lessons_match else ""
    if not lessons:
        problems.append("no LESSONS block")
    else:
        # Only each lesson's own count, right after its bold title; the text may quote other "(n of m)" figures,
        # e.g. from the pass section (the first Nov 10, 2026 rebuild was rejected for that)
        counts = re.findall(r"^\*\*\d+\..*?\*\*\s*\((\d+) of (\d+)\)", lessons, re.MULTILINE)
        if not counts:
            problems.append("the lessons have no counts")
        elif any(int(of) != total or int(n) > total for n, of in counts):
            problems.append(f"lesson counts must be out of {total}")
    return {i: c for i, c in cards.items() if i in new_ids}, lessons, problems


# ---------------------------------------------------------------------------
# How the market closed on every analyzed bet (picks and passes)
# ---------------------------------------------------------------------------

BET_FIELDS = {   # bet type: (market, fair, close, decision) columns of games_analyzed
    "spread": ("market_home_spread", "fair_home_spread", "closing_home_spread", "spread_decision"),
    "total": ("market_total", "fair_total", "closing_total", "total_decision"),
}


@dataclass
class BetOutcome:
    """One decided bet: where the market was, the fair line, and where it closed (in points)."""

    game: AnalyzedGame
    bet_type: str
    decision: str            # "pick" or "pass"
    market: float
    fair: float
    close: float

    @property
    def toward_fair(self) -> Optional[float]:
        """Points the close moved toward the fair line (negative: away); None if fair = market."""
        gap = self.fair - self.market
        if gap == 0:
            return None
        return (self.close - self.market) * (1 if gap > 0 else -1)


def decided_bets(week: int, season: int, db_path: Path | None = None) -> list[BetOutcome]:
    """
    Every spread and total the deep dives picked or passed before `week`, with a
    fair line and a close. A bet deferred on Tuesday counts with its Thursday
    decision. Moneylines are left out: their close is a price, not a line.
    """
    games: dict[str, dict[str, AnalyzedGame]] = {}
    for game in get_analyzed_games(sport=SPORT, season=season, db_path=db_path):
        if game.week < week:
            games.setdefault(game.game_id, {})[game.pull_timing] = game
    bets = []
    for by_timing in games.values():
        if "standard" not in by_timing:
            continue
        for bet_type, (market_f, fair_f, close_f, decision_f) in BET_FIELDS.items():
            game = by_timing["standard"]
            if getattr(game, decision_f) == "defer" and "followup" in by_timing:
                game = by_timing["followup"]
            elif getattr(game, decision_f) == "defer":
                # From Week 10, 2026: the re-run that decided it (a re-run may have moved it once)
                for timing in sorted(t for t in by_timing if is_rerun(t)):
                    if (getattr(by_timing[timing], decision_f) or "").split(":")[0].strip() in ("pick", "pass"):
                        game = by_timing[timing]
                        break
            decision = getattr(game, decision_f).split(":")[0].strip()
            values = [getattr(game, f) for f in (market_f, fair_f, close_f)]
            if decision in ("pick", "pass") and None not in values:
                bets.append(BetOutcome(game, bet_type, decision, *values))
    return sorted(bets, key=lambda b: (b.game.week, b.game.commence_time, b.game.home_team, b.bet_type))


def _summary_line(label: str, bets: list[BetOutcome]) -> str:
    moved = [b.toward_fair for b in bets if b.toward_fair is not None]
    same = len(bets) - len(moved)
    if not moved:
        return f"- {label}: {len(bets)}, all with the fair line the same as the market."
    toward, away = sum(1 for m in moved if m > 0), sum(1 for m in moved if m < 0)
    return (f"- {label}: {len(bets)}. Of the {len(moved)} where the fair line differed from the market, the close "
            f"moved toward it in {toward}, away from it in {away} and not at all in {len(moved) - toward - away} "
            f"(on average {sum(moved) / len(moved):+.2f} points toward it); {same} had the fair line the same as "
            "the market.")


def _bet_line(b: BetOutcome) -> str:
    g = b.game
    what = "picked" if b.decision == "pick" else "passed"
    if b.bet_type == "spread":
        numbers = f"market {g.home_team} {b.market:+g}, fair {b.fair:+g}, close {b.close:+g}"
    else:
        numbers = f"market {b.market:g}, fair {b.fair:g}, close {b.close:g}"
    move = b.toward_fair
    if move is None:
        verdict = "fair line the same as the market"
    elif move == 0:
        verdict = "the close didn't move"
    else:
        verdict = f"moved {abs(move):g} {'toward' if move > 0 else 'away from'} the fair line"
        if move > abs(b.fair - b.market):
            verdict += ", past it"
    return f"- Week {g.week}, {g.away_team} at {g.home_team}, {b.bet_type} ({what}): {numbers} — {verdict}"


def market_outcomes(week: int, season: int, db_path: Path | None = None) -> str:
    """
    The builder's section on how the market closed on every analyzed bet, so
    passes count as evidence alongside the reviewed picks. Uses only the
    market, the deep dive's own fair line and the close (the median of our
    books, never Pinnacle) from the arm's own analyzed-game records.
    """
    bets = decided_bets(week, season, db_path)
    if not bets:
        return "No analyzed games with a fair line and a close yet."
    lines = [
        "Lines are from the median of the analyst's own books: the market when the game was analyzed, the "
        "analysis's fair line (after blending toward the market) and the close. Spreads are the home team's. "
        "Moneylines are not included.",
        "",
    ]
    for bet_type in BET_FIELDS:
        for decision, label in (("pick", "picks"), ("pass", "passes")):
            lines.append(_summary_line(f"{bet_type.capitalize()} {label}",
                                       [b for b in bets if b.bet_type == bet_type and b.decision == decision]))
    for side, label in ((-1, "below"), (1, "above")):
        group = [b for b in bets if b.bet_type == "total" and (b.fair - b.market) * side > 0]
        if group:
            lines.append(_summary_line(f"Totals with the fair total {label} the market (picks and passes)", group))
    lines += ["", "Every bet:"] + [_bet_line(b) for b in bets]
    return "\n".join(lines)


@dataclass
class RebuildReport:
    week: int
    new_cards: int = 0
    method: str = ""
    message: str = ""
    path: Optional[Path] = None
    problems: list[str] = field(default_factory=list)


def rebuild_lessons(
    week: int, season: int, model: str = DEFAULT_MODEL, effort: str = DEFAULT_DEEP_DIVE_EFFORT,
    claude_path: str = "", db_path: Path | None = None, directory: Path | None = None,
    save_dir: Path | None = None, rebuild_reason: str = "",
) -> RebuildReport:
    """
    Build the lessons for Week `week`'s deep dives from the seed cards plus every
    review of the Self-Improving arm's own picks from earlier weeks, and how the
    market closed on every bet the arm analyzed (picks and passes).

    Reads reviews and analyzed games from the Self-Improving database ONLY
    (never the Control's).

    rebuild_reason: rebuild the week's lessons list again even when there are no
    new reviews (the operator's OK only, e.g. after the builder's rules
    changed). The week's existing file is moved to lessons/superseded/, and is
    left untouched if the rebuild fails.
    """
    db_path = db_path or SELF_IMPROVING.db_path
    report = RebuildReport(week=week)
    existing = _week_path(week, season, directory)
    if existing.exists() and json.loads(existing.read_text()).get("method", "").startswith("seed"):
        report.method = "kept"
        report.message = f"Week {week} uses the operator-approved seed lessons; they are not rebuilt."
        report.path = existing
        return report
    cards = load_cards(directory)
    previous = load_lessons(week - 1, season, directory)
    if previous is None:
        report.message = "No earlier lessons exist (the Week 6 seed is missing), so nothing was built."
        report.problems.append(report.message)
        return report

    reviews = {pid: r for pid, r in get_reviews(SPORT, season, db_path=db_path).items() if r.week < week}
    picks = {p.pick_id: p for p in get_picks(sport=SPORT, season=season, db_path=db_path)}
    own_ids = [pid for pid in sorted(reviews, key=lambda i: (reviews[i].week, i)) if pid in picks]
    new_ids = [pid for pid in own_ids if pid not in cards]
    card_ids = [i for i in previous.card_ids if i in cards] + [i for i in own_ids if i in cards and i not in previous.card_ids]
    previous_numbered = re.sub(r"^These come from reviews.*?\n\n", "", previous.lessons, count=1, flags=re.DOTALL)
    sources = [f"{SEED_SOURCE}:{i}" if cards.get(i, {}).get("source") == SEED_SOURCE else f"{OWN_SOURCE}:{i}" for i in card_ids]

    if not new_ids and not rebuild_reason.strip() and existing.exists():
        # Already built for this week (e.g. by hand before the scheduled Monday run) and nothing new
        # was reviewed since: keep it, rather than replacing it with last week's list carried over
        report.method = "kept"
        report.message = (f"Week {week} lessons were already built "
                          f"({json.loads(existing.read_text()).get('method', 'unknown')}) and nothing new was "
                          "reviewed since, so they were kept.")
        report.path = existing
        return report
    if not new_ids and not rebuild_reason.strip():
        lesson_set = compose(week, season, previous_numbered, cards, card_ids)
        report.path = save_week(lesson_set, previous_numbered, "carried over (no new reviews)", sources, directory)
        report.method, report.message = "carried over", "No new reviews: last week's lessons and cards carried over."
        return report

    # Pass cards (from Nov 10, 2026): chosen by fixed rules, written by the builder like the pick cards
    from src.self_improving.pass_lessons import (mechanical_pass_card, pass_findings, pass_material,
                                                 select_pass_cards)
    games = {g.game_id: f"{g.away_team} at {g.home_team}" for g in get_analyzed_games(SPORT, season, db_path=db_path)}
    pass_rows = {r["pass_id"]: r for r in select_pass_cards(cards, week, season, db_path)}
    new_pass_ids = list(pass_rows)
    total = len(card_ids) + len(new_ids) + len(new_pass_ids)
    material = ([review_material(picks[i], reviews[i]) for i in new_ids]
                + [pass_material(pass_rows[i], games.get(pass_rows[i]["game_id"], "")) for i in new_pass_ids])
    prompt = BUILDER_PROMPT.format(
        total=total,
        previous_lessons=previous_numbered,
        existing_cards="\n\n".join(cards[i]["card"] for i in card_ids),
        new_material="\n\n".join(material) or "None: every reviewed pick and pass already has a card.",
        market_outcomes=pass_findings(week, season, db_path),
    )
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    folder = save_dir or ((directory or SI_LESSONS_DIR) / "sessions")
    new_cards: dict[str, str] = {}
    numbered = ""
    problems: list[str] = []
    for attempt in (1, 2):
        text = prompt if attempt == 1 else prompt + (
            f"\n\nIMPORTANT: your previous answer could not be used: {'; '.join(problems)}. "
            "Give the full answer again in exactly the required format.")
        run = run_claude(text, model=model, max_turns=4, timeout_minutes=30, claude_path=claude_path,
                         save_stream_to=folder / f"{stamp}_week_{week}_attempt{attempt}.jsonl", effort=effort)
        if not run.ok:
            problems = [f"the session failed ({run.error})"]
            continue
        new_cards, numbered, problems = parse_builder_output(run.text, new_ids + new_pass_ids, total)
        if problems and run.all_text != run.text:
            # The answer hit the output limit and was continued in a second
            # message (Week 9, 2026 rebuild): read it whole
            new_cards, numbered, problems = parse_builder_output(run.all_text, new_ids + new_pass_ids, total)
        if not problems:
            break

    if problems and rebuild_reason.strip():
        report.problems = problems
        report.method = "failed"
        report.message = (f"The Week {week} rebuild failed ({'; '.join(problems)}); the existing lessons "
                          "and cards were left as they were.")
        return report
    if problems:
        report.problems = problems
        for i in new_ids:
            cards[i] = {"week": picks[i].week, "source": OWN_SOURCE, "card": mechanical_card(picks[i], reviews[i])}
        for i in new_pass_ids:
            cards[i] = {"week": pass_rows[i]["week"], "source": PASS_SOURCE,
                        "card": mechanical_pass_card(pass_rows[i], games.get(pass_rows[i]["game_id"], ""))}
        numbered = previous_numbered
        note = (f"The lessons rebuild for Week {week} failed ({'; '.join(problems)}), so last week's lessons "
                f"list was kept and the {len(new_ids)} new card(s) were made straight from the reviews.")
        report.method = "fallback"
    else:
        for i in new_ids:
            cards[i] = {"week": picks[i].week, "source": OWN_SOURCE, "card": new_cards[i]}
        for i in new_pass_ids:
            cards[i] = {"week": pass_rows[i]["week"], "source": PASS_SOURCE, "card": new_cards[i]}
        note = ""
        report.method = "rebuilt"
    save_cards(cards, directory)
    all_ids = card_ids + new_ids + new_pass_ids
    sources += [f"{OWN_SOURCE}:{i}" for i in new_ids] + [f"{PASS_SOURCE}:{i}" for i in new_pass_ids]
    lesson_set = compose(week, season, numbered, cards, all_ids, note)
    if rebuild_reason.strip() and existing.exists():
        old_version = json.loads(existing.read_text()).get("version", "unknown")
        superseded = existing.parent / "superseded" / f"{existing.stem}_{old_version}.json"
        superseded.parent.mkdir(parents=True, exist_ok=True)
        existing.rename(superseded)
        report.method = "rebuilt again"
    report.path = save_week(lesson_set, numbered, report.method, sources, directory,
                            rebuild_reason=rebuild_reason.strip())
    report.new_cards = len(new_ids) + len(new_pass_ids)
    report.message = (f"Week {week} lessons {report.method}: {len(new_ids)} new card(s)"
                      + (f" and {len(new_pass_ids)} pass card(s)" if new_pass_ids else "") + f", {len(all_ids)} in total."
                      + (f" {note}" if note else ""))
    return report
