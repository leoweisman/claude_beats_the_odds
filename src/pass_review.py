"""
Pass reviews — after-action reviews of the Self-Improving arm's passes (the operator's design, Nov 3, 2026)

Picks have been reviewed since Week 5; passes, about 45 a week against 4-5
picks, never were, so the arm learned only from its picks. A pass review
covers one GAME: every bet type the deep dive passed on in that game, in one
headless session with the whole write-up (including any pick it made in
that game, for context). Each pass gets its own verdict from a list made for
passes, and the reviewer's reading of what really held the analysis back.

What the reviewer is given for each pass comes from the pass outcomes
(src/pass_outcomes.py): the lean, the stand-in bet on it at the best New York
price at the decision, its EV against Pinnacle's fair price at each
line-path checkpoint and at the close, its CLV against the median close, and
the lean side's result (context only). The same hindsight rules as the pick
reviews apply, and the analysis never sees Pinnacle (Option A), so advice
must name something it could see. The pick reviewer is unchanged.

Stored in the arm's `pass_reviews` table (newest per pass counts; earlier
reviews are kept) and in data/self_improving/reviews/{sport}_week_{week}_{season}_passes.md.
"""

import hashlib
import json
import logging
import re
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

from src.arms import SELF_IMPROVING
from src.cfbd_client import CFBDClient
from src.claude_runner import DEFAULT_DEEP_DIVE_EFFORT, DEFAULT_MODEL, ClaudeRun, run_claude
from src.data_models import AnalyzedGame, Pick
from src.game_context import fair_line_text, game_heading
from src.grading import format_clv_pct
from src.line_path import PathRow, load_week_checkpoints
from src.pass_outcomes import PassBet, get_outcomes, get_pass_path, pass_bets
from src.review_job import _et, gather_game_facts, line_path_text, research_list

logger = logging.getLogger(__name__)

SPORT = "ncaaf"
BATCH_SIZE = 4
MAX_ANALYSIS_CHARS = 30000
TABLE = "pass_reviews"

PASS_VERDICTS = {
    "right_pass": "No edge worth betting at the price; the close agrees",
    "sound_caution": "The risk that held it back is what the market then priced",
    "missed_value": "A sound read was held back by a reasoning mistake",
    "late_news": "The lean gained value from news published after the decision",
    "market_came_to_lean": "With no news, the market moved to the analysis's lean: the read was right",
    "missed_information": "Knowable information was missed that would have made it a bet",
    "unclear": "No valid review could be had",
}
HELD_BACK = ("number matched the market", "blend toward the market", "uncertainty (injury, weather, quarterback)",
             "a lesson or case card", "edge only from one book's price or margin", "waiting for news",
             "same view already bet in this game", "other")

