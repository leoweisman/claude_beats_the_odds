"""
The Self-Improving arm's Tuesday run, its deferral re-runs (from Week 10,
2026: each deferred bet type re-runs at the time its deep dive chose, see
reruns.py) and the Thursday follow-up (Weeks 6-9, 2026).

Same games, timing, scope, model, effort, unit scale, pick standard and
deferral rules as the Control (src/weekly_job.py, src/followup_job.py),
but each deep dive gets:

  - the line movement since Sunday noon (from our own odds pulls),
  - the CollegeFootballData.com data pack,
  - the CFBD lookup tool (up to 15 lookups),
  - the lessons list and case cards built from reviews,
  - the Self-Improving prompt (MARKET_READ block, PATTERN_CHECK line).

There is no scan. Everything is written under data/self_improving/: its own
database, pick log, deep-dive transcripts, data packs, odds snapshots and
rankings copy. Nothing here reads or writes the Control's data.
"""

import json
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

from src.exchange_fees import fee_adjust_games
from src.arms import SELF_IMPROVING, SI_CFBD_CACHE_DIR, SI_LESSONS_DIR, SI_SUNDAY_SNAPSHOTS_DIR
from src.cfbd_client import CFBDClient
from src.claude_runner import DEFAULT_DEEP_DIVE_EFFORT, DEFAULT_MODEL
from src.data_models import AnalyzedGame, Pick
from src.deep_dive import DeepDiveResult, format_kickoff, game_label, kickoff_time, run_deep_dive
from src.followup_job import followup_note
from src.game_context import build_analyzed_game, fair_line_text, load_rankings_file
from src.game_filter import EASTERN, filter_by_window, filter_games, find_rank, load_rankings, special_scope
from src.game_log import get_analyzed_games, log_analyzed_games
from src.odds_client import OddsClient
from src.odds_formatter import format_odds_table
from src.pick_logger import get_latest_session, has_session, log_picks, log_session
from src.rankings import update_rankings
from src.ratings import load_ratings
from src.schedule_check import load_espn_games, run_schedule_check, schedule_section
from src.self_improving.cfbd_tool import mcp_config
from src.self_improving.data_pack import PackBuilder, drive_check_note, fetch_preview, save_pack
from src.self_improving.lessons import LessonSet, load_lessons
from src.self_improving.line_movement import find_same_game, format_line_movement
from src.self_improving.prompts import (
    SI_RERUN_NOTE,
    SI_RESCHEDULE_ALLOWED,
    SI_RESCHEDULE_ALLOWED_POST,
    SI_RESCHEDULE_NOT_ALLOWED,
    SI_RESCHEDULE_NOT_ALLOWED_POST,
    TOOL_CAP,
    build_si_prompt,
    si_prompt_version,
)
from src.self_improving.reruns import (
    MAX_ATTEMPTS,
    finish,
    format_et,
    latest_rerun,
    pending_lines,
    release_failed,
    rerun_lines,
    schedule_deferrals,
    too_late,
    uses_reruns,
)
from src.self_improving.records import (
    parse_market_read,
    parse_own_numbers,
    parse_pattern_checks,
    parse_pick_lines,
    save_game_extras,
    save_pick_extras,
)
from src.self_improving.sunday_lines import buy_missed_sunday_lines, load_latest_sunday_snapshot, load_sunday_snapshot
from src import postseason as post
from src.weekly_job import DEFAULT_BATCH_SIZE, DEFAULT_DEEP_DIVE_CAP, SPORT, WeeklyJobError, current_week

logger = logging.getLogger(__name__)

# How far after the Tuesday records' time its odds snapshot file may be stamped
_GRACE = timedelta(minutes=10)


@dataclass
class SIPaths:
    """Where a Self-Improving run writes (a temporary folder in dry runs)."""

    root: Path
    sunday_dir: Path = SI_SUNDAY_SNAPSHOTS_DIR      # read; a missed Sunday pull is bought into here
    lessons_dir: Path = SI_LESSONS_DIR              # read only
    # The Option B test only (src/option_b.py): each game's Pinnacle text for the prompt. None for the
    # Self-Improving arm, whose prompt never shows Pinnacle.
    pinnacle: Optional[dict[str, str]] = None
    # A postseason run (src/postseason.py, from Week 16, 2026): each game's details for the prompt
    # ({'note', 'run_timing', 'fallback_text', 'cfp', 'category', 'name', 'round'}). None in the regular season.
    postseason: Optional[dict[str, dict]] = None

    @property
    def variant(self) -> str:
        parts = (["post"] if self.postseason is not None else []) + (["option_b"] if self.pinnacle is not None else [])
        return "+".join(parts)

    @property
    def db_path(self) -> Path:
        return self.root / "cfb_agent.db"

    @property
    def picks_dir(self) -> Path:
        return self.root / "picks"

    @property
    def snapshots_dir(self) -> Path:
        return self.root / "odds_snapshots"

    @property
    def packs_dir(self) -> Path:
        return self.root / "data_packs"

    @property
    def rankings_file(self) -> Path:
        return self.root / "rankings.json"

    @property
    def rankings_archive(self) -> Path:
        return self.root / "rankings"

    @property
    def ratings_dir(self) -> Path:
        return self.root / "ratings"

    def transcripts(self, week: int, season: int) -> Path:
        return self.root / "deep_dives" / f"{SPORT}_week_{week}_{season}"


def default_paths() -> SIPaths:
    return SIPaths(root=SELF_IMPROVING.data_dir)


@dataclass
class SIReport:
    """What a Self-Improving run did (the fields the picks email needs match the Control's)."""

    week: int
    season: int
    stage: str = "main"
    nothing_to_do: bool = False
    message: str = ""
    games_in_scope: int = 0
    deep_dived: list[str] = field(default_factory=list)
    games: list[dict] = field(default_factory=list)
    picks: list[Pick] = field(default_factory=list)
    logged: list[Pick] = field(default_factory=list)
    analyzed: list[AnalyzedGame] = field(default_factory=list)
    passes: list[dict] = field(default_factory=list)
    deferrals: list[dict] = field(default_factory=list)
    rejected: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    sections: list[tuple[str, list[str]]] = field(default_factory=list)
    total_turns: int = 0
    total_cost_usd: float = 0.0
    cfbd_calls: int = 0


@dataclass
class _Dive:
    """One game's Self-Improving deep dive and what went into it."""

    game: dict[str, Any]
    result: DeepDiveResult
    pack_path: str = ""
    pack_problems: list[str] = field(default_factory=list)
    week: Optional[int] = None                      # the game's own week (postseason runs span weeks)
    days_off: tuple[Optional[int], Optional[int]] = (None, None)    # (home, away), postseason runs only


def _stamp(when: datetime) -> str:
    local = when.astimezone(EASTERN)
    return f"{local.strftime('%a %b %d')} {local.strftime('%I:%M %p').lstrip('0')} ET"


