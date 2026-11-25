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

  # Self-Improving PATTERN_CHECK / EST_WIN_PROB: the value is read from the pick's
  # own saved deep-dive write-up (no --value)
  python scripts/correct_pick_metadata.py --arm self_improving --field pattern_check \\
      --pick-id <full pick id> --reason "..."
"""

import argparse
import sys
from pathlib import Path

# Add project root to path
sys.path.insert(0, str(Path(__file__).parent.parent))

from src.arms import get_arm
from src.backup import backup_database
from src.corrections import (
    GAME_METADATA_FIELDS,
    METADATA_FIELDS,
    SI_EXTRAS_FIELDS,
    CorrectionError,
    correct_game_metadata,
    correct_pick_metadata,
    correct_si_pick_extras,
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
    parser.add_argument("--field", required=True, choices=sorted(METADATA_FIELDS | SI_EXTRAS_FIELDS))
    parser.add_argument("--value", default=None,
                        help="The corrected value (not used for pattern_check / est_win_prob, which come from the write-up)")
    parser.add_argument("--arm", default="control", choices=["control", "self_improving", "option_b"],
                        help="Which arm's picks (default: control)")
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
    si_extra = args.field in SI_EXTRAS_FIELDS
    if si_extra and (args.arm != "self_improving" or args.games_week is not None or args.value is not None):
        parser.error(f"{args.field} is a Self-Improving pick field: use --arm self_improving and --pick-id, "
                     "without --value (the value is read from the pick's own write-up)")
    if not si_extra and args.value is None:
        parser.error("--value is required for this field")
    arm = get_arm(args.arm)
    db_path = None if arm.is_control else arm.db_path

    target = (f"{args.sport} week {args.games_week}, {args.season} analyzed games" if args.games_week is not None
              else f"{len(args.pick_id)} pick(s)")
    describe = (METADATA_FIELDS | SI_EXTRAS_FIELDS)[args.field]
    to = "the value in each pick's own write-up" if si_extra else f"'{args.value}'"
    print(f"\n  Correcting '{args.field}' ({describe}) to {to} on {target} ({arm.label}).")
    print(f"  Reason: {args.reason}")
    if not args.yes:
        if not sys.stdin.isatty() or input("\n  Go ahead? [y/N]: ").strip().lower() != "y":
            print("  Nothing was changed.")
            return 0

    try:
        backup = backup_database(db_path, None if arm.is_control else arm.backups_dir)
        if si_extra:
            corrections = correct_si_pick_extras(args.pick_id, args.field, args.reason, arm.db_path, arm.deep_dives_dir)
        elif args.games_week is not None:
            value = parse_value(args.field, args.value)
            corrections = correct_game_metadata(args.sport, args.season, args.games_week, args.field, value,
                                                args.reason, db_path=db_path)
        else:
            value = parse_value(args.field, args.value)
            corrections = correct_pick_metadata(args.pick_id, args.field, value, args.reason, db_path=db_path,
                                                picks_dir=None if arm.is_control else arm.picks_dir)
    except CorrectionError as e:
        print(f"\nERROR: {e}")
        return 1

    print(f"\n  Database backed up to {backup}")
    for c in corrections:
        if c.changed:
            old, new = (str(c.old_value), str(c.new_value))
            if si_extra:
                old, new = (old[:90] + "…" if len(old) > 90 else old), (new[:90] + "…" if len(new) > 90 else new)
            print(f"  Corrected: {c.description}:\n      was: {old}\n      now: {new}")
        else:
            print(f"  Unchanged (already {c.new_value}): {c.description}")
    table = "game_corrections" if args.games_week is not None else "pick_corrections"
    print(f"\n  Recorded in the {table} table and data/archive/corrections_log.md")
    return 0


if __name__ == "__main__":
    sys.exit(main())