CFB_PASS_REVIEW = """\
You are reviewing the PASSES a college football betting analysis made on one game, AFTER the game, \
to learn whether the decisions not to bet were sound. This is an after-action review of the \
decisions, not a second chance to make them. Passes are most of what the analysis decides, and \
until now only its picks were reviewed, so its lessons have come from its picks alone.

**The game:** {game_line}
**Decided:** {decision_time} (Eastern). **Kickoff:** {kickoff}.

## How the analysis decides

It forms its own number, blends it toward the market with a weight it chooses, turns the result \
into a win chance and an expected value (EV) at the best price on offer, and bets by a fixed \
ladder: EV under 1% is a pass; 1% to 4% is a 0.25-unit lean; bigger edges are bigger bets. So a \
pass means the EV it stated was under 1%, or its number matched the market.

## Rules — read these first

1. **Judge the decision, not the outcome.** A pass on a side that then won wasn't wrong for that \
reason, and a pass on a side that lost wasn't right for that reason.
2. **Only what was knowable at the decision counts as "missed".** You may call information missed \
only if you can cite a source published BEFORE {decision_time} Eastern that the analysis didn't \
use or misread. **The analysis never sees Pinnacle.** Pinnacle isn't available in New York, so by \
design the deep dives are shown only our New York books' odds and their movement, never \
Pinnacle's prices, lines or fair price. The Pinnacle figures below are for you, after the game. So \
missed information, WOULD_HAVE_CHANGED and any advice must name something the analysis could see \
or find (its odds table, its line movement, its data pack, public news), never a check against \
Pinnacle or another price it wasn't shown.
3. **Closing line value is your anchor.** For each pass with a lean, the code has priced a stand-in \
bet: one unit on the side the analysis leaned, at the best New York price at the decision. Its \
value against Pinnacle's fair price is shown at the decision, at each checkpoint, and at the \
close. Pinnacle's two prices at that line are turned into probabilities that sum to 100%; the \
value is the bet's decimal odds x that fair probability - 1, its estimated expected value \
(0 = break-even). That rests on an assumption, that Pinnacle's close is the fair price; it is well \
supported but not a fact, and any single close can be off. Judge whether the pass was right by \
that value at the close and how it got there, not by points alone: half a point of movement \
toward the lean often doesn't cover the price, so a lean the market moved toward can still have \
been a correct pass.
4. **A pass can be wrong only if a bet was there to be made.** missed_value needs the stand-in to \
have closed with real value AND a reason, visible to the analysis at the time, why its own read \
deserved more weight than it gave it. If the value came from news published after the decision \
that it couldn't have known, that is late_news, not a mistake. If the market moved to the lean with \
no news behind it, that is market_came_to_lean: the analysis's read was right and the pass left \
value, whether or not what held it back was a mistake; say what held it back and whether that was \
reasonable. If both played a part, choose the one that moved the price more.
6. **Was a known release the deciding news?** Say whether a release the analysis knew was due \
when it decided (an availability report on its published schedule, a coach's scheduled \
announcement, an updated forecast) decided where the market went. That shows whether waiting for \
it, by deferring with a chosen re-run time, could have captured the value.
5. **Don't build a story from the box score.** The result explains the game, not whether the \
decision was wrong.

## The deep-dive write-up (its full analysis of this game)

{analysis_text}

### What the deep dive researched, in order

{research_list}

## Context at the time of the decision

{context}

## The passes to review

{passes}

## What happened (CollegeFootballData.com)

{game_facts}

## Your task

For EACH pass listed above, work out what really held the analysis back (from the write-up, not \
just its one-line reason), whether that was sound, and what, knowable and visible to it at the \
time, would have changed the decision. You may search the web for recaps and for WHEN news broke \
(note publication dates and times). Then give one block per pass, last, in this structure:

---
PASS_REVIEW
BET_TYPE: spread | total | moneyline
VERDICT: right_pass | sound_caution | missed_value | market_came_to_lean | late_news | missed_information
CONFIDENCE: low | medium | high
HELD_BACK_BY: number matched the market | blend toward the market | uncertainty (injury, weather, quarterback) | a lesson or case card | edge only from one book's price or margin | waiting for news | same view already bet in this game | other
HELD_BACK_DETAIL: [one sentence: the specific reason, naming the lesson or card if one was used]
KEY_EVIDENCE:
- [2-4 bullets: the specific facts behind the verdict]
WOULD_HAVE_CHANGED: [one sentence: what, knowable and visible to the analysis, would have made it a bet — or "Nothing"]
PRE_DECISION_SOURCES: [for missed_information only: each source with its publication date and time, before the decision — otherwise "none"]
RELEASE_DECIDED: yes | no  [yes only if a release the analysis knew was due when it decided (an availability report on its published schedule, a scheduled announcement, a forecast update) is what moved the market after the decision; no if nothing moved, the move had no news behind it, or the news wasn't a scheduled release]
RELEASE: [if yes: what it was and when it came out — otherwise "none"]
SUMMARY: [2-3 plain-English sentences]
---

What each verdict means:
- **right_pass**: there was no edge worth betting at the price; the close shows no value the \
analysis should have taken (or the lean was too small to cover the price).
- **sound_caution**: the specific risk that held it back (the report it waited for, the move it \
suspected, the uncertainty it named) is what the market then priced, against the lean.
- **missed_value**: the stand-in closed with real value, and what held the analysis back was a \
reasoning mistake it could have avoided with what it had: blending away a sound read, applying a \
lesson that didn't fit, waiting for certainty it didn't need.
- **market_came_to_lean**: with no news behind it, the market moved to the analysis's lean after \
the decision and the stand-in closed with value: the read was right and the pass left value. \
HELD_BACK_DETAIL says what kept it from being a bet; use missed_value instead only if that was a \
clear reasoning mistake.
- **late_news**: the lean gained value from news published after the decision that couldn't be \
known then (if it was a release the analysis knew was due, answer RELEASE_DECIDED yes).
- **missed_information**: something knowable before the decision, that would have produced a \
lean or a bet, wasn't found or was misread. Requires PRE_DECISION_SOURCES.
"""