def dive_one(
    game: dict[str, Any], week: int, season: int, builder: PackBuilder, cfbd: CFBDClient,
    pulls: list[tuple[str, Optional[datetime], Optional[dict]]], lessons: LessonSet, rankings: list[Any],
    paths: SIPaths, stage: str, model: str, claude_path: str, effort: str, now: Optional[datetime],
    extra_note: str = "", only_bet_types: set[str] | None = None,
    pull_timing: Optional[str] = None, allow_defer: Optional[bool] = None,
) -> _Dive:
    """
    Build one game's pack and prompt, and run its deep dive with the lookup tool.

    Args:
        stage: 'main' (Tuesday), 'rerun' or 'followup'.
        pull_timing: Recorded on picks; defaults to 'standard' (main) or 'followup'.
        allow_defer: Whether a deferral is accepted; defaults to True only for 'main'
            (a first re-run passes True: it may move the re-run once).
    """
    label = game_label(game)
    pull_timing = pull_timing or ("standard" if stage == "main" else "followup")
    allow_defer = (stage == "main") if allow_defer is None else allow_defer
    kickoff = kickoff_time(game)
    pack = builder.build(game)
    pack = builder.build(game, fetch_preview(cfbd, pack.cfbd_game_id))
    pack_path = save_pack(pack, label, week, season, stage, paths.packs_dir)
    home, away = game.get("home_team", ""), game.get("away_team", "")
    prompt = build_si_prompt(
        away_team=away, home_team=home, week=week, season=season,
        kickoff=format_kickoff(game), odds_table=format_odds_table(game),
        line_movement=format_line_movement(game, pulls),
        data_pack=pack.text, pack_time=_stamp(builder.now), fbs_count=len(builder.fbs) or 138,
        lessons=lessons.lessons, case_cards=lessons.cards,
        away_rank=find_rank(away, rankings) or "", home_rank=find_rank(home, rankings) or "",
        extra_note=extra_note, allow_defer=(stage == "main"),
        latest_rerun=format_et(latest_rerun(kickoff)) if kickoff else "",
        pinnacle_table=(None if paths.pinnacle is None else paths.pinnacle.get(
            game.get("id", ""), "Pinnacle had no price for this game at the moment; it often posts college lines late.")),
        postseason=None if paths.postseason is None else paths.postseason.get(game.get("id", ""), {}),
    )
    transcripts = paths.transcripts(week, season)
    slug = re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_")
    tool_log = transcripts / f"{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}_{slug}_cfbd_lookups.jsonl"
    result = run_deep_dive(
        game, week, season, sport=SPORT, rankings=rankings,
        pull_timing=pull_timing,
        model=model, claude_path=claude_path, save_dir=transcripts, now=now,
        scan_flagged=None, allow_defer=allow_defer, only_bet_types=only_bet_types, effort=effort,
        prompt=prompt, mcp_config=mcp_config(season, TOOL_CAP, tool_log),
    )
    days_off = (None, None)
    if getattr(builder, "postseason", False):
        days_off = (builder.days_off(pack.home_school, kickoff), builder.days_off(pack.away_school, kickoff))
    return _Dive(game=game, result=result, pack_path=str(pack_path), pack_problems=pack.problems, week=week,
                 days_off=days_off)


def _record(dives: list[_Dive], report: SIReport, config: dict, season: int, week: int, stage: str,
            snapshot_time: datetime, rankings_info: dict, ratings: Any, espn_games: Any, lessons: LessonSet,
            model: str, paths: SIPaths, extra_passes: dict[str, list[dict]] | None = None,
            pull_timing: Optional[str] = None) -> None:
    """Record analyzed games, picks and the Self-Improving extras."""
    prompt_version = si_prompt_version(stage, paths.variant)
    pull_timing = pull_timing or ("standard" if stage == "main" else "followup")
    now_text = datetime.now(timezone.utc).isoformat()
    for dive in dives:
        result = dive.result
        if not (result.run.ok and result.run.research_calls > 0):
            continue
        passes = result.passes + (extra_passes or {}).get(dive.game.get("id", ""), [])
        record = build_analyzed_game(
            dive.game, SPORT, season, week, rankings_info, ratings if ratings.available else None, espn_games,
            pull_timing=pull_timing, snapshot_time=snapshot_time,
            bookmaker_keys=config.get("odds_api", {}).get("bookmakers"),
            fair_line=result.fair_line, picks=result.picks, passes=passes, deferrals=result.deferrals,
            scan_flagged=None, model_version=result.run.model or model, prompt_version=prompt_version,
            analyzed_at=datetime.now(timezone.utc), effort_level=result.run.effort,
            claude_code_version=result.run.claude_code_version,
        )
        report.analyzed.append(record)
        market = parse_market_read(result.run.text)
        if market is None:
            report.notes.append(f"{result.label}: no MARKET_READ block.")
        own_spread, own_total = parse_own_numbers(result.run.text, dive.game.get("home_team", ""),
                                                  dive.game.get("away_team", ""))
        save_game_extras(dive.game.get("id", ""), season, week, pull_timing, market, dive.pack_path,
                         lessons.version, result.run.cfbd_lookups, now_text, paths.db_path,
                         own_home_spread=own_spread, own_total=own_total)
        details = (paths.postseason or {}).get(dive.game.get("id", ""))
        if details is not None:
            facts = post.parse_facts(result.run.text)
            if not facts:
                report.notes.append(f"{result.label}: no POSTSEASON_FACTS block.")
            post.save_facts({
                "game_id": dive.game.get("id", ""), "season": season, "week": week, "pull_timing": pull_timing,
                "category": details.get("category", ""), "game_name": details.get("name", ""),
                "cfp_round": details.get("round", ""), "home_team": dive.game.get("home_team", ""),
                "away_team": dive.game.get("away_team", ""), "head_coach_change": facts.get("head_coach_change"),
                "opt_outs": facts.get("opt_outs"), "home_layoff_days": dive.days_off[0],
                "away_layoff_days": dive.days_off[1], "recorded_at": now_text}, paths.db_path)
    log_analyzed_games(report.analyzed, paths.db_path)

    # Only this call's games' picks (a postseason run records each week's games separately)
    ids = {d.game.get("id", "") for d in dives}
    logged = log_picks([pk for pk in report.picks if pk.game_id in ids], paths.db_path, paths.picks_dir)
    report.logged += logged
    # Each pick's lines come from its OWN game's write-up: two games can have the same
    # selection text (e.g. "Under 43.5"), so lines are never pooled across games
    checks: dict[str, dict[tuple[str, str], str]] = {}
    probs: dict[str, dict[tuple[str, str], str]] = {}
    for dive in dives:
        game_id = dive.game.get("id", "")
        checks[game_id] = parse_pattern_checks(dive.result.run.text)
        probs[game_id] = parse_pick_lines(dive.result.run.text, "EST_WIN_PROB")
    for pick in logged:
        key = (pick.bet_type, pick.selection)
        game_checks, game_probs = checks.get(pick.game_id, {}), probs.get(pick.game_id, {})
        for name, found in (("PATTERN_CHECK", game_checks), ("EST_WIN_PROB", game_probs)):
            if key not in found:
                report.notes.append(f"{pick.away_team} at {pick.home_team}: {pick.selection} has no {name} line.")
        save_pick_extras(pick.pick_id, game_checks.get(key, ""), lessons.version, paths.db_path, game_probs.get(key, ""))


