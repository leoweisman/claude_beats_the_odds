"""
The Thursday follow-up: a second look at decisions deferred on Tuesday.

The main weekly run (Tuesday night) may defer a bet type when specific
news expected by Thursday — player availability or weather — would decide
it. This job, scheduled Thursday night:

  1. Reads the week's Tuesday session. If nothing was deferred, it stops
     straight away: no API calls, no Claude, no email.
  2. Pulls fresh odds (3 credits) and runs a deep dive on each game with a
     deferred decision. The deep dive is told what was deferred, what it
     was waiting for, what Tuesday said it would bet, and Tuesday's fair
     line. It must PICK or PASS (it can't defer again), and only on the
     deferred bet types.
  3. Logs the picks unattended (pull timing 'followup'), records each
     game's context as an analyzed-game row (pull timing 'followup'),
     records the session, and returns what the picks email needs.

The scripts/followup_job.py wrapper handles sign-in, dry runs, the email,
and the error email.
"""

import logging
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src.analysis_prompts import CFB_FOLLOWUP_NOTE
from src.claude_runner import DEFAULT_DEEP_DIVE_EFFORT, DEFAULT_MODEL
from src.data_models import AnalyzedGame, Pick
from src.deep_dive import DEEP_DIVES_DIR, DeepDiveResult, game_label, kickoff_time, run_deep_dive
from src.game_context import (
    build_analyzed_game,
    deep_dive_prompt_version,
    fair_line_text,
    load_rankings_file,
)
from src.game_filter import load_rankings
from src.game_log import get_analyzed_games, log_analyzed_games
from src.odds_client import OddsClient
from src.pick_logger import get_latest_session, has_session, log_picks, log_session
from src.ratings import load_ratings
from src.schedule_check import load_espn_games
from src.weekly_job import SPORT, WeeklyJobError, current_week

logger = logging.getLogger(__name__)

# How many follow-up deep dives run at once
BATCH_SIZE = 4


@dataclass
class FollowupReport:
    """What a follow-up run did."""

    week: int
    season: int
    nothing_to_do: bool = False
    message: str = ""
    deferrals: list[dict] = field(default_factory=list)     # Tuesday's deferrals
    deep_dived: list[str] = field(default_factory=list)
    picks: list[Pick] = field(default_factory=list)
    logged: list[Pick] = field(default_factory=list)
    passes: list[dict] = field(default_factory=list)
    rejected: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    sections: list[tuple[str, list[str]]] = field(default_factory=list)
    analyzed: list[AnalyzedGame] = field(default_factory=list)
    total_turns: int = 0
    total_cost_usd: float = 0.0


def followup_note(deferrals: list[dict], tuesday: AnalyzedGame | None) -> str:
    """The context given to a game's follow-up deep dive."""
    items = []
    for item in deferrals:
        bet = (item.get("bet_type") or "bet").capitalize()
        line = f"- {bet}: {item.get('reason', '')}"
        if item.get("waiting_for"):
            line += f" Waiting for: {item['waiting_for']}."
        if item.get("pick_if"):
            line += f" Tuesday said it would bet: {item['pick_if']}"
        items.append(line)
    return CFB_FOLLOWUP_NOTE.format(
        items="\n".join(items),
        fair_line=fair_line_text(tuesday) if tuesday else "none recorded",
    )


