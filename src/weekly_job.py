"""
The automated weekly job.

Runs the whole college football workflow with nobody at the keyboard:

  1. Refresh the rankings (ESPN) and the SP+ ratings table.
  2. Pull odds; keep this week's ranked-team games that have NOT kicked off.
  3. Check every ranked team against ESPN's schedule (game in odds / bye /
     missing from odds).
  4. Scan: one headless Claude run looks across all in-scope games and
     flags the ones worth a deep dive.
  5. Deep dives: one headless Claude run per flagged game, one at a time,
     each checked for web research and against the odds snapshot.
  6. Log the picks (no confirmation — this is the unattended job), record
     passes, rejections and run notes, and send the picks email.

The scripts/weekly_job.py wrapper handles sign-in, dry runs, and the
error email if anything here fails.
"""

import logging
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from src.analysis_prompts import build_cfb_scan_prompt
from src.claude_runner import DEFAULT_MODEL, run_claude
from src.data_models import Pick
from src.deep_dive import (
    DEEP_DIVES_DIR,
    DeepDiveResult,
    exposure_note,
    format_kickoff,
    game_label,
    kickoff_time,
    run_deep_dive,
)
from src.game_filter import EASTERN, filter_by_window, filter_games, find_rank, load_rankings
from src.odds_client import OddsClient
from src.odds_formatter import format_odds_table
from src.pick_logger import get_picks, log_picks, log_session
from src.pick_parser import find_game
from src.rankings import update_rankings
from src.ratings import Ratings, load_ratings
from src.schedule_check import run_schedule_check, schedule_section

logger = logging.getLogger(__name__)

SPORT = "ncaaf"

# The scan looks at every in-scope game, so it gets more turns than a deep dive
SCAN_MAX_TURNS = 80


class WeeklyJobError(Exception):
    """The weekly job can't continue. The message is safe to email."""


@dataclass
class WeeklyReport:
    """What a weekly run did."""

    week: int
    season: int
    games_in_scope: int = 0
    flagged: list[str] = field(default_factory=list)       # game labels chosen for deep dives
    picks: list[Pick] = field(default_factory=list)        # picks produced this run
    logged: list[Pick] = field(default_factory=list)       # picks actually logged
    passes: list[dict] = field(default_factory=list)
    rejected: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)         # short notes for the top of the email
    sections: list[tuple[str, list[str]]] = field(default_factory=list)
    total_turns: int = 0
    total_cost_usd: float = 0.0
    snapshot_path: str = ""


