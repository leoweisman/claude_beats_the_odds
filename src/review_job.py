"""
After-action reviews of graded picks (scheduled Sunday morning).

For every graded pick (win, loss or push) that hasn't been reviewed, a
headless Claude session — the same model and effort as the deep dives —
gets:

  - the pick as logged and the deep dive's full write-up
  - the list of searches and pages that deep dive used
  - the game's context when picked (rankings, SP+, fair line, market)
  - CLV and how the line moved to the close
  - the line path: our New York books' line and the bet's price at each
    checkpoint through the week (never Pinnacle's; the operator's choice,
    October 2026), so the reviewer knows WHEN the market moved
  - what happened, from CollegeFootballData.com: score by quarter, each
    book's opening and closing lines, actual weather, box score, EPA and
    success rates, drives, and the plays that swung win probability

and returns a verdict from a fixed list, with evidence. Rules guard against
hindsight: "missed information" must cite a source published before the
pick, CLV is the anchor, and the result is sized against the fair line.

Reviews go to the `pick_reviews` table and data/reviews/. They are NEVER
given to the deep dives that make future picks.
"""

import json
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional
from zoneinfo import ZoneInfo

from src.analysis_prompts import CFB_REVIEW, CFB_REVIEW_REMINDER
from src.cfbd_client import CFBDClient, CFBDError
from src.claude_runner import DEFAULT_DEEP_DIVE_EFFORT, DEFAULT_MODEL, ClaudeRun, run_claude
from src.config_loader import get_bookmakers
from src.data_models import AnalyzedGame, Pick, PickReview
from src.deep_dive import DEEP_DIVES_DIR
from src.exports import find_game
from src.game_context import fair_line_text, game_heading, market_consensus
from src.game_facts import find_cfbd_game, game_summary, result_surprise
from src.game_log import get_analyzed_games
from src.grading import format_clv_pct
from src.line_path import (PathRow, checkpoint_name, checkpoint_order, get_path, is_rerun_label,
                           load_week_checkpoints, pick_moment)
from src.pick_logger import get_picks
from src.review_log import REVIEWS_DIR, VERDICTS, get_reviews, parse_review, save_review

logger = logging.getLogger(__name__)

EASTERN = ZoneInfo("America/New_York")
BATCH_SIZE = 4
MAX_ANALYSIS_CHARS = 30000


def review_prompt_version() -> str:
    """A tag that changes when the review prompt's wording changes."""
    import hashlib
    return "cfb-review-" + hashlib.sha256(CFB_REVIEW.encode()).hexdigest()[:8]


@dataclass
class ReviewJobReport:
    """What a review run did."""

    nothing_to_do: bool = False
    message: str = ""
    reviews: list[PickReview] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    files: list[Path] = field(default_factory=list)
    cfbd_calls: int = 0


# ---------------------------------------------------------------------------
# Inputs
# ---------------------------------------------------------------------------

def _et(when: Optional[datetime]) -> str:
    if when is None:
        return "unknown"
    local = when.astimezone(EASTERN)
    return f"{local.strftime('%A %b')} {local.day}, {local.strftime('%I:%M %p').lstrip('0')}"


def find_transcript(pick: Pick, deep_dives_dir: Path) -> tuple[Optional[Path], Optional[Path]]:
    """
    The deep dive's saved write-up (.md) and event stream (.jsonl) behind a pick:
    the latest session for that game that started before the pick was logged.
    """
    folder = deep_dives_dir / f"{pick.sport}_week_{pick.week}_{pick.season}"
    slug = re.sub(r"[^a-z0-9]+", "_", f"{pick.away_team} at {pick.home_team}".lower()).strip("_")
    cutoff = pick.timestamp.astimezone(timezone.utc).strftime("%Y%m%d_%H%M%S")
    texts = sorted(p for p in folder.glob(f"*_{slug}.md") if p.name[:15] <= cutoff)
    if not texts:
        return None, None
    text = texts[-1]
    streams = sorted(folder.glob(f"{text.name[:15]}_{slug}_attempt*.jsonl"))
    return text, (streams[-1] if streams else None)