PASS_REVIEW_REMINDER = """

IMPORTANT: your previous answer could not be accepted: {problem}. Give the review again, ending \
with exactly one PASS_REVIEW block for each pass listed ({bet_types}), in the required structure."""


def pass_review_prompt_version() -> str:
    """A tag that changes when the pass-review prompt's wording changes."""
    return "cfb-pass-review-" + hashlib.sha256(CFB_PASS_REVIEW.encode()).hexdigest()[:8]


# ---------------------------------------------------------------------------
# Inputs
# ---------------------------------------------------------------------------

def pass_reasons(week: int, season: int, picks_dir: Path) -> dict[tuple[str, str], str]:
    """The one-line reason logged for each passed bet, by (game_id, bet_type); the latest session wins."""
    path = picks_dir / f"{SPORT}_week_{week}_{season}_sessions.json"
    out: dict[tuple[str, str], str] = {}
    if not path.exists():
        return out
    for session in sorted(json.loads(path.read_text()).get("sessions", []), key=lambda s: s.get("logged_at", "")):
        for p in session.get("passes", []):
            out[(p.get("game_id"), p.get("bet_type"))] = p.get("reason", "")
    return out


def _value(v: Optional[float]) -> str:
    return "NM (Pinnacle had no two-sided price at this line)" if v is None else format_clv_pct(v)


def pass_section(bet: PassBet, outcome: Optional[dict], reason: str, path_text: str) -> str:
    """What the reviewer is told about one pass."""
    lines = [f"### {bet.bet_type.capitalize()}" + (" (deferred first, then passed)" if bet.deferred else ""),
             f"Its one-line reason: \"{reason or '(not recorded)'}\""]
    if bet.stated:
        lines.append("Its stated lean: " + "; ".join(f"{k.replace('_', ' ')} {v}" for k, v in bet.stated.items()))
    if bet.lean == "none":
        lines.append("Its fair line matched the market: no lean, so there is no stand-in bet. Judge whether "
                     "something it could see should have given it a lean.")
        return "\n".join(lines)
    if bet.pick is None:
        lines.append(f"It leaned {bet.side}, but no stand-in bet could be priced ({bet.note or 'no price'}).")
        return "\n".join(lines)
    unit = "points" if bet.bet_type != "moneyline" else "percentage points of win chance"
    by = f"by {bet.lean_size:g} {unit}" if bet.lean_size is not None else f"(its stated lean; {bet.note.split('(')[-1].rstrip(')')})"
    lines.append(f"It leaned {bet.side} {by}. Stand-in bet: {bet.pick.selection} at "
                 f"{bet.pick.bookmaker} {bet.pick.odds:+d} (the best New York price at the decision).")
    if outcome:
        result = (outcome.get("result") or "not graded")
        pnl = f" ({outcome['pnl_units']:+.2f}u at 1 unit)" if outcome.get("pnl_units") is not None else ""
        lines.append(f"Value against Pinnacle's fair price: at the decision {_value(outcome.get('ev_at_decision'))}; "
                     f"at the close {_value(outcome.get('clv_pct_pinnacle'))}. CLV against the median close: "
                     f"{format_clv_pct(outcome.get('clv_pct_consensus'))}. The lean side's result: {result}{pnl} "
                     "(context only).")
    lines += ["", "How the price moved through the week:", path_text.replace("(pick made)", "(decided)")]
    return "\n".join(lines)


def context_lines(record: AnalyzedGame) -> str:
    lines = [f"Game as analyzed: {game_heading(record)}"
             + (f" ({record.poll} poll dated {record.poll_date[:10]})" if record.poll else "")]
    if record.sp_implied_home_spread is not None:
        lines.append(f"SP+-implied spread: {record.home_team} {record.sp_implied_home_spread:+g}")
    lines.append(f"The deep dive's fair line: {fair_line_text(record)}")
    market = [f"{record.home_team} {record.market_home_spread:+g}" if record.market_home_spread is not None else "",
              f"total {record.market_total:g}" if record.market_total is not None else ""]
    close = [f"{record.home_team} {record.closing_home_spread:+g}" if record.closing_home_spread is not None else "",
             f"total {record.closing_total:g}" if record.closing_total is not None else ""]
    if any(market):
        lines.append("Market when analyzed (median of books): " + ", ".join(m for m in market if m))
    if any(close):
        lines.append("Market at kickoff (median of books): " + ", ".join(c for c in close if c))
    return "\n".join(lines)


