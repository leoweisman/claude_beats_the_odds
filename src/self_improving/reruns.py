"""
Deferral re-runs for the Self-Improving arm (the operator's design, October
2026; live from Week 10, 2026).

In the Tuesday run, a deep dive that defers a bet type also chooses when to
look again (RERUN_AT): a time in Eastern on :00, :15, :30 or :45, no later
than 90 minutes before kickoff, with no earliest limit. Each bet type gets its
own time. The re-run job (scripts/si_rerun_job.py, every 15 minutes) re-runs
the deep dive on whatever is due; the first re-run may PICK, PASS, or move
the re-run once to a later time, and the second must PICK or PASS.

  - A missing, unreadable, off-grid or out-of-range time means Thursday
    9:00 PM ET (or the latest allowed time, if that is earlier), noted in the
    email.
  - If the laptop is asleep at the chosen time, the job runs as soon as it
    wakes; if nothing has run by 90 minutes before kickoff, the bet is a pass.
  - Re-runs due at the same time run side by side and share one picks email.

The schedule for each week is kept in data/self_improving/reruns/
(ncaaf_week_N_SEASON.json): one item per deferred bet type, with its status
(scheduled, running, done, moved, missed, failed). Only this module writes it.

The Control keeps its fixed Thursday 9 PM follow-up (src/followup_job.py).
"""

import fcntl
import json
import re
import uuid
from contextlib import contextmanager
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator, Optional

from src.game_filter import EASTERN

# Self-Improving deferrals use re-runs from this week (earlier weeks used the Thursday follow-up)
RERUNS_FROM_WEEK = {2026: 10}

QUARTERS = (0, 15, 30, 45)
LATEST_BEFORE_KICKOFF = timedelta(minutes=90)
RERUN_GRACE = timedelta(minutes=5)            # start-up allowance at the latest slot (see too_late)
FALLBACK_WEEKDAY, FALLBACK_TIME = 3, time(21, 0)       # Thursday 9:00 PM ET (Monday = 0)
MAX_ATTEMPTS = 2                                       # the first re-run may move once; the second decides
CFP_MAX_ATTEMPTS = 3                                   # a CFP game's re-run may move twice (from the 2026 postseason)
MAX_FAILURES = 2                                       # a re-run that fails twice is left undecided (a pass)
STALE_RUNNING = timedelta(hours=3)                     # a "running" item this old was interrupted: run it again
PULL_TIMING_PREFIX = "rerun_"

_WEEKDAYS = {name: i for i, names in enumerate((
    ("monday", "mon"), ("tuesday", "tue", "tues"), ("wednesday", "wed"), ("thursday", "thu", "thur", "thurs"),
    ("friday", "fri"), ("saturday", "sat"), ("sunday", "sun"))) for name in names}
_MONTHS = {name: i + 1 for i, names in enumerate((
    ("january", "jan"), ("february", "feb"), ("march", "mar"), ("april", "apr"), ("may",), ("june", "jun"),
    ("july", "jul"), ("august", "aug"), ("september", "sep", "sept"), ("october", "oct"), ("november", "nov"),
    ("december", "dec"))) for name in names}


def uses_reruns(week: int, season: int) -> bool:
    """Do this week's Self-Improving deferrals go to re-runs (rather than the Thursday follow-up)?"""
    first = RERUNS_FROM_WEEK.get(season)
    return first is not None and week >= first


def is_rerun(pull_timing: Optional[str]) -> bool:
    """Is this pull timing a Self-Improving re-run ('rerun_20261105T2015')?"""
    return bool(pull_timing) and str(pull_timing).startswith(PULL_TIMING_PREFIX)


# ---------------------------------------------------------------------------
# Times
# ---------------------------------------------------------------------------

def format_et(when: datetime) -> str:
    """'Thu Nov 5, 8:15 PM ET'."""
    local = when.astimezone(EASTERN)
    return f"{local.strftime('%a %b')} {local.day}, {local.strftime('%I:%M %p').lstrip('0')} ET"


