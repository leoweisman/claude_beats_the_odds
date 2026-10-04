#!/usr/bin/env python3
"""
Correct Pick Metadata (audited) — CFB Betting Analysis Agent

Fix a metadata field that a known bug recorded wrongly on logged picks, or
fill in a metadata field added after picks were logged. Only metadata can be
changed (model_version, scan_flagged, effort_level, claude_code_version).
The pick decision — side, line, price, units, timing — can never be changed.
With --games-week, the same goes for a week's analyzed-game records
(effort_level and claude_code_version only).

Every correction needs a reason and is recorded in the `pick_corrections`
table, in data/archive/corrections_log.md, and in the JSON pick log.

Usage:
  python scripts/correct_pick_metadata.py --field model_version --value claude-opus-5-5 \\
      --pick-id <full pick id> --pick-id <another> \\
      --reason "What was wrong and why"

  # A week's analyzed-game records
  python scripts/correct_pick_metadata.py --field effort_level --value default \\
      --games-week 5 --season 2026 --reason "..."
"""

import argparse
import sys
from pathlib import Path

# Add project root to path
sys.path.insert(0, str(Path(__file__).parent.parent))

from src.backup import backup_database
from src.corrections import (
    GAME_METADATA_FIELDS,
    METADATA_FIELDS,
    CorrectionError,
    correct_game_metadata,
    correct_pick_metadata,
)


def parse_value(field: str, text: str):
    """Turn the command-line text into the right type for the field."""
    if field == "scan_flagged":
        lowered = text.strip().lower()
        if lowered in ("true", "yes", "1"):
            return 1
        if lowered in ("false", "no", "0"):
            return 0
        if lowered in ("none", "blank", "unknown", ""):
            return None
        raise CorrectionError("scan_flagged must be true, false, or blank.")
    return text


def main() -> int:
    parser = argparse.ArgumentParser(description="Correct a metadata field on logged picks, with an audit trail.")
    parser.add_argument("--field", required=True, choices=sorted(METADATA_FIELDS))
    parser.add_argument("--value", required=True, help="The corrected value")
    parser.add_argument("--pick-id", action="append", default=[], help="Full pick ID; repeat for several")
    parser.add_argument("--games-week", type=int, default=None,
                        help="Change this week's analyzed-game records instead of picks")
    parser.add_argument("--season", type=int, default=2026, help="Season (with --games-week)")
    parser.add_argument("--sport", default="ncaaf", help="Sport (with --games-week)")
    parser.add_argument("--reason", required=True, help="Why the recorded value was wrong")
    parser.add_argument("--yes", action="store_true", help="Don't ask for confirmation")
    args = parser.parse_args()
    if bool(args.pick_id) == (args.games_week is not None):
        parser.error("give either --pick-id (one or more) or --games-week")
    if args.games_week is not None and args.field not in GAME_METADATA_FIELDS:
        parser.error(f"on analyzed games only these can be changed: {', '.join(sorted(GAME_METADATA_FIELDS))}")

    target = (f"{args.sport} week {args.games_week}, {args.season} analyzed games" if args.games_week is not None
              else f"{len(args.pick_id)} pick(s)")
    print(f"\n  Correcting '{args.field}' ({METADATA_FIELDS[args.field]}) to '{args.value}' on {target}.")
    print(f"  Reason: {args.reason}")
    if not args.yes:
        if not sys.stdin.isatty() or input("\n  Go ahead? [y/N]: ").strip().lower() != "y":
            print("  Nothing was changed.")
            return 0

    try:
        value = parse_value(args.field, args.value)
        backup = backup_database()
        if args.games_week is not None:
            corrections = correct_game_metadata(args.sport, args.season, args.games_week, args.field, value, args.reason)
        else:
            corrections = correct_pick_metadata(args.pick_id, args.field, value, args.reason)
    except CorrectionError as e:
        print(f"\nERROR: {e}")
        return 1

    print(f"\n  Database backed up to {backup}")
    for c in corrections:
        if c.changed:
            print(f"  Corrected: {c.description}: {c.old_value} -> {c.new_value}")
        else:
            print(f"  Unchanged (already {c.new_value}): {c.description}")
    table = "game_corrections" if args.games_week is not None else "pick_corrections"
    print(f"\n  Recorded in the {table} table and data/archive/corrections_log.md")
    return 0


if __name__ == "__main__":
    sys.exit(main())
