"""
Email notification system for the CFB Betting Analysis Agent.

Sends pick summaries via Gmail SMTP after analysis sessions.
Supports HTML email with plain-text fallback.
"""

import logging
import smtplib
import time
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Optional

from src.data_models import AnalyzedGame, Pick
from src.game_context import game_heading, game_numbers, kickoff_label, short_matchup, short_selection

logger = logging.getLogger(__name__)

# A temporary failure (a 4xx reply such as Gmail's "421 Temporary System Problem", a dropped connection, or no
# network) is tried again after these waits, in seconds; anything else (a 5xx reply, a bad password) is not.
# Nov 16, 2026: Gmail refused the 2:15 AM Self-Improving results email with a 421, and that was the week's last
# scheduled run, so nothing tried again.
RETRY_WAITS = (60, 120, 240)

# Sport display names
SPORT_NAMES = {
    "ncaaf": "CFB",
    "ncaab": "NCAAM",
    "ncaaw": "NCAAW",
}


def send_email(subject: str, text_body: str, html_body: str | None, config: dict | None) -> bool:
    """
    Send an email through the SMTP account in config.yaml.

    Used for every email the system sends: picks, post-mortems, and
    error alerts from the scheduled jobs.

    Args:
        subject: Subject line.
        text_body: Plain-text body.
        html_body: HTML body, or None for a plain-text-only email.
        config: Loaded config dict with email settings.

    Returns:
        True if the email was sent, False if email is disabled in config.

    Raises:
        ValueError: If config is missing.
        smtplib.SMTPException: If sending fails.
    """
    if config is None:
        raise ValueError("Config required to send email. Pass the loaded config dict.")

    email_config = config.get("notifications", {}).get("email", {})
    if not email_config.get("enabled", False):
        logger.info("Email notifications disabled in config.")
        return False

    sender = email_config["sender_email"]
    recipients = email_config["recipient_emails"]

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = sender
    msg["To"] = ", ".join(recipients)
    msg.attach(MIMEText(text_body, "plain"))
    if html_body:
        msg.attach(MIMEText(html_body, "html"))

    for attempt in range(len(RETRY_WAITS) + 1):
        delivered = False
        try:
            server = smtplib.SMTP(email_config["smtp_server"], email_config["smtp_port"], timeout=60)
            try:
                server.starttls()
                server.login(sender, email_config["sender_password"])
                server.sendmail(sender, recipients, msg.as_string())
                delivered = True                  # accepted: never sent again, whatever happens next
            finally:
                try:
                    server.quit()
                except (smtplib.SMTPException, OSError) as e:
                    if delivered:                 # e.g. a 421 to QUIT after the message went through
                        logger.warning("Email sent, but closing the connection failed (%s)", e)
                    server.close()
            logger.info("Email sent to %s", ", ".join(recipients))
            return True
        except smtplib.SMTPAuthenticationError:
            logger.error(
                "Email auth failed. Check your Gmail app password in config.yaml. "
                "You need a Gmail App Password, not your regular password. "
                "See: https://support.google.com/accounts/answer/185833"
            )
            raise
        except (smtplib.SMTPException, OSError) as e:
            if delivered:
                logger.info("Email sent to %s", ", ".join(recipients))
                return True
            if not _temporary(e) or attempt == len(RETRY_WAITS):
                logger.error("Failed to send email: %s", e)
                raise
            logger.warning("Email not sent (temporary failure: %s); trying again in %d seconds",
                           e, RETRY_WAITS[attempt])
            time.sleep(RETRY_WAITS[attempt])
    return True


def _temporary(error: Exception) -> bool:
    """
    Worth trying again: a 4xx SMTP reply, a dropped connection, or a network error. Other SMTP errors without
    a code (a refused recipient, an unsupported command) are permanent. smtplib's errors are a kind of OSError,
    so they are checked first.
    """
    code = getattr(error, "smtp_code", None)
    if isinstance(code, int):
        return 400 <= code < 500
    if isinstance(error, (smtplib.SMTPServerDisconnected, smtplib.SMTPConnectError)):
        return True
    if isinstance(error, smtplib.SMTPException):
        return False
    return isinstance(error, OSError)            # no network, timeouts, refused connections