def run_followup_job(
    config: dict,
    client: OddsClient,
    week: int | None = None,
    season: int | None = None,
    now: datetime | None = None,
    model: str = DEFAULT_MODEL,
    claude_path: str = "",
    db_path: Path | None = None,
    picks_dir: Path | None = None,
    save_dir: Path | None = None,
    rerun: bool = False,
) -> FollowupReport:
    """
    Run the Thursday follow-up on Tuesday's deferred decisions and log the picks.

    Does not send email: the caller sends the picks email if anything was
    deferred (report.nothing_to_do is False).

    Args:
        rerun: Run even if this week's follow-up already ran (e.g. after a
            failure). Picks already logged are not logged twice.

    Raises:
        WeeklyJobError: If the odds pull fails (the error email says so).
    """
    fixed_now = now

    def clock() -> datetime:
        return fixed_now or datetime.now(timezone.utc)

    now = clock()
    season = season or config.get("season", {}).get("year") or now.year
    week = current_week(config, now) if week is None else week
    report = FollowupReport(week=week, season=season)

    tuesday = get_latest_session(SPORT, week, season, picks_dir, stage="main")
    report.deferrals = tuesday["deferrals"]
    if not report.deferrals:
        report.nothing_to_do = True
        report.message = (f"Nothing was deferred in Week {week}'s main run, so there is nothing to do. "
                          f"No API calls were made and no email was sent.")
        return report
    if not rerun and has_session(SPORT, week, season, "followup", picks_dir):
        report.nothing_to_do = True
        report.message = f"Week {week}'s follow-up has already run, so it was not run again."
        return report

    # Fresh odds for the deferred games
    try:
        odds_games = {g.get("id"): g for g in client.fetch_odds(SPORT)}
    except Exception as e:
        raise WeeklyJobError(f"The odds pull for the Thursday follow-up failed: {e}")
    snapshot_time = clock()

    rankings = load_rankings()
    rankings_info = load_rankings_file()
    ratings = load_ratings()
    espn_games, espn_warning = load_espn_games(now)
    if espn_warning:
        report.notes.append(espn_warning)
    tuesday_records = {g.game_id: g for g in get_analyzed_games(SPORT, season, week, db_path)
                       if g.pull_timing == "standard"}
    scan_labels = {g.get("game_id"): g.get("scan_flagged") for g in tuesday["games"]}

    by_game: dict[str, list[dict]] = {}
    for item in report.deferrals:
        by_game.setdefault(item.get("game_id", ""), []).append(item)

    to_dive: list[tuple[dict[str, Any], list[dict]]] = []
    for game_id, items in by_game.items():
        game = odds_games.get(game_id)
        label = items[0].get("game", "Unknown game")
        if game is None:
            report.rejected.append(f"{label}: no longer in the odds data, so the deferred decision(s) were not made.")
            continue
        kickoff = kickoff_time(game)
        if kickoff is not None and kickoff <= now:
            report.rejected.append(f"{label}: kicked off before the follow-up, so the deferred decision(s) were not made.")
            continue
        to_dive.append((game, items))

    def dive(entry: tuple[dict[str, Any], list[dict]]) -> DeepDiveResult:
        game, items = entry
        return run_deep_dive(
            game, week, season,
            sport=SPORT,
            rankings=rankings,
            ratings=ratings if ratings.available else None,
            extra_note=followup_note(items, tuesday_records.get(game.get("id", ""))),
            pull_timing="followup",
            model=model,
            claude_path=claude_path,
            save_dir=save_dir or (DEEP_DIVES_DIR / f"{SPORT}_week_{week}_{season}"),
            now=fixed_now,
            scan_flagged=scan_labels.get(game.get("id")),
            allow_defer=False,
            only_bet_types={str(i.get("bet_type", "")).lower() for i in items},
            effort=config.get("analysis", {}).get("deep_dive_effort", DEFAULT_DEEP_DIVE_EFFORT),
        )

    results: list[DeepDiveResult] = []
    if to_dive:
        with ThreadPoolExecutor(max_workers=BATCH_SIZE) as pool:
            results = list(pool.map(dive, to_dive))

    prompt_version = deep_dive_prompt_version("followup")
    games_summary = []
    for (game, items), result in zip(to_dive, results):
        report.deep_dived.append(result.label)
        report.picks.extend(result.picks)
        report.rejected.extend(result.rejected)
        report.notes.extend(result.notes)
        report.total_turns += result.run.num_turns
        report.total_cost_usd += result.run.cost_usd

        # Every deferred bet type ends as a pick or a pass
        passes = list(result.passes)
        decided = {p.bet_type for p in result.picks} | {str(p.get("bet_type", "")).lower() for p in passes}
        if result.run.ok and result.run.research_calls > 0:
            for item in items:
                bet = str(item.get("bet_type", "")).lower()
                if bet not in decided:
                    passes.append({"game": result.label, "game_id": game.get("id", ""), "bet_type": bet,
                                   "scan_flagged": result.scan_flagged,
                                   "reason": "No final decision was given on Thursday, so it was treated as a pass."})
            report.analyzed.append(build_analyzed_game(
                game, SPORT, season, week, rankings_info, ratings if ratings.available else None, espn_games,
                pull_timing="followup", snapshot_time=snapshot_time,
                bookmaker_keys=config.get("odds_api", {}).get("bookmakers"),
                fair_line=result.fair_line, picks=result.picks, passes=passes,
                scan_flagged=result.scan_flagged, model_version=result.run.model or model,
                prompt_version=prompt_version, analyzed_at=clock(),
                effort_level=result.run.effort, claude_code_version=result.run.claude_code_version,
            ))
        report.passes.extend(passes)
        games_summary.append({"game": result.label, "game_id": game.get("id", ""),
                              "scan_flagged": result.scan_flagged, "picks": len(result.picks), "passes": len(passes)})

    report.logged = log_picks(report.picks, db_path, picks_dir)
    log_analyzed_games(report.analyzed, db_path)

    report.notes.insert(0, (
        f"Thursday follow-up on {len(report.deferrals)} decision(s) deferred in Tuesday's run: "
        f"{len(report.picks)} pick(s), {len(report.passes)} pass(es)."
    ))
    report.sections.append(("Deferred on Tuesday", [
        f"{item.get('game', '?')} ({(item.get('bet_type') or '').capitalize()}): {item.get('reason', '')}"
        + (f" Waiting for: {item['waiting_for']}." if item.get("waiting_for") else "")
        + (f" Tuesday said it would bet: {item['pick_if']}" if item.get("pick_if") else "")
        for item in report.deferrals
    ]))
    report.sections.append(("Deep dives and research", [
        f"{r.label}: {r.research_summary}; {len(r.picks)} pick(s)"
        + (" — FAILED" if not r.run.ok else "")
        for r in results
    ] + [f"Claude usage this run: {report.total_turns} turns, about ${report.total_cost_usd:.2f} "
         f"at API list prices (not billed on a subscription)."]))

    log_session(SPORT, week, season, report.passes, report.rejected, picks_dir,
                notes=report.notes, sections=report.sections, games=games_summary, stage="followup")
    return report