def current_week(config: dict, now: datetime | None = None) -> int:
    """
    Work out the college football week number for the coming Saturday.

    Week 0 is the week whose Saturday is `season.week_0_start` in config.

    Args:
        config: Loaded config dict.
        now: Current time (tests pass a fixed value).

    Returns:
        The week number (0 or more).

    Raises:
        WeeklyJobError: If the config date is missing or unreadable.
    """
    now = now or datetime.now(timezone.utc)
    raw = str(config.get("season", {}).get("week_0_start", ""))
    try:
        week_zero = date.fromisoformat(raw)
    except ValueError:
        raise WeeklyJobError(
            f"season.week_0_start in config.yaml is '{raw}', not a date like 2026-08-29. "
            f"Fix it, or pass --week."
        )
    today = now.astimezone(EASTERN).date()   # the football week is judged in Eastern time
    saturday = today + timedelta(days=(5 - today.weekday()) % 7)   # Saturday is weekday 5
    return max(0, (saturday - week_zero).days // 7)


def build_scan_prompt(
    games: list[dict[str, Any]],
    week: int,
    season: int,
    rankings: list[Any],
    ratings: Ratings,
    config: dict,
    rankings_note: str = "",
) -> str:
    """Build the Phase 1 scan prompt covering every in-scope game."""
    sections = []
    for game in games:
        home, away = game.get("home_team", ""), game.get("away_team", "")
        away_label = f"{find_rank(away, rankings) or ''} {away}".strip()
        home_label = f"{find_rank(home, rankings) or ''} {home}".strip()
        lines = [f"### {away_label} at {home_label}", f"Kickoff: {format_kickoff(game)}"]

        if ratings.available:
            parts = []
            for team in (away, home):
                rating = ratings.get(team)
                parts.append(f"{team} {rating.describe()}" if rating else f"{team} has no SP+ rating")
            lines.append("Ratings: " + "; ".join(parts))
            implied = ratings.implied_home_spread(home, away)
            if implied is not None:
                lines.append(f"Ratings-implied spread: {home} {implied:+.1f}")

        lines += ["", format_odds_table(game)]
        sections.append("\n".join(lines))

    notes = [rankings_note] if rankings_note else []
    if ratings.available:
        notes.append(
            "SP+ ratings are points vs. an average team; the ratings-implied spread adds "
            f"about 2.5 points for home field. {ratings.update_note()}"
        )
    analysis = config.get("analysis", {})
    return build_cfb_scan_prompt(
        week=week,
        season=season,
        games_section="\n\n".join(sections),
        rankings_note=" ".join(notes),
        min_deep_dives=analysis.get("min_deep_dives", 3),
        max_deep_dives=analysis.get("max_deep_dives", 8),
    )


def parse_flags(text: str, games: list[dict[str, Any]]) -> tuple[list[tuple[dict, str]], list[str]]:
    """
    Read the scan's FLAG blocks and match each to a game.

    Args:
        text: The scan's full output.
        games: The in-scope games the scan was shown.

    Returns:
        (flagged, problems): `flagged` is a list of (game, why) in the
        order the scan listed them, without duplicates; `problems` lists
        FLAG lines that didn't match exactly one in-scope game.
    """
    flagged: list[tuple[dict, str]] = []
    problems: list[str] = []
    for match in re.finditer(r"^FLAG:\s*(.+?)\s*$(?:\n^WHY:\s*(.+?)\s*$)?", text, flags=re.MULTILINE):
        name, why = match.group(1), match.group(2) or ""
        # The scan often copies the ranking from the game heading
        # ("#5 Ohio State Buckeyes at #14 Iowa Hawkeyes"); drop it before matching
        cleaned = re.sub(r"#\d+(\s+CFP)?\s+", "", name)
        game = find_game(cleaned, games)
        if game is None:
            problems.append(f"The scan flagged '{name}', which doesn't match one in-scope game.")
        elif all(game is not existing for existing, _ in flagged):
            flagged.append((game, why))
    return flagged, problems


def run_weekly_job(
    config: dict,
    client: OddsClient,
    week: int | None = None,
    season: int | None = None,
    now: datetime | None = None,
    model: str = DEFAULT_MODEL,
    claude_path: str = "",
    max_deep_dives: int | None = None,
    db_path: Path | None = None,
    picks_dir: Path | None = None,
    save_dir: Path | None = None,
) -> WeeklyReport:
    """
    Run the weekly workflow and log the picks.

    Does not send email — the caller sends the picks email (or the error
    email if this raises).

    Args:
        config: Loaded config dict.
        client: Odds client.
        week: Week number. Worked out from config if omitted.
        season: Season year. Read from config if omitted.
        now: Current time (tests pass a fixed value).
        model: Claude model ID.
        claude_path: Explicit path to the `claude` program (optional).
        max_deep_dives: Cap on deep dives. Defaults to analysis.max_deep_dives in config.
        db_path: Optional override for the picks database (dry runs).
        picks_dir: Optional override for the pick log folder (dry runs).
        save_dir: Optional override for the deep-dive transcripts folder.

    Returns:
        WeeklyReport.

    Raises:
        WeeklyJobError: If the run can't produce picks (odds pull failed,
            the scan failed or couldn't be read, and so on).
    """
    # A fixed `now` (tests) is used throughout; otherwise the real clock is read
    # each time, since the deep dives take a while and games may kick off meanwhile
    fixed_now = now

    def clock() -> datetime:
        return fixed_now or datetime.now(timezone.utc)

    now = clock()
    season = season or config.get("season", {}).get("year") or now.year
    week = current_week(config, now) if week is None else week
    report = WeeklyReport(week=week, season=season)
    transcripts = save_dir or (DEEP_DIVES_DIR / f"{SPORT}_week_{week}_{season}")
    logger.info("Weekly job: Week %d, %d", week, season)

    # 1. Rankings and ratings (both fall back gracefully and say so)
    rankings_status = update_rankings()
    rankings = load_rankings()
    if not rankings:
        raise WeeklyJobError(f"No rankings are available, so no games are in scope. {rankings_status.message}")
    if not rankings_status.fresh:
        report.notes.append(rankings_status.message)

    ratings = load_ratings()
    report.notes.append(ratings.update_note() if ratings.available else ratings.message)
    if ratings.unmapped:
        report.notes.append(
            f"SP+ teams with no name match (no rating used): {', '.join(ratings.unmapped)}."
        )

    # 2. Odds: this week's ranked-team games that have not kicked off
    try:
        all_games = client.fetch_odds(SPORT)
    except Exception as e:
        raise WeeklyJobError(f"The odds pull failed: {e}")
    report.snapshot_path = str(client.last_snapshot_path or "")

    in_window = filter_by_window(all_games, SPORT, now=now)
    in_scope = filter_games(in_window, sport=SPORT, week=week, config=config, rankings=rankings)
    in_scope = sorted(in_scope, key=lambda g: g.get("commence_time", ""))
    report.games_in_scope = len(in_scope)

    # 3. Schedule check for every ranked team
    statuses, schedule_warning = run_schedule_check(rankings, all_games, now)
    report.sections.append(("Ranked teams this week", schedule_section(statuses, schedule_warning)))

    if not in_scope:
        report.notes.append(
            "No ranked-team games were in scope (none on the schedule, or all had kicked off), "
            "so no analysis was run."
        )
        return report

    # 4. Scan
    scan_prompt = build_scan_prompt(
        in_scope, week, season, rankings, ratings, config,
        rankings_note="" if rankings_status.fresh else rankings_status.message,
    )
    stamp = now.strftime("%Y%m%d_%H%M%S")
    scan = run_claude(
        scan_prompt,
        model=model,
        max_turns=SCAN_MAX_TURNS,
        claude_path=claude_path,
        save_stream_to=transcripts / f"{stamp}_scan.jsonl",
    )
    report.total_turns += scan.num_turns
    report.total_cost_usd += scan.cost_usd
    if not scan.ok:
        raise WeeklyJobError(f"The scan failed, so no games were analyzed: {scan.error}")
    try:
        (transcripts / f"{stamp}_scan.md").write_text(scan.text)
    except OSError:
        pass

    flagged, flag_problems = parse_flags(scan.text, in_scope)
    report.rejected.extend(flag_problems)
    if not flagged:
        raise WeeklyJobError(
            "The scan finished but its output had no FLAG blocks that matched an in-scope "
            f"game, so there was nothing to deep dive. The scan's text is saved in {transcripts}."
        )

    flagged_count = len(flagged)
    limit = max_deep_dives if max_deep_dives is not None else config.get("analysis", {}).get("max_deep_dives", 8)
    if len(flagged) > limit:
        dropped = ", ".join(game_label(g) for g, _ in flagged[limit:])
        report.notes.append(f"The scan flagged {len(flagged)} games; only the first {limit} were deep-dived (skipped: {dropped}).")
        flagged = flagged[:limit]
    report.flagged = [game_label(game) for game, _ in flagged]

    # 5. Deep dives, one at a time so each knows what has already been picked
    already_logged = get_picks(sport=SPORT, season=season, week=week, db_path=db_path)
    results: list[DeepDiveResult] = []
    for game, why in flagged:
        kickoff = kickoff_time(game)
        if kickoff is not None and kickoff <= clock():
            report.rejected.append(f"{game_label(game)}: skipped — the game kicked off before its deep dive started.")
            continue

        note = exposure_note(already_logged + report.picks)
        if why:
            note = f"Why the scan flagged this game: {why}\n\n{note}".strip()
        result = run_deep_dive(
            game, week, season,
            sport=SPORT,
            rankings=rankings,
            ratings=ratings if ratings.available else None,
            extra_note=note,
            pull_timing="standard",
            model=model,
            claude_path=claude_path,
            save_dir=transcripts,
            now=fixed_now,
        )
        results.append(result)
        report.picks.extend(result.picks)
        report.passes.extend(result.passes)
        report.rejected.extend(result.rejected)
        report.total_turns += result.run.num_turns
        report.total_cost_usd += result.run.cost_usd

    # 6. Log (unattended: no confirmation) and record the session for the email
    report.logged = log_picks(report.picks, db_path, picks_dir)
    skipped = len(report.picks) - len(report.logged)
    if skipped:
        report.notes.append(f"{skipped} pick(s) were already logged for this week and were not logged again.")

    research_lines = [
        f"Scan: {scan.searches} searches, {scan.fetches} page fetches, {scan.num_turns} turns "
        f"(about ${scan.cost_usd:.2f})"
    ]
    if scan.research_calls == 0:
        research_lines[0] += " — NO WEB RESEARCH"
    for result in results:
        line = f"{result.label}: {result.research_summary}"
        if result.run.ok and result.run.research_calls == 0:
            line += " — NO WEB RESEARCH, picks discarded"
        elif not result.run.ok:
            line += " — FAILED"
        research_lines.append(line)
    research_lines.append(
        f"Claude usage this run: {report.total_turns} turns, about ${report.total_cost_usd:.2f} "
        f"at API list prices (not billed on a subscription)."
    )
    report.sections.insert(0, ("Research done", research_lines))
    report.notes.append(
        f"Scan covered {len(in_scope)} games and flagged {flagged_count} for deep dives."
    )

    log_session(SPORT, week, season, report.passes, report.rejected, picks_dir,
                notes=report.notes, sections=report.sections)
    return report
