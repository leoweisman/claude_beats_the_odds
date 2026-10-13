"""
Deep dives on single games, run by headless Claude.

One function, run_deep_dive(), takes ONE game and returns its picks,
passes, and anything that was rejected. The scheduled weekly job calls
it for each flagged game; scripts/deep_dive_run.py calls it for games
you name on the command line. Nothing here writes to the picks log —
the caller decides whether to log (the weekly job logs automatically;
interactive runs ask first).

Every deep dive judges its game on its own: it is not told about other
games, other picks, or what the scan flagged.

Checks applied to every deep dive:
  - Claude must finish normally (no timeout, turn limit, or sign-in failure).
  - It must have done web research. A deep dive with zero searches and
    zero page fetches is retried once, then discarded and flagged.
  - Picks are checked against the odds snapshot (see pick_parser).
  - Picks may only be on the game that was asked about.
  - The game must not have kicked off by the time the analysis is done.

The deep dive also states its own fair line (spread, total, win chance).
A missing or inconsistent fair line, or a pick that disagrees with it, is
noted for the picks email but never blocks a pick.
"""

import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional
from zoneinfo import ZoneInfo

from src.analysis_prompts import build_cfb_deep_dive_prompt
from src.claude_runner import (
    DEFAULT_DEEP_DIVE_EFFORT,
    DEFAULT_MAX_TURNS,
    DEFAULT_MODEL,
    DEFAULT_TIMEOUT_MINUTES,
    ClaudeRun,
    run_claude,
)
from src.config_loader import PROJECT_ROOT
from src.data_models import Pick
from src.game_filter import find_rank
from src.odds_formatter import format_odds_table
from src.pick_parser import FairLine, fair_line_conflicts, parse_analysis, parse_fair_line
from src.ratings import Ratings, ratings_note_for_game

logger = logging.getLogger(__name__)

# Raw output of each deep dive is kept here as a record
DEEP_DIVES_DIR = PROJECT_ROOT / "data" / "deep_dives"

EASTERN = ZoneInfo("America/New_York")

# Added to the prompt when a deep dive came back with no web research
RESEARCH_REMINDER = (
    "\nIMPORTANT: Your previous attempt at this analysis made no web searches. "
    "You MUST search the web for current injuries and availability, the weather "
    "forecast, and line movement before forming a view. Do not answer from memory.\n"
)


@dataclass
class DeepDiveResult:
    """Everything that came out of one game's deep dive."""

    game: dict[str, Any]
    run: ClaudeRun
    picks: list[Pick] = field(default_factory=list)
    passes: list[dict] = field(default_factory=list)
    # One message per problem: a failed run, no research, or a rejected pick
    rejected: list[str] = field(default_factory=list)
    attempts: int = 1
    # Whether the weekly scan flagged this game (None if there was no scan)
    scan_flagged: Optional[bool] = None
    # The deep dive's own fair line (None if it gave none or the run failed)
    fair_line: Optional[FairLine] = None
    # Fair-line problems for the email (missing, unreadable, or a pick that disagrees with it)
    notes: list[str] = field(default_factory=list)
    # Decisions put off to the Thursday follow-up (Tuesday run only)
    deferrals: list[dict] = field(default_factory=list)

    @property
    def label(self) -> str:
        return game_label(self.game)

    @property
    def research_summary(self) -> str:
        """e.g. '9 searches, 12 page fetches, 22 turns'."""
        return (
            f"{self.run.searches} searches, {self.run.fetches} page fetches, "
            f"{self.run.num_turns} turns"
        )


def game_label(game: dict[str, Any]) -> str:
    """'Auburn Tigers at Tennessee Volunteers'."""
    return f"{game.get('away_team', '?')} at {game.get('home_team', '?')}"