def research_list(stream: Optional[Path]) -> str:
    """The searches and page fetches a deep dive made, in order."""
    if stream is None or not stream.exists():
        return "(no record of the deep dive's research was found)"
    items = []
    for line in stream.read_text().splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if event.get("type") != "assistant":
            continue
        for block in (event.get("message") or {}).get("content") or []:
            if block.get("type") != "tool_use":
                continue
            data = block.get("input") or {}
            if block.get("name") == "WebSearch":
                items.append(f"Search: {data.get('query', '')}")
            elif block.get("name") == "WebFetch":
                items.append(f"Read: {data.get('url', '')}")
            elif block.get("name", "").startswith("mcp__cfbd__"):   # Self-Improving deep dives only
                args = ", ".join(f"{k}={v}" for k, v in data.items())
                items.append(f"CFBD lookup: {block['name'][len('mcp__cfbd__'):]} ({args})")
    return "\n".join(f"{i}. {item}" for i, item in enumerate(items, 1)) or "(no searches or page reads recorded)"


def pick_detail(pick: Pick) -> str:
    play_to = f", play to {pick.play_to_odds:+d}" if pick.play_to_odds is not None else ""
    lines = [
        f"Bet: {pick.selection} ({pick.bet_type}) at {pick.bookmaker or '?'}, {pick.odds:+d}{play_to}; "
        f"{pick.unit_size:g}u at {pick.confidence} confidence",
        "Key factors:",
        *[f"- {factor}" for factor in pick.key_factors],
        "",
        "Reasoning (with the primary risk it named):",
        pick.reasoning or "(none recorded)",
    ]
    if pick.data_sources:
        lines += ["", "Sources it listed: " + ", ".join(pick.data_sources)]
    return "\n".join(lines)


def context_text(pick: Pick, game: Optional[AnalyzedGame]) -> str:
    lines = []
    if game is not None:
        lines.append(f"Game as analyzed: {game_heading(game)}"
                     + (f" ({game.poll} poll dated {game.poll_date[:10]})" if game.poll else ""))
        if game.home_sp_rating is not None or game.away_sp_rating is not None:
            lines.append(f"SP+ ratings: {game.away_team} {game.away_sp_rating}, {game.home_team} {game.home_sp_rating}; "
                         f"SP+-implied spread {game.home_team} {game.sp_implied_home_spread:+g}"
                         if game.sp_implied_home_spread is not None else
                         f"SP+ ratings: {game.away_team} {game.away_sp_rating}, {game.home_team} {game.home_sp_rating}")
        lines.append(f"The deep dive's fair line: {fair_line_text(game)}")
        market = []
        if game.market_home_spread is not None:
            market.append(f"{game.home_team} {game.market_home_spread:+g}")
        if game.market_total is not None:
            market.append(f"total {game.market_total:g}")
        closing = []
        if game.closing_home_spread is not None:
            closing.append(f"{game.home_team} {game.closing_home_spread:+g}")
        if game.closing_total is not None:
            closing.append(f"total {game.closing_total:g}")
        if market:
            lines.append(f"Market when analyzed (median of books): {', '.join(market)}")
        if closing:
            lines.append(f"Market at kickoff (median of books): {', '.join(closing)}")
    if pick.closing_price_at_line is not None or pick.consensus_price_at_line is not None:
        lines.append(f"Closing price for this exact bet: {pick.bookmaker} "
                     f"{pick.closing_price_at_line:+d}" if pick.closing_price_at_line is not None else
                     "Closing price for this exact bet at its own book: not available")
        if pick.consensus_price_at_line is not None:
            lines.append(f"Median closing price across books for this exact bet: {pick.consensus_price_at_line:+.0f}")
    if pick.closing_line is not None and pick.line is not None:
        lines.append(f"This book's main line moved from {pick.line:+g} (when picked) to {pick.closing_line:+g} at the close"
                     if pick.bet_type == "spread" else
                     f"This book's main total moved from {pick.line:g} (when picked) to {pick.closing_line:g} at the close")
    return "\n".join(lines) or "(no context recorded)"


