"""
Audited corrections to pick metadata.

The append-only rule protects the pick DECISION: which side, the line,
the price, the units, and when the pick was made. Those can never be
changed after a pick is logged.

Metadata about a pick — fields that describe how it was produced, not
what was picked — can be corrected when a known bug recorded it wrongly.
Such a correction must go through correct_pick_metadata(), which:

  - refuses any field that isn't on the short metadata list below,
  - requires a reason,
  - records the old value, new value, reason, and time in the
    `pick_corrections` table and in data/archive/corrections_log.md,
  - and updates the readable JSON pick log to match, with a note.
"""

import json
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src.config_loader import PROJECT_ROOT
from src.pick_logger import PICKS_DIR, _get_db_connection

logger = logging.getLogger(__name__)

# The ONLY fields that may be corrected. None of them is part of the pick decision.
METADATA_FIELDS = {
    "model_version": "which Claude model produced the analysis",
    "scan_flagged": "whether the weekly scan flagged the game (a label)",
    "effort_level": "the Claude effort level the deep dive ran at",
    "claude_code_version": "the Claude Code version that ran the deep dive",
}

# Metadata on analyzed-game records that may be filled in or corrected the same way
GAME_METADATA_FIELDS = {
    "effort_level": "the Claude effort level the deep dive ran at",
    "claude_code_version": "the Claude Code version that ran the deep dive",
}

CREATE_GAME_CORRECTIONS_TABLE = """
CREATE TABLE IF NOT EXISTS game_corrections (
    correction_id INTEGER PRIMARY KEY AUTOINCREMENT,
    game_id TEXT NOT NULL,
    pull_timing TEXT NOT NULL,
    field TEXT NOT NULL,
    old_value TEXT,
    new_value TEXT,
    reason TEXT NOT NULL,
    corrected_at TEXT NOT NULL
);
"""

CORRECTIONS_LOG = PROJECT_ROOT / "data" / "archive" / "corrections_log.md"

CREATE_CORRECTIONS_TABLE = """
CREATE TABLE IF NOT EXISTS pick_corrections (
    correction_id INTEGER PRIMARY KEY AUTOINCREMENT,
    pick_id TEXT NOT NULL,
    field TEXT NOT NULL,
    old_value TEXT,
    new_value TEXT,
    reason TEXT NOT NULL,
    corrected_at TEXT NOT NULL
);
"""


class CorrectionError(Exception):
    """A correction was refused. The message says why."""


@dataclass
class Correction:
    """One recorded change."""

    pick_id: str
    description: str   # e.g. "Ohio State Buckeyes at Iowa Hawkeyes — Iowa Hawkeyes +14.5"
    field: str
    old_value: Any
    new_value: Any
    changed: bool      # False if the pick already had the new value


def correct_pick_metadata(
    pick_ids: list[str],
    field: str,
    new_value: Any,
    reason: str,
    db_path: Path | None = None,
    picks_dir: Path | None = None,
    log_path: Path | None = None,
) -> list[Correction]:
    """
    Correct one metadata field on one or more logged picks, with an audit trail.

    Args:
        pick_ids: Full pick IDs to correct.
        field: The metadata field (must be in METADATA_FIELDS).
        new_value: The corrected value.
        reason: Why the recorded value was wrong (required).
        db_path: Optional override for the database path.
        picks_dir: Optional override for data/picks/.
        log_path: Optional override for the corrections log file.

    Returns:
        One Correction per pick.

    Raises:
        CorrectionError: If the field isn't correctable metadata, the reason
            is empty, or a pick ID doesn't exist. Nothing is changed in that case.
    """
    if field not in METADATA_FIELDS:
        raise CorrectionError(
            f"'{field}' can't be corrected. Only metadata can be: {', '.join(sorted(METADATA_FIELDS))}. "
            f"The pick decision (side, line, price, units, timing) is append-only."
        )
    if not reason.strip():
        raise CorrectionError("A reason is required for every correction.")
    if not pick_ids:
        raise CorrectionError("No pick IDs were given.")

    corrected_at = datetime.now(timezone.utc).isoformat()
    corrections: list[Correction] = []

    conn = _get_db_connection(db_path)
    try:
        conn.execute(CREATE_CORRECTIONS_TABLE)
        rows = {}
        for pick_id in pick_ids:
            row = conn.execute("SELECT * FROM picks WHERE pick_id = ?", (pick_id,)).fetchone()
            if row is None:
                raise CorrectionError(f"No logged pick has the ID '{pick_id}'. Nothing was changed.")
            rows[pick_id] = row

        # One transaction: every pick is corrected and recorded, or none is
        with conn:
            for pick_id, row in rows.items():
                old_value = row[field]
                changed = old_value != new_value
                description = f"{row['away_team']} at {row['home_team']} — {row['selection']}"
                if changed:
                    conn.execute(f"UPDATE picks SET {field} = ? WHERE pick_id = ?", (new_value, pick_id))
                    conn.execute(
                        "INSERT INTO pick_corrections (pick_id, field, old_value, new_value, reason, corrected_at) "
                        "VALUES (?, ?, ?, ?, ?, ?)",
                        (pick_id, field, _text(old_value), _text(new_value), reason, corrected_at),
                    )
                corrections.append(Correction(pick_id, description, field, old_value, new_value, changed))
                if changed:
                    _correct_json_log(row, field, new_value, reason, corrected_at, picks_dir)
    finally:
        conn.close()

    changed = [c for c in corrections if c.changed]
    if changed:
        _append_to_log(changed, reason, corrected_at, log_path or CORRECTIONS_LOG)
        logger.info("Corrected %s on %d pick(s): %s", field, len(changed), reason)
    return corrections