def find_write_up(record: AnalyzedGame, deep_dives_dir: Path) -> tuple[Optional[Path], Optional[Path]]:
    """The deep dive's write-up and event stream for the run that decided these passes (its latest session
    that started before the decision was recorded)."""
    folder = deep_dives_dir / f"{SPORT}_week_{record.week}_{record.season}"
    slug = re.sub(r"[^a-z0-9]+", "_", f"{record.away_team} at {record.home_team}".lower()).strip("_")
    cutoff = (record.analyzed_at + timedelta(minutes=5)).astimezone(timezone.utc).strftime("%Y%m%d_%H%M%S")
    texts = sorted(p for p in folder.glob(f"*_{slug}.md") if p.name[:15] <= cutoff)
    if not texts:
        return None, None
    text = texts[-1]
    streams = sorted(folder.glob(f"{text.name[:15]}_{slug}_attempt*.jsonl"))
    return text, (streams[-1] if streams else None)


# ---------------------------------------------------------------------------
# Parsing and storage
# ---------------------------------------------------------------------------

def parse_pass_reviews(text: str, bet_types: list[str]) -> tuple[dict[str, dict], list[str]]:
    """Read every PASS_REVIEW block. Returns ({bet_type: fields}, problems)."""
    blocks = re.findall(r"^\s*PASS_REVIEW\s*$(.*?)(?=^\s*---\s*$|^\s*PASS_REVIEW\s*$|\Z)", text or "",
                        flags=re.MULTILINE | re.DOTALL)
    out: dict[str, dict] = {}
    problems: list[str] = []
    for body in blocks:
        def field(name: str, multiline: bool = False) -> str:
            if multiline:
                m = re.search(rf"^\s*{name}:\s*(.*?)(?=^\s*[A-Z_]+:|\Z)", body, flags=re.MULTILINE | re.DOTALL)
            else:
                m = re.search(rf"^\s*{name}:\s*(.+?)\s*$", body, flags=re.MULTILINE)
            return m.group(1).strip().strip("*").strip() if m else ""
        bet_type = field("BET_TYPE").lower().strip("[]")
        verdict = field("VERDICT").lower().replace(" ", "_").strip("[]")
        evidence = [ln.strip().lstrip("-•* ").strip() for ln in field("KEY_EVIDENCE", True).splitlines()
                    if ln.strip().lstrip("-•* ")]
        fields = {"verdict": verdict, "confidence": field("CONFIDENCE").lower().strip("[]"),
                  "held_back_by": field("HELD_BACK_BY").lower().strip("[]"),
                  "held_back_detail": field("HELD_BACK_DETAIL", True), "key_evidence": evidence,
                  "would_have_changed": field("WOULD_HAVE_CHANGED", True),
                  "pre_decision_sources": field("PRE_DECISION_SOURCES", True), "summary": field("SUMMARY", True),
                  "release_decided": field("RELEASE_DECIDED").lower().strip("[]").split()[0] if field("RELEASE_DECIDED") else "",
                  "known_release": field("RELEASE", True)}
        if bet_type not in bet_types:
            problems.append(f"a PASS_REVIEW block is for '{bet_type or 'no bet type'}', which wasn't one of the passes")
            continue
        if fields["held_back_by"] not in HELD_BACK:     # kept to the listed reasons, so the lessons' counts add up
            fields["held_back_detail"] = (f"({fields['held_back_by']}) " if fields["held_back_by"] else "") \
                + fields["held_back_detail"]
            fields["held_back_by"] = "other"
        if verdict not in PASS_VERDICTS or verdict == "unclear":
            problems.append(f"{bet_type}: VERDICT '{verdict or 'missing'}' is not one of the listed verdicts")
        if fields["confidence"] not in ("low", "medium", "high"):
            problems.append(f"{bet_type}: CONFIDENCE must be low, medium or high")
        if verdict == "missed_information" and fields["pre_decision_sources"].lower() in ("", "none"):
            problems.append(f"{bet_type}: missed_information needs PRE_DECISION_SOURCES")
        if fields["release_decided"] not in ("yes", "no"):
            problems.append(f"{bet_type}: RELEASE_DECIDED must be yes or no")
        if not fields["summary"]:
            problems.append(f"{bet_type}: SUMMARY is missing")
        out[bet_type] = fields
    for bet_type in bet_types:
        if bet_type not in out:
            problems.append(f"no PASS_REVIEW block for the {bet_type}")
    return out, problems