def clv_values(pick: Pick) -> dict[str, str]:
    """
    The three CLV % numbers the review prompt shows. Pinnacle appears only as
    the fair-price EV figure, never its prices or line (they never reach a review).
    """
    return {
        "clv_book": format_clv_pct(pick.clv_pct_same_book),
        "clv_median": format_clv_pct(pick.clv_pct_consensus),
        "clv_pinnacle": "NM" if pick.clv_pct_pinnacle is None else format_clv_pct(pick.clv_pct_pinnacle),
    }


# ---------------------------------------------------------------------------
# The line path, for the reviewer (our books' lines and prices; Pinnacle only as
# the bet's EV against its fair price — its prices and lines are in the same
# files and must never reach a review)
# ---------------------------------------------------------------------------

BENCHMARK_BOOKS = {"pinnacle"}


def _main_line(pick: Pick, game: Optional[dict], books: list[str]) -> str:
    """The median main line of our books for the pick's market, from the pick's side ('n/a' if none)."""
    numbers = market_consensus(game, books) if game else {}
    if pick.bet_type == "total":
        return "n/a" if numbers.get("total") is None else f"{numbers['total']:g}"
    if pick.bet_type == "spread":
        home = numbers.get("home_spread")
        if home is None:
            return "n/a"
        return f"{(home if pick.selection_side == 'home' else -home):+g}"
    price = numbers.get("home_ml" if pick.selection_side == "home" else "away_ml")
    return "n/a" if price is None else f"{price:+.0f}"


def _price(value: Optional[float]) -> str:
    return "n/a" if value is None else f"{value:+.0f}"


def _ev(value: Optional[float]) -> str:
    """The bet's EV against Pinnacle's fair price ('NM' when Pinnacle had no two-sided price at the bet's line)."""
    return "NM" if value is None else format_clv_pct(value)