def _research_section(dives: list[_Dive], report: SIReport) -> tuple[str, list[str]]:
    lines = []
    for dive in dives:
        r = dive.result
        line = (f"{r.label}: {r.research_summary}, {r.run.cfbd_lookups} CFBD lookup(s); "
                f"{len(r.picks)} pick(s), {len(r.passes)} pass(es)"
                + (f", {len(r.deferrals)} deferred" if r.deferrals else ""))
        if r.run.ok and r.run.research_calls == 0:
            line += " — NO WEB RESEARCH, picks discarded"
        elif not r.run.ok:
            line += " — FAILED"
        lines.append(line)
    lines.append(f"Claude usage this run: {report.total_turns} turns, about ${report.total_cost_usd:.2f} "
                 f"at API list prices (not billed on a subscription). CFBD calls: {report.cfbd_calls}.")
    return ("Deep dives and research", lines)


def run_si_weekly_job(
    config: dict,
    client: OddsClient,
    cfbd: CFBDClient | None = None,
    week: int | None = None,
    season: int | None = None,
    now: datetime | None = None,
    model: str = DEFAULT_MODEL,
    claude_path: str = "",
    max_deep_dives: int | None = None,
    batch_size: int | None = None,
    paths: SIPaths | None = None,
    skip_game_ids: set[str] | None = None,
    postseason: "post.PostseasonRun | None" = None,
) -> SIReport:
    """
    The Self-Improving Tuesday run. Logs picks unattended; the caller sends the email.
    With `postseason` (from Week 16, 2026), a postseason run instead: see _run_postseason.

    Args:
        skip_game_ids: Games to leave out (the retry option passes the games
            that already have a completed deep dive).

    Raises:
        WeeklyJobError: If the run can't start (no rankings, or the odds pull failed).
    """
    fixed_now = now

    def clock() -> datetime:
        return fixed_now or datetime.now(timezone.utc)

    now = clock()
    paths = paths or default_paths()
    cfbd = cfbd or CFBDClient(cache_dir=SI_CFBD_CACHE_DIR)
    season = season or config.get("season", {}).get("year") or now.year
    week = current_week(config, now) if week is None else week
    report = SIReport(week=week, season=season)
    analysis = config.get("analysis", {})
    effort = analysis.get("deep_dive_effort", DEFAULT_DEEP_DIVE_EFFORT)
    calls_before = cfbd.calls_made

    # 1. Rankings (its own copy, so the two arms never write the same file) and SP+ (for the game records)
    rankings_status = update_rankings(paths.rankings_file, paths.rankings_archive, now=now)
    rankings = load_rankings(paths.rankings_file)
    if not rankings:
        raise WeeklyJobError(f"No rankings are available, so no games are in scope. {rankings_status.message}")
    base, _, warning = rankings_status.message.partition(" WARNING: ")
    report.notes.append(base)
    if warning:
        report.notes.append(f"WARNING: {warning}")
    ratings = load_ratings(save_dir=paths.ratings_dir)

    # 2. Odds: same scope rule as the Control
    try:
        all_games = client.fetch_odds(SPORT, snapshot_dir=paths.snapshots_dir)
    except Exception as e:
        raise WeeklyJobError(f"The odds pull failed: {e}")
    snapshot_time = clock()
    if postseason is not None:
        return _run_postseason(config, client, cfbd, report, all_games, snapshot_time, clock, fixed_now, rankings,
                               ratings, paths, postseason, model, claude_path, effort, max_deep_dives, batch_size,
                               calls_before, season)
    in_window = filter_by_window(all_games, SPORT, now=now)
    espn = load_espn_games(now)
    always_in = special_scope(in_window, espn[0])
    in_scope = sorted(filter_games(in_window, sport=SPORT, week=week, config=config, rankings=rankings,
                                   always_in=always_in),
                      key=lambda g: g.get("commence_time", ""))
    report.games_in_scope = len(in_scope)
    if always_in:
        report.notes.append("In scope whatever the rankings: " + "; ".join(
            f"{g['away_team']} vs {g['home_team']} ({always_in[g['id']]})" for g in in_scope if g.get("id") in always_in) + ".")
    statuses, schedule_warning = run_schedule_check(rankings, all_games, now, espn=espn)
    schedule = ("Ranked teams this week", schedule_section(statuses, schedule_warning))
    if not in_scope:
        report.notes.append("No ranked-team games were in scope, so no analysis was run.")
        report.sections.append(schedule)
        return report

    # 3. Sunday-noon line (bought from the historical endpoint if the Sunday pull was missed)
    sunday = load_sunday_snapshot(week, season, paths.sunday_dir)
    if sunday is None:
        try:
            buy_missed_sunday_lines(client, week, season, now, paths.sunday_dir)
            sunday = load_sunday_snapshot(week, season, paths.sunday_dir)
            report.notes.append("The Sunday-noon odds pull was missed, so it was bought from the historical endpoint (30 credits).")
        except Exception as e:
            report.notes.append(f"WARNING: no Sunday-noon line this week ({e}); line movement starts at Tuesday's pull.")
    sunday_games = sunday["games"] if sunday else []
    sunday_time = sunday["as_of"] if sunday else None

    # 4. Lessons and case cards
    lessons = load_lessons(week, season, paths.lessons_dir)
    if lessons is None:
        raise WeeklyJobError("No lessons and case cards are available for the Self-Improving deep dives.")
    report.notes.append(f"Lessons in use: {lessons.version} ({len(lessons.card_ids)} case cards).")
    if lessons.note:
        report.notes.append(f"WARNING: {lessons.note}")

    # 5. CFBD data for the week (shared by every game's pack)
    builder = PackBuilder(cfbd, season, week, now)
    builder.load()
    if builder.problems:
        report.notes.append("CFBD data not available for the pack: " + "; ".join(builder.problems))
    if getattr(builder, "drive_check", None):
        report.notes.append(drive_check_note(builder.drive_check))

    # 6. Deep dive every in-scope game, a few at a time
    cap = max_deep_dives if max_deep_dives is not None else analysis.get("deep_dive_cap", DEFAULT_DEEP_DIVE_CAP)
    size = max(1, batch_size if batch_size is not None else analysis.get("deep_dive_batch_size", DEFAULT_BATCH_SIZE))
    candidates = [g for g in in_scope if g.get("id") not in (skip_game_ids or set())]
    to_dive = candidates[:cap]
    if len(candidates) > cap:
        report.notes.append(f"{len(candidates)} games were in scope; the safety cap is {cap} deep dives, so these got none: "
                            + ", ".join(game_label(g) for g in candidates[cap:]) + ".")

    def dive(game: dict[str, Any]) -> _Dive:
        pulls = [("Sunday noon", sunday_time, find_same_game(game, sunday_games)), ("Tuesday", snapshot_time, game)]
        return dive_one(game, week, season, builder, cfbd, pulls, lessons, rankings, paths, "main",
                        model, claude_path, effort, fixed_now)

    dives: list[_Dive] = []
    for start in range(0, len(to_dive), size):
        batch = []
        for game in to_dive[start:start + size]:
            kickoff = kickoff_time(game)
            if kickoff is not None and kickoff <= clock():
                report.rejected.append(f"{game_label(game)}: skipped — the game kicked off before its deep dive started.")
            else:
                batch.append(game)
        if batch:
            with ThreadPoolExecutor(max_workers=size) as pool:
                dives += list(pool.map(dive, batch))

    for d in dives:
        r = d.result
        report.picks += r.picks
        report.passes += r.passes
        report.deferrals += r.deferrals
        report.rejected += r.rejected
        report.total_turns += r.run.num_turns
        report.total_cost_usd += r.run.cost_usd
        report.games.append({"game": r.label, "game_id": d.game.get("id", ""), "scan_flagged": None,
                             "picks": len(r.picks), "passes": len(r.passes), "deferrals": len(r.deferrals)})
        if d.pack_problems and d.pack_problems != builder.problems:
            report.notes.append(f"{r.label}: data pack — " + "; ".join(p for p in d.pack_problems if p not in builder.problems))
    report.deep_dived = [d.result.label for d in dives]
    report.cfbd_calls = cfbd.calls_made - calls_before

    rankings_info = load_rankings_file(paths.rankings_file)
    _record(dives, report, config, season, week, "main", snapshot_time, rankings_info, ratings, espn[0], lessons,
            model, paths)

    if len(report.picks) - len(report.logged):
        report.notes.append(f"{len(report.picks) - len(report.logged)} pick(s) were already logged and were not logged again.")
    if report.deferrals and uses_reruns(week, season):
        _schedule(dives, report, clock(), week, season, paths, attempt=1, deferred_in="standard")
    if report.deferrals:
        report.notes.append(f"{len(report.deferrals)} decision(s) deferred; each re-runs at the time shown under Deferred."
                            if uses_reruns(week, season) else
                            f"{len(report.deferrals)} decision(s) deferred to Thursday night's follow-up.")
    report.notes.append(f"{len(in_scope)} games in scope; {len(dives)} got a deep dive (no scan in this arm). "
                        f"Line movement from Sunday noon ({'a ' + sunday['source'] + ' pull' if sunday else 'none'}).")
    report.sections.append(_research_section(dives, report))
    fair_notes = [n for d in dives for n in d.result.notes]
    if fair_notes:
        report.sections.append(("Fair line and format notes", fair_notes))
    report.sections.append(schedule)
    if skip_game_ids:
        # A retry: keep the first run's decisions in the week's record, so Thursday sees every deferral
        prior = get_latest_session(SPORT, week, season, paths.picks_dir, stage="main")
        report.passes = prior["passes"] + report.passes
        report.deferrals = prior["deferrals"] + report.deferrals
        report.games = prior["games"] + report.games
        report.notes.insert(0, f"Retry run: {len(dives)} game(s) analyzed now; {len(skip_game_ids)} already had a "
                               f"completed deep dive from the first run.")
    log_session(SPORT, week, season, report.passes, report.rejected, paths.picks_dir, notes=report.notes,
                sections=report.sections, games=report.games, deferrals=report.deferrals, stage="main")
    return report