def slot_label(when: datetime) -> str:
    """The pull timing (and line-path checkpoint) for a re-run that pulled its odds at `when`: 'rerun_20261105T2015'."""
    return PULL_TIMING_PREFIX + when.astimezone(EASTERN).strftime("%Y%m%dT%H%M")


def label_time(label: str) -> Optional[datetime]:
    """The Eastern time in a re-run label, or None."""
    try:
        return datetime.strptime(label[len(PULL_TIMING_PREFIX):], "%Y%m%dT%H%M").replace(tzinfo=EASTERN)
    except ValueError:
        return None


def latest_rerun(kickoff: datetime) -> datetime:
    """The latest time a re-run may be chosen for: 90 minutes before kickoff, rounded down to the quarter hour."""
    latest = (kickoff - LATEST_BEFORE_KICKOFF).astimezone(EASTERN)
    return latest.replace(minute=latest.minute - latest.minute % 15, second=0, microsecond=0)


def too_late(now: datetime, kickoff: datetime) -> bool:
    """
    Whether a re-run for a game kicking off at `kickoff` can no longer run at `now`: more than 90 minutes
    before kickoff has passed, allowing RERUN_GRACE for the job's start-up. launchd starts the job a few
    seconds after the quarter, so a re-run due at the latest allowed slot (kickoff minus 90 minutes,
    rounded down) used to be marked missed every time (found Nov 23, 2026).
    """
    return now > kickoff - LATEST_BEFORE_KICKOFF + RERUN_GRACE


POSTSEASON_FALLBACK_BEFORE = timedelta(hours=24)


def postseason_fallback(now: datetime, kickoff: datetime) -> Optional[datetime]:
    """
    A postseason run's default re-run time (from the 2026 postseason): 24 hours before kickoff, on the quarter
    hour, or the latest allowed time if that is earlier. None if no time is left.
    """
    when = (kickoff - POSTSEASON_FALLBACK_BEFORE).astimezone(EASTERN)
    when = when.replace(minute=when.minute - when.minute % 15, second=0, microsecond=0)
    when = min(when, latest_rerun(kickoff))
    if when <= now:
        when = latest_rerun(kickoff)
    return when if when > now else None


def fallback_time(now: datetime, kickoff: datetime, postseason: bool = False) -> Optional[datetime]:
    """
    The default re-run time: the next Thursday 9:00 PM ET after `now`, or the
    latest allowed time if that is earlier. None if no time is left. A postseason
    run's default is 24 hours before kickoff (postseason_fallback).
    """
    if postseason:
        return postseason_fallback(now, kickoff)
    local = now.astimezone(EASTERN)
    days = (FALLBACK_WEEKDAY - local.weekday()) % 7
    when = datetime.combine(local.date() + timedelta(days=days), FALLBACK_TIME, tzinfo=EASTERN)
    if when <= now:
        when += timedelta(days=7)
    latest = latest_rerun(kickoff)
    when = min(when, latest)
    return when if when > now else None


