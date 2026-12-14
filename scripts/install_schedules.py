#!/usr/bin/env python3
"""
Install Schedules — CFB Betting Analysis Agent

Sets up the scheduled jobs on this Mac using launchd (macOS's built-in
scheduler). Control arm (unchanged):

  Weekly analysis   Tuesday 11:00 PM      scripts/weekly_job.py
  Follow-up         Thursday 9:00 PM      scripts/followup_job.py
  Results           Sunday 2:00 AM        scripts/post_mortem.py
  Results (final)   Monday 2:00 AM        scripts/post_mortem.py --final
  Reviews           Sun & Mon 10:00 AM    scripts/review_job.py

Self-Improving arm (from Week 6, 2026):

  Sunday lines      Sunday 12:00 PM       scripts/sunday_lines.py
  Weekly analysis   Tuesday 11:00 PM      scripts/si_weekly_job.py
  Re-runs           every 15 minutes      scripts/si_rerun_job.py (from Week 10, 2026;
                                          replaced the Thursday 9 PM follow-up)
  Results           Sunday 2:15 AM        scripts/post_mortem.py --arm self_improving
  Results (final)   Monday 2:15 AM        scripts/post_mortem.py --final --arm self_improving
  Reviews           Sun & Mon 10:15 AM    scripts/review_job.py --arm self_improving
  Lessons           Monday 12:00 PM       scripts/si_rebuild_lessons.py

Both arms (the line path, from Week 7, 2026):

  Line checkpoints  Wed, Thu & Fri 9:00 PM  scripts/line_path.py

The Self-Improving results run 15 minutes after the Control's so they can
reuse the closing odds the Control's run saved. The line checkpoints are
odds pulls for measuring CLV through the week (never shown to a deep dive);
a missed one is bought afterwards by the results job.

The Tuesday run comes after both the AP poll (Sunday) and the CFP rankings
(Tuesday evening). Its deep dives may defer a decision that depends on
player availability or weather news. The Control's Thursday follow-up
decides those, and does nothing (no API calls, no email) if nothing was
deferred. The Self-Improving arm's deferrals each re-run at the time the deep
dive chose; the re-run job checks every 15 minutes and does nothing (no API
calls, no email) when nothing is due.

The Sunday run grades everything (late West Coast games included) and
sends the week's one results email if every pick is graded. The Monday
run does nothing if that email has gone out; otherwise it finishes the
week and sends it, listing anything still ungraded.

Times are this Mac's local time (Eastern). A job only runs while you are logged
in. If the Mac is asleep at the scheduled time, the job runs when it
next wakes; if it is switched off, that run is skipped.

Each job writes to a log file in the project's logs/ folder.

Usage:
  # Show exactly what would be installed, without changing anything
  python scripts/install_schedules.py --show

  # Install (or re-install) the schedules
  python scripts/install_schedules.py --install

  # Check whether they're loaded
  python scripts/install_schedules.py --status

  # Remove them
  python scripts/install_schedules.py --uninstall

  # Run the results job right now THROUGH the scheduler (to test it)
  python scripts/install_schedules.py --run-results-now

  # Run the REAL weekly job right now through the scheduler (logs picks, sends the email)
  python scripts/install_schedules.py --run-weekly-now

  # Rehearse the weekly job through the scheduler: dry run, two deep dives,
  # nothing logged or emailed. Output goes to logs/weekly_rehearsal.log
  python scripts/install_schedules.py --rehearse-weekly

  # The same for the Self-Improving weekly job (logs/self_improving_weekly_rehearsal.log)
  python scripts/install_schedules.py --rehearse-si-weekly
"""

import argparse
import os
import plistlib
import re
import subprocess
import sys
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
PYTHON = PROJECT_ROOT / "venv" / "bin" / "python"
LOGS_DIR = PROJECT_ROOT / "logs"
AGENTS_DIR = Path.home() / "Library" / "LaunchAgents"