def _run_postseason(config: dict, client: OddsClient, cfbd: CFBDClient, report: SIReport, all_games: list[dict],
                    snapshot_time: datetime, clock, fixed_now: Optional[datetime], rankings: list[Any], ratings: Any,
                    paths: SIPaths, run: "post.PostseasonRun", model: str, claude_path: str, effort: str,
                    max_deep_dives: Optional[int], batch_size: Optional[int], calls_before: int, season: int) -> SIReport:
    """
    A postseason run (bowls and the CFP; the operator's design, Dec 11-13, 2026): the games src/postseason.py
    selects (bowls within 4 days of kickoff, CFP rounds from their run dates, none analyzed yet by this arm),
    each recorded under its own week with the run's own label as pull timing and pick moment, with the frozen
    Week 15 lessons, the most recent Sunday-noon line, the postseason data pack and prompt wording.
    """
    now = clock()
    analysis = config.get("analysis", {})
    sel = run.select(all_games, now)
    in_scope = sel.games
    report.games_in_scope = len(in_scope)
    report.notes += sel.waiting
    details = {}
    for g in in_scope:
        p = sel.info[g["id"]]
        kickoff = kickoff_time(g)
        details[g["id"]] = {"note": post.game_type_note(p, kickoff, now), "cfp": p.category == "cfp",
                            "run_timing": post.run_timing_text(kickoff, now),
                            "fallback_text": "24 hours before kickoff", "category": p.category, "name": p.name,
                            "round": p.cfp_round}
    paths = replace(paths, postseason=details)
    listing = [f"{post.run_timing_text(kickoff_time(g), now).capitalize()}: {g['away_team']} at {g['home_team']} "
               f"({details[g['id']]['name'] or details[g['id']]['category']})" for g in in_scope]
    schedule = ("Postseason games in this run", listing or ["None."])
    if not in_scope:
        report.nothing_to_do = True
        report.notes.append("No postseason games were due for analysis, so no deep dives were run.")
        report.sections.append(schedule)
        return report

    sunday = load_latest_sunday_snapshot(season, now, paths.sunday_dir)
    if sunday is None:
        report.notes.append("WARNING: no Sunday-noon line was found; line movement starts at this run's pull.")
    sunday_games = sunday["games"] if sunday else []
    sunday_time = sunday["as_of"] if sunday else None

    lessons = load_lessons(run.lessons_week, season, paths.lessons_dir)
    if lessons is None:
        raise WeeklyJobError("No lessons and case cards are available for the postseason deep dives.")
    report.notes.append(f"Lessons in use: {lessons.version} ({len(lessons.card_ids)} case cards), frozen at Week "
                        f"{run.lessons_week} for the postseason.")

    run_week = report.week
    builder = PackBuilder(cfbd, season, run_week, now, postseason=True)
    builder.load()
    if builder.problems:
        report.notes.append("CFBD data not available for the pack: " + "; ".join(builder.problems))

    cap = max_deep_dives if max_deep_dives is not None else analysis.get("deep_dive_cap", DEFAULT_DEEP_DIVE_CAP)
    size = max(1, batch_size if batch_size is not None else analysis.get("deep_dive_batch_size", DEFAULT_BATCH_SIZE))
    to_dive = in_scope[:cap]
    if len(in_scope) > cap:
        report.notes.append(f"{len(in_scope)} games were due; the safety cap is {cap} deep dives, so these wait for "
                            f"the next run: " + ", ".join(game_label(g) for g in in_scope[cap:]) + ".")

    def dive(game: dict[str, Any]) -> _Dive:
        week = current_week(config, kickoff_time(game) or now)
        pulls = [("Sunday noon", sunday_time, find_same_game(game, sunday_games)), ("This run", snapshot_time, game)]
        return dive_one(game, week, season, builder, cfbd, pulls, lessons, rankings, paths, "main",
                        model, claude_path, effort, fixed_now, pull_timing=run.label, allow_defer=True)

    dives: list[_Dive] = []
    for start in range(0, len(to_dive), size):
        batch = [g for g in to_dive[start:start + size] if (kickoff_time(g) or clock()) > clock()]
        if batch:
            with ThreadPoolExecutor(max_workers=size) as pool:
                dives += list(pool.map(dive, batch))

    for d in dives:
        r = d.result
        report.picks += r.picks
        report.passes += r.passes
        report.deferrals += r.deferrals
        report.rejected += r.rejected
        report.total_turns += r.run.num_turns
        report.total_cost_usd += r.run.cost_usd
        report.games.append({"game": r.label, "game_id": d.game.get("id", ""), "scan_flagged": None,
                             "picks": len(r.picks), "passes": len(r.passes), "deferrals": len(r.deferrals)})
        if d.pack_problems and d.pack_problems != builder.problems:
            report.notes.append(f"{r.label}: data pack — " + "; ".join(p for p in d.pack_problems if p not in builder.problems))
    report.deep_dived = [d.result.label for d in dives]
    report.cfbd_calls = cfbd.calls_made - calls_before

    rankings_info = load_rankings_file(paths.rankings_file)
    weeks = sorted({d.week for d in dives})
    week_of = {d.game.get("id", ""): d.week for d in dives}
    for week in weeks:
        group = [d for d in dives if d.week == week]
        _record(group, report, config, season, week, "main", snapshot_time, rankings_info, ratings, run.espn_games,
                lessons, model, paths, pull_timing=run.label)
        deferrals = [x for x in report.deferrals if week_of.get(x.get("game_id")) == week]
        if deferrals:
            _schedule(group, report, clock(), week, season, paths, attempt=1, deferred_in=run.label, deferrals=deferrals)
    if len(report.picks) - len(report.logged):
        report.notes.append(f"{len(report.picks) - len(report.logged)} pick(s) were already logged and were not logged again.")
    if report.deferrals:
        report.notes.append(f"{len(report.deferrals)} decision(s) deferred; each re-runs at the time shown under Deferred.")
    report.notes.append(f"{len(in_scope)} postseason game(s) due; {len(dives)} got a deep dive. Line movement from "
                        f"Sunday noon ({'a ' + sunday['source'] + ' pull, ' + _stamp(sunday['as_of']) if sunday else 'none'}).")
    report.sections.append(_research_section(dives, report))
    fair_notes = [n for d in dives for n in d.result.notes]
    if fair_notes:
        report.sections.append(("Fair line and format notes", fair_notes))
    report.sections.append(schedule)
    for week in weeks:
        ids = {gid for gid, w in week_of.items() if w == week}
        log_session(SPORT, week, season, [x for x in report.passes if x.get("game_id") in ids],
                    report.rejected if week == weeks[0] else [], paths.picks_dir, notes=report.notes,
                    sections=report.sections, games=[x for x in report.games if x.get("game_id") in ids],
                    deferrals=[x for x in report.deferrals if x.get("game_id") in ids], stage="main")
    return report


