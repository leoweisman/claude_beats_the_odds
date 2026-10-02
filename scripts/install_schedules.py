#!/usr/bin/env python3
"""
Install Schedules — CFB Betting Analysis Agent

Sets up the three scheduled jobs on this Mac using launchd (macOS's
built-in scheduler):

  Weekly analysis   Thursday 8:00 PM      scripts/weekly_job.py
  Results           Fri, Sat, Sun 11 PM   scripts/post_mortem.py
  Results (final)   Monday 11:00 PM       scripts/post_mortem.py --final

Times are this Mac's local time. A job only runs while you are logged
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
"""

import argparse
import os
import plistlib
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
PYTHON = PROJECT_ROOT / "venv" / "bin" / "python"
LOGS_DIR = PROJECT_ROOT / "logs"
AGENTS_DIR = Path.home() / "Library" / "LaunchAgents"

# launchd weekdays: 0 = Sunday, 1 = Monday, ... 6 = Saturday
JOBS = [
    {
        "label": "com.cfbagent.weekly",
        "description": "Weekly analysis — Thursday 8:00 PM",
        "script": "weekly_job.py",
        "args": [],
        "when": [{"Weekday": 4, "Hour": 20, "Minute": 0}],
        "log": "weekly_job.log",
    },
    {
        "label": "com.cfbagent.results",
        "description": "Results — Friday, Saturday, Sunday 11:00 PM",
        "script": "post_mortem.py",
        "args": [],
        "when": [{"Weekday": day, "Hour": 23, "Minute": 0} for day in (5, 6, 0)],
        "log": "results_job.log",
    },
    {
        "label": "com.cfbagent.results-final",
        "description": "Results (final run of the week) — Monday 11:00 PM",
        "script": "post_mortem.py",
        "args": ["--final"],
        "when": [{"Weekday": 1, "Hour": 23, "Minute": 0}],
        "log": "results_job.log",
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
        "StartCalendarInterval": job["when"],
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


def install() -> int:
    if not PYTHON.exists():
        print(f"\nERROR: {PYTHON} not found. Create the virtual environment first.")
        return 1
    LOGS_DIR.mkdir(exist_ok=True)
    AGENTS_DIR.mkdir(parents=True, exist_ok=True)

    for job in JOBS:
        unload(job)   # so a re-install picks up changes
        with open(plist_path(job), "wb") as f:
            plistlib.dump(build_plist(job), f)
        result = subprocess.run(
            ["launchctl", "bootstrap", domain(), str(plist_path(job))], capture_output=True, text=True
        )
        if result.returncode != 0:
            print(f"  FAILED to load {job['label']}: {result.stderr.strip() or result.stdout.strip()}")
            return 1
        print(f"  Installed: {job['description']}")

    print("\n  All three schedules are installed. Check them any time with:")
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
    for job in JOBS:
        state = "loaded" if is_loaded(job) else "NOT loaded"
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
    return status()


if __name__ == "__main__":
    sys.exit(main())