def send_picks_email(
    picks: list[Pick],
    passes: list[dict] | None = None,
    sport: str = "ncaaf",
    week: int = 0,
    season: int = 2026,
    round_name: str = "",
    config: dict | None = None,
    dry_run: bool = False,
    rejected: list[str] | None = None,
    notes: list[str] | None = None,
    sections: list[tuple[str, list[str]]] | None = None,
    games: list[AnalyzedGame] | None = None,
    deferrals: list[dict] | None = None,
    subject_suffix: str = "",
    no_picks_text: str = "No picks this week.",
    arm_label: str = "",
) -> str:
    """
    Send an email summarizing this session's picks.

    Args:
        picks: List of Pick objects to include.
        passes: List of pass dicts with 'game' and 'reason' keys.
        rejected: Messages for picks that were rejected and NOT logged
            (e.g. the line didn't match the book's odds), each with its reason.
        notes: Short run notes shown near the top (e.g. the ratings page's
            update date, so stale data is easy to spot).
        sections: Extra sections shown after the picks, as (title, lines)
            pairs (e.g. the ranked-team schedule check).
        games: The analyzed-game records for this week. When given, each
            pick's heading shows the rankings at the time of analysis, and a
            line compares the market, the deep dive's fair line, and SP+.
        deferrals: Decisions the Tuesday run put off to Thursday's follow-up.
        subject_suffix: Added to the subject, e.g. " — Thursday follow-up".
        no_picks_text: What the summary table says when there are no picks.
        arm_label: Which arm of the experiment ('Control' or 'Self-Improving'),
            shown in the subject and heading, e.g. "[CFB Control] Agent Picks".
        sport: Sport alias ('ncaaf', 'ncaab', 'ncaaw').
        week: Week number.
        season: Season year.
        round_name: Optional round name (e.g., "Sweet 16") for display.
        config: Loaded config dict with email settings.
        dry_run: If True, return the email body without sending.

    Returns:
        The formatted email body (HTML). In dry_run mode, also prints to stdout.
    """
    passes = passes or []
    rejected = rejected or []
    sport_label = SPORT_NAMES.get(sport, sport.upper())
    if arm_label:
        sport_label = f"{sport_label} {arm_label}"
    week_label = round_name if round_name else f"Week {week}"
    subject = f"[{sport_label}] Agent Picks — {week_label}, {season}{subject_suffix}"
    if rejected:
        subject += f" ({len(rejected)} rejected)"

    html_body = _build_html_body(picks, passes, sport_label, week_label, season, rejected, notes, sections, games,
                                 deferrals, no_picks_text)
    text_body = _build_text_body(picks, passes, sport_label, week_label, season, rejected, notes, sections, games,
                                 deferrals, no_picks_text)

    if dry_run:
        print(f"\n{'='*60}")
        print(f"  DRY RUN — Email Preview")
        print(f"  Subject: {subject}")
        print(f"{'='*60}")
        print(text_body)
        print(f"{'='*60}")
        print(f"  (HTML version also generated — {len(html_body)} chars)")
        print(f"{'='*60}\n")
        return html_body

    # Send for real
    send_email(subject, text_body, html_body, config)
    return html_body


# ---------------------------------------------------------------------------
# Layout shared by both versions: a summary table, then each game in order
# ---------------------------------------------------------------------------

@dataclass
class _GameBlock:
    """One analyzed game in the email: its heading, numbers, picks, and passes."""

    heading: str
    kickoff: Optional[datetime] = None
    numbers: str = ""
    picks: list[Pick] = field(default_factory=list)
    passes: list[dict] = field(default_factory=list)
    deferrals: list[dict] = field(default_factory=list)


SUMMARY_COLUMNS = ["Kickoff", "Matchup", "Pick", "Book", "Odds", "Play to", "Units"]