def line_path_text(pick: Pick, config: dict, rows: dict[str, PathRow],
                   checkpoints: dict[str, Optional[dict]], game: Optional[AnalyzedGame] = None) -> str:
    """
    How the market moved through the week, for one pick: at each checkpoint
    before kickoff, the median main line of our New York books, and the bet's
    price at its exact line at its book and as the median of our books, with
    CLV % against that moment's price, and the bet's EV against Pinnacle's fair
    price at that moment (added Nov 1, 2026, the operator's choice). Pinnacle's
    prices and lines never appear.
    """
    books = [b for b in get_bookmakers(config) if b not in BENCHMARK_BOOKS]
    market = {"spread": f"median spread ({pick.selection.rsplit(' ', 1)[0]})", "total": "median total",
              "moneyline": "median moneyline (this side)"}.get(pick.bet_type, "median line")
    lines = [
        f"| Checkpoint | Time (Eastern) | Main line: {market} | {pick.bookmaker} price at {pick.selection} "
        f"| CLV % at {pick.bookmaker} | Median price at {pick.selection} | CLV % vs median "
        f"| EV vs Pinnacle fair |",
        "|---|---|---|---|---|---|---|---|",
    ]
    moment = pick_moment(pick)
    shown, others = 0, False
    for label, data in sorted(((k, v) for k, v in checkpoints.items() if v is not None),
                              key=lambda kv: checkpoint_order(kv[0], kv[1]["as_of"])):
        name = checkpoint_name(label)
        if pick.commence_time is None or data["as_of"] >= pick.commence_time:
            continue
        if is_rerun_label(label) and label != pick.pull_timing:
            # Taken for another game's (or another arm's) re-run: only a timed checkpoint for this bet (Dec 2, 2026)
            name, others = "Checkpoint" + name[len("Re-run"):], True
        games = {g.get("id"): g for g in data.get("games", [])}
        row = rows.get(label)
        flag = " (pick made)" if label == moment else ""
        lines.append(
            f"| {name}{flag} | {_et(data['as_of'])} | {_main_line(pick, games.get(pick.game_id), books)} "
            f"| {_price(row.price_at_book if row else None)} "
            f"| {format_clv_pct(row.clv_pct_same_book if row else None)} "
            f"| {_price(row.consensus_price if row else None)} "
            f"| {format_clv_pct(row.clv_pct_consensus if row else None)} "
            f"| {_ev(row.clv_pct_pinnacle if row else None)} |")
        shown += 1
    if not shown:
        return "No line-path checkpoints were recorded for this pick."
    close_line = "n/a"
    if game is not None:
        if pick.bet_type == "total" and game.closing_total is not None:
            close_line = f"{game.closing_total:g}"
        elif pick.bet_type == "spread" and game.closing_home_spread is not None:
            close_line = f"{(game.closing_home_spread if pick.selection_side == 'home' else -game.closing_home_spread):+g}"
    # The pick record's closing prices are at the closing main line, which may not be the bet's line,
    # so the close row shows only the CLV % (worked out at the bet's line)
    lines.append(f"| Close | {_et(pick.commence_time)} | {close_line} | — "
                 f"| {format_clv_pct(pick.clv_pct_same_book)} | — | {format_clv_pct(pick.clv_pct_consensus)} "
                 f"| {_ev(pick.clv_pct_pinnacle)} |")
    if others:
        lines += ["", "A row named 'Checkpoint' with a time is an extra pull taken for another game's or another "
                  "test arm's re-run. Nothing was decided on this bet then; it is only one more look at the market."]
    lines += ["", "CLV % at each checkpoint is the bet's price against that moment's price at the same line, "
              "worked out like the closing CLV above. After the pick, positive = the market had moved toward "
              "the bet since it was made. Before the pick, positive = the bet's side cost more then than when "
              "it was bet (the market moved away from it before the pick); negative = a better price had been "
              "available earlier. n/a = no price at the bet's line at that moment. Checkpoints after kickoff "
              "are left out.",
              "",
              "EV vs Pinnacle fair is the bet's price as made against Pinnacle's fair price at that moment, at "
              "the bet's exact line, worked out like the closing Pinnacle number above: its estimated expected "
              "value. At the pick it is the edge the bet had when it was made; from the pick to the close, a "
              "rise means the fair price moved toward the bet and a fall means it moved away. Before the pick, "
              "higher than at the pick = the fair price favored this side more then (it moved away before the "
              "pick). NM = Pinnacle had no two-sided price at the bet's line at that moment (common on Sunday)."]
    return "\n".join(lines)


def week_checkpoints(week: int, season: int) -> dict[str, Optional[dict]]:
    """Every saved checkpoint for a week (re-run checkpoints included), by label."""
    return load_week_checkpoints(week, season, [])


def build_review_prompt(pick: Pick, game: Optional[AnalyzedGame], facts: str, analysis: str, research: str,
                        line_path: str = "No line-path checkpoints were recorded for this pick.") -> str:
    surprise = result_surprise(pick, game)
    score = (f"Final: {pick.away_team} {pick.away_score}, {pick.home_team} {pick.home_score}."
             if pick.home_score is not None else "Final score not recorded.")
    pnl = f"{pick.pnl_units:+.2f}u" if pick.pnl_units is not None else ""
    return CFB_REVIEW.format(
        bet_line=f"{pick.selection} ({pick.bet_type}) at {pick.bookmaker}, {pick.odds:+d}, {pick.unit_size:g}u — "
                 f"{pick.away_team} at {pick.home_team}",
        result_line=f"{(pick.result or 'not graded').upper()} {pnl}. {score}",
        pick_time=_et(pick.timestamp),
        kickoff=_et(pick.commence_time),
        **clv_values(pick),
        surprise_line=surprise["text"],
        pick_detail=pick_detail(pick),
        analysis_text=analysis[:MAX_ANALYSIS_CHARS] if analysis else "(the full write-up wasn't found)",
        research_list=research,
        context=context_text(pick, game),
        week_line_moves=line_path,
        game_facts=facts,
    )