def kickoff_time(game: dict[str, Any]) -> Optional[datetime]:
    """A game's scheduled start as a timezone-aware datetime (None if unreadable)."""
    try:
        return datetime.fromisoformat(game.get("commence_time", "").replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return None


def format_kickoff(game: dict[str, Any]) -> str:
    """Format a game's start time in Eastern time, e.g. 'Sat Oct 03, 3:30 PM ET'."""
    kickoff = kickoff_time(game)
    if kickoff is None:
        return "time unknown"
    local = kickoff.astimezone(EASTERN)
    return f"{local.strftime('%a %b %d')}, {local.strftime('%I:%M %p').lstrip('0')} ET"


def build_prompt(
    game: dict[str, Any],
    week: int,
    season: int,
    rankings: list[Any] | None = None,
    ratings: Ratings | None = None,
    extra_note: str = "",
    allow_defer: bool = False,
) -> str:
    """Build the full deep-dive prompt for one game."""
    home, away = game.get("home_team", ""), game.get("away_team", "")
    notes = []
    if ratings is not None:
        ratings_note = ratings_note_for_game(ratings, home, away)
        if ratings_note:
            notes.append(ratings_note)
    if extra_note:
        notes.append(extra_note)

    return build_cfb_deep_dive_prompt(
        away_team=away,
        home_team=home,
        week=week,
        season=season,
        kickoff=format_kickoff(game),
        odds_table=format_odds_table(game),
        away_rank=find_rank(away, rankings or []) or "",
        home_rank=find_rank(home, rankings or []) or "",
        extra_note="\n\n".join(notes),
        allow_defer=allow_defer,
    )


def run_deep_dive(
    game: dict[str, Any],
    week: int,
    season: int,
    sport: str = "ncaaf",
    rankings: list[Any] | None = None,
    ratings: Ratings | None = None,
    extra_note: str = "",
    pull_timing: str = "standard",
    model: str = DEFAULT_MODEL,
    max_turns: int = DEFAULT_MAX_TURNS,
    timeout_minutes: int = DEFAULT_TIMEOUT_MINUTES,
    claude_path: str = "",
    save_dir: Path | None = None,
    now: datetime | None = None,
    scan_flagged: Optional[bool] = None,
    allow_defer: bool = False,
    only_bet_types: set[str] | None = None,
    effort: str = DEFAULT_DEEP_DIVE_EFFORT,
    prompt: str | None = None,
    mcp_config: dict | None = None,
) -> DeepDiveResult:
    """
    Run a deep dive on one game and return its checked picks and passes.

    Never raises for an ordinary failure; problems are reported in the
    result's `rejected` list so they can be shown in the picks email.

    Args:
        game: The game's dict from the odds snapshot.
        week: Week number.
        season: Season year.
        sport: Sport alias.
        rankings: Ranked team entries (for the ranking labels in the prompt).
        ratings: SP+ ratings, or None to run without them.
        extra_note: Extra text for the end of the prompt (optional). Nothing
            about other games or other picks belongs here: each deep dive
            judges its own game independently.
        pull_timing: 'standard' for the weekly run, 'on_demand' for one-off runs.
        model: Claude model ID.
        max_turns: Turn cap for the headless run.
        timeout_minutes: Time limit for the headless run.
        claude_path: Explicit path to the `claude` program (optional).
        save_dir: Folder for the raw output. Defaults to data/deep_dives/.
        now: Current time (tests pass a fixed value).
        scan_flagged: Whether the weekly scan flagged this game (None if
            there was no scan). Recorded on every pick and pass as a label.
            It is NOT shown to Claude, so the deep dive is not influenced by it.
        allow_defer: True only in the Tuesday run: the deep dive may defer a
            bet type to Thursday (a deferral missing its reason or its
            PICK_IF is treated as a pass). Elsewhere a deferral is a pass.
        only_bet_types: In the Thursday follow-up, the bet types that were
            deferred; decisions on any other bet type are dropped.
        effort: Claude effort level for the session (default xhigh). It and
            the Claude Code version are recorded on every pick.
        prompt: Self-Improving arm only: its own full prompt, used instead of
            the Control prompt built here (rankings, ratings, extra_note and
            allow_defer are then already part of it).
        mcp_config: Self-Improving arm only: the CFBD lookup tool to attach.

    Returns:
        DeepDiveResult.
    """
    label = game_label(game)
    prompt = prompt or build_prompt(game, week, season, rankings, ratings, extra_note, allow_defer)
    directory = save_dir or (DEEP_DIVES_DIR / f"{sport}_week_{week}_{season}")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    slug = re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_")

    def attempt(number: int, text: str) -> ClaudeRun:
        return run_claude(
            text,
            model=model,
            max_turns=max_turns,
            timeout_minutes=timeout_minutes,
            claude_path=claude_path,
            save_stream_to=directory / f"{stamp}_{slug}_attempt{number}.jsonl",
            effort=effort,
            mcp_config=mcp_config,
        )

    # Keep the exact prompt the deep dive was given (for prompt-size tracking: scripts/token_usage.py)
    try:
        directory.mkdir(parents=True, exist_ok=True)
        (directory / f"{stamp}_{slug}_prompt.md").write_text(prompt)
    except OSError as e:
        logger.warning("Could not save the prompt text: %s", e)

    logger.info("Deep dive: %s", label)
    run = attempt(1, prompt)
    result = DeepDiveResult(game=game, run=run, scan_flagged=scan_flagged)

    # A deep dive with no web research gets one more try with a firm reminder
    if run.ok and run.research_calls == 0:
        logger.warning("Deep dive on %s did no web research — retrying once.", label)
        run = attempt(2, prompt + RESEARCH_REMINDER)
        result.run, result.attempts = run, 2

    if not run.ok:
        result.rejected.append(f"{label}: deep dive failed — {run.error}. No picks from this game.")
        return result

    if run.research_calls == 0:
        result.rejected.append(
            f"{label}: deep dive did NO web research (0 searches, 0 page fetches) in "
            f"{result.attempts} attempts, so its picks were discarded."
        )
        return result

    # Keep the readable analysis next to the raw stream
    try:
        (directory / f"{stamp}_{slug}.md").write_text(run.text)
    except OSError as e:
        logger.warning("Could not save the analysis text: %s", e)

    # Only this game is offered to the parser, so a pick on any other game is rejected
    parsed = parse_analysis(
        run.text,
        sport=sport,
        week=week,
        season=season,
        games=[game],
        pull_timing=pull_timing,
        model_version=run.model or model,
    )
    # Deferrals: only in the Tuesday run, and only complete ones
    for item in parsed.deferrals:
        bet = item.get("bet_type", "") or "bet"
        if not allow_defer:
            problem = "deferring isn't possible in this run"
        elif not item.get("reason") or not item.get("pick_if"):
            problem = "the deferral didn't say what it was waiting for and what it would bet"
        else:
            result.deferrals.append(item)
            continue
        result.notes.append(f"{label} ({bet}): {problem}, so it was treated as a pass.")
        parsed.passes.append({"game": item.get("game", label), "bet_type": item.get("bet_type", ""),
                              "game_id": item.get("game_id", game.get("id", "")),
                              "reason": f"Deferred ({item.get('reason') or 'no reason given'}), treated as a pass: {problem}."})

    # Thursday follow-up: only the deferred bet types are decided again
    if only_bet_types is not None:
        for kind, items in (("pick", parsed.picks), ("pass", parsed.passes)):
            dropped = [i for i in items if (i.bet_type if kind == "pick" else str(i.get("bet_type", "")).lower()) not in only_bet_types]
            for item in dropped:
                bet = item.bet_type if kind == "pick" else item.get("bet_type", "")
                result.notes.append(f"{label} ({bet}): a {kind} on a bet type that wasn't deferred was ignored (decided on Tuesday).")
                items.remove(item)

    for pick in parsed.picks:
        pick.scan_flagged = scan_flagged
        pick.effort_level = run.effort
        pick.claude_code_version = run.claude_code_version or None
    for item in parsed.passes + result.deferrals:
        item["scan_flagged"] = scan_flagged
    result.passes = parsed.passes
    result.rejected.extend(parsed.errors)

    # The fair line: recorded for every game; problems are noted, never fatal
    result.fair_line = parse_fair_line(run.text, game.get("home_team", ""), game.get("away_team", ""))
    if result.fair_line is None:
        result.notes.append(f"{label}: no FAIR_LINE block, so no fair line was recorded.")
    else:
        result.notes += [f"{label}: fair line — {problem}." for problem in result.fair_line.problems]
        result.notes += [f"{label}: {conflict}." for conflict in fair_line_conflicts(result.fair_line, parsed.picks)]
    result.notes += [
        f"{label}: {pick.selection} has no PLAY_TO price." for pick in parsed.picks if pick.play_to_odds is None
    ]

    if not parsed.picks and not parsed.passes and not parsed.errors and not result.deferrals:
        result.rejected.append(
            f"{label}: the analysis contained no pick or pass blocks in the required format."
        )

    # No picks against a game that has already started
    kickoff = kickoff_time(game)
    if kickoff is not None and kickoff <= (now or datetime.now(timezone.utc)):
        for pick in parsed.picks:
            result.rejected.append(
                f"{label} ({pick.bet_type}): {pick.selection} rejected — the game kicked off "
                f"before the analysis finished."
            )
    else:
        result.picks = parsed.picks

    return result