CREATE = f"""
CREATE TABLE IF NOT EXISTS {TABLE} (
    review_id INTEGER PRIMARY KEY AUTOINCREMENT, pass_id TEXT, game_id TEXT, season INTEGER, week INTEGER,
    bet_type TEXT, verdict TEXT, confidence TEXT, held_back_by TEXT, held_back_detail TEXT, key_evidence TEXT,
    would_have_changed TEXT, pre_decision_sources TEXT, release_decided TEXT, known_release TEXT, summary TEXT, flags TEXT,
    prompt_version TEXT,
    model_version TEXT, effort_level TEXT, claude_code_version TEXT, research_calls INTEGER, reviewed_at TEXT
)"""


def _connect(db_path: Path | None) -> sqlite3.Connection:
    path = db_path or SELF_IMPROVING.db_path
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute(CREATE)
    columns = {r["name"] for r in conn.execute(f"PRAGMA table_info({TABLE})")}
    for name in ("known_release", "release_decided"):                      # added Nov 4-5, 2026
        if name not in columns:
            conn.execute(f"ALTER TABLE {TABLE} ADD COLUMN {name} TEXT")
    return conn


def save_pass_review(row: dict, db_path: Path | None = None) -> None:
    """Add a pass review (earlier reviews of the same pass are kept)."""
    values = {**row, "key_evidence": json.dumps(row.get("key_evidence", [])), "flags": json.dumps(row.get("flags", []))}
    with _connect(db_path) as conn:
        conn.execute(f"INSERT INTO {TABLE} ({', '.join(values)}) VALUES ({', '.join('?' * len(values))})",
                     list(values.values()))


def get_pass_reviews(season: int, week: Optional[int] = None, db_path: Path | None = None) -> dict[str, dict]:
    """The newest review of each pass, by pass_id."""
    with _connect(db_path) as conn:
        query, params = f"SELECT * FROM {TABLE} WHERE season = ?", [season]
        if week is not None:
            query += " AND week = ?"
            params.append(week)
        out = {}
        for r in conn.execute(query + " ORDER BY reviewed_at, review_id", params):
            d = dict(r)
            d["key_evidence"], d["flags"] = json.loads(d["key_evidence"] or "[]"), json.loads(d["flags"] or "[]")
            out[d["pass_id"]] = d
        return out


# ---------------------------------------------------------------------------
# The job
# ---------------------------------------------------------------------------

@dataclass
class PassReviewReport:
    nothing_to_do: bool = False
    message: str = ""
    reviews: list[dict] = field(default_factory=list)
    games: int = 0
    problems: list[str] = field(default_factory=list)
    files: list[Path] = field(default_factory=list)