def run_si_followup_job(
    config: dict,
    client: OddsClient,
    cfbd: CFBDClient | None = None,
    week: int | None = None,
    season: int | None = None,
    now: datetime | None = None,
    model: str = DEFAULT_MODEL,
    claude_path: str = "",
    paths: SIPaths | None = None,
    rerun: bool = False,
) -> SIReport:
    """
    The Self-Improving Thursday follow-up on its own Tuesday deferrals.

    Does nothing at all (no API calls, no email) if nothing was deferred.
    """
    fixed_now = now

    def clock() -> datetime:
        return fixed_now or datetime.now(timezone.utc)

    now = clock()
    paths = paths or default_paths()
    season = season or config.get("season", {}).get("year") or now.year
    week = current_week(config, now) if week is None else week
    report = SIReport(week=week, season=season, stage="followup")
    if uses_reruns(week, season):
        report.nothing_to_do = True
        report.message = (f"From Week 10, 2026 the Self-Improving arm's deferrals re-run at the times their deep dives "
                          f"chose (scripts/si_rerun_job.py), so there is no Thursday follow-up for Week {week}.")
        return report

    tuesday = get_latest_session(SPORT, week, season, paths.picks_dir, stage="main")
    report.deferrals = tuesday["deferrals"]
    if not report.deferrals:
        report.nothing_to_do = True
        report.message = (f"Nothing was deferred in Week {week}'s Self-Improving run, so there is nothing to do. "
                          f"No API calls were made and no email was sent.")
        return report
    if not rerun and has_session(SPORT, week, season, "followup", paths.picks_dir):
        report.nothing_to_do = True
        report.message = f"Week {week}'s Self-Improving follow-up has already run, so it was not run again."
        return report

    cfbd = cfbd or CFBDClient(cache_dir=SI_CFBD_CACHE_DIR)
    calls_before = cfbd.calls_made
    try:
        thursday_games = client.fetch_odds(SPORT, snapshot_dir=paths.snapshots_dir)
    except Exception as e:
        raise WeeklyJobError(f"The odds pull for the Self-Improving follow-up failed: {e}")
    snapshot_time = clock()
    odds_games = {g.get("id"): g for g in thursday_games}

    rankings = load_rankings(paths.rankings_file)
    rankings_info = load_rankings_file(paths.rankings_file)
    ratings = load_ratings(save_dir=paths.ratings_dir)
    espn_games, espn_warning = load_espn_games(now)
    if espn_warning:
        report.notes.append(espn_warning)
    lessons = load_lessons(week, season, paths.lessons_dir)
    if lessons is None:
        raise WeeklyJobError("No lessons and case cards are available for the Self-Improving deep dives.")
    tuesday_records = {g.game_id: g for g in get_analyzed_games(SPORT, season, week, paths.db_path)
                       if g.pull_timing == "standard"}
    tuesday_snapshot = _tuesday_snapshot(paths, tuesday_records)
    sunday = load_sunday_snapshot(week, season, paths.sunday_dir)

    by_game: dict[str, list[dict]] = {}
    for item in report.deferrals:
        by_game.setdefault(item.get("game_id", ""), []).append(item)
    to_dive: list[tuple[dict, list[dict]]] = []
    for game_id, items in by_game.items():
        game = odds_games.get(game_id)
        label = items[0].get("game", "Unknown game")
        if game is None:
            report.rejected.append(f"{label}: no longer in the odds data, so the deferred decision(s) were not made.")
        elif kickoff_time(game) is not None and kickoff_time(game) <= now:
            report.rejected.append(f"{label}: kicked off before the follow-up, so the deferred decision(s) were not made.")
        else:
            to_dive.append((game, items))

    builder = PackBuilder(cfbd, season, week, now)
    if to_dive:
        builder.load()

    def dive(entry: tuple[dict, list[dict]]) -> _Dive:
        game, items = entry
        tuesday_record = tuesday_records.get(game.get("id", ""))
        pulls = [
            ("Sunday noon", sunday["as_of"] if sunday else None, find_same_game(game, sunday["games"]) if sunday else None),
            ("Tuesday", tuesday_snapshot[0], find_same_game(game, tuesday_snapshot[1]) if tuesday_snapshot[1] else None),
            ("Thursday", snapshot_time, game),
        ]
        return dive_one(game, week, season, builder, cfbd, pulls, lessons, rankings, paths, "followup",
                        model, claude_path, config.get("analysis", {}).get("deep_dive_effort", DEFAULT_DEEP_DIVE_EFFORT),
                        fixed_now, extra_note=followup_note(items, tuesday_record),
                        only_bet_types={str(i.get("bet_type", "")).lower() for i in items})

    dives: list[_Dive] = []
    if to_dive:
        with ThreadPoolExecutor(max_workers=DEFAULT_BATCH_SIZE) as pool:
            dives = list(pool.map(dive, to_dive))

    extra_passes: dict[str, list[dict]] = {}
    games_summary = []
    for (game, items), d in zip(to_dive, dives):
        r = d.result
        report.deep_dived.append(r.label)
        report.picks += r.picks
        report.rejected += r.rejected
        report.notes += r.notes
        report.total_turns += r.run.num_turns
        report.total_cost_usd += r.run.cost_usd
        passes = list(r.passes)
        decided = {p.bet_type for p in r.picks} | {str(p.get("bet_type", "")).lower() for p in passes}
        if r.run.ok and r.run.research_calls > 0:
            for item in items:
                bet = str(item.get("bet_type", "")).lower()
                if bet not in decided:
                    extra = {"game": r.label, "game_id": game.get("id", ""), "bet_type": bet, "scan_flagged": None,
                             "reason": "No final decision was given on Thursday, so it was treated as a pass."}
                    passes.append(extra)
                    extra_passes.setdefault(game.get("id", ""), []).append(extra)
        report.passes += passes
        games_summary.append({"game": r.label, "game_id": game.get("id", ""), "scan_flagged": None,
                              "picks": len(r.picks), "passes": len(passes)})
    report.cfbd_calls = cfbd.calls_made - calls_before
    _record(dives, report, config, season, week, "followup", snapshot_time, rankings_info, ratings, espn_games,
            lessons, model, paths, extra_passes)

    report.notes.insert(0, f"Thursday follow-up on {len(report.deferrals)} decision(s) deferred in Tuesday's "
                           f"Self-Improving run: {len(report.picks)} pick(s), {len(report.passes)} pass(es).")
    report.sections.append(("Deferred on Tuesday", [
        f"{item.get('game', '?')} ({(item.get('bet_type') or '').capitalize()}): {item.get('reason', '')}"
        + (f" Waiting for: {item['waiting_for']}." if item.get("waiting_for") else "")
        + (f" Tuesday said it would bet: {item['pick_if']}" if item.get("pick_if") else "")
        for item in report.deferrals
    ]))
    report.sections.append(_research_section(dives, report))
    log_session(SPORT, week, season, report.passes, report.rejected, paths.picks_dir, notes=report.notes,
                sections=report.sections, games=games_summary, stage="followup")
    return report


