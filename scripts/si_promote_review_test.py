#!/usr/bin/env python3
"""
Promote a Review Test — Self-Improving arm (the operator's OK only)

After scripts/si_review_test.py has built new reviews, case cards and a
week's lessons in a temporary folder, and the operator has audited them,
this moves exactly that output into the real arm, so what was audited is
what the deep dives use (running the reviews again would give different
text):

  - the staged reviews are added to the arm's database as the newest review
    of each pick (earlier reviews are kept, as always; nothing is deleted);
  - the week's current lessons file is moved to lessons/superseded/, and the
    staged lessons, cards.json and cards_retired.json replace the current
    ones (the retired cards stay in cards_retired.json);
  - the weekly review files and CSV exports are rewritten.

No email (send the re-review emails afterwards with
review_job.py --email-only --rerun-note). Refuses if the real lessons or
cards changed after the test copied them, or if the staged lessons build
fell back to plain cards.

Usage:
  python scripts/si_promote_review_test.py --root <the test's folder> --lessons-week 10 --reason "why" --dry-run
  python scripts/si_promote_review_test.py --root <the test's folder> --lessons-week 10 --reason "why"
"""

import argparse
import json
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

# Add project root to path
sys.path.insert(0, str(Path(__file__).parent.parent))

from src.arms import SELF_IMPROVING
from src.exports import write_exports
from src.review_job import write_week_file
from src.review_log import _reviews_in_order, save_review
from src.self_improving.lessons import SI_LESSONS_DIR

SPORT = "ncaaf"
LESSON_FILES = ("cards.json", "cards_retired.json")


def promote(root: Path, week: int, season: int, reason: str, dry_run: bool = False,
            db_path: Path | None = None, lessons_dir: Path | None = None,
            reviews_dir: Path | None = None) -> list[str]:
    """Move a review test's output into the arm. Returns what was (or would be) done; raises ValueError if unsafe."""
    db_path = db_path or SELF_IMPROVING.db_path
    lessons_dir = lessons_dir or SI_LESSONS_DIR
    staged_db, staged_lessons = root / "test" / "cfb_agent.db", root / "test" / "lessons"
    summary = json.loads((root / "summary.json").read_text())
    stat = (root / "test").stat()
    started = datetime.fromtimestamp(getattr(stat, "st_birthtime", stat.st_ctime), tz=timezone.utc)
    if not reason.strip():
        raise ValueError("A reason is required.")

    staged_week = staged_lessons / f"{SPORT}_{season}_week_{week}.json"
    week_data = json.loads(staged_week.read_text())
    if week_data.get("method") != "rebuilt":
        raise ValueError(f"The staged Week {week} lessons were not rebuilt (method: {week_data.get('method')}).")
    for name in (*LESSON_FILES, f"{SPORT}_{season}_week_{week}.json"):
        real = lessons_dir / name
        if real.exists() and datetime.fromtimestamp(real.stat().st_mtime, tz=timezone.utc) > started:
            raise ValueError(f"{real} changed after the test copied it; run the test again.")

    staged = [r for r in _reviews_in_order(SPORT, season, None, staged_db)
              if r.prompt_version == summary["prompt_version"] and r.reviewed_at >= started]
    existing = {(r.pick_id, r.reviewed_at) for r in _reviews_in_order(SPORT, season, None, db_path)}
    new = [r for r in staged if (r.pick_id, r.reviewed_at) not in existing]
    if any(r.verdict == "unclear" for r in new):
        raise ValueError("A staged review is 'unclear' (failed); redo it in the test before promoting.")
    done = [f"{len(new)} staged review(s) ({summary['prompt_version']}) added as the newest review of each pick"
            + (f"; {len(staged) - len(new)} already there" if len(staged) != len(new) else "")]
    current = lessons_dir / staged_week.name
    old_version = json.loads(current.read_text()).get("version", "unknown") if current.exists() else None
    if old_version:
        done.append(f"Week {week} lessons {old_version} moved to lessons/superseded/; "
                    f"staged {week_data.get('version')} put in place")
    done.append(f"cards.json ({len(json.loads((staged_lessons / 'cards.json').read_text()))} cards) and "
                "cards_retired.json replaced by the staged ones")
    if dry_run:
        return ["(dry run) " + line for line in done]

    for record in new:
        save_review(record, db_path)
    if old_version:
        superseded = lessons_dir / "superseded" / f"{current.stem}_{old_version}.json"
        superseded.parent.mkdir(parents=True, exist_ok=True)
        current.rename(superseded)
    week_data["rebuild_reason"] = reason.strip()
    week_data["promoted_from"] = str(root)
    (lessons_dir / staged_week.name).write_text(json.dumps(week_data, indent=2))
    for name in LESSON_FILES:
        shutil.copy(staged_lessons / name, lessons_dir / name)
    for wk in sorted({r.week for r in new}):
        write_week_file(SPORT, season, wk, db_path, reviews_dir or SELF_IMPROVING.reviews_dir)
    return done


def main() -> int:
    parser = argparse.ArgumentParser(description="Promote an audited review test into the Self-Improving arm.")
    parser.add_argument("--root", required=True, help="The review test's folder (si_review_test.py prints it)")
    parser.add_argument("--lessons-week", type=int, required=True)
    parser.add_argument("--season", type=int, default=2026)
    parser.add_argument("--reason", required=True, help="Why (recorded in the lessons file)")
    parser.add_argument("--dry-run", action="store_true", help="Say what would happen; change nothing")
    args = parser.parse_args()
    try:
        lines = promote(Path(args.root), args.lessons_week, args.season, args.reason, args.dry_run)
    except (ValueError, OSError) as e:
        print(f"\nERROR: {e}")
        return 1
    print()
    for line in lines:
        print(f"  {line}")
    if not args.dry_run:
        write_exports(SPORT, args.season, SELF_IMPROVING.db_path, SELF_IMPROVING.exports_dir)
        print("  CSV exports updated. No email was sent.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