def _summary_rows(picks: list[Pick], games: list[AnalyzedGame] | None) -> list[list[str]]:
    """One row per pick, earliest kickoff first."""
    rows = []
    for pick in sorted(picks, key=_kickoff_sort_key):
        record = _game_for(pick, games)
        matchup = short_matchup(
            pick.away_team, pick.home_team,
            record.away_rank if record else None, record.home_rank if record else None,
            record.neutral_site if record else None,
        )
        rows.append([
            kickoff_label(pick.commence_time),
            matchup,
            short_selection(pick),
            pick.bookmaker or "—",
            f"{pick.odds:+d}",
            f"{pick.play_to_odds:+d}" if pick.play_to_odds is not None else "—",
            f"{pick.unit_size:g}u",
        ])
    return rows


def _kickoff_sort_key(item: Any) -> str:
    """Sort key putting the earliest kickoff first (unknown times last)."""
    kickoff = getattr(item, "commence_time", None) if not isinstance(item, _GameBlock) else item.kickoff
    return kickoff.isoformat() if kickoff else "9999"


def _game_blocks(picks: list[Pick], passes: list[dict], games: list[AnalyzedGame] | None,
                 deferrals: list[dict] | None = None) -> list[_GameBlock]:
    """Every analyzed game with its picks and passes, earliest kickoff first."""
    blocks: dict[str, _GameBlock] = {}
    names: dict[str, str] = {}   # 'Away at Home' -> block key, for passes without a game ID

    for record in games or []:
        key = record.game_id
        blocks[key] = _GameBlock(
            heading=game_heading(record), kickoff=record.commence_time, numbers=game_numbers(record)
        )
        names[f"{record.away_team} at {record.home_team}"] = key

    for pick in picks:
        key = pick.game_id or _game_key(pick)
        if key not in blocks:
            blocks[key] = _GameBlock(heading=f"{pick.away_team} at {pick.home_team}", kickoff=pick.commence_time)
            names[f"{pick.away_team} at {pick.home_team}"] = key
        blocks[key].picks.append(pick)
        blocks[key].kickoff = blocks[key].kickoff or pick.commence_time

    for kind, items in (("passes", passes), ("deferrals", deferrals or [])):
        for item in items:
            key = item.get("game_id") or names.get(item.get("game", ""), item.get("game", "") or "?")
            if key not in blocks:
                blocks[key] = _GameBlock(heading=item.get("game", "Unknown game"))
            getattr(blocks[key], kind).append(item)

    return sorted(blocks.values(), key=lambda b: (_kickoff_sort_key(b), b.heading))


def _split_notes(notes: list[str] | None) -> tuple[list[str], list[str]]:
    """(warnings for the top of the email, other run notes for the bottom)."""
    warnings = [n for n in notes or [] if n.upper().startswith("WARNING")]
    return warnings, [n for n in notes or [] if n not in warnings]


def _deferral_line(item: dict) -> str:
    """'Total: reason Waiting for: ... Would bet: ...' for a deferral."""
    bet_type = (item.get("bet_type") or "bet").strip().capitalize()
    parts = [f"{bet_type}{_scan_tag(item.get('scan_flagged'))}: {item.get('reason', '')}"]
    if item.get("waiting_for"):
        parts.append(f"Waiting for: {item['waiting_for']}")
    if item.get("pick_if"):
        parts.append(f"Would bet: {item['pick_if']}")
    if item.get("rerun_at_text"):
        parts.append(f"Re-run: {item['rerun_at_text']}")
    return " ".join(p if p.endswith((".", "?", "!")) else p + "." for p in parts)


def _reruns(deferrals: list[dict]) -> bool:
    """Self-Improving deferrals from Week 10, 2026 carry their own re-run time (src/self_improving/reruns.py)."""
    return any(item.get("rerun_at_text") for item in deferrals)


def _deferral_rows(deferrals: list[dict], games: list[AnalyzedGame] | None) -> list[list[str]]:
    """
    [matchup, bet type, waiting for, would bet, re-run time] for the deferred
    list, soonest re-run first ('' for a Thursday follow-up deferral).
    """
    rows = []
    for item in sorted(deferrals, key=lambda i: i.get("rerun_at") or ""):
        record = next((g for g in games or [] if g.game_id == item.get("game_id")), None)
        if record:
            matchup = short_matchup(record.away_team, record.home_team, record.away_rank,
                                    record.home_rank, record.neutral_site)
        else:
            matchup = item.get("game", "?")
        rows.append([matchup, (item.get("bet_type") or "").capitalize(),
                     item.get("waiting_for") or item.get("reason", ""), item.get("pick_if", ""),
                     item.get("rerun_at_text", "")])
    return rows