def _schedule(dives: list[_Dive], report: SIReport, now: datetime, week: int, season: int, paths: SIPaths,
              attempt: int, deferred_in: str, deferrals: Optional[list[dict]] = None,
              moved_from: Optional[dict[str, dict]] = None) -> list[dict]:
    """
    Put deferrals on the re-run schedule (each at its chosen time; see reruns.py).
    A deferral with no time left before kickoff becomes a pass. Returns the items scheduled.
    """
    deferrals = report.deferrals if deferrals is None else deferrals
    texts, kickoffs = {}, {}
    for d in dives:
        game_id = d.game.get("id", "")
        kickoffs[game_id] = kickoff_time(d.game)
        for bet, text in rerun_lines(d.result.run.text).items():
            texts[(game_id, bet)] = text
    scheduled, no_time = schedule_deferrals(deferrals, kickoffs, texts, now, week, season, paths.root,
                                            attempt=attempt, deferred_in=deferred_in, moved_from=moved_from,
                                            postseason=paths.postseason)
    for d in deferrals:
        if d.get("rerun_note"):
            report.notes.append(f"{d.get('game', '?')} ({str(d.get('bet_type', '')).capitalize()}): {d['rerun_note']}.")
    for d in no_time:
        if d in report.deferrals:
            report.deferrals.remove(d)
        report.passes.append({"game": d.get("game", ""), "game_id": d.get("game_id", ""), "bet_type": d.get("bet_type", ""),
                              "scan_flagged": None,
                              "reason": f"Deferred ({d.get('reason', '')}), but no time was left for a re-run before "
                                        f"kickoff, so it is a pass."})
    return scheduled