# launchd weekdays: 0 = Sunday, 1 = Monday, ... 6 = Saturday
JOBS = [
    {
        "label": "com.cfbagent.weekly",
        "description": "Weekly analysis — Tuesday 11:00 PM",
        "script": "weekly_job.py",
        "args": [],
        "when": [{"Weekday": 2, "Hour": 23, "Minute": 0}],
        "log": "weekly_job.log",
    },
    {
        "label": "com.cfbagent.results",
        "description": "Results — Sunday 2:00 AM",
        "script": "post_mortem.py",
        "args": [],
        "when": [{"Weekday": 0, "Hour": 2, "Minute": 0}],
        "log": "results_job.log",
    },
    {
        "label": "com.cfbagent.results-final",
        "description": "Results (final run of the week, only if needed) — Monday 2:00 AM",
        "script": "post_mortem.py",
        "args": ["--final"],
        "when": [{"Weekday": 1, "Hour": 2, "Minute": 0}],
        "log": "results_job.log",
    },
    {
        "label": "com.cfbagent.followup",
        "description": "Follow-up on deferred decisions (only if any) — Thursday 9:00 PM",
        "script": "followup_job.py",
        "args": [],
        "when": [{"Weekday": 4, "Hour": 21, "Minute": 0}],
        "log": "followup_job.log",
    },
    {
        "label": "com.cfbagent.reviews",
        "description": "After-action reviews (only if any picks are waiting) — Sunday and Monday 10:00 AM",
        "script": "review_job.py",
        "args": [],
        "when": [{"Weekday": 0, "Hour": 10, "Minute": 0}, {"Weekday": 1, "Hour": 10, "Minute": 0}],
        "log": "review_job.log",
    },
    # ---- Self-Improving arm ----
    {
        "label": "com.cfbagent.si-sunday-lines",
        "description": "Self-Improving: Sunday-noon opening line — Sunday 12:00 PM",
        "script": "sunday_lines.py",
        "args": [],
        "when": [{"Weekday": 0, "Hour": 12, "Minute": 0}],
        "log": "self_improving_sunday_lines.log",
    },
    {
        "label": "com.cfbagent.si-weekly",
        "description": "Self-Improving: weekly analysis — Tuesday 11:00 PM",
        "script": "si_weekly_job.py",
        "args": [],
        "when": [{"Weekday": 2, "Hour": 23, "Minute": 0}],
        "log": "self_improving_weekly_job.log",
    },
    {
        "label": "com.cfbagent.si-reruns",
        "description": "Self-Improving: re-runs of deferred decisions at their chosen times (only if any are due) "
                       "— every 15 minutes",
        "script": "si_rerun_job.py",
        "args": [],
        "when": [{"Minute": m} for m in (0, 15, 30, 45)],
        "log": "self_improving_rerun_job.log",
    },
    {
        "label": "com.cfbagent.si-results",
        "description": "Self-Improving: results — Sunday 2:15 AM",
        "script": "post_mortem.py",
        "args": ["--arm", "self_improving"],
        "when": [{"Weekday": 0, "Hour": 2, "Minute": 15}],
        "log": "self_improving_results_job.log",
    },
    {
        "label": "com.cfbagent.si-results-final",
        "description": "Self-Improving: results (final run, only if needed) — Monday 2:15 AM",
        "script": "post_mortem.py",
        "args": ["--final", "--arm", "self_improving"],
        "when": [{"Weekday": 1, "Hour": 2, "Minute": 15}],
        "log": "self_improving_results_job.log",
    },
    {
        "label": "com.cfbagent.si-reviews",
        "description": "Self-Improving: after-action reviews (only if any) — Sunday and Monday 10:15 AM",
        "script": "review_job.py",
        "args": ["--arm", "self_improving"],
        "when": [{"Weekday": 0, "Hour": 10, "Minute": 15}, {"Weekday": 1, "Hour": 10, "Minute": 15}],
        "log": "self_improving_review_job.log",
    },
    {
        "label": "com.cfbagent.si-lessons",
        "description": "Self-Improving: rebuild lessons and case cards — Monday 12:00 PM",
        "script": "si_rebuild_lessons.py",
        "args": [],
        "when": [{"Weekday": 1, "Hour": 12, "Minute": 0}],
        "log": "self_improving_lessons.log",
    },
    # ---- The Option B test arm (src/option_b.py; the operator's design, Nov 24, 2026) ----
    {
        "label": "com.cfbagent.optionb-reruns",
        "description": "Option B test: re-runs of deferred decisions (only if any are due) — every 15 minutes, "
                       "a minute after the Self-Improving job so they share its checkpoint",
        "script": "si_rerun_job.py",
        "args": ["--arm", "option_b"],
        "when": [{"Minute": m} for m in (1, 16, 31, 46)],
        "log": "option_b_rerun_job.log",
    },
    {
        "label": "com.cfbagent.optionb-results",
        "description": "Option B test: results — Sunday 2:30 AM",
        "script": "post_mortem.py",
        "args": ["--arm", "option_b"],
        "when": [{"Weekday": 0, "Hour": 2, "Minute": 30}],
        "log": "option_b_results_job.log",
    },
    {
        "label": "com.cfbagent.optionb-results-final",
        "description": "Option B test: results (final run, only if needed) — Monday 2:30 AM",
        "script": "post_mortem.py",
        "args": ["--final", "--arm", "option_b"],
        "when": [{"Weekday": 1, "Hour": 2, "Minute": 30}],
        "log": "option_b_results_job.log",
    },
    # ---- Postseason (bowls and the CFP, from the 2026 postseason) ----
    {
        "label": "com.cfbagent.si-postseason",
        "description": "Self-Improving: postseason deep dives (bowls within 4 days, CFP rounds from their dates; only if any are due) — every night 11:00 PM",
        "script": "postseason_job.py",
        "args": [],
        "when": [{"Hour": 23, "Minute": 0}],
        "log": "self_improving_postseason_job.log",
    },
    {
        "label": "com.cfbagent.optionb-postseason",
        "description": "Option B test: postseason deep dives (only if any are due) — every night 11:01 PM",
        "script": "postseason_job.py",
        "args": ["--arm", "option_b"],
        "when": [{"Hour": 23, "Minute": 1}],
        "log": "option_b_postseason_job.log",
    },
    # ---- Both arms ----
    {
        "label": "com.cfbagent.line-checkpoints",
        "description": "Line path: odds checkpoint for both arms' picks — Sunday, Monday, Wednesday, Thursday and Friday 9:00 PM",
        "script": "line_path.py",
        "args": [],
        "when": [{"Weekday": 0, "Hour": 21, "Minute": 0}, {"Weekday": 1, "Hour": 21, "Minute": 0},
                 {"Weekday": 3, "Hour": 21, "Minute": 0}, {"Weekday": 4, "Hour": 21, "Minute": 0},
                 {"Weekday": 5, "Hour": 21, "Minute": 0}],
        "log": "line_checkpoints.log",
    },
]