def parse_rerun_at(text: str, now: datetime) -> tuple[Optional[datetime], str]:
    """
    Read a RERUN_AT value such as 'Thursday Nov 5, 8:15 PM ET', 'Thu 11/5 8:15 PM',
    '2026-11-05 20:15 ET' or 'Wednesday 10:00 AM' (a weekday alone means its next
    one on or after `now`'s date). Times are Eastern. Returns (time, problem).
    """
    raw = (text or "").strip().strip("*").strip('"').strip()
    if not raw:
        return None, "no RERUN_AT was given"
    low = raw.lower().replace(".", "")
    low = re.sub(r"\b(et|edt|est|eastern( time)?)\b", " ", low)

    # The time of day
    clock: Optional[time] = None
    if re.search(r"\bnoon\b", low):
        clock = time(12, 0)
    elif re.search(r"\bmidnight\b", low):
        clock = time(0, 0)
    else:
        match = re.search(r"\b(\d{1,2})(?::(\d{2}))?\s*([ap])m\b", low)
        if match:
            hour, minute = int(match.group(1)), int(match.group(2) or 0)
            if not 1 <= hour <= 12 or minute > 59:
                return None, f"'{raw}' is not a time of day"
            hour = hour % 12 + (12 if match.group(3) == "p" else 0)
            clock = time(hour, minute)
        else:
            match = re.search(r"(?:\bt|\s|^)(\d{2}):(\d{2})\b", low)     # 24-hour, e.g. 2026-11-05 20:15
            if match and int(match.group(1)) <= 23 and int(match.group(2)) <= 59 and \
                    (int(match.group(1)) > 12 or int(match.group(1)) == 0 or re.search(r"\d{4}-\d{2}-\d{2}", low)):
                clock = time(int(match.group(1)), int(match.group(2)))
    if clock is None:
        return None, f"'{raw}' has no clear time of day (give AM/PM)"

    # The date
    local_now = now.astimezone(EASTERN)
    day: Optional[date] = None
    match = re.search(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b", low)
    if match:
        day = _safe_date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
    if day is None:
        match = re.search(r"\b(" + "|".join(sorted(_MONTHS, key=len, reverse=True)) + r")[a-z]*\s+(\d{1,2})\b", low)
        if match:
            day = _nearest_year(_MONTHS[match.group(1)], int(match.group(2)), local_now.date())
    if day is None:
        match = re.search(r"\b(\d{1,2})/(\d{1,2})\b", low)
        if match:
            day = _nearest_year(int(match.group(1)), int(match.group(2)), local_now.date())
    if day is None:
        match = re.search(r"\b(" + "|".join(sorted(_WEEKDAYS, key=len, reverse=True)) + r")\b", low)
        if match:
            day = local_now.date() + timedelta(days=(_WEEKDAYS[match.group(1)] - local_now.weekday()) % 7)
    if day is None:
        return None, f"'{raw}' has no day or date"
    return datetime.combine(day, clock, tzinfo=EASTERN), ""


def _safe_date(year: int, month: int, day: int) -> Optional[date]:
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _nearest_year(month: int, day: int, today: date) -> Optional[date]:
    """A month and day with no year: this year's, or next year's if that is closer (a December run)."""
    options = [d for d in (_safe_date(today.year, month, day), _safe_date(today.year + 1, month, day)) if d]
    return min(options, key=lambda d: abs((d - today).days)) if options else None


def choose_rerun_time(text: str, now: datetime, kickoff: datetime,
                      postseason: bool = False) -> tuple[Optional[datetime], str]:
    """
    The re-run time for a deferral: the analyst's RERUN_AT if it is usable
    (Eastern, on :00/:15/:30/:45, after `now`, no later than 90 minutes before
    kickoff), otherwise the default (fallback_time) with a note saying why.
    (None, note) when there is no time left before kickoff.
    """
    chosen, problem = parse_rerun_at(text, now)
    if chosen is not None:
        latest = latest_rerun(kickoff)
        if chosen.minute not in QUARTERS or chosen.second:
            problem = f"{format_et(chosen)} is not on :00, :15, :30 or :45"
        elif chosen <= now:
            problem = f"{format_et(chosen)} has already passed"
        elif chosen > latest:
            problem = f"{format_et(chosen)} is later than {format_et(latest)} (90 minutes before kickoff)"
        else:
            return chosen, ""
    default = fallback_time(now, kickoff, postseason)
    if default is None:
        return None, f"RERUN_AT: {problem}, and no time is left before kickoff, so it is a pass"
    return default, f"RERUN_AT: {problem}, so it re-runs at the default time, {format_et(default)}"


# ---------------------------------------------------------------------------
# The schedule (one file per week)
# ---------------------------------------------------------------------------

def schedule_dir(root: Path) -> Path:
    return root / "reruns"


def schedule_file(root: Path, week: int, season: int, sport: str = "ncaaf") -> Path:
    return schedule_dir(root) / f"{sport}_week_{week}_{season}.json"


@contextmanager
def _locked(root: Path) -> Iterator[None]:
    """Only one process changes the schedule at a time (re-runs can overlap)."""
    directory = schedule_dir(root)
    directory.mkdir(parents=True, exist_ok=True)
    with open(directory / ".lock", "w") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def _read(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return json.loads(path.read_text()).get("items", [])


def _write(path: Path, items: list[dict[str, Any]], week: int, season: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"week": week, "season": season, "items": items}, indent=2, default=str))
    tmp.replace(path)


def load_schedule(root: Path, week: int, season: int) -> list[dict[str, Any]]:
    """A week's re-run items (empty if none)."""
    return _read(schedule_file(root, week, season))


def all_items(root: Path) -> list[dict[str, Any]]:
    """Every week's re-run items."""
    items = []
    for path in sorted(schedule_dir(root).glob("*_week_*.json")):
        items += _read(path)
    return items


def schedule_deferrals(
    deferrals: list[dict], kickoffs: dict[str, Optional[datetime]], rerun_texts: dict[tuple[str, str], str],
    now: datetime, week: int, season: int, root: Path, attempt: int = 1, deferred_in: str = "standard",
    moved_from: Optional[dict[str, dict]] = None,
    postseason: Optional[dict[str, dict]] = None,
) -> tuple[list[dict], list[dict]]:
    """
    Put deferrals on the schedule, each at its own time, and add the time to
    each deferral dict ('rerun_at', 'rerun_at_text', 'rerun_note') for the email.

    Args:
        deferrals: The run's deferral dicts (game, game_id, bet_type, reason, waiting_for, pick_if).
        kickoffs: Kickoff for each game_id.
        rerun_texts: The RERUN_AT text for each (game_id, bet_type).
        attempt: 1 for the Tuesday run's deferrals, 2 for a move made at a re-run.
        deferred_in: The pull timing of the run that deferred ('standard' or a re-run's).
        moved_from: For a move, the item each (game_id:bet_type) moves from.
        postseason: For a postseason run (from Week 16, 2026), each game's postseason details
            ({'note', 'cfp', ...}): its deferrals default to 24 hours before kickoff, and a CFP game's
            re-run may be moved twice (max_attempts 3). A move keeps the item's details.

    Returns:
        (items scheduled, deferrals that had no time left: passes).
    """
    scheduled, no_time = [], []
    path = schedule_file(root, week, season)
    with _locked(root):
        items = _read(path)
        for d in deferrals:
            game_id, bet = d.get("game_id", ""), str(d.get("bet_type", "")).lower()
            kickoff = kickoffs.get(game_id)
            text = rerun_texts.get((game_id, bet), "")
            previous = (moved_from or {}).get(f"{game_id}:{bet}")
            post = (postseason or {}).get(game_id) or (previous or {}).get("postseason")
            if kickoff is None:
                when, note = fallback_time(now, now + timedelta(days=7), bool(post)), "no kickoff time was known"
            else:
                when, note = choose_rerun_time(text, now, kickoff, bool(post))
            d["rerun_at_given"] = text
            d["rerun_note"] = note
            if when is None:
                d["rerun_at"] = d["rerun_at_text"] = ""
                no_time.append(d)
                continue
            d["rerun_at"], d["rerun_at_text"] = when.isoformat(), format_et(when)
            item = {
                "id": uuid.uuid4().hex[:12], "week": week, "season": season, "game_id": game_id,
                "game": d.get("game", ""), "bet_type": bet, "reason": d.get("reason", ""),
                "waiting_for": d.get("waiting_for", ""), "pick_if": d.get("pick_if", ""),
                "rerun_at": when.isoformat(), "rerun_at_text": format_et(when), "rerun_at_given": text,
                "time_note": note, "kickoff": kickoff.isoformat() if kickoff else "",
                "attempt": (previous.get("attempt", 1) + 1) if previous else attempt,
                "max_attempts": (previous or {}).get("max_attempts") or (CFP_MAX_ATTEMPTS if (post or {}).get("cfp") else MAX_ATTEMPTS),
                "postseason": post or None,
                "deferred_in": deferred_in, "deferred_at": now.isoformat(),
                "first_item": previous.get("first_item") or previous.get("id") if previous else None,
                "status": "scheduled", "failures": 0, "result": "", "ran_in": "",
            }
            items.append(item)
            scheduled.append(item)
        _write(path, items, week, season)
    return scheduled, no_time


def claim_due(root: Path, now: datetime) -> tuple[list[dict], list[dict]]:
    """
    Take the items whose time has come (marked 'running'), and the ones it is
    now too late for (marked 'missed'). A 'running' item older than
    STALE_RUNNING was interrupted and is taken again.

    Returns:
        (due items, missed items).
    """
    due, missed = [], []
    with _locked(root):
        for path in sorted(schedule_dir(root).glob("*_week_*.json")):
            items = _read(path)
            changed = False
            for item in items:
                stale = (item["status"] == "running" and item.get("started_at")
                         and now - datetime.fromisoformat(item["started_at"]) > STALE_RUNNING)
                if item["status"] != "scheduled" and not stale:
                    continue
                if datetime.fromisoformat(item["rerun_at"]) > now:
                    continue
                kickoff = datetime.fromisoformat(item["kickoff"]) if item.get("kickoff") else None
                if kickoff is not None and too_late(now, kickoff):
                    item.update(status="missed", result="pass", finished_at=now.isoformat(),
                                result_note=f"Nothing had run by 90 minutes before kickoff (the re-run was due "
                                            f"{item['rerun_at_text']}; the laptop was probably asleep), so it is a pass.")
                    missed.append(item)
                else:
                    item.update(status="running", started_at=now.isoformat())
                    due.append(item)
                changed = True
            if changed:
                _write(path, items, items[0]["week"], items[0]["season"])
    return due, missed


def finish(root: Path, item: dict, **updates: Any) -> None:
    """Record what happened to an item (status, result, ran_in, result_note...)."""
    path = schedule_file(root, item["week"], item["season"])
    with _locked(root):
        items = _read(path)
        for existing in items:
            if existing["id"] == item["id"]:
                existing.update(updates)
                item.update(updates)
        _write(path, items, item["week"], item["season"])


def release_failed(root: Path, item: dict, error: str, now: datetime) -> bool:
    """
    A re-run failed: put the item back on the schedule to try at the next
    quarter hour, or, after MAX_FAILURES, leave it undecided. Returns True if
    it will be tried again. An item the batch had already decided (done or
    moved) before the error is left alone, so it can't be decided twice or
    logged twice (found Nov 23, 2026).
    """
    path = schedule_file(root, item["week"], item["season"])
    with _locked(root):
        items = _read(path)
        current = next((i for i in items if i["id"] == item["id"]), None)
        if current is None or current["status"] != "running":
            if current is not None:
                item.update(current)
            return False
        failures = int(current.get("failures", 0)) + 1
        if failures >= MAX_FAILURES:
            updates = dict(status="failed", failures=failures, result="pass", finished_at=now.isoformat(),
                           result_note=f"The re-run failed {failures} times ({error}), so no decision was made: a pass.")
        else:
            updates = dict(status="scheduled", failures=failures, last_error=error)
        current.update(updates)
        item.update(updates)
        _write(path, items, item["week"], item["season"])
    return updates["status"] == "scheduled"


def pending_lines(root: Path, week: int, season: int) -> list[str]:
    """One line per item still to run, for the emails ('Thu Nov 5, 8:15 PM ET — Game (Total)')."""
    items = [i for i in load_schedule(root, week, season) if i["status"] in ("scheduled", "running")]
    return [f"{i['rerun_at_text']} — {i['game']} ({i['bet_type'].capitalize()})"
            for i in sorted(items, key=lambda i: i["rerun_at"])]


def rerun_lines(text: str) -> dict[str, str]:
    """The RERUN_AT text of each deferral block in one game's deep-dive output, keyed by BET_TYPE (lowercased)."""
    found: dict[str, str] = {}
    for block in re.split(r"\n---\s*\n", text):
        if not re.search(r"^\**DEFER\**:", block, re.MULTILINE):
            continue
        bet = re.search(r"^\**BET_TYPE\**:\s*(.+?)\s*$", block, re.MULTILINE)
        when = re.search(r"^\**RERUN_AT\**:\s*\**\s*(.+?)\s*$", block, re.MULTILINE)
        if bet:
            found[bet.group(1).strip().strip("*").lower()] = when.group(1).strip().strip("*").strip() if when else ""
    return found