def rerun_note(items: list[dict], record: Optional[AnalyzedGame], now: datetime, latest_text: str,
               movable: list[str], away: str, home: str) -> str:
    """The context given to a re-run deep dive."""
    lines = []
    for item in items:
        line = f"- {item['bet_type'].capitalize()}: {item.get('reason', '')}"
        if item.get("waiting_for"):
            line += f" Waiting for: {item['waiting_for']}."
        if item.get("pick_if"):
            line += f" It said it would bet: {item['pick_if']}"
        line += f" (Deferred {format_et(datetime.fromisoformat(item['deferred_at']))}"
        line += "; this is its second look, after it was moved once.)" if item.get("attempt", 1) > 1 else ".)"
        lines.append(line)
    post_item = next((i for i in items if i.get("postseason")), None)
    if post_item is not None:
        # Postseason (from Week 16, 2026): a CFP game's re-run may be moved twice in all
        left = min(i.get("max_attempts", MAX_ATTEMPTS) - i.get("attempt", 1) for i in items if i["bet_type"] in movable) \
            if movable else 0
        reschedule = SI_RESCHEDULE_ALLOWED_POST.format(
            latest_rerun=latest_text, away_team=away, home_team=home,
            movable=", ".join(b.capitalize() for b in movable), moves_left="once more" if left == 1 else "up to twice more",
            after_move="That later re-run must PICK or PASS." if left == 1 else
            "If the news still hasn't come out then, you may move it once more.") if movable else SI_RESCHEDULE_NOT_ALLOWED_POST
    elif movable:
        reschedule = SI_RESCHEDULE_ALLOWED.format(latest_rerun=latest_text, away_team=away, home_team=home,
                                                  movable=", ".join(b.capitalize() for b in movable))
    else:
        reschedule = SI_RESCHEDULE_NOT_ALLOWED
    return SI_RERUN_NOTE.format(now=format_et(now), items="\n".join(lines),
                                fair_line=fair_line_text(record) if record else "none recorded",
                                reschedule=reschedule)


def run_si_rerun_batch(
    config: dict,
    client: OddsClient,
    items: list[dict],
    label: str,
    cfbd: CFBDClient | None = None,
    now: datetime | None = None,
    model: str = DEFAULT_MODEL,
    claude_path: str = "",
    paths: SIPaths | None = None,
    earlier_pulls: Optional[list[tuple[str, datetime, list[dict]]]] = None,
    missed: Optional[list[dict]] = None,
) -> SIReport:
    """
    Re-run the deep dive on the deferred bet types that are due (all from one
    week), side by side, log the picks, and put any moved bet type back on the
    schedule. The caller sends the email.

    Args:
        items: The due schedule items (already marked running by reruns.claim_due).
        label: This re-run's pull timing ('rerun_20261105T2015'), recorded on its picks and game records.
        earlier_pulls: Our books' boards at the week's earlier checkpoints, for the line movement
            table (label, when, games), never including Pinnacle; the caller provides them.
        missed: Items it was too late for (passes; listed in the email).
    """
    fixed_now = now

    def clock() -> datetime:
        return fixed_now or datetime.now(timezone.utc)

    now = clock()
    paths = paths or default_paths()
    week, season = (items or missed)[0]["week"], (items or missed)[0]["season"]
    report = SIReport(week=week, season=season, stage="rerun")
    missed = list(missed or [])
    for item in missed:
        report.passes.append({"game": item["game"], "game_id": item["game_id"], "bet_type": item["bet_type"],
                              "scan_flagged": None, "reason": item.get("result_note", "Too late for a re-run: a pass.")})
    if not items:
        report.notes.insert(0, f"No re-run could be made: {len(missed)} deferred decision(s) ran out of time.")
        report.sections.append(_deferred_section(missed, "Deferred decisions it was too late for"))
        log_session(SPORT, week, season, report.passes, report.rejected, paths.picks_dir, notes=report.notes,
                    sections=report.sections, games=[], stage="rerun")
        return report

    cfbd = cfbd or CFBDClient(cache_dir=SI_CFBD_CACHE_DIR)
    calls_before = cfbd.calls_made
    try:
        games_now = client.fetch_odds(SPORT, snapshot_dir=paths.snapshots_dir)
    except Exception as e:
        raise WeeklyJobError(f"The odds pull for the Self-Improving re-run failed: {e}")
    snapshot_time = clock()
    odds_games = {g.get("id"): g for g in games_now}

    rankings = load_rankings(paths.rankings_file)
    rankings_info = load_rankings_file(paths.rankings_file)
    ratings = load_ratings(save_dir=paths.ratings_dir)
    espn_games, espn_warning = load_espn_games(now)
    if espn_warning:
        report.notes.append(espn_warning)
    # Postseason deferrals (from Week 16, 2026) carry their game's details: the postseason prompt wording,
    # the frozen lessons and the most recent Sunday-noon line
    post_details = {i["game_id"]: i["postseason"] for i in items if i.get("postseason")}
    if post_details:
        paths = replace(paths, postseason=post_details)
    lessons = load_lessons(15 if post_details else week, season, paths.lessons_dir)
    if lessons is None:
        raise WeeklyJobError("No lessons and case cards are available for the Self-Improving deep dives.")
    records = {(g.game_id, g.pull_timing): g for g in get_analyzed_games(SPORT, season, week, paths.db_path)}
    tuesday_records = {gid: g for (gid, timing), g in records.items() if timing == "standard"}
    tuesday_snapshot = _tuesday_snapshot(paths, tuesday_records)
    sunday = (load_latest_sunday_snapshot(season, now, paths.sunday_dir) if post_details
              else load_sunday_snapshot(week, season, paths.sunday_dir))

    by_game: dict[str, list[dict]] = {}
    for item in items:
        by_game.setdefault(item["game_id"], []).append(item)
    to_dive: list[tuple[dict, list[dict]]] = []
    for game_id, group in by_game.items():
        game = odds_games.get(game_id)
        kickoff = kickoff_time(game) if game else None
        if game is None or (kickoff is not None and too_late(now, kickoff)):
            why = ("is no longer in the odds data" if game is None
                   else f"kicks off {format_et(kickoff)}, less than 90 minutes from now")
            for item in group:
                note = f"The game {why}, so the deferred decision was not made: a pass."
                finish(paths.root, item, status="missed", result="pass", ran_in=label, finished_at=now.isoformat(),
                       result_note=note)
                report.passes.append({"game": item["game"], "game_id": game_id, "bet_type": item["bet_type"],
                                      "scan_flagged": None, "reason": note})
                missed.append(item)
        else:
            to_dive.append((game, group))

    builder = PackBuilder(cfbd, season, week, now, **({"postseason": True} if post_details else {}))
    if to_dive:
        builder.load()
    effort = config.get("analysis", {}).get("deep_dive_effort", DEFAULT_DEEP_DIVE_EFFORT)
    tuesday_time = tuesday_snapshot[0]

    def dive(entry: tuple[dict, list[dict]]) -> _Dive:
        game, group = entry
        pulls = [
            ("Sunday noon", sunday["as_of"] if sunday else None, find_same_game(game, sunday["games"]) if sunday else None),
            ("Tuesday", tuesday_time, find_same_game(game, tuesday_snapshot[1]) if tuesday_snapshot[1] else None),
        ]
        for name, when, board in earlier_pulls or []:
            if (tuesday_time is None or when > tuesday_time) and when < snapshot_time:
                pulls.append((name, when, find_same_game(game, board)))
        pulls.append(("Now", snapshot_time, game))
        movable = [i["bet_type"] for i in group if i.get("attempt", 1) < i.get("max_attempts", MAX_ATTEMPTS)]
        record = records.get((game.get("id", ""), group[0].get("deferred_in", "standard"))) or \
            tuesday_records.get(game.get("id", ""))
        kickoff = kickoff_time(game)
        note = rerun_note(group, record, now, format_et(latest_rerun(kickoff)) if kickoff else "90 minutes before kickoff",
                          movable, game.get("away_team", ""), game.get("home_team", ""))
        return dive_one(game, week, season, builder, cfbd, pulls, lessons, rankings, paths, "rerun",
                        model, claude_path, effort, fixed_now, extra_note=note,
                        only_bet_types={i["bet_type"] for i in group}, pull_timing=label, allow_defer=bool(movable))

    dives: list[_Dive] = []
    if to_dive:
        with ThreadPoolExecutor(max_workers=max(1, len(to_dive))) as pool:
            dives = list(pool.map(dive, to_dive))

    extra_passes: dict[str, list[dict]] = {}
    moves: list[dict] = []
    moved_from: dict[str, dict] = {}
    games_summary = []
    recorded: list[_Dive] = []
    for (game, group), d in zip(to_dive, dives):
        r = d.result
        game_id = game.get("id", "")
        report.deep_dived.append(r.label)
        report.total_turns += r.run.num_turns
        report.total_cost_usd += r.run.cost_usd
        if not (r.run.ok and r.run.research_calls > 0):
            error = r.rejected[0] if r.rejected else "the deep dive failed"
            for item in group:
                again = release_failed(paths.root, item, error, clock())
                report.notes.append(f"{r.label} ({item['bet_type'].capitalize()}): the re-run failed ({error}); "
                                    + ("it will be tried again at the next quarter hour." if again
                                       else "it failed twice, so no decision was made (a pass)."))
            report.rejected += r.rejected
            continue
        recorded.append(d)
        report.picks += r.picks
        report.rejected += r.rejected
        report.notes += r.notes
        passes = list(r.passes)
        movable = {i["bet_type"] for i in group if i.get("attempt", 1) < i.get("max_attempts", MAX_ATTEMPTS)}
        bets = {i["bet_type"] for i in group}
        kept_moves = []
        for m in r.deferrals:
            bet = str(m.get("bet_type", "")).lower()
            if bet in movable:
                kept_moves.append(m)
                moved_from[f"{game_id}:{bet}"] = next(i for i in group if i["bet_type"] == bet)
            elif bet in bets:
                report.notes.append(f"{r.label} ({bet.capitalize()}): it was already moved once, so the new deferral "
                                    f"was treated as a pass.")
            else:
                report.notes.append(f"{r.label} ({bet.capitalize()}): a deferral on a bet type that wasn't "
                                    f"deferred was ignored (decided earlier).")
        r.deferrals = kept_moves
        moves += kept_moves
        decided = {p.bet_type for p in r.picks} | {str(p.get("bet_type", "")).lower() for p in passes} | \
            {str(m.get("bet_type", "")).lower() for m in kept_moves}
        for bet in sorted(bets - decided):
            extra = {"game": r.label, "game_id": game_id, "bet_type": bet, "scan_flagged": None,
                     "reason": "No final decision was given at the re-run, so it was treated as a pass."}
            passes.append(extra)
            extra_passes.setdefault(game_id, []).append(extra)
        report.passes += passes
        games_summary.append({"game": r.label, "game_id": game_id, "scan_flagged": None,
                              "picks": len(r.picks), "passes": len(passes), "deferrals": len(kept_moves)})
        for item in group:
            bet = item["bet_type"]
            if any(p.bet_type == bet for p in r.picks):
                finish(paths.root, item, status="done", result="pick", ran_in=label, finished_at=clock().isoformat())
            elif bet in {str(m.get("bet_type", "")).lower() for m in kept_moves}:
                finish(paths.root, item, status="moved", result="moved", ran_in=label, finished_at=clock().isoformat())
            else:
                finish(paths.root, item, status="done", result="pass", ran_in=label, finished_at=clock().isoformat())
    report.cfbd_calls = cfbd.calls_made - calls_before
    _record(recorded, report, config, season, week, "rerun", snapshot_time, rankings_info, ratings, espn_games,
            lessons, model, paths, extra_passes, pull_timing=label)
    report.deferrals = moves
    if moves:
        _schedule(recorded, report, clock(), week, season, paths, attempt=MAX_ATTEMPTS, deferred_in=label,
                  deferrals=moves, moved_from=moved_from)

    report.notes.insert(0, f"Re-run of {len(items)} deferred decision(s) ({format_et(snapshot_time)}): "
                           f"{len(report.picks)} pick(s), {len(report.passes)} pass(es)"
                           + (f", {len(report.deferrals)} moved to a later re-run" if report.deferrals else "") + ".")
    report.sections.append(_deferred_section(items, "Deferred decisions in this re-run"))
    if missed:
        report.sections.append(_deferred_section(missed, "Deferred decisions it was too late for"))
    still = pending_lines(paths.root, week, season)
    if still:
        report.sections.append(("Still scheduled this week", still))
    report.sections.append(_research_section(dives, report))
    log_session(SPORT, week, season, report.passes, report.rejected, paths.picks_dir, notes=report.notes,
                sections=report.sections, games=games_summary, deferrals=report.deferrals, stage="rerun")
    return report


