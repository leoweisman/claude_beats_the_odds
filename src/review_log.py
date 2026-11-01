"""
Storage and parsing for after-action reviews of graded picks.

One row per review in the `pick_reviews` table; if a pick is reviewed
again (a deliberate re-run), the newest review is the one reports use and
the earlier one stays in the table. A readable file per week is written
to data/reviews/.

Reviews are never passed to the deep dives that make future picks.
"""

import json
import logging
import re
from datetime import datetime
from pathlib import Path
from typing import Optional

from src.config_loader import PROJECT_ROOT
from src.data_models import PickReview
from src.pick_logger import _get_db_connection

logger = logging.getLogger(__name__)

TABLE = "pick_reviews"
REVIEWS_DIR = PROJECT_ROOT / "data" / "reviews"
LIST_FIELDS = ("key_evidence", "flags")

VERDICTS = {
    "variance": "Sound bet, ordinary randomness",
    "bad_beat": "Sound bet, lost to a freak or late event",
    "lucky_break": "Won thanks to a freak or late event",
    "news_after_pick": "News after the pick changed the game",
    "missed_information": "Knowable information was missed",
    "misjudged": "Had the information, weighed it wrongly",
    "poor_number": "Reasonable read, poor number",
    "unclear": "No valid review could be had",
}
CONFIDENCES = ("low", "medium", "high")


# ---------------------------------------------------------------------------
# Parsing the reviewer's answer
# ---------------------------------------------------------------------------

def parse_review(text: str, result: str) -> tuple[dict, list[str]]:
    """
    Read the REVIEW block and check it against the rules.

    Args:
        text: The reviewer's full answer.
        result: The pick's result ('win', 'loss', 'push').

    Returns:
        (fields, problems): fields has verdict, confidence, key_evidence,
        would_have_changed, pre_pick_sources, summary; problems lists every
        rule the block broke (empty if it's acceptable).
    """
    blocks = re.findall(r"^\s*REVIEW\s*$(.*?)(?=^\s*---\s*$|\Z)", text, flags=re.MULTILINE | re.DOTALL)
    if not blocks:
        return {}, ["there was no REVIEW block"]
    body = blocks[-1]

    def field(name: str, multiline: bool = False) -> str:
        if multiline:
            match = re.search(rf"^\s*{name}:\s*(.*?)(?=^\s*[A-Z_]+:|\Z)", body, flags=re.MULTILINE | re.DOTALL)
        else:
            match = re.search(rf"^\s*{name}:\s*(.+?)\s*$", body, flags=re.MULTILINE)
        return match.group(1).strip().strip("*").strip() if match else ""

    verdict = field("VERDICT").lower().replace(" ", "_").strip("[]")
    confidence = field("CONFIDENCE").lower().strip("[]")
    evidence_text = field("KEY_EVIDENCE", multiline=True)
    evidence = [line.strip().lstrip("-•* ").strip() for line in evidence_text.splitlines() if line.strip().lstrip("-•* ")]
    fields = {
        "verdict": verdict,
        "confidence": confidence,
        "key_evidence": evidence,
        "would_have_changed": field("WOULD_HAVE_CHANGED", multiline=True),
        "pre_pick_sources": field("PRE_PICK_SOURCES", multiline=True),
        "summary": field("SUMMARY", multiline=True),
    }

    problems = []
    if verdict not in VERDICTS or verdict == "unclear":
        problems.append(f"VERDICT '{verdict or 'missing'}' is not one of the listed verdicts")
    if confidence not in CONFIDENCES:
        problems.append(f"CONFIDENCE '{confidence or 'missing'}' is not low, medium or high")
    if verdict == "missed_information" and fields["pre_pick_sources"].lower().strip(". ") in ("", "none", "n/a"):
        problems.append("missed_information needs PRE_PICK_SOURCES published before the pick")
    if verdict == "bad_beat" and result == "win":
        problems.append("bad_beat is for losses and pushes; this bet won")
    if verdict == "lucky_break" and result != "win":
        problems.append("lucky_break is for wins; this bet did not win")
    if not fields["summary"]:
        problems.append("SUMMARY is missing")
    return fields, problems


# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------

def _connect(db_path: Path | None = None):
    conn = _get_db_connection(db_path)
    columns = {
        name: "INTEGER" if name in ("week", "season", "research_calls", "cfbd_game_id")
        else "REAL" if name.startswith("surprise_") and name != "surprise_basis" or name == "clv_pct_consensus"
        else "TEXT"
        for name in PickReview.model_fields
    }
    conn.execute(
        f"CREATE TABLE IF NOT EXISTS {TABLE} (review_id INTEGER PRIMARY KEY AUTOINCREMENT, "
        + ", ".join(f"{n} {t}" for n, t in columns.items()) + ")"
    )
    existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({TABLE})")}
    for name, sql_type in columns.items():
        if name not in existing:
            conn.execute(f"ALTER TABLE {TABLE} ADD COLUMN {name} {sql_type}")
    conn.commit()
    return conn


def save_review(review: PickReview, db_path: Path | None = None) -> None:
    """Add a review (earlier reviews of the same pick are kept)."""
    row = review.model_dump(mode="json")
    for name in LIST_FIELDS:
        row[name] = json.dumps(row[name])
    conn = _connect(db_path)
    try:
        conn.execute(f"INSERT INTO {TABLE} ({', '.join(row)}) VALUES ({', '.join(':' + n for n in row)})", row)
        conn.commit()
    finally:
        conn.close()


def _reviews_in_order(sport: Optional[str], season: Optional[int], week: Optional[int],
                      db_path: Path | None) -> list[PickReview]:
    """Every stored review, oldest first."""
    conn = _connect(db_path)
    try:
        query, params = f"SELECT * FROM {TABLE} WHERE 1=1", []
        for column, value in (("sport", sport), ("season", season), ("week", week)):
            if value is not None:
                query += f" AND {column} = ?"
                params.append(value)
        rows = conn.execute(query + " ORDER BY reviewed_at, review_id", params).fetchall()
    finally:
        conn.close()
    reviews = []
    for row in rows:
        data = {k: row[k] for k in row.keys() if k in PickReview.model_fields}
        for name in LIST_FIELDS:
            data[name] = json.loads(data[name] or "[]")
        reviews.append(PickReview(**data))
    return reviews


def get_reviews(
    sport: Optional[str] = None,
    season: Optional[int] = None,
    week: Optional[int] = None,
    db_path: Path | None = None,
) -> dict[str, PickReview]:
    """The newest review of each pick, keyed by pick ID."""
    return {r.pick_id: r for r in _reviews_in_order(sport, season, week, db_path)}


def get_previous_reviews(
    sport: Optional[str] = None,
    season: Optional[int] = None,
    week: Optional[int] = None,
    db_path: Path | None = None,
) -> dict[str, PickReview]:
    """
    For each pick reviewed more than once, the review before its newest, keyed
    by pick ID. Failed attempts (no valid review block after a retry, e.g. the
    connection dropped) are skipped, so the earlier review is a real one.
    """
    latest: dict[str, PickReview] = {}
    previous: dict[str, PickReview] = {}
    for r in _reviews_in_order(sport, season, week, db_path):
        if r.verdict == "unclear" and any(f.startswith("Review rejected after a retry") for f in r.flags):
            continue
        if r.pick_id in latest:
            previous[r.pick_id] = latest[r.pick_id]
        latest[r.pick_id] = r
    return previous