def _pass_line(item: dict) -> str:
    """'Spread: reason' for a pass, with the scan tag."""
    bet_type = (item.get("bet_type") or "bet").strip().capitalize()
    return f"{bet_type}{_scan_tag(item.get('scan_flagged'))}: {item.get('reason', 'No edge found.')}"


# ---------------------------------------------------------------------------
# Plain-text body
# ---------------------------------------------------------------------------

def _text_table(header: list[str], rows: list[list[str]]) -> list[str]:
    """A fixed-width table."""
    widths = [max(len(str(r[i])) for r in [header] + rows) for i in range(len(header))]
    def line(cells):
        return "  " + "  ".join(str(c).ljust(w) for c, w in zip(cells, widths)).rstrip()
    return [line(header), "  " + "  ".join("-" * w for w in widths)] + [line(r) for r in rows]


def _build_text_body(
    picks: list[Pick],
    passes: list[dict],
    sport_label: str,
    week_label: str,
    season: int,
    rejected: list[str] | None = None,
    notes: list[str] | None = None,
    sections: list[tuple[str, list[str]]] | None = None,
    games: list[AnalyzedGame] | None = None,
    deferrals: list[dict] | None = None,
    no_picks_text: str = "No picks this week.",
) -> str:
    """Build a clean plain-text email body."""
    rejected = rejected or []
    deferrals = deferrals or []
    warnings, run_notes = _split_notes(notes)
    lines = [f"{sport_label} Agent Picks — {week_label}, {season}", "=" * 50, ""]

    counts = (f"Games analyzed: {_count_games(picks, passes, deferrals)} | Picks: {len(picks)} | Passes: {len(passes)} | "
              f"Total units: {sum(p.unit_size for p in picks):.2f}u | "
              f"Very-high/max picks: {_count_big_picks(picks)}")
    if deferrals:
        counts += f" | Deferred (re-run times below): {len(deferrals)}" if _reruns(deferrals) else \
            f" | Deferred to Thursday: {len(deferrals)}"
    if rejected:
        counts += f" | Rejected (NOT logged): {len(rejected)}"
    lines.append(counts)
    lines += warnings
    lines.append("")

    lines += ["-" * 50, "PICKS AT A GLANCE", "-" * 50]
    rows = _summary_rows(picks, games)
    lines += _text_table(SUMMARY_COLUMNS, rows) if rows else [f"  {no_picks_text}"]
    lines.append("")

    # Rejected picks come straight after the summary so they can't be missed
    if rejected:
        lines += ["-" * 50, "REJECTED PICKS — not logged", "-" * 50,
                  "  These picks failed a check and were left out of the log:"]
        lines += [f"  - {message}" for message in rejected]
        lines.append("")

    if deferrals and _reruns(deferrals):
        lines += ["-" * 50, "DEFERRED — RE-RUN TIMES", "-" * 50,
                  "  Each is decided again at its own time, once this news is in:"]
        for matchup, bet, waiting, would, when in _deferral_rows(deferrals, games):
            lines.append(f"  - {when or 'time not set'}: {matchup} ({bet}) — waiting for: {waiting}. Would bet: {would}")
        lines.append("")
    elif deferrals:
        lines += ["-" * 50, "DEFERRED TO THURSDAY", "-" * 50,
                  "  Decided on Thursday night once this news is in:"]
        for matchup, bet, waiting, would, _ in _deferral_rows(deferrals, games):
            lines.append(f"  - {matchup} ({bet}) — waiting for: {waiting}. Would bet: {would}")
        lines.append("")

    lines += ["-" * 50, "GAME BY GAME", "-" * 50]
    for block in _game_blocks(picks, passes, games, deferrals):
        lines += ["", f"  {block.heading}", f"  {kickoff_label(block.kickoff)}"]
        if block.numbers:
            lines.append(f"  {block.numbers}")
        for pick in block.picks:
            lines += [
                "",
                f"    PICK — {pick.bet_type.upper()}: {pick.selection}",
                f"    {pick.bookmaker or 'Best available'} ({pick.odds:+d})"
                + (f", play to {pick.play_to_odds:+d}" if pick.play_to_odds is not None else "")
                + f" — {pick.unit_size:g}u [{pick.confidence}]{_scan_tag(pick.scan_flagged)}",
            ]
            brief = _truncate_reasoning(pick.reasoning, max_sentences=3)
            if brief:
                lines.append(f"    {brief}")
            lines += [f"      - {factor}" for factor in pick.key_factors[:5]]
        if block.passes or block.deferrals:
            lines.append("")
            lines += [f"    Deferred — {_deferral_line(item)}" for item in block.deferrals]
            lines += [f"    Pass — {_pass_line(item)}" for item in block.passes]

    if run_notes:
        lines += ["", "-" * 50, "ABOUT THIS RUN", "-" * 50]
        lines += [f"  {note}" for note in run_notes]

    for title, section_lines in sections or []:
        lines += ["", "-" * 50, title.upper(), "-" * 50]
        lines += [f"  {line}" for line in section_lines]

    lines += ["", "— CFB Betting Analysis Agent", ""]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# HTML body
