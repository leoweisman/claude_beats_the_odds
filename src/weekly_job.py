"""
The automated weekly job.

Runs the whole college football workflow with nobody at the keyboard:

  1. Refresh the rankings (ESPN) and the SP+ ratings table.
  2. Pull odds; keep this week's ranked-team games that have NOT kicked off.
  3. Check every ranked team against ESPN's schedule (game in odds / bye /
     missing from odds).
  4. Scan: one headless Claude run looks across all in-scope games and
     flags the ones it thinks are worth a look. The flag is a LABEL, not
     a gate: it is recorded on every pick and pass so reports can show,
     over time, whether the scan predicts value.
  5. Deep dives: one headless Claude run for EVERY in-scope game (up to a
     safety cap), four at a time. Each is checked for web research and
     against the odds snapshot. Each deep dive judges its own game
     independently: it is not told what the scan flagged or what was
     picked in other games. Batches only limit how many run at once.
  6. Log the picks (no confirmation — this is the unattended job), record
     passes, deferrals, rejections and run notes, and send the picks email.
     A deep dive may defer a bet type to Thursday's follow-up
     (src/followup_job.py), but only for player availability or weather.
  7. Record every deep-dived game's context in the analyzed-games table:
     rankings, SP+, conferences (ESPN), the market, and the deep dive's
     fair line and decisions — passes included.

The scripts/weekly_job.py wrapper handles sign-in, dry runs, and the
error email if anything here fails.
"""

import logging
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from src.analysis_prompts import build_cfb_scan_prompt
from src.claude_runner import DEFAULT_DEEP_DIVE_EFFORT, DEFAULT_MODEL, ClaudeRun, run_claude
from src.data_models import AnalyzedGame, Pick
from src.deep_dive import (
    DEEP_DIVES_DIR,
    DeepDiveResult,
    format_kickoff,
    game_label,
    kickoff_time,
    run_deep_dive,
)
from src.game_context import (
    build_analyzed_game,
    deep_dive_prompt_version,
    load_rankings_file,
)
from src.game_filter import EASTERN, filter_by_window, filter_games, find_rank, load_rankings, special_scope
from src.game_log import log_analyzed_games
from src.odds_client import OddsClient
from src.odds_formatter import format_odds_table
from src.pick_logger import get_latest_session, log_picks, log_session
from src.pick_parser import find_game
from src.rankings import update_rankings
from src.ratings import Ratings, load_ratings
from src.schedule_check import load_espn_games, run_schedule_check, schedule_section

logger = logging.getLogger(__name__)

SPORT = "ncaaf"

# The scan looks at every in-scope game, so it gets more turns than a deep dive
SCAN_MAX_TURNS = 80

# The scan's effort level, set explicitly so the operator's own Claude Code
# default (saved by /effort) can't change it. Weeks 6-8, 2026 ran unpinned,
# on the operator's default of medium (pinned: the operator's choice, October 2026).
SCAN_EFFORT = "medium"

# Safety limit on deep dives per run, and how many run at the same time.
# Both can be set in config.yaml under `analysis` (deep_dive_cap, deep_dive_batch_size).
DEFAULT_DEEP_DIVE_CAP = 25
DEFAULT_BATCH_SIZE = 4


class WeeklyJobError(Exception):
    """The weekly job can't continue. The message is safe to email."""