def _text(value: Any) -> str | None:
    return None if value is None else str(value)


def _correct_json_log(row, field: str, new_value: Any, reason: str, corrected_at: str,
                      picks_dir: Path | None) -> None:
    """Update the readable JSON pick log to match, and note the correction in it."""
    path = (picks_dir or PICKS_DIR) / f"{row['sport']}_week_{row['week']}_{row['season']}.json"
    if not path.exists():
        return
    with open(path) as f:
        data = json.load(f)
    for pick in data.get("picks", []):
        if pick.get("pick_id") == row["pick_id"]:
            old_value = pick.get(field)
            pick[field] = new_value
            data.setdefault("corrections", []).append({
                "pick_id": row["pick_id"], "field": field, "old_value": old_value,
                "new_value": new_value, "reason": reason, "corrected_at": corrected_at,
            })
    with open(path, "w") as f:
        json.dump(data, f, indent=2, default=str)


def _append_to_log(corrections: list[Correction], reason: str, corrected_at: str, log_path: Path) -> None:
    """Add a dated entry to the human-readable corrections log."""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    new_file = not log_path.exists()
    with open(log_path, "a") as f:
        if new_file:
            f.write(
                "# Corrections log\n\n"
                "Every change made to a logged pick's metadata, with the reason. Pick decisions "
                "(side, line, price, units, timing) are never changed.\n"
            )
        f.write(f"\n## {corrected_at[:19].replace('T', ' ')} UTC\n\n")
        f.write(f"Reason: {reason}\n\n")
        for c in corrections:
            kind = "game" if c.description.endswith("(analyzed game)") else "pick"
            f.write(f"- `{c.field}`: `{c.old_value}` → `{c.new_value}` on {c.description} ({kind} `{c.pick_id}`)\n")


def correct_game_metadata(
    sport: str,
    season: int,
    week: int,
    field: str,
    new_value: Any,
    reason: str,
    pull_timing: str = "standard",
    db_path: Path | None = None,
    log_path: Path | None = None,
) -> list[Correction]:
    """
    Fill in or correct one metadata field on a week's analyzed-game records, with an audit trail.

    Only the fields in GAME_METADATA_FIELDS can be changed. Each change is
    recorded in the `game_corrections` table and data/archive/corrections_log.md.

    Raises:
        CorrectionError: If the field isn't allowed, the reason is empty, or
            the week has no analyzed games. Nothing is changed in that case.
    """
    from src.game_log import TABLE, _connect

    if field not in GAME_METADATA_FIELDS:
        raise CorrectionError(f"'{field}' can't be changed on analyzed games. Allowed: {', '.join(sorted(GAME_METADATA_FIELDS))}.")
    if not reason.strip():
        raise CorrectionError("A reason is required for every correction.")

    corrected_at = datetime.now(timezone.utc).isoformat()
    corrections: list[Correction] = []
    conn = _connect(db_path)
    try:
        conn.execute(CREATE_GAME_CORRECTIONS_TABLE)
        rows = conn.execute(
            f"SELECT * FROM {TABLE} WHERE sport = ? AND season = ? AND week = ? AND pull_timing = ?",
            (sport, season, week, pull_timing),
        ).fetchall()
        if not rows:
            raise CorrectionError(f"No analyzed games for {sport} week {week}, {season} ({pull_timing}). Nothing was changed.")
        with conn:
            for row in rows:
                old_value = row[field]
                changed = old_value != new_value
                description = f"{row['away_team']} at {row['home_team']} (analyzed game)"
                if changed:
                    conn.execute(
                        f"UPDATE {TABLE} SET {field} = ? WHERE game_id = ? AND sport = ? AND season = ? AND pull_timing = ?",
                        (new_value, row["game_id"], sport, season, pull_timing),
                    )
                    conn.execute(
                        "INSERT INTO game_corrections (game_id, pull_timing, field, old_value, new_value, reason, corrected_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (row["game_id"], pull_timing, field, _text(old_value), _text(new_value), reason, corrected_at),
                    )
                corrections.append(Correction(row["game_id"], description, field, old_value, new_value, changed))
    finally:
        conn.close()

    changed = [c for c in corrections if c.changed]
    if changed:
        _append_to_log(changed, reason, corrected_at, log_path or CORRECTIONS_LOG)
        logger.info("Set %s on %d analyzed game(s): %s", field, len(changed), reason)
    return corrections