# ---------------------------------------------------------------------------

def _build_html_body(
    picks: list[Pick],
    passes: list[dict],
    sport_label: str,
    week_label: str,
    season: int,
    rejected: list[str] | None = None,
    notes: list[str] | None = None,
    sections: list[tuple[str, list[str]]] | None = None,
    games: list[AnalyzedGame] | None = None,
    deferrals: list[dict] | None = None,
    no_picks_text: str = "No picks this week.",
) -> str:
    """Build an HTML email body that reads well on mobile."""
    rejected = rejected or []
    deferrals = deferrals or []
    warnings, run_notes = _split_notes(notes)

    warnings_html = "".join(
        f"<div style='margin-top:6px;font-size:13px;color:#a12626;'>{_esc(w)}</div>" for w in warnings
    )
    rejected_count_html = f" &nbsp;|&nbsp; <strong>Rejected:</strong> {len(rejected)}" if rejected else ""
    reruns = _reruns(deferrals)
    if deferrals:
        rejected_count_html = (f" &nbsp;|&nbsp; <strong>{'Deferred' if reruns else 'Deferred to Thursday'}:</strong> "
                               f"{len(deferrals)}" + rejected_count_html)

    deferred_html = ""
    if deferrals:
        items = "".join(
            f"<li style='margin:4px 0;'>"
            + (f"<strong style='color:#8a6100;'>{_esc(t or 'time not set')}</strong>: " if reruns else "")
            + f"<strong>{_esc(m)}</strong> ({_esc(b)}) — waiting for: {_esc(w)}. "
            f"Would bet: {_esc(p)}</li>"
            for m, b, w, p, t in _deferral_rows(deferrals, games)
        )
        title = f"Deferred — re-run times ({len(deferrals)})" if reruns else f"Deferred to Thursday ({len(deferrals)})"
        intro = ("Each is decided again at its own time, once this news is in:" if reruns
                 else "Decided on Thursday night once this news is in:")
        deferred_html = f"""
        <div style="border:1px solid #e6c46a;border-radius:8px;padding:14px;margin:16px 0;background:#fff8e6;">
            <div style="font-size:15px;font-weight:bold;color:#8a6100;">{title}</div>
            <div style="margin-top:4px;font-size:13px;color:#555;">{intro}</div>
            <ul style="margin:6px 0 0 0;padding-left:20px;font-size:14px;color:#333;">{items}</ul>
        </div>
        """

    # Summary table
    rows = _summary_rows(picks, games)
    cell = "padding:6px 8px;border-bottom:1px solid #e5e5e5;vertical-align:top;"
    if rows:
        header = "".join(
            f"<th style='{cell}text-align:left;font-size:12px;color:#666;font-weight:600;'>{c}</th>"
            for c in SUMMARY_COLUMNS
        )
        body = "".join(
            "<tr>" + "".join(
                f"<td style='{cell}{'white-space:nowrap;' if i >= 3 else ''}'>{_esc(v)}</td>"
                for i, v in enumerate(row)
            ) + "</tr>"
            for row in rows
        )
        summary_html = (
            "<div style='overflow-x:auto;'><table style='border-collapse:collapse;width:100%;font-size:13px;'>"
            f"<thead><tr>{header}</tr></thead><tbody>{body}</tbody></table></div>"
        )
    else:
        summary_html = f"<p style='color:#777;font-size:14px;'>{_esc(no_picks_text)}</p>"

    rejected_html = ""
    if rejected:
        items = "".join(f"<li style='margin:4px 0;'>{_esc(m)}</li>" for m in rejected)
        rejected_html = f"""
        <div style="border:1px solid #e0a8a8;border-radius:8px;padding:14px;margin:16px 0;background:#fdf3f3;">
            <div style="font-size:15px;font-weight:bold;color:#a12626;">
                Rejected picks — not logged ({len(rejected)})
            </div>
            <div style="margin-top:4px;font-size:13px;color:#555;">
                These picks failed a check and were left out of the log:
            </div>
            <ul style="margin:6px 0 0 0;padding-left:20px;font-size:14px;color:#333;">{items}</ul>
        </div>
        """

    conf_colors = {"low": "#888888", "medium": "#2196F3", "high": "#4CAF50",
                   "very_high": "#FF9800", "max": "#f44336"}

    games_html = ""
    for block in _game_blocks(picks, passes, games, deferrals):
        picks_html = ""
        for pick in block.picks:
            color = conf_colors.get(pick.confidence, "#333333")
            brief = _truncate_reasoning(pick.reasoning, max_sentences=3)
            factors = "".join(f"<li style='margin:2px 0;'>{_esc(f)}</li>" for f in pick.key_factors[:5])
            play_to = f", play to {pick.play_to_odds:+d}" if pick.play_to_odds is not None else ""
            picks_html += f"""
            <div style="margin-top:10px;padding:10px;border-left:3px solid {color};background:#ffffff;">
                <span style="background:{color};color:white;border-radius:4px;padding:2px 8px;font-size:12px;font-weight:bold;">
                    {pick.confidence.upper()}
                </span>
                <span style="margin-left:8px;font-size:15px;font-weight:bold;">{_esc(pick.selection)}</span>
                <div style="margin-top:4px;font-size:14px;color:#555;">
                    {pick.bet_type.upper()} — {_esc(pick.bookmaker) or 'Best available'} ({pick.odds:+d}){play_to}
                    — {pick.unit_size:g}u{_esc(_scan_tag(pick.scan_flagged))}
                </div>
                {f"<p style='margin:6px 0 0 0;color:#555;font-size:14px;'>{_esc(brief)}</p>" if brief else ""}
                {f"<ul style='margin:4px 0 0 0;padding-left:20px;font-size:14px;'>{factors}</ul>" if factors else ""}
            </div>
            """
        passes_html = "".join(
            f"<div style='margin-top:6px;font-size:13px;color:#8a6100;'>Deferred — {_esc(_deferral_line(item))}</div>"
            for item in block.deferrals
        ) + "".join(
            f"<div style='margin-top:6px;font-size:13px;color:#777;'>Pass — {_esc(_pass_line(item))}</div>"
            for item in block.passes
        )
        numbers_html = (
            f"<div style='margin-top:4px;font-size:13px;color:#666;'>{_esc(block.numbers)}</div>"
            if block.numbers else ""
        )
        games_html += f"""
        <div style="border:1px solid #ddd;border-radius:8px;padding:14px;margin-bottom:12px;background:#fafafa;">
            <div style="font-size:15px;font-weight:bold;color:#333;">{_esc(block.heading)}</div>
            <div style="font-size:13px;color:#777;">{_esc(kickoff_label(block.kickoff))}</div>
            {numbers_html}
            {picks_html}
            {passes_html}
        </div>
        """

    about_html = ""
    if run_notes:
        about_html = "<h3 style='color:#888;margin-top:20px;'>About this run</h3>" + "".join(
            f"<div style='padding:3px 0;font-size:13px;color:#555;'>{_esc(n)}</div>" for n in run_notes
        )
    sections_html = ""
    for title, section_lines in sections or []:
        items = "".join(
            f"<div style='padding:3px 0;font-size:13px;color:#555;'>{_esc(line)}</div>" for line in section_lines
        )
        sections_html += f"<h3 style='color:#888;margin-top:20px;'>{_esc(title)}</h3>{items}"

    return f"""\
<!DOCTYPE html>
<html>
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"></head>
<body style="font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;max-width:640px;margin:0 auto;padding:16px;color:#333;">
    <h2 style="margin:0 0 4px 0;">{sport_label} Agent Picks</h2>
    <p style="margin:0 0 16px 0;color:#777;font-size:14px;">{week_label}, {season}</p>

    <div style="background:#f0f4f8;border-radius:8px;padding:12px;margin-bottom:16px;font-size:14px;">
        <strong>Games analyzed:</strong> {_count_games(picks, passes, deferrals)} &nbsp;|&nbsp;
        <strong>Picks:</strong> {len(picks)} &nbsp;|&nbsp;
        <strong>Passes:</strong> {len(passes)} &nbsp;|&nbsp;
        <strong>Total units:</strong> {sum(p.unit_size for p in picks):.2f}u &nbsp;|&nbsp;
        <strong>Very-high/max picks:</strong> {_count_big_picks(picks)}{rejected_count_html}
        {warnings_html}
    </div>

    <h3 style="margin:0 0 8px 0;">Picks at a glance</h3>
    {summary_html}
    {rejected_html}
    {deferred_html}

    <h3 style="margin:20px 0 8px 0;">Game by game</h3>
    {games_html}
    {about_html}
    {sections_html}

    <p style="margin-top:24px;color:#aaa;font-size:12px;">— CFB Betting Analysis Agent</p>
</body>
</html>"""


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _game_for(pick: Pick, games: list[AnalyzedGame] | None) -> Optional[AnalyzedGame]:
    """The analyzed-game record for a pick's game (same run type preferred), for display."""
    same_game = [g for g in games or [] if g.game_id == pick.game_id]
    return next((g for g in same_game if g.pull_timing == pick.pull_timing), same_game[0] if same_game else None)