@dataclass
class WeeklyReport:
    """What a weekly run did."""

    week: int
    season: int
    games_in_scope: int = 0
    deep_dived: list[str] = field(default_factory=list)    # game labels that got a deep dive
    flagged: list[str] = field(default_factory=list)       # game labels the scan flagged
    # Scan flags that didn't match exactly one in-scope game (shown in their own email section)
    unmatched_flags: list[str] = field(default_factory=list)
    scan_ok: bool = False                                  # False = scan labels are unknown
    # One dict per deep-dived game: game, game_id, scan_flagged, picks, passes
    games: list[dict] = field(default_factory=list)
    picks: list[Pick] = field(default_factory=list)        # picks produced this run
    logged: list[Pick] = field(default_factory=list)       # picks actually logged
    analyzed: list[AnalyzedGame] = field(default_factory=list)  # one record per deep-dived game
    passes: list[dict] = field(default_factory=list)
    deferrals: list[dict] = field(default_factory=list)    # decisions put off to Thursday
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
            problems.append(f"'{name}' — no single in-scope game matches this name.")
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
    batch_size: int | None = None,
    db_path: Path | None = None,
    picks_dir: Path | None = None,
    save_dir: Path | None = None,
    skip_game_ids: set[str] | None = None,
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
        max_deep_dives: Safety cap on deep dives. Defaults to
            analysis.deep_dive_cap in config, or 25.
        batch_size: How many deep dives run at the same time. Defaults to
            analysis.deep_dive_batch_size in config, or 4.
        db_path: Optional override for the picks database (dry runs).
        picks_dir: Optional override for the pick log folder (dry runs).
        save_dir: Optional override for the deep-dive transcripts folder.
        skip_game_ids: The retry option (after a failure): games that already
            have a completed deep dive this week are left out, the scan is not
            run again (retried games get no scan label), and the first run's
            passes and deferrals are kept in the week's session record.

    Returns:
        WeeklyReport.

    Raises:
        WeeklyJobError: If the run can't start (no rankings, or the odds pull failed).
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
    analysis = config.get("analysis", {})
    logger.info("Weekly job: Week %d, %d", week, season)

    # 1. Rankings and ratings (both fall back gracefully and say so)
    rankings_status = update_rankings()
    rankings = load_rankings()
    if not rankings:
        raise WeeklyJobError(f"No rankings are available, so no games are in scope. {rankings_status.message}")
    # Always shown: which poll decided what's in scope. A warning (stale or
    # last week's poll) goes in its own note so the email puts it at the top.
    base, _, warning = rankings_status.message.partition(" WARNING: ")
    report.notes.append(base)
    if warning:
        report.notes.append(f"WARNING: {warning}")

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
    snapshot_time = clock()

    in_window = filter_by_window(all_games, SPORT, now=now)
    # ESPN's schedule is read once: for the scope (conference championships), the schedule check and
    # each game's conferences
    espn = load_espn_games(now)
    always_in = special_scope(in_window, espn[0])
    in_scope = filter_games(in_window, sport=SPORT, week=week, config=config, rankings=rankings, always_in=always_in)
    in_scope = sorted(in_scope, key=lambda g: g.get("commence_time", ""))
    report.games_in_scope = len(in_scope)
    if always_in:
        report.notes.append("In scope whatever the rankings: " + "; ".join(
            f"{g['away_team']} vs {g['home_team']} ({always_in[g['id']]})" for g in in_scope if g.get("id") in always_in) + ".")

    # 3. Schedule check for every ranked team
    statuses, schedule_warning = run_schedule_check(rankings, all_games, now, espn=espn)
    if espn[0] is None:
        report.notes.append("ESPN's schedule could not be read, so conference and neutral-site details are blank this week.")
    schedule = ("Ranked teams this week", schedule_section(statuses, schedule_warning))

    if not in_scope:
        report.notes.append(
            "No ranked-team games were in scope (none on the schedule, or all had kicked off), "
            "so no analysis was run."
        )
        report.sections.append(schedule)
        return report

    # 4. Scan — a label, not a gate. If it fails, the deep dives still run.
    stamp = now.strftime("%Y%m%d_%H%M%S")
    if skip_game_ids is not None:
        # Retry: the scan already ran in the first run; it is not repeated
        scan = ClaudeRun(error="not run again in a retry")
    else:
        scan_prompt = build_scan_prompt(
            in_scope, week, season, rankings, ratings, config,
            rankings_note="" if rankings_status.fresh else rankings_status.message,
        )
        scan = run_claude(
            scan_prompt,
            model=model,
            max_turns=SCAN_MAX_TURNS,
            claude_path=claude_path,
            effort=SCAN_EFFORT,
            save_stream_to=transcripts / f"{stamp}_scan.jsonl",
        )
    report.total_turns += scan.num_turns
    report.total_cost_usd += scan.cost_usd

    flag_reasons: dict[str, str] = {}   # game id -> why the scan flagged it
    if scan.ok:
        try:
            (transcripts / f"{stamp}_scan.md").write_text(scan.text)
        except OSError:
            pass
        flagged, report.unmatched_flags = parse_flags(scan.text, in_scope)
        flag_reasons = {game.get("id", ""): why for game, why in flagged}
        report.flagged = [game_label(game) for game, _ in flagged]
        # A scan with no readable flags at all is treated as unreadable, not as "nothing flagged"
        report.scan_ok = bool(flagged)
        if not flagged:
            report.notes.append(
                "WARNING: the scan's output had no readable FLAG blocks, so scan labels are "
                "blank for this run. Deep dives ran as normal."
            )
    elif skip_game_ids is None:
        report.notes.append(
            f"WARNING: the scan failed ({scan.error}), so scan labels are blank for this run. "
            f"Deep dives ran as normal."
        )

    def label_for(game: dict[str, Any]) -> bool | None:
        """True/False if the scan worked, None if its labels are unknown."""
        return (game.get("id", "") in flag_reasons) if report.scan_ok else None

    # 5. Deep dive EVERY in-scope game, up to the safety cap, a few at a time
    cap = max_deep_dives if max_deep_dives is not None else analysis.get("deep_dive_cap", DEFAULT_DEEP_DIVE_CAP)
    size = max(1, batch_size if batch_size is not None else analysis.get("deep_dive_batch_size", DEFAULT_BATCH_SIZE))
    candidates = [g for g in in_scope if g.get("id") not in (skip_game_ids or set())]
    to_dive = candidates[:cap]
    if len(candidates) > cap:
        skipped = ", ".join(game_label(g) for g in candidates[cap:])
        report.notes.append(
            f"{len(candidates)} games were in scope; the safety cap is {cap} deep dives, "
            f"so these got none: {skipped}."
        )

    results: list[DeepDiveResult] = []

    def dive(game: dict[str, Any]) -> DeepDiveResult:
        # Each deep dive sees only its own game: nothing about other games,
        # other picks, or the scan's flags
        return run_deep_dive(
            game, week, season,
            sport=SPORT,
            rankings=rankings,
            ratings=ratings if ratings.available else None,
            pull_timing="standard",
            model=model,
            claude_path=claude_path,
            save_dir=transcripts,
            now=fixed_now,
            scan_flagged=label_for(game),
            allow_defer=True,   # the main (Tuesday) run may defer to Thursday's follow-up
            effort=analysis.get("deep_dive_effort", DEFAULT_DEEP_DIVE_EFFORT),
        )

    for start in range(0, len(to_dive), size):
        batch = []
        for game in to_dive[start:start + size]:
            kickoff = kickoff_time(game)
            if kickoff is not None and kickoff <= clock():
                report.rejected.append(f"{game_label(game)}: skipped — the game kicked off before its deep dive started.")
            else:
                batch.append(game)
        if not batch:
            continue

        # Batches only limit how many Claude sessions run at once
        logger.info("Deep-dive batch %d: %s", start // size + 1, "; ".join(game_label(g) for g in batch))
        with ThreadPoolExecutor(max_workers=size) as pool:
            batch_results = list(pool.map(dive, batch))

        for result in batch_results:
            results.append(result)
            report.picks.extend(result.picks)
            report.passes.extend(result.passes)
            report.deferrals.extend(result.deferrals)
            report.rejected.extend(result.rejected)
            report.total_turns += result.run.num_turns
            report.total_cost_usd += result.run.cost_usd
            report.games.append({
                "game": result.label,
                "game_id": result.game.get("id", ""),
                "scan_flagged": result.scan_flagged,
                "picks": len(result.picks),
                "passes": len(result.passes),
                "deferrals": len(result.deferrals),
            })
    report.deep_dived = [result.label for result in results]

    # 7. Record each analyzed game's context (games whose deep dive failed are left out)
    rankings_info = load_rankings_file()
    prompt_version = deep_dive_prompt_version("main")
    for result in results:
        if not (result.run.ok and result.run.research_calls > 0):
            continue
        report.analyzed.append(build_analyzed_game(
            result.game, SPORT, season, week, rankings_info,
            ratings if ratings.available else None, espn[0],
            pull_timing="standard",
            snapshot_time=snapshot_time,
            bookmaker_keys=config.get("odds_api", {}).get("bookmakers"),
            fair_line=result.fair_line,
            picks=result.picks,
            passes=result.passes,
            deferrals=result.deferrals,
            scan_flagged=result.scan_flagged,
            model_version=result.run.model or model,
            prompt_version=prompt_version,
            analyzed_at=clock(),
            effort_level=result.run.effort,
            claude_code_version=result.run.claude_code_version,
        ))
    log_analyzed_games(report.analyzed, db_path)

    # 6. Log (unattended: no confirmation) and record the session for the email
    report.logged = log_picks(report.picks, db_path, picks_dir)
    skipped_duplicates = len(report.picks) - len(report.logged)
    if skipped_duplicates:
        report.notes.append(
            f"{skipped_duplicates} pick(s) were already logged for this week and were not logged again."
        )

    if report.deferrals:
        report.notes.append(
            f"{len(report.deferrals)} decision(s) deferred to Thursday night's follow-up "
            f"(player availability or weather news expected by then)."
        )
    report.notes.append(
        f"{len(in_scope)} games in scope; {len(results)} got a deep dive. "
        + (f"The scan flagged {len(report.flagged)} of them (a label only — every game is deep-dived)."
           if report.scan_ok else "Scan labels are blank for this run.")
    )

    # Email sections, in the order they appear after the picks and passes
    if report.unmatched_flags:
        report.sections.append((
            "Scan flags that matched no in-scope game",
            ["The scan named these games, but they couldn't be matched to a game in scope:"]
            + report.unmatched_flags,
        ))
    if report.scan_ok:
        report.sections.append((
            "Games the scan flagged",
            [f"{game_label(game)}: {why or 'no reason given'}" for game, why in flagged],
        ))

    def tag(flag: bool | None) -> str:
        return {True: "scan-flagged", False: "not flagged", None: "scan label unknown"}[flag]

    research_lines = [
        "Scan: not run again (retry)" if skip_game_ids is not None else
        f"Scan: {scan.searches} searches, {scan.fetches} page fetches, {scan.num_turns} turns "
        f"(about ${scan.cost_usd:.2f})"
        + (" — NO WEB RESEARCH" if scan.ok and scan.research_calls == 0 else "")
        + ("" if scan.ok else " — FAILED")
    ]
    for result in results:
        line = (
            f"{result.label} [{tag(result.scan_flagged)}]: {result.research_summary}; "
            f"{len(result.picks)} pick(s), {len(result.passes)} pass(es)"
            + (f", {len(result.deferrals)} deferred" if result.deferrals else "")
        )
        if result.run.ok and result.run.research_calls == 0:
            line += " — NO WEB RESEARCH, picks discarded"
        elif not result.run.ok:
            line += " — FAILED"
        research_lines.append(line)
    research_lines.append(
        f"Claude usage this run: {report.total_turns} turns, about ${report.total_cost_usd:.2f} "
        f"at API list prices (not billed on a subscription)."
    )
    report.sections.append(("Deep dives and research", research_lines))
    fair_line_notes = [note for result in results for note in result.notes]
    if fair_line_notes:
        report.sections.append(("Fair line notes", fair_line_notes))
    report.sections.append(schedule)

    if skip_game_ids is not None:
        # Keep the first run's decisions in the week's record, so Thursday sees every deferral
        prior = get_latest_session(SPORT, week, season, picks_dir, stage="main")
        report.passes = prior["passes"] + report.passes
        report.deferrals = prior["deferrals"] + report.deferrals
        report.games = prior["games"] + report.games
        report.notes.insert(0, f"Retry run: {len(results)} game(s) analyzed now; {len(skip_game_ids)} already had a "
                               f"completed deep dive from the first run. The scan was not run again, so the "
                               f"retried games have no scan label.")

    log_session(SPORT, week, season, report.passes, report.rejected, picks_dir,
                notes=report.notes, sections=report.sections, games=report.games,
                deferrals=report.deferrals, stage="main")
    return report
