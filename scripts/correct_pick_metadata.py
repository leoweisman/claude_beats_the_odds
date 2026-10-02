#!/usr/bin/env python3
"""
Correct Pick Metadata (audited) — CFB Betting Analysis Agent

Fix a metadata field that a known bug recorded wrongly on logged picks.
Only metadata can be corrected (currently: model_version, scan_flagged).
The pick decision — side, line, price, units, timing — can never be changed.

Every correction needs a reason and is recorded in the `pick_corrections`
table, in data/archive/corrections_log.md, and in the JSON pick log.

Usage:
  python scripts/correct_pick_metadata.py --field model_version --value claude-opus-5-5 \\
      --pick-id <full pick id> --pick-id <another> \\
      --reason "What was wrong and why"
"""

import argparse
import sys
from pathlib import Path

# Add project root to path
sys.path.insert(0, str(Path(__file__).parent.parent))

from src.backup import backup_database
from src.corrections import METADATA_FIELDS, CorrectionError, correct_pick_metadata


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
    parser.add_argument("--pick-id", action="append", required=True, help="Full pick ID; repeat for several")
    parser.add_argument("--reason", required=True, help="Why the recorded value was wrong")
    parser.add_argument("--yes", action="store_true", help="Don't ask for confirmation")
    args = parser.parse_args()

    print(f"\n  Correcting '{args.field}' ({METADATA_FIELDS[args.field]}) to '{args.value}' "
          f"on {len(args.pick_id)} pick(s).")
    print(f"  Reason: {args.reason}")
    if not args.yes:
        if not sys.stdin.isatty() or input("\n  Go ahead? [y/N]: ").strip().lower() != "y":
            print("  Nothing was changed.")
            return 0

    try:
        value = parse_value(args.field, args.value)
        backup = backup_database()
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
    print("\n  Recorded in the pick_corrections table and data/archive/corrections_log.md")
    return 0


if __name__ == "__main__":
    sys.exit(main())
