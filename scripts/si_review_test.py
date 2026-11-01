#!/usr/bin/env python3
"""
Review Test — Self-Improving arm (nothing real is changed)

Tries a new review prompt on the Self-Improving arm before it is used for
real: re-reviews the arm's graded picks from the chosen weeks, then builds
the next week's lessons and case cards from those new reviews, all in a
temporary folder. Optionally (--baseline) it also builds the same week's
lessons from the CURRENT reviews in a second copy, so the two lessons lists
can be compared side by side (what Monday's rebuild would make either way).

Everything goes to a new temporary folder (printed at the start), with
comparison.md listing each pick's old and new verdict and both lessons
lists. The real database, reviews, cards and lessons are only read. No
email. Odds credits: none. CFBD: game facts come from the saved cache.

Usage:
  python scripts/si_review_test.py --weeks 6 7 8 9 --lessons-week 10 --baseline
"""

import argparse
import json
import logging
import shutil
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

# Add project root to path
sys.path.insert(0, str(Path(__file__).parent.parent))

from scripts.weekly_job import load_env_file
from src.arms import SELF_IMPROVING
from src.cfbd_client import CFBDClient
from src.claude_runner import DEFAULT_DEEP_DIVE_EFFORT, DEFAULT_MODEL, find_claude
from src.config_loader import load_config
from src.grading import format_clv_pct
from src.pick_logger import get_picks
from src.review_job import review_prompt_version, run_review_job
from src.review_log import get_reviews
from src.self_improving.lessons import SI_LESSONS_DIR, load_lessons, rebuild_lessons, retire_cards

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger(__name__)

SPORT = "ncaaf"


def copy_arm(folder: Path) -> tuple[Path, Path]:
    """A private copy of the arm's database and lessons folder (sessions left out). Returns (db, lessons)."""
    folder.mkdir(parents=True)
    db = folder / "cfb_agent.db"
    shutil.copy(SELF_IMPROVING.db_path, db)
    lessons = folder / "lessons"
    shutil.copytree(SI_LESSONS_DIR, lessons, ignore=shutil.ignore_patterns("sessions"))
    return db, lessons


def build_lessons(week: int, season: int, db: Path, lessons: Path, config: dict, claude_path: str, model: str):
    return rebuild_lessons(week, season, model=model,
                           effort=config.get("analysis", {}).get("deep_dive_effort", DEFAULT_DEEP_DIVE_EFFORT),
                           claude_path=claude_path, db_path=db, directory=lessons,
                           save_dir=lessons.parent / "lessons_sessions")


def comparison(weeks: list[int], season: int, old: dict, new: dict, picks: dict, lessons_week: int,
               test_lessons: Path, baseline_lessons: Path | None) -> str:
    """The comparison file: each pick's old and new review, then the lessons list(s)."""
    out = [f"# Self-Improving review test — Weeks {weeks[0]}–{weeks[-1]}, {season}", "",
           f"New review prompt: `{review_prompt_version()}`. Made {datetime.now().strftime('%a %b %d, %I:%M %p')}.",
           "Nothing here was saved to the real arm.", "",
           "| Week | Pick | Result | CLV % book / median / Pinnacle fair | Old verdict | New verdict |",
           "|---|---|---|---|---|---|"]
    changed = 0
    for pid in sorted(new, key=lambda i: (picks[i].week, picks[i].commence_time or datetime.min.replace(tzinfo=timezone.utc))):
        p, n, o = picks[pid], new[pid], old.get(pid)
        before = f"{o.verdict} ({o.confidence})" if o else "none"
        after = f"{n.verdict} ({n.confidence})"
        if o is None or o.verdict != n.verdict:
            changed += 1
            after = f"**{after}**"
        pinn = "NM" if p.clv_pct_pinnacle is None else format_clv_pct(p.clv_pct_pinnacle)
        out.append(f"| {p.week} | {p.away_team} at {p.home_team}: {p.selection} ({p.bookmaker} {p.odds:+d}, "
                   f"{p.unit_size:g}u) | {p.result} | {format_clv_pct(p.clv_pct_same_book)} / "
                   f"{format_clv_pct(p.clv_pct_consensus)} / {pinn} | {before} | {after} |")
    out += ["", f"Verdicts changed: {changed} of {len(new)} (bold).", ""]
    for pid in sorted(new, key=lambda i: (picks[i].week, i)):
        p, n, o = picks[pid], new[pid], old.get(pid)
        out += [f"## Week {p.week}: {p.away_team} at {p.home_team} — {p.selection}", "",
                f"**Old ({o.prompt_version if o else 'none'}): {o.verdict if o else 'none'}.** {o.summary if o else ''}", "",
                f"**New: {n.verdict} ({n.confidence}).** {n.summary}", ""]
        out += [f"- {e}" for e in n.key_evidence] + [""]
    for title, folder in (("Lessons built from the NEW reviews", test_lessons),
                          ("Lessons built from the CURRENT reviews (baseline)", baseline_lessons)):
        if folder is None:
            continue
        lesson_set = load_lessons(lessons_week, season, folder)
        out += [f"# {title} — Week {lessons_week}", ""]
        out += [lesson_set.lessons if lesson_set else "(not built — see the run's messages)", ""]
    return "\n".join(out)