def run_pass_review_job(config: dict, season: int, weeks: list[int], rerun: bool = False, model: str = DEFAULT_MODEL,
                        pass_ids: Optional[set[str]] = None,
                        claude_path: str = "", cfbd: CFBDClient | None = None, db_path: Path | None = None,
                        deep_dives_dir: Path | None = None, picks_dir: Path | None = None,
                        reviews_dir: Path | None = None, save_dir: Path | None = None,
                        line_path_dir: Path | None = None, runner=run_claude) -> PassReviewReport:
    """
    Review every measured pass of the given weeks that hasn't been reviewed yet
    (or all of them with `rerun`), one session per game. A pass is ready once
    the results job has measured it (its row in pass_outcomes).
    `pass_ids` limits the run to the games holding those passes.
    """
    report = PassReviewReport()
    db_path = db_path or SELF_IMPROVING.db_path
    deep_dives_dir = deep_dives_dir or SELF_IMPROVING.deep_dives_dir
    picks_dir = picks_dir or SELF_IMPROVING.picks_dir
    reviews_dir = reviews_dir or SELF_IMPROVING.reviews_dir
    out_dir = save_dir or (reviews_dir / "sessions")
    cfbd = cfbd or CFBDClient()
    effort = config.get("analysis", {}).get("review_effort",
                                            config.get("analysis", {}).get("deep_dive_effort", DEFAULT_DEEP_DIVE_EFFORT))
    version = pass_review_prompt_version()
    # a review that came back unclear is tried again on the next run (Nov 24, 2026)
    reviewed = {k: r for k, r in get_pass_reviews(season, db_path=db_path).items() if r['verdict'] != 'unclear'}
    paths = get_pass_path(db_path)

    by_game: dict[tuple[int, str, str], list[PassBet]] = {}
    outcomes: dict[str, dict] = {}
    checkpoints: dict[int, dict] = {}
    reasons: dict[int, dict] = {}
    for week in weeks:
        outcomes.update({o["pass_id"]: o for o in get_outcomes(season, week, db_path)})
        checkpoints[week] = load_week_checkpoints(week, season, [db_path], line_path_dir)
        reasons[week] = pass_reasons(week, season, picks_dir)
        for bet in pass_bets(week, season, config, db_path, line_path_dir, deep_dives_dir):
            if bet.pass_id not in outcomes or (bet.pass_id in reviewed and not rerun):
                continue
            by_game.setdefault((week, bet.record.game_id, bet.record.pull_timing), []).append(bet)
    if pass_ids is not None:        # only games holding one of these passes (all of that game's passes are reviewed)
        by_game = {k: v for k, v in by_game.items() if any(b.pass_id in pass_ids for b in v)}
    if not by_game:
        report.nothing_to_do = True
        report.message = "No measured passes are waiting for a review."
        return report

    # CFBD game facts, once per game (a stand-in pick per game carries the game's details)
    reps = {key: next((b.pick for b in bets if b.pick is not None), None) for key, bets in by_game.items()}
    from src.line_path import _as_pick
    for key, bets in by_game.items():
        if reps[key] is None:
            r = bets[0].record
            reps[key] = _as_pick(r, "moneyline", r.home_team, None, "none", -110).model_copy(
                update={"pick_id": f"game:{r.game_id}", "timestamp": r.analyzed_at})
    facts, report.problems = gather_game_facts([p for p in reps.values()], cfbd)

    def review(key) -> list[dict]:
        week, game_id, _ = key
        bets = sorted(by_game[key], key=lambda b: list(("spread", "total", "moneyline")).index(b.bet_type))
        record = bets[0].record
        text_path, stream_path = find_write_up(record, deep_dives_dir)
        analysis = text_path.read_text() if text_path else ""
        sections = []
        for bet in bets:
            rows = {label: PathRow(**{k: v for k, v in r.items() if k in PathRow.__dataclass_fields__})
                    for label, r in paths.get(bet.pass_id, {}).items()}
            for row in rows.values():
                if isinstance(row.as_of, str):
                    row.as_of = datetime.fromisoformat(row.as_of)
            outcome = outcomes.get(bet.pass_id) or {}
            stand_in = bet.pick.model_copy(update={"clv_pct_consensus": outcome.get("clv_pct_consensus"),
                                                   "clv_pct_pinnacle": outcome.get("clv_pct_pinnacle")}) if bet.pick else None
            path_text = line_path_text(stand_in, config, rows, checkpoints[week], record) if stand_in else ""
            sections.append(pass_section(bet, outcomes.get(bet.pass_id), reasons[week].get((game_id, bet.bet_type), ""),
                                         path_text))
        prompt = CFB_PASS_REVIEW.format(
            game_line=game_heading(record), decision_time=_et(record.analyzed_at), kickoff=_et(record.commence_time),
            analysis_text=analysis[:MAX_ANALYSIS_CHARS] if analysis else "(the full write-up wasn't found)",
            research_list=research_list(stream_path), context=context_lines(record),
            passes="\n\n".join(sections), game_facts=facts.get(reps[key].pick_id, ("(no game data)", None))[0])
        bet_types = [b.bet_type for b in bets]
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        run: ClaudeRun = runner(prompt, model=model, claude_path=claude_path, effort=effort,
                                save_stream_to=out_dir / f"{stamp}_{game_id[:8]}_pass_review.jsonl")
        fields, problems = parse_pass_reviews(run.text, bet_types) if run.ok else ({}, [run.error or "the review failed"])
        if problems and run.ok:
            run = runner(prompt + PASS_REVIEW_REMINDER.format(problem="; ".join(problems), bet_types=", ".join(bet_types)),
                         model=model, claude_path=claude_path, effort=effort,
                         save_stream_to=out_dir / f"{stamp}_{game_id[:8]}_pass_review_retry.jsonl")
            fields, problems = parse_pass_reviews(run.text, bet_types) if run.ok else ({}, [run.error or "the review failed"])
        now = datetime.now(timezone.utc).isoformat()
        rows = []
        for bet in bets:
            f = fields.get(bet.bet_type, {})
            bad = [p for p in problems if p.startswith(bet.bet_type) or "PASS_REVIEW block for the " + bet.bet_type in p
                   or not run.ok]
            rows.append(dict(
                pass_id=bet.pass_id, game_id=game_id, season=season, week=week, bet_type=bet.bet_type,
                verdict="unclear" if bad else f.get("verdict", "unclear"), confidence="" if bad else f.get("confidence", ""),
                held_back_by=f.get("held_back_by", ""), held_back_detail=f.get("held_back_detail", ""),
                key_evidence=f.get("key_evidence", []), would_have_changed=f.get("would_have_changed", ""),
                pre_decision_sources=f.get("pre_decision_sources", ""), release_decided=f.get("release_decided", ""),
                known_release=f.get("known_release", ""),
                summary=f.get("summary", ""),
                flags=[f"Review rejected after a retry: {p}" for p in bad] + ([] if text_path else
                      ["The deep dive's write-up wasn't found; the review used the records only."]),
                prompt_version=version, model_version=run.model or model, effort_level=run.effort,
                claude_code_version=run.claude_code_version, research_calls=run.research_calls, reviewed_at=now))
        return rows

    with ThreadPoolExecutor(max_workers=BATCH_SIZE) as pool:
        for rows in pool.map(review, list(by_game)):
            for row in rows:
                save_pass_review(row, db_path)
                report.reviews.append(row)
    report.games = len(by_game)
    for week in sorted({k[0] for k in by_game}):
        report.files.append(write_pass_week_file(season, week, db_path, reviews_dir))
    report.message = f"Reviewed {len(report.reviews)} pass(es) in {report.games} game(s)."
    return report