def gather_game_facts(picks: list[Pick], client: CFBDClient) -> tuple[dict[str, tuple[str, Optional[int]]], list[str]]:
    """
    CFBD game facts for each pick's game: {pick_id: (text, cfbd_game_id)}.

    Week-level data (games, lines, weather, team stats) is fetched once per
    week; box score, drives and win probability once per game.
    """
    facts: dict[str, tuple[str, Optional[int]]] = {}
    problems: list[str] = []
    fallback = "Detailed game data wasn't available{why}. Use web search for the box score and recap."
    if not client.available:
        why = " (no CFBD key configured)"
        return {p.pick_id: (fallback.format(why=why), None) for p in picks}, ["No CFBD key: reviews used web search only."]

    by_week: dict[tuple[int, int], list[Pick]] = {}
    for pick in picks:
        by_week.setdefault((pick.season, pick.week), []).append(pick)

    for (season, week), group in by_week.items():
        try:
            games = client.games(season, week)
            if any((g := find_cfbd_game(p.home_team, p.away_team, p.commence_time, games)) and not g.get("completed")
                   for p in group):
                games = client.get("/games", use_cache=False, year=season, week=week, seasonType="regular")
            lines = client.lines(season, week)
            weather = client.weather(season, week)
            stats = client.team_stats(season, week)
        except CFBDError as e:
            problems.append(f"CFBD week {week} data: {e}")
            for pick in group:
                facts[pick.pick_id] = (fallback.format(why=f" ({e})"), None)
            continue

        per_game: dict[int, str] = {}
        for pick in group:
            game = find_cfbd_game(pick.home_team, pick.away_team, pick.commence_time, games)
            if game is None:
                problems.append(f"{pick.away_team} at {pick.home_team}: not found in CFBD's week {week} games")
                facts[pick.pick_id] = (fallback.format(why=" (game not found in CFBD)"), None)
                continue
            gid = game["id"]
            if gid not in per_game:
                extras: dict[str, Any] = {}
                for name, call in (("box", lambda: client.box_advanced(gid)),
                                   ("drives", lambda: client.drives(season, week, game["homeTeam"])),
                                   ("win_probability", lambda: client.win_probability(gid))):
                    try:
                        extras[name] = call()
                    except CFBDError as e:
                        problems.append(f"{game['awayTeam']} at {game['homeTeam']}: {name} unavailable ({e})")
                per_game[gid] = game_summary(game, lines, weather, stats, **extras)
            facts[pick.pick_id] = (per_game[gid], gid)
    return facts, problems


# ---------------------------------------------------------------------------
# The job
# ---------------------------------------------------------------------------

