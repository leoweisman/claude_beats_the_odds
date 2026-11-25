#!/usr/bin/env python3
"""
How far along a weekly deep-dive run is, for both arms (the operator's request, Nov 18, 2026).

Read only: it looks at the files each deep dive already writes (its prompt when it starts, its write-up
when it finishes) and the job's log for how many games are in scope. It never touches a running job.

Usage:
  python scripts/progress.py              # both arms, once
  python scripts/progress.py --watch      # refresh every 15 seconds (Ctrl-C to stop)
  python scripts/progress.py --log <file> # a run started by hand, logged somewhere else
"""

import argparse
import re
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from src.arms import CONTROL, OPTION_B, SELF_IMPROVING

LOGS = Path(__file__).parent.parent / "logs"
ARM_LOGS = {CONTROL.key: LOGS / "weekly_job.log", SELF_IMPROVING.key: LOGS / "self_improving_weekly_job.log",
            OPTION_B.key: LOGS / "option_b_weekly_job.log"}
RUN_GAP = timedelta(hours=2)            # deep dives this far apart belong to different runs
STAMP = re.compile(r"^(\d{8}_\d{6})_(.+)_prompt\.md$")
SCOPE = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d).*Filtered \d+ → (\d+) in-scope games")
WIDTH = 24


def _games(folder: Path) -> list[dict]:
    """Each deep dive in the latest run in this folder: name, start, finish (None while running), attempts."""
    found = []
    for prompt in folder.glob("*_prompt.md"):
        m = STAMP.match(prompt.name)
        if not m:
            continue
        prefix = prompt.name[: -len("_prompt.md")]
        write_up = folder / f"{prefix}.md"
        found.append(dict(
            name=m.group(2).replace("_", " ").title().replace(" At ", " at "),
            start=datetime.fromtimestamp(prompt.stat().st_mtime),
            end=datetime.fromtimestamp(write_up.stat().st_mtime) if write_up.exists() else None,
            failed_attempts=len(list(folder.glob(f"{prefix}_attempt*.jsonl"))) - (1 if write_up.exists() else 0),
        ))
    found.sort(key=lambda g: g["start"])
    run = []
    for g in found:                       # keep only the last run (deep dives started close together)
        if run and g["start"] - run[-1]["start"] > RUN_GAP:
            run = []
        run.append(g)
    return run


def _in_scope(log: Path, since: datetime) -> int | None:
    """The number of in-scope games the run's log reported, if it is from this run."""
    if not log or not log.exists():
        return None
    total = None
    for line in log.read_text(errors="ignore").splitlines()[-5000:]:
        m = SCOPE.match(line)
        if m and datetime.fromisoformat(m.group(1)) >= since - timedelta(minutes=10):
            total = int(m.group(2))
    return total


def report(arm, log: Path | None) -> list[str]:
    weeks = sorted(arm.deep_dives_dir.glob("ncaaf_week_*_*"), key=lambda p: p.stat().st_mtime)
    if not weeks:
        return [f"{arm.label}: no deep dives yet"]
    folder = weeks[-1]
    games = _games(folder)
    if not games:
        return [f"{arm.label}: no deep dives yet in {folder.name}"]
    started = games[0]["start"]
    done = [g for g in games if g["end"]]
    running = [g for g in games if not g["end"]]
    week = folder.name.split("_")[2]
    if not running and datetime.now() - max(g["end"] for g in done) > timedelta(minutes=30):
        last = max(g["end"] for g in done)
        return [f"{arm.label}, Week {week} — last run: {len(done)} deep dives, {started:%a %-I:%M %p} to {last:%-I:%M %p} (nothing running)"]
    total = _in_scope(log or ARM_LOGS[arm.key], started) or len(games)
    total = max(total, len(games))
    filled = round(WIDTH * len(done) / total) if total else 0
    lines = [f"{arm.label}, Week {week} — started {started:%a %-I:%M %p}",
             f"  [{'█' * filled}{'░' * (WIDTH - filled)}] {len(done)}/{total} done · {len(running)} running"
             + (f" · {total - len(games)} not started" if total > len(games) else "")]
    if done:
        durations = sorted((g["end"] - g["start"]).total_seconds() for g in done)
        elapsed = sorted((datetime.now() - g["start"]).total_seconds() for g in running)
        typical = durations[len(durations) // 2]
        if len(done) < 3 and elapsed:        # early on, the quickest ones finish first: don't trust them alone
            typical = max(typical, elapsed[len(elapsed) // 2])
        lines[-1] += f" · typical {typical / 60:.0f} min each"
        if running or total > len(games):
            # The jobs start deep dives in batches; each batch waits for its slowest game before the next starts
            at_once = max(sum(g["start"] - started <= timedelta(minutes=2) for g in games), len(running), 1)
            batch_time = max(durations[-1], typical * 1.3)
            current = max(batch_time - (elapsed[-1] if elapsed else 0), 60) if running else 0
            batches_left = -(-(total - len(games)) // at_once)
            left = current + batches_left * batch_time
            lines.append(f"  About {left / 60:.0f} min to go (finish around {datetime.now() + timedelta(seconds=left):%-I:%M %p}; "
                         f"{at_once} at a time, each batch waits for its slowest game)")
    else:
        lines[-1] += " · first results usually take 5–10 min"
    if not running and len(done) >= total:
        last = max(g["end"] for g in done)
        lines.append(f"  All deep dives done at {last:%-I:%M %p} (logging and the email follow within a minute or two)")
    for g in running:
        minutes = (datetime.now() - g["start"]).total_seconds() / 60
        retry = f", retrying (attempt {g['failed_attempts'] + 1})" if g["failed_attempts"] > 0 else ""
        lines.append(f"    running: {g['name']} ({minutes:.0f} min{retry})")
    return lines


def main() -> int:
    parser = argparse.ArgumentParser(description="How far along a weekly deep-dive run is.")
    parser.add_argument("--watch", action="store_true", help="Refresh every 15 seconds (Ctrl-C to stop)")
    parser.add_argument("--log", type=Path, help="The run's log, if it was started by hand")
    parser.add_argument("--arm", choices=["control", "self_improving", "option_b", "all"], default="all")
    args = parser.parse_args()
    arms = [a for a in (SELF_IMPROVING, OPTION_B, CONTROL) if args.arm in ("all", a.key) and a.deep_dives_dir.exists()]
    while True:
        out = [line for arm in arms for line in report(arm, args.log) + [""]]
        if args.watch:
            print("\033[2J\033[H" + f"Deep-dive progress — {datetime.now():%-I:%M:%S %p} (Ctrl-C to stop)\n")
        print("\n".join(out).rstrip())
        if not args.watch:
            return 0
        try:
            time.sleep(15)
        except KeyboardInterrupt:
            return 0


if __name__ == "__main__":
    sys.exit(main())