def main() -> int:
    parser = argparse.ArgumentParser(description="Test a review prompt on the Self-Improving arm (temporary copies only).")
    parser.add_argument("--weeks", type=int, nargs="+", required=True, help="Weeks whose graded picks are re-reviewed")
    parser.add_argument("--lessons-week", type=int, required=True, help="The week whose lessons are then built")
    parser.add_argument("--season", type=int, default=None)
    parser.add_argument("--baseline", action="store_true",
                        help="Also build the lessons from the current reviews, in a second copy, for comparison")
    parser.add_argument("--model", default=DEFAULT_MODEL)
    args = parser.parse_args()
    weeks = sorted(args.weeks)

    load_env_file()
    try:
        config = load_config()
    except FileNotFoundError as e:
        print(f"\nERROR: {e}")
        return 1
    season = args.season or config.get("season", {}).get("year") or datetime.now(timezone.utc).year
    claude_path = find_claude(config.get("claude", {}).get("path", "")) or ""

    root = Path(tempfile.mkdtemp(prefix="cfb-agent-si-review-test-"))
    print(f"\n  REVIEW TEST — everything goes to {root}; the real arm is only read.")
    test_db, test_lessons = copy_arm(root / "test")
    baseline_db = baseline_lessons = None
    if args.baseline:
        baseline_db, baseline_lessons = copy_arm(root / "baseline")

    picks = {p.pick_id: p for p in get_picks(sport=SPORT, season=season, db_path=test_db)
             if p.week in weeks and p.result is not None}
    old = {pid: r for pid, r in get_reviews(SPORT, season, db_path=test_db).items() if pid in picks}
    print(f"  {len(picks)} graded pick(s) in Weeks {', '.join(map(str, weeks))}; "
          f"new review prompt {review_prompt_version()}")

    with ThreadPoolExecutor(max_workers=2) as pool:
        # The baseline lessons need no new reviews, so they are built while the reviews run
        baseline = (pool.submit(build_lessons, args.lessons_week, season, baseline_db, baseline_lessons,
                                config, claude_path, args.model) if args.baseline else None)
        report = run_review_job(
            config, season, sport=SPORT, pick_ids=list(picks), rerun=True, model=args.model,
            claude_path=claude_path, cfbd=CFBDClient(), db_path=test_db, reviews_dir=root / "test" / "reviews",
            deep_dives_dir=SELF_IMPROVING.deep_dives_dir, save_dir=root / "test" / "review_sessions",
        )
        print(f"\n  {report.message}")
        for problem in report.problems:
            print(f"  ! {problem}")

        # Cards of the re-reviewed weeks are retired in the test copy, so they are written again
        for week in weeks:
            retire_cards(week, f"review test of {review_prompt_version()}", test_lessons)
        test = build_lessons(args.lessons_week, season, test_db, test_lessons, config, claude_path, args.model)
        print(f"  Test lessons: {test.message}")
        if baseline is not None:
            print(f"  Baseline lessons: {baseline.result().message}")

    new = {pid: r for pid, r in get_reviews(SPORT, season, db_path=test_db).items() if pid in picks}
    path = root / "comparison.md"
    path.write_text(comparison(weeks, season, old, new, picks, args.lessons_week, test_lessons, baseline_lessons))
    summary = {"root": str(root), "prompt_version": review_prompt_version(), "reviews": len(new),
               "changed": sum(1 for pid in new if old.get(pid) is None or old[pid].verdict != new[pid].verdict)}
    (root / "summary.json").write_text(json.dumps(summary, indent=2))
    print(f"\n  Comparison: {path}\n\nDone.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
