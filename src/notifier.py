"""
Email notification system for the CFB Betting Analysis Agent.

Sends pick summaries via Gmail SMTP after analysis sessions.
Supports HTML email with plain-text fallback.
"""

import logging
import smtplib
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import Optional

from src.data_models import AnalyzedGame, Pick
from src.game_context import game_heading, game_numbers

logger = logging.getLogger(__name__)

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

    try:
        with smtplib.SMTP(email_config["smtp_server"], email_config["smtp_port"]) as server:
            server.starttls()
            server.login(sender, email_config["sender_password"])
            server.sendmail(sender, recipients, msg.as_string())
        logger.info("Email sent to %s", ", ".join(recipients))
    except smtplib.SMTPAuthenticationError:
        logger.error(
            "Email auth failed. Check your Gmail app password in config.yaml. "
            "You need a Gmail App Password, not your regular password. "
            "See: https://support.google.com/accounts/answer/185833"
        )
        raise
    except smtplib.SMTPException as e:
        logger.error("Failed to send email: %s", e)
        raise
    return True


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
    week_label = round_name if round_name else f"Week {week}"
    subject = f"[{sport_label}] Agent Picks — {week_label}, {season}"
    if rejected:
        subject += f" ({len(rejected)} rejected)"

    html_body = _build_html_body(picks, passes, sport_label, week_label, season, rejected, notes, sections, games)
    text_body = _build_text_body(picks, passes, sport_label, week_label, season, rejected, notes, sections, games)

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
# Plain-text body
# ---------------------------------------------------------------------------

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
) -> str:
    """Build a clean plain-text email body."""
    rejected = rejected or []
    lines = []
    lines.append(f"{sport_label} Agent Picks — {week_label}, {season}")
    lines.append("=" * 50)
    lines.append("")

    total_games = _count_games(picks, passes)
    total_units = sum(p.unit_size for p in picks)

    lines.append(f"Games analyzed: {total_games}")
    lines.append(f"Picks made: {len(picks)}")
    lines.append(f"Passes: {len(passes)}")
    if rejected:
        lines.append(f"Rejected picks (NOT logged): {len(rejected)}")
    lines.append(f"Total units wagered: {total_units:.2f}u")
    lines.append(f"Very-high/max confidence picks: {_count_big_picks(picks)}")
    for note in notes or []:
        lines.append(note)
    lines.append("")

    # Rejected picks go first so they can't be missed
    if rejected:
        lines.append("-" * 50)
        lines.append("REJECTED PICKS — not logged")
        lines.append("-" * 50)
        lines.append("  These picks failed a check and were left out of the log:")
        for message in rejected:
            lines.append(f"  - {message}")
        lines.append("")

    # Picks
    if picks:
        lines.append("-" * 50)
        lines.append("PICKS")
        lines.append("-" * 50)

        for i, pick in enumerate(picks, 1):
            lines.append("")
            record = _game_for(pick, games)
            lines.append(f"  {i}. {game_heading(record) if record else f'{pick.away_team} vs. {pick.home_team}'}")
            lines.append(f"     {pick.bet_type.upper()}: {pick.selection}")
            lines.append(
                f"     {pick.bookmaker or 'Best available'} ({pick.odds:+d}) — "
                f"{pick.unit_size}u [{pick.confidence}]{_scan_tag(pick.scan_flagged)}"
            )
            if record:
                lines.append(f"     {game_numbers(record)}")

            # Brief reasoning (first 2-3 sentences)
            brief = _truncate_reasoning(pick.reasoning, max_sentences=3)
            if brief:
                lines.append(f"     {brief}")

            if pick.key_factors:
                for factor in pick.key_factors[:5]:
                    lines.append(f"       - {factor}")

    # Passes
    if passes:
        lines.append("")
        lines.append("-" * 50)
        lines.append("PASSES")
        lines.append("-" * 50)

        for p in passes:
            lines.append(
                f"  {p.get('game', '???')} ({p.get('bet_type') or 'bet'})"
                f"{_scan_tag(p.get('scan_flagged'))}: {p.get('reason', 'No edge found.')}"
            )

    for title, section_lines in sections or []:
        lines.append("")
        lines.append("-" * 50)
        lines.append(title.upper())
        lines.append("-" * 50)
        for line in section_lines:
            lines.append(f"  {line}")

    lines.append("")
    lines.append("— CFB Betting Analysis Agent")
    lines.append("")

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
) -> str:
    """Build an HTML email body that reads well on mobile."""
    rejected = rejected or []

    notes_html = "".join(
        f"<div style='margin-top:6px;font-size:13px;color:#555;'>{_esc(note)}</div>"
        for note in notes or []
    )
    sections_html = ""
    for title, section_lines in sections or []:
        items = "".join(
            f"<div style='padding:3px 0;font-size:13px;color:#555;'>{_esc(line)}</div>"
            for line in section_lines
        )
        sections_html += f"<h3 style='color:#888;margin-top:20px;'>{_esc(title)}</h3>{items}"
    total_games = _count_games(picks, passes)
    total_units = sum(p.unit_size for p in picks)

    # Rejected picks go first so they can't be missed
    rejected_html = ""
    rejected_count_html = ""
    if rejected:
        items = "".join(f"<li style='margin:4px 0;'>{_esc(m)}</li>" for m in rejected)
        rejected_html = f"""
        <div style="border:1px solid #e0a8a8;border-radius:8px;padding:14px;margin-bottom:16px;background:#fdf3f3;">
            <div style="font-size:15px;font-weight:bold;color:#a12626;">
                Rejected picks — not logged ({len(rejected)})
            </div>
            <div style="margin-top:4px;font-size:13px;color:#555;">
                These picks failed a check and were left out of the log:
            </div>
            <ul style="margin:6px 0 0 0;padding-left:20px;font-size:14px;color:#333;">{items}</ul>
        </div>
        """
        rejected_count_html = f" &nbsp;|&nbsp; <strong>Rejected:</strong> {len(rejected)}"

    # Confidence → color mapping
    conf_colors = {
        "low": "#888888",
        "medium": "#2196F3",
        "high": "#4CAF50",
        "very_high": "#FF9800",
        "max": "#f44336",
    }

    picks_html = ""
    for pick in picks:
        color = conf_colors.get(pick.confidence, "#333333")

        factors_html = ""
        if pick.key_factors:
            factors_html = "<ul style='margin:4px 0 0 0;padding-left:20px;'>"
            for f in pick.key_factors[:5]:
                factors_html += f"<li style='margin:2px 0;'>{_esc(f)}</li>"
            factors_html += "</ul>"

        brief = _truncate_reasoning(pick.reasoning, max_sentences=3)
        reasoning_html = f"<p style='margin:6px 0 0 0;color:#555;font-size:14px;'>{_esc(brief)}</p>" if brief else ""
        record = _game_for(pick, games)
        heading = game_heading(record) if record else f"{pick.away_team} vs. {pick.home_team}"
        numbers_html = (
            f"<div style='margin-top:4px;font-size:13px;color:#666;'>{_esc(game_numbers(record))}</div>"
            if record else ""
        )

        picks_html += f"""
        <div style="border:1px solid #ddd;border-radius:8px;padding:14px;margin-bottom:12px;background:#fafafa;">
            <div style="font-size:15px;font-weight:bold;color:#333;">
                {_esc(heading)}
            </div>
            <div style="margin-top:6px;">
                <span style="background:{color};color:white;border-radius:4px;padding:2px 8px;font-size:12px;font-weight:bold;">
                    {pick.confidence.upper()}
                </span>
                <span style="margin-left:8px;font-size:15px;font-weight:bold;">
                    {_esc(pick.selection)}
                </span>
            </div>
            <div style="margin-top:4px;font-size:14px;color:#555;">
                {pick.bet_type.upper()} — {_esc(pick.bookmaker) or 'Best available'}
                ({pick.odds:+d}) — {pick.unit_size}u{_esc(_scan_tag(pick.scan_flagged))}
            </div>
            {numbers_html}
            {reasoning_html}
            {factors_html}
        </div>
        """

    passes_html = ""
    if passes:
        passes_html = "<h3 style='color:#888;margin-top:20px;'>Passes</h3>"
        for p in passes:
            passes_html += f"""
            <div style="padding:8px 0;border-bottom:1px solid #eee;color:#777;font-size:14px;">
                <strong>{_esc(p.get('game', '???'))}</strong> ({_esc(p.get('bet_type') or 'bet')}){_esc(_scan_tag(p.get('scan_flagged')))}: {_esc(p.get('reason', 'No edge found.'))}
            </div>
            """

    html = f"""\
<!DOCTYPE html>
<html>
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"></head>
<body style="font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;max-width:600px;margin:0 auto;padding:16px;color:#333;">
    <h2 style="margin:0 0 4px 0;">{sport_label} Agent Picks</h2>
    <p style="margin:0 0 16px 0;color:#777;font-size:14px;">
        {week_label}, {season}
    </p>

    <div style="background:#f0f4f8;border-radius:8px;padding:12px;margin-bottom:20px;font-size:14px;">
        <strong>Games analyzed:</strong> {total_games} &nbsp;|&nbsp;
        <strong>Picks:</strong> {len(picks)} &nbsp;|&nbsp;
        <strong>Passes:</strong> {len(passes)} &nbsp;|&nbsp;
        <strong>Total units:</strong> {total_units:.2f}u &nbsp;|&nbsp;
        <strong>Very-high/max picks:</strong> {_count_big_picks(picks)}{rejected_count_html}
        {notes_html}
    </div>

    {rejected_html}
    {picks_html}
    {passes_html}
    {sections_html}

    <p style="margin-top:24px;color:#aaa;font-size:12px;">
        — CFB Betting Analysis Agent
    </p>
</body>
</html>"""

    return html


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _game_for(pick: Pick, games: list[AnalyzedGame] | None) -> Optional[AnalyzedGame]:
    """The analyzed-game record a pick belongs to (same game and run type), if any."""
    for game in games or []:
        if game.game_id == pick.game_id and game.pull_timing == pick.pull_timing:
            return game
    return None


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


def _count_games(picks: list[Pick], passes: list[dict]) -> int:
    """
    Count the distinct games covered by picks and passes.

    A game with a spread pick and a total pass counts once. Games are
    identified by their API game ID when there is one, otherwise by name.
    """
    games = {p.game_id or _game_key(p) for p in picks}
    games |= {p.get("game_id") or p.get("game", "") for p in passes}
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