def run_review_job(
    config: dict,
    season: int,
    sport: str = "ncaaf",
    week: int | None = None,
    pick_ids: list[str] | None = None,
    rerun: bool = False,
    model: str = DEFAULT_MODEL,
    claude_path: str = "",
    cfbd: CFBDClient | None = None,
    db_path: Path | None = None,
    reviews_dir: Path | None = None,
    deep_dives_dir: Path | None = None,
    save_dir: Path | None = None,
    runner=run_claude,
) -> ReviewJobReport:
    """
    Review every graded pick that hasn't been reviewed yet.

    Args:
        week / pick_ids: Limit the run to one week or to specific picks.
        rerun: Review picks again even if already reviewed (the earlier
            review is kept; the newest is the one reports use).
        cfbd: CFBD client (default: one using CFBD_API_KEY).
        runner: The headless Claude runner (tests pass a fake).

    Returns:
        ReviewJobReport. If nothing is waiting, no CFBD calls are made and
        no Claude session is started.
    """
    report = ReviewJobReport()
    cfbd = cfbd or CFBDClient()
    reviewed = get_reviews(sport, season, db_path=db_path)
    picks = [
        p for p in get_picks(sport=sport, season=season, week=week, db_path=db_path)
        if p.result is not None
        and (rerun or p.pick_id not in reviewed)
        and (pick_ids is None or p.pick_id in pick_ids)
    ]
    if not picks:
        report.nothing_to_do = True
        report.message = "No graded picks are waiting for a review. No API calls were made."
        return report

    games = get_analyzed_games(sport, season, db_path=db_path)
    facts, report.problems = gather_game_facts(picks, cfbd)
    report.cfbd_calls = cfbd.calls_made
    effort = config.get("analysis", {}).get("review_effort",
                                            config.get("analysis", {}).get("deep_dive_effort", DEFAULT_DEEP_DIVE_EFFORT))
    prompt_version = review_prompt_version()
    dd_dir = deep_dives_dir or DEEP_DIVES_DIR
    paths = get_path(db_path, [p.pick_id for p in picks])
    checkpoints = {wk: week_checkpoints(wk, season) for wk in {p.week for p in picks}}
    out_dir = save_dir or (REVIEWS_DIR / "sessions")

    def review(pick: Pick) -> PickReview:
        game = find_game(pick, games)
        text_path, stream_path = find_transcript(pick, dd_dir)
        analysis = text_path.read_text() if text_path else ""
        fact_text, cfbd_id = facts.get(pick.pick_id, ("(no game data)", None))
        try:
            path_text = line_path_text(pick, config, paths.get(pick.pick_id, {}), checkpoints[pick.week], game)
        except Exception as e:   # the review goes ahead without it
            logger.warning("Line path for pick %s not shown to the review (%s)", pick.pick_id[:8], e)
            path_text = "The line path couldn't be read for this pick."
        prompt = build_review_prompt(pick, game, fact_text, analysis, research_list(stream_path), path_text)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")

        run: ClaudeRun = runner(prompt, model=model, claude_path=claude_path, effort=effort,
                                save_stream_to=out_dir / f"{stamp}_{pick.pick_id[:8]}_review.jsonl")
        fields, problems = parse_review(run.text, pick.result) if run.ok else ({}, [run.error or "the review failed"])
        if problems and run.ok:
            run = runner(prompt + CFB_REVIEW_REMINDER.format(problem="; ".join(problems)), model=model,
                         claude_path=claude_path, effort=effort,
                         save_stream_to=out_dir / f"{stamp}_{pick.pick_id[:8]}_review_retry.jsonl")
            fields, problems = parse_review(run.text, pick.result) if run.ok else ({}, [run.error or "the review failed"])

        surprise = result_surprise(pick, game)
        record = PickReview(
            pick_id=pick.pick_id, sport=pick.sport, season=pick.season, week=pick.week, result=pick.result,
            verdict=fields.get("verdict", "unclear") if not problems else "unclear",
            confidence=fields.get("confidence", "") if not problems else "",
            key_evidence=fields.get("key_evidence", []),
            would_have_changed=fields.get("would_have_changed", ""),
            pre_pick_sources=fields.get("pre_pick_sources", ""),
            summary=fields.get("summary", ""),
            surprise_basis=surprise["basis"], surprise_expected=surprise["expected"],
            surprise_actual=surprise["actual"], surprise_sd=surprise["sd"],
            clv_pct_consensus=pick.clv_pct_consensus,
            flags=[f"Review rejected after a retry: {p}" for p in problems],
            cfbd_game_id=cfbd_id,
            model_version=run.model or model, effort_level=run.effort, claude_code_version=run.claude_code_version,
            prompt_version=prompt_version, research_calls=run.research_calls,
        )
        if not text_path:
            record.flags.append("The deep dive's write-up wasn't found; the review used the pick log only.")
        return record

    with ThreadPoolExecutor(max_workers=BATCH_SIZE) as pool:
        report.reviews = list(pool.map(review, picks))
    for record in report.reviews:
        save_review(record, db_path)

    for wk in sorted({p.week for p in picks}):
        report.files.append(write_week_file(sport, season, wk, db_path, reviews_dir))
    report.message = f"Reviewed {len(report.reviews)} pick(s)."
    return report