def write_pass_week_file(season: int, week: int, db_path: Path | None = None, reviews_dir: Path | None = None) -> Path:
    """Rewrite data/self_improving/reviews/ncaaf_week_{week}_{season}_passes.md from the database."""
    reviews_dir = reviews_dir or SELF_IMPROVING.reviews_dir
    reviews = get_pass_reviews(season, week, db_path)
    outcomes = {o["pass_id"]: o for o in get_outcomes(season, week, db_path)}
    from src.game_log import get_analyzed_games
    names = {g.game_id: f"{g.away_team} at {g.home_team}" for g in get_analyzed_games(SPORT, season, week, db_path)}
    counts: dict[str, int] = {}
    for r in reviews.values():
        counts[r["verdict"]] = counts.get(r["verdict"], 0) + 1
    lines = [f"# Pass reviews — Week {week}, {season}", "",
             f"{len(reviews)} pass(es): " + ", ".join(f"{n} {v.replace('_', ' ')}" for v, n in
                                                      sorted(counts.items(), key=lambda x: -x[1])), ""]
    for pid, r in sorted(reviews.items(), key=lambda kv: kv[0]):
        o = outcomes.get(pid, {})
        size = f"{o['lean_size']:g}" if o.get("lean_size") is not None else "stated lean"
        lean = (f"leaned {o.get('side')} ({size}); stand-in {o.get('book')} {o.get('odds'):+d}; value "
                f"at decision {format_clv_pct(o.get('ev_at_decision'))}, at close {format_clv_pct(o.get('clv_pct_pinnacle'))}"
                if o.get("lean") == "lean" and o.get("odds") is not None else "no lean")
        lines += [f"## {names.get(r['game_id'], r['game_id'])} — {r['bet_type']} ({lean})", "",
                  f"**{r['verdict']}** ({r['confidence']}) — held back by: {r['held_back_by']}. {r['held_back_detail']}", "",
                  r["summary"], "", *[f"- {e}" for e in r["key_evidence"]], "",
                  f"What would have changed it: {r['would_have_changed']}", ""]
    path = reviews_dir / f"{SPORT}_week_{week}_{season}_passes.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines))
    return path