def build_plist(job: dict) -> dict:
    """Build the launchd job definition for one job."""
    log_path = str(LOGS_DIR / job["log"])
    return {
        "Label": job["label"],
        # caffeinate -i keeps the Mac awake until the job finishes
        "ProgramArguments": [
            "/usr/bin/caffeinate", "-i",
            str(PYTHON), str(PROJECT_ROOT / "scripts" / job["script"]), *job["args"],
        ],
        "WorkingDirectory": str(PROJECT_ROOT),
        "StartCalendarInterval": job["when"],   # removed for run-once jobs
        "StandardOutPath": log_path,
        "StandardErrorPath": log_path,
        # Scheduled jobs don't get your shell's PATH; this covers where `claude` is installed
        "EnvironmentVariables": {
            "PATH": f"{Path.home()}/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin",
        },
        "RunAtLoad": False,
    }


def plist_path(job: dict) -> Path:
    return AGENTS_DIR / f"{job['label']}.plist"


def domain() -> str:
    """This user's launchd domain."""
    return f"gui/{os.getuid()}"


def is_loaded(job: dict) -> bool:
    result = subprocess.run(
        ["launchctl", "print", f"{domain()}/{job['label']}"], capture_output=True, text=True
    )
    return result.returncode == 0


# A temporary job used only by --rehearse-weekly; it is removed when the rehearsal ends
REHEARSAL_JOB = {
    "label": "com.cfbagent.weekly-rehearsal",
    "description": "Weekly analysis rehearsal (dry run, two deep dives)",
    "script": "weekly_job.py",
    "args": ["--dry-run", "--max-deep-dives", "2"],
    "when": [],
    "log": "weekly_rehearsal.log",
}


SI_REHEARSAL_JOB = {
    "label": "com.cfbagent.si-weekly-rehearsal",
    "description": "Self-Improving weekly analysis rehearsal (dry run, two deep dives)",
    "script": "si_weekly_job.py",
    "args": ["--dry-run", "--max-deep-dives", "2"],
    "when": [],
    "log": "self_improving_weekly_rehearsal.log",
}