# ---------------------------------------------------------------------------
# The readable weekly file
# ---------------------------------------------------------------------------

def write_week_file(sport: str, season: int, week: int, db_path: Path | None = None,
                    reviews_dir: Path | None = None) -> Path:
    """Rewrite data/reviews/{sport}_week_{week}_{season}.md from the database."""
    reviews = get_reviews(sport, season, week, db_path)
    picks = {p.pick_id: p for p in get_picks(sport=sport, season=season, week=week, db_path=db_path)}
    games = get_analyzed_games(sport, season, week, db_path)
    ordered = sorted((r for r in reviews.values() if r.pick_id in picks),
                     key=lambda r: (picks[r.pick_id].commence_time.isoformat() if picks[r.pick_id].commence_time else "",
                                    picks[r.pick_id].home_team))

    counts: dict[str, int] = {}
    for r in ordered:
        counts[r.verdict] = counts.get(r.verdict, 0) + 1
    lines = [
        f"# After-action reviews — {sport.upper()} Week {week}, {season}", "",
        f"{len(ordered)} pick(s) reviewed. Verdicts: "
        + ", ".join(f"{VERDICTS.get(v, v).lower()} ({v}) {n}" for v, n in sorted(counts.items(), key=lambda x: -x[1])),
        "",
        "Each review judges the decision, not the outcome. 'Surprise' compares the result with the deep "
        "dive's fair line (or the closing line where there was none); within 1 SD is ordinary noise.",
    ]
    for r in ordered:
        p = picks[r.pick_id]
        record = find_game(p, games)
        heading = game_heading(record) if record else f"{p.away_team} at {p.home_team}"
        sd = f"{r.surprise_sd:+.1f} SD vs the {r.surprise_basis}" if r.surprise_sd is not None else "n/a"
        lines += [
            "", "---", "",
            f"## {heading} — {p.selection}",
            "",
            f"- **Result:** {p.result.upper() if p.result else '?'} "
            f"({p.pnl_units:+.2f}u) — final {p.away_team} {p.away_score}, {p.home_team} {p.home_score}"
            if p.pnl_units is not None else f"- **Result:** {p.result}",
            f"- **Bet:** {p.selection} ({p.bet_type}) at {p.bookmaker} {p.odds:+d}, {p.unit_size:g}u [{p.confidence}]",
            f"- **CLV:** {format_clv_pct(p.clv_pct_same_book)} at its book / {format_clv_pct(p.clv_pct_consensus)} vs median"
            f" / {clv_values(p)['clv_pinnacle']} vs Pinnacle fair",
            f"- **Surprise:** {sd}",
            f"- **Verdict:** **{r.verdict}** — {VERDICTS.get(r.verdict, '')} (confidence: {r.confidence or 'n/a'})",
            "",
            r.summary or "(no summary)",
            "",
            "**Key evidence**",
            *[f"- {e}" for e in r.key_evidence],
            "",
            f"**What would have changed the decision:** {r.would_have_changed or 'n/a'}",
        ]
        if r.verdict == "missed_information" or (r.pre_pick_sources and r.pre_pick_sources.lower() != "none"):
            lines += ["", f"**Sources from before the pick:** {r.pre_pick_sources}"]
        if r.flags:
            lines += ["", "**Flags:** " + " ".join(r.flags)]
        lines += ["", f"<sub>Reviewed {r.reviewed_at:%Y-%m-%d %H:%M} UTC · {r.model_version} · effort {r.effort_level} · "
                      f"Claude Code {r.claude_code_version} · {r.prompt_version} · {r.research_calls} web lookups</sub>"]

    directory = reviews_dir or REVIEWS_DIR
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{sport}_week_{week}_{season}.md"
    path.write_text("\n".join(lines) + "\n")
    return path