# ---------------------------------------------------------------------------
# Self-Improving pick extras (the operator's OK, October 2026)
# ---------------------------------------------------------------------------
#
# The Self-Improving arm keeps two more metadata fields per pick in the
# `si_pick_extras` table: the deep dive's PATTERN_CHECK note and its
# EST_WIN_PROB. Like the fields above, they describe how a pick was produced,
# not what was picked. A correction never takes a typed-in value: the new
# value is read from the pick's OWN saved deep-dive write-up, the record the
# field was supposed to copy in the first place.

SI_EXTRAS_FIELDS = {
    "pattern_check": "the deep dive's PATTERN_CHECK note (Self-Improving)",
    "est_win_prob": "the deep dive's EST_WIN_PROB line (Self-Improving)",
}
_WRITE_UP_LINES = {"pattern_check": "PATTERN_CHECK", "est_win_prob": "EST_WIN_PROB"}


def value_from_write_up(pick, field: str, deep_dives_dir: Path) -> str:
    """
    The field's value as the pick's own deep-dive write-up states it.

    Raises:
        CorrectionError: If the write-up or the pick's line in it can't be found.
    """
    from src.review_job import find_transcript
    from src.self_improving.records import parse_pick_lines

    text_path, _ = find_transcript(pick, deep_dives_dir)
    if text_path is None:
        raise CorrectionError(f"No saved write-up found for {pick.away_team} at {pick.home_team}. Nothing was changed.")
    lines = parse_pick_lines(text_path.read_text(), _WRITE_UP_LINES[field])
    value = lines.get((pick.bet_type, pick.selection))
    if not value:
        raise CorrectionError(f"{text_path.name} has no {_WRITE_UP_LINES[field]} line for {pick.selection}. "
                              "Nothing was changed.")
    return value


def correct_si_pick_extras(
    pick_ids: list[str],
    field: str,
    reason: str,
    db_path: Path,
    deep_dives_dir: Path,
    log_path: Path | None = None,
) -> list[Correction]:
    """
    Correct a Self-Improving pick's PATTERN_CHECK or EST_WIN_PROB from its own write-up.

    Recorded like every other correction: the `pick_corrections` table (in the
    Self-Improving database) and data/archive/corrections_log.md. The picks
    table itself is never touched.

    Raises:
        CorrectionError: If the field isn't one of SI_EXTRAS_FIELDS, the reason is
            empty, a pick or its write-up can't be found. Nothing is changed then.
    """
    from src.pick_logger import _row_to_pick

    if field not in SI_EXTRAS_FIELDS:
        raise CorrectionError(f"'{field}' can't be corrected here. Allowed: {', '.join(sorted(SI_EXTRAS_FIELDS))}.")
    if not reason.strip():
        raise CorrectionError("A reason is required for every correction.")
    if not pick_ids:
        raise CorrectionError("No pick IDs were given.")

    corrected_at = datetime.now(timezone.utc).isoformat()
    corrections: list[Correction] = []
    conn = _get_db_connection(db_path)
    try:
        conn.execute(CREATE_CORRECTIONS_TABLE)
        planned = []
        for pick_id in pick_ids:
            row = conn.execute("SELECT * FROM picks WHERE pick_id = ?", (pick_id,)).fetchone()
            extras = conn.execute("SELECT * FROM si_pick_extras WHERE pick_id = ?", (pick_id,)).fetchone()
            if row is None or extras is None:
                raise CorrectionError(f"No Self-Improving pick with extras has the ID '{pick_id}'. Nothing was changed.")
            new_value = value_from_write_up(_row_to_pick(row), field, deep_dives_dir)
            planned.append((row, extras[field], new_value))

        with conn:
            for row, old_value, new_value in planned:
                changed = old_value != new_value
                description = f"{row['away_team']} at {row['home_team']} — {row['selection']}"
                if changed:
                    conn.execute(f"UPDATE si_pick_extras SET {field} = ? WHERE pick_id = ?", (new_value, row["pick_id"]))
                    conn.execute(
                        "INSERT INTO pick_corrections (pick_id, field, old_value, new_value, reason, corrected_at) "
                        "VALUES (?, ?, ?, ?, ?, ?)",
                        (row["pick_id"], field, _text(old_value), new_value, reason, corrected_at),
                    )
                corrections.append(Correction(row["pick_id"], description, field, old_value, new_value, changed))
    finally:
        conn.close()

    changed = [c for c in corrections if c.changed]
    if changed:
        _append_to_log(changed, reason, corrected_at, log_path or CORRECTIONS_LOG)
        logger.info("Corrected %s on %d Self-Improving pick(s): %s", field, len(changed), reason)
    return corrections