def _deferred_section(items: list[dict], title: str) -> tuple[str, list[str]]:
    return (title, [
        f"{i.get('game', '?')} ({i['bet_type'].capitalize()}), due {i.get('rerun_at_text', '?')}: {i.get('reason', '')}"
        + (f" Waiting for: {i['waiting_for']}." if i.get("waiting_for") else "")
        + (f" Said it would bet: {i['pick_if']}" if i.get("pick_if") else "")
        + (" (second look, after a move)" if i.get("attempt", 1) > 1 else "")
        for i in items
    ])


def _tuesday_snapshot(paths: SIPaths, records: dict[str, AnalyzedGame]) -> tuple[Optional[datetime], list[dict]]:
    """The odds pull the Tuesday run used (the newest snapshot saved at or before its records' snapshot time)."""
    times = [r.market_snapshot_time for r in records.values() if r.market_snapshot_time is not None]
    if not times:
        return None, []
    target = max(times)
    best: tuple[Optional[datetime], list[dict]] = (None, [])
    for path in sorted(paths.snapshots_dir.glob(f"{SPORT}_*.json")):
        try:
            data = json.loads(path.read_text())
            taken = datetime.fromisoformat(str(data.get("fetched_at"))).replace(tzinfo=timezone.utc)
        except (OSError, ValueError, TypeError):
            continue
        if taken <= target + _GRACE and (best[0] is None or taken > best[0]):
            best = (taken, fee_adjust_games(data.get("games", []), taken))
    return best