def job_state(job: dict) -> tuple[bool, str]:
    """
    Ask launchd about a job.

    Returns:
        (running, last exit code as text — "0" means success, "" if unknown).
    """
    result = subprocess.run(
        ["launchctl", "print", f"{domain()}/{job['label']}"], capture_output=True, text=True
    )
    running = bool(re.search(r"^\s*state = running", result.stdout, re.MULTILINE))
    code = re.search(r"last exit code = (\S+)", result.stdout)
    return running, code.group(1) if code else ""


def wait_for(job: dict, minutes: int) -> str:
    """Wait for a job to finish and return its exit code text."""
    deadline = time.time() + minutes * 60
    time.sleep(3)   # give launchd a moment to start it
    while time.time() < deadline:
        running, code = job_state(job)
        if not running:
            return code
        time.sleep(10)
    return "still running"


def run_results_now() -> int:
    """Start the installed results job through launchd and wait for it."""
    job = JOBS[1]
    if not is_loaded(job):
        print("\nERROR: The schedules aren't installed. Run with --install first.")
        return 1
    print(f"  Starting '{job['label']}' through launchd...")
    subprocess.run(["launchctl", "kickstart", f"{domain()}/{job['label']}"], capture_output=True)
    code = wait_for(job, minutes=10)
    print(f"  Finished. Exit code: {code or 'unknown'} (0 means success)")
    print(f"  Log: {LOGS_DIR / job['log']}")
    return 0 if code == "0" else 1


def run_weekly_now() -> int:
    """Start the installed weekly job through launchd and wait for it. This is a REAL run."""
    job = JOBS[0]
    if not is_loaded(job):
        print("\nERROR: The schedules aren't installed. Run with --install first.")
        return 1
    print(f"  Starting '{job['label']}' through launchd — a real run: it logs picks and sends the email.")
    subprocess.run(["launchctl", "kickstart", f"{domain()}/{job['label']}"], capture_output=True)
    code = wait_for(job, minutes=120)
    print(f"  Finished. Exit code: {code or 'unknown'} (0 means success)")
    print(f"  Log: {LOGS_DIR / job['log']}")
    return 0 if code == "0" else 1


def rehearse_weekly(job: dict = REHEARSAL_JOB, as_of: str = "") -> int:
    """Run a weekly job as a dry run through launchd, using a temporary job."""
    if as_of:   # act as if it were the scheduled time (e.g. rehearsing on a Sunday)
        job = {**job, "args": [*job["args"], "--as-of", as_of]}
    LOGS_DIR.mkdir(exist_ok=True)
    AGENTS_DIR.mkdir(parents=True, exist_ok=True)
    unload(job)
    definition = build_plist(job)
    del definition["StartCalendarInterval"]   # no schedule: it runs once, now
    definition["RunAtLoad"] = True
    with open(plist_path(job), "wb") as f:
        plistlib.dump(definition, f)

    print(f"  Starting the rehearsal through launchd (this takes several minutes)...")
    result = subprocess.run(
        ["launchctl", "bootstrap", domain(), str(plist_path(job))], capture_output=True, text=True
    )
    if result.returncode != 0:
        print(f"  FAILED to start: {result.stderr.strip() or result.stdout.strip()}")
        plist_path(job).unlink(missing_ok=True)
        return 1
    try:
        code = wait_for(job, minutes=40)
    finally:
        unload(job)
        plist_path(job).unlink(missing_ok=True)
    print(f"  Finished. Exit code: {code or 'unknown'} (0 means success)")
    print(f"  Log: {LOGS_DIR / job['log']}")
    return 0 if code == "0" else 1


def show() -> None:
    for job in JOBS:
        print(f"\n  {job['description']}")
        print(f"    File:    {plist_path(job)}")
        print(f"    Runs:    {' '.join(build_plist(job)['ProgramArguments'][2:])}")
        print(f"    Log:     {LOGS_DIR / job['log']}")
    print()


def unload(job: dict) -> None:
    if is_loaded(job):
        subprocess.run(["launchctl", "bootout", f"{domain()}/{job['label']}"], capture_output=True)


# Jobs that were replaced: --install removes them if they are still there
RETIRED_JOBS = [
    {"label": "com.cfbagent.si-followup",   # replaced by com.cfbagent.si-reruns (Week 10, 2026)
     "description": "Self-Improving: Thursday 9:00 PM follow-up (retired)"},
]