def _count_big_picks(picks: list[Pick]) -> int:
    """How many picks are at very_high or max confidence (shown for information only)."""
    return sum(1 for p in picks if p.confidence in ("very_high", "max"))


def _scan_tag(scan_flagged: Optional[bool]) -> str:
    """Label showing whether the weekly scan flagged the game ('' if there was no scan)."""
    if scan_flagged is None:
        return ""
    return " · scan-flagged" if scan_flagged else " · not flagged by scan"


def _game_key(pick: Pick) -> str:
    """Unique key for a game from a pick."""
    return f"{pick.away_team}@{pick.home_team}"


def _count_games(picks: list[Pick], passes: list[dict], deferrals: list[dict] | None = None) -> int:
    """
    Count the distinct games covered by picks and passes.

    A game with a spread pick and a total pass counts once. Games are
    identified by their API game ID when there is one, otherwise by name.
    """
    games = {p.game_id or _game_key(p) for p in picks}
    games |= {p.get("game_id") or p.get("game", "") for p in passes}
    games |= {d.get("game_id") or d.get("game", "") for d in deferrals or []}
    return len(games)


def _truncate_reasoning(reasoning: str, max_sentences: int = 3) -> str:
    """Extract the first N sentences from reasoning text."""
    if not reasoning:
        return ""
    sentences = reasoning.replace("\n", " ").split(". ")
    truncated = ". ".join(sentences[:max_sentences])
    if not truncated.endswith("."):
        truncated += "."
    return truncated


def _esc(text: str) -> str:
    """Basic HTML escaping."""
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )
