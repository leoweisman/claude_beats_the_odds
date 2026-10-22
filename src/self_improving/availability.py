"""
When each team's official availability reports are due, for the
Self-Improving data pack (the operator's request, October 2026).

Conferences publish player availability reports only for conference games,
each on its own schedule. The pack gives the analyst this schedule (not the
reports themselves, which come from six different conference sites) so
"when is the next report due?" (lesson 3) is answered the same way every
time. Schedules are from each conference's 2026 policy as published
(researched October 2026). Reports give a status only, never the injury.
"""

from dataclasses import dataclass
from datetime import datetime, time, timedelta
from typing import Optional
from zoneinfo import ZoneInfo

from src.game_filter import EASTERN


@dataclass(frozen=True)
class ReportPolicy:
    days_before: tuple[int, ...]           # midweek reports, in days before the game
    deadline: Optional[time]               # midweek deadline (local time), or None if not published
    deadline_zone: str                     # time zone of the deadline
    final_minutes: int                     # final report, minutes before kickoff
    where: str                             # where the reports are posted


POLICIES: dict[str, ReportPolicy] = {
    "SEC": ReportPolicy((3, 2, 1), time(20, 0), "America/New_York", 90, "SECSports.com"),
    "Big Ten": ReportPolicy((3, 2, 1), time(20, 0), "America/New_York", 120, "BigTen.org"),
    "Big 12": ReportPolicy((3, 2, 1), None, "America/New_York", 90, "Big12Sports.com"),
    "ACC": ReportPolicy((3, 2, 1), None, "America/New_York", 120, "theACC.com"),
    "Pac-12": ReportPolicy((3, 2, 1), time(20, 0), "America/Denver", 120, "Pac-12.com"),
    "Mountain West": ReportPolicy((2,), None, "America/New_York", 180, "TheMW.com"),
}


def _clock(moment: datetime) -> str:
    local = moment.astimezone(EASTERN)
    return f"{local.strftime('%a %b %d')} {local.strftime('%I:%M %p').lstrip('0')} ET"


def report_schedule(conference: str, conference_game: Optional[bool], kickoff: Optional[datetime],
                    now: datetime) -> str:
    """The pack's availability-report section for one game."""
    if not conference_game:
        return ("Non-conference game: no conference requires an official availability report, so "
                "availability comes only from the coaches and reporting.")
    policy = POLICIES.get(conference)
    if policy is None:
        return (f"{conference} conference game: no league-wide availability report policy was found "
                f"(checked October 2026), so availability comes from the coaches and reporting.")
    if kickoff is None:
        return f"{conference} conference game: official availability reports apply, but the kickoff time is unknown."

    zone = ZoneInfo(policy.deadline_zone)
    game_day = kickoff.astimezone(zone).date()
    midweek: list[tuple[datetime, str]] = []
    for days in policy.days_before:
        day = game_day - timedelta(days=days)
        if policy.deadline is not None:
            due = datetime.combine(day, policy.deadline, zone)
            midweek.append((due, _clock(due)))
        else:
            due = datetime.combine(day, time(23, 59), zone)      # 'that night', for ordering only
            midweek.append((due, f"{due.astimezone(EASTERN).strftime('%a %b %d')} evening (no set time)"))
    final = kickoff - timedelta(minutes=policy.final_minutes)
    final_text = f"{_clock(final)}, {policy.final_minutes} min before kickoff"
    reports = midweek + [(final, final_text)]

    lines = [f"{conference} conference game: each team posts official availability reports on {policy.where}, "
             f"due {', '.join(text for _, text in midweek)}, and a final report by {final_text}. "
             "Status only (probable, questionable, doubtful, out); players not listed are available."]
    upcoming = [text for due, text in reports if due > now]
    filed = len(reports) - len(upcoming)
    if not upcoming:
        return lines[0]
    if filed == 0:
        lines.append(f"As of this pack ({_clock(now)}), no report for this game is out yet; the first is due "
                     f"{upcoming[0]}.")
    else:
        lines.append(f"As of this pack ({_clock(now)}), {filed} of {len(reports)} reports should be out; "
                     f"the next is due {upcoming[0]}.")
    return "\n".join(lines)