def paused_jobs() -> set[str]:
    """
    Jobs paused in config.yaml (schedules.paused: short names such as 'weekly' or 'si-lessons'): --install
    writes their files but leaves them unloaded, so a reinstall never switches them back on (from Dec 13, 2026:
    the Control paused indefinitely, the Monday lessons rebuild off for the postseason).
    """
    import sys
    root = str(Path(__file__).resolve().parent.parent)
    if root not in sys.path:
        sys.path.insert(0, root)
    from src.config_loader import load_config      # a failure here stops the install: never ignore the list silently
    names = (load_config().get("schedules") or {}).get("paused") or []
    return {n if str(n).startswith("com.cfbagent.") else f"com.cfbagent.{n}" for n in names}


def install() -> int:
    paused = paused_jobs()
    for job in RETIRED_JOBS:
        if is_loaded(job) or plist_path(job).exists():
            unload(job)
            if plist_path(job).exists():
                plist_path(job).unlink()
            print(f"  Removed (retired): {job['description']}")
    if not PYTHON.exists():
        print(f"\nERROR: {PYTHON} not found. Create the virtual environment first.")
        return 1
    LOGS_DIR.mkdir(exist_ok=True)
    AGENTS_DIR.mkdir(parents=True, exist_ok=True)

    for job in JOBS:
        unload(job)   # so a re-install picks up changes
        with open(plist_path(job), "wb") as f:
            plistlib.dump(build_plist(job), f)
        if job["label"] in paused:
            print(f"  Paused (schedules.paused in config.yaml), not loaded: {job['description']}")
            continue
        result = subprocess.run(
            ["launchctl", "bootstrap", domain(), str(plist_path(job))], capture_output=True, text=True
        )
        if result.returncode != 0:
            print(f"  FAILED to load {job['label']}: {result.stderr.strip() or result.stdout.strip()}")
            return 1
        print(f"  Installed: {job['description']}")

    print(f"\n  {len(JOBS) - len(paused & {j['label'] for j in JOBS})} of {len(JOBS)} schedules are installed"
          + (f" ({len(paused & {j['label'] for j in JOBS})} paused in config.yaml)" if paused else "") + ". Check them any time with:")
    print("    python scripts/install_schedules.py --status")
    return 0


def uninstall() -> int:
    for job in JOBS:
        unload(job)
        if plist_path(job).exists():
            plist_path(job).unlink()
        print(f"  Removed: {job['description']}")
    return 0


def status() -> int:
    paused = paused_jobs()
    for job in JOBS:
        state = "loaded" if is_loaded(job) else ("paused in config" if job["label"] in paused else "NOT loaded")
        exists = "file present" if plist_path(job).exists() else "no file"
        print(f"  {job['description']}: {state} ({exists})")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Install, remove, or check the scheduled jobs.")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--show", action="store_true", help="Show what would be installed")
    group.add_argument("--install", action="store_true", help="Install or re-install the schedules")
    group.add_argument("--uninstall", action="store_true", help="Remove the schedules")
    group.add_argument("--status", action="store_true", help="Check whether the schedules are loaded")
    group.add_argument("--run-results-now", action="store_true",
                       help="Run the installed results job now, through the scheduler")
    group.add_argument("--run-weekly-now", action="store_true",
                       help="Run the installed weekly job now, through the scheduler (REAL: logs picks, sends email)")
    group.add_argument("--rehearse-weekly", action="store_true",
                       help="Dry-run the weekly job through the scheduler (two deep dives, nothing logged)")
    group.add_argument("--rehearse-si-weekly", action="store_true",
                       help="Dry-run the Self-Improving weekly job through the scheduler")
    parser.add_argument("--as-of", default="",
                        help="With a rehearsal: act as if it were this time, e.g. 2026-10-06T23:00-04:00")
    args = parser.parse_args()

    if sys.platform != "darwin":
        print("\nERROR: These schedules use launchd, which only exists on macOS.")
        return 1
    if args.show:
        show()
        return 0
    if args.install:
        return install()
    if args.uninstall:
        return uninstall()
    if args.run_results_now:
        return run_results_now()
    if args.run_weekly_now:
        return run_weekly_now()
    if args.rehearse_weekly:
        return rehearse_weekly(REHEARSAL_JOB, args.as_of)
    if args.rehearse_si_weekly:
        return rehearse_weekly(SI_REHEARSAL_JOB, args.as_of)
    return status()


if __name__ == "__main__":
    sys.exit(main())
