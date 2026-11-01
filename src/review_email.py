"""
The after-action review email (the operator's request, October 2026).

A second email per week, separate from the results email: the results email
is the quick look at P/L and CLV; this one carries the reviews themselves —
the same content as data/reviews/{sport}_week_{week}_{season}.md, laid out
for reading in an inbox. It changes nothing about how reviews are made.

When it goes out:
  - right after a review run, for every review not emailed yet;
  - only once that week's results email has gone out, so it always follows
    the results email. Reviews made before then wait for the next review run
    (Monday 10 AM, after the Monday 2 AM final results run);
  - a pick reviewed again (--rerun) is emailed again, since it is a new review.

What was emailed is recorded in the arm's results folder
({sport}_week_{week}_{season}_reviews_emailed.json), so nothing is sent twice.
Weeks before Week 6, 2026 (reviewed before this email existed) are never sent.
"""

import json
import logging
from datetime import datetime, timezone
from html import escape
from pathlib import Path
from typing import Callable, Optional

from src.data_models import Pick, PickReview
from src.exports import find_game
from src.game_context import game_heading, short_selection, short_team_name
from src.game_log import get_analyzed_games
from src.grading import format_clv_pct
from src.notifier import send_email
from src.pick_logger import get_picks
from src.results_job import RESULT_COLORS, RESULTS_DIR, SPORT_NAMES, post_mortem_sent, summarize
from src.review_log import VERDICTS, get_previous_reviews, get_reviews

logger = logging.getLogger(__name__)

FIRST_EMAILED_WEEK = {2026: 6}   # earlier weeks were reviewed before this email existed



def _pinnacle(pick) -> str:
    """The pick's Pinnacle fair-price CLV % (estimated EV; NM when Pinnacle had no price at the line)."""
    return "NM" if pick.clv_pct_pinnacle is None else format_clv_pct(pick.clv_pct_pinnacle)

def _marker(sport: str, week: int, season: int, results_dir: Path | None) -> Path:
    return (results_dir or RESULTS_DIR) / f"{sport}_week_{week}_{season}_reviews_emailed.json"


def _review_key(review: PickReview) -> str:
    """One review (a rerun of the same pick is a different review)."""
    return f"{review.pick_id}@{review.reviewed_at.isoformat()}"


def _emailed_keys(marker: Path) -> set[str]:
    if not marker.exists():
        return set()
    return {key for send in json.loads(marker.read_text()).get("sends", []) for key in send.get("reviews", [])}


def _record_send(marker: Path, reviews: list[PickReview], subject: str) -> None:
    data = json.loads(marker.read_text()) if marker.exists() else {"sends": []}
    data["sends"].append({"sent_at": datetime.now(timezone.utc).isoformat(), "subject": subject,
                          "reviews": [_review_key(r) for r in reviews]})
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(json.dumps(data, indent=2))


def _verdict_tally(reviews: list[PickReview]) -> str:
    counts: dict[str, int] = {}
    for r in reviews:
        counts[r.verdict] = counts.get(r.verdict, 0) + 1
    return ", ".join(f"{n} {v.replace('_', ' ')}" for v, n in sorted(counts.items(), key=lambda x: (-x[1], x[0])))


def _matchup(pick: Pick, games) -> str:
    record = find_game(pick, games)
    return game_heading(record) if record else f"{pick.away_team} at {pick.home_team}"


def _glance_pick(pick: Pick) -> str:
    """The pick in the at-a-glance table, with short team names: 'Nebraska +7.5', 'UCF/Alabama Under 47.5'."""
    if pick.bet_type == "total":
        return f"{short_team_name(pick.away_team)}/{short_team_name(pick.home_team)} {pick.selection}"
    return short_selection(pick)


def _final_text(pick: Pick) -> str:
    """How the game ended for this bet: 'lost by 4' (the picked team's margin) or '41 total'."""
    if pick.home_score is None or pick.away_score is None:
        return ""
    if pick.bet_type == "total":
        return f"{pick.home_score + pick.away_score} total"
    margin = pick.home_score - pick.away_score
    margin = margin if pick.selection_side == "home" else -margin
    return "tied" if margin == 0 else f"{'won' if margin > 0 else 'lost'} by {abs(margin)}"


def _total_rows(week: int, week_picks: list[Pick], season_picks: list[Pick]) -> list[tuple[str, str, str, str]]:
    """
    The two rows under the at-a-glance table: this week and the season to date
    (all graded picks, not just this email's), as (label, record and P/L,
    CLV % book / median, Pinnacle). CLV % is the unit-weighted average, as in
    the results email; Pinnacle shows its coverage when some picks are NM.
    """
    rows = []
    for label, group in ((f"Week {week}", week_picks), ("Season to date", season_picks)):
        graded = [p for p in group if p.result is not None]
        if not graded:
            continue
        s = summarize(graded)
        pinnacle = format_clv_pct(s["clv_pct_pinnacle"]) if s["clv_pct_pinnacle"] is not None else "NM"
        if s["clv_pct_pinnacle"] is not None and s["pinnacle_picks"] < len(graded):
            pinnacle += f" ({s['pinnacle_picks']}/{len(graded)})"
        rows.append((f"{label} ({len(graded)} picks)", f"{s['record']} ({s['pnl']:+.2f}u)",
                     f"{format_clv_pct(s['clv_pct_same_book'])} / {format_clv_pct(s['clv_pct_consensus'])}", pinnacle))
    return rows


def _result_text(pick: Pick) -> str:
    if pick.pnl_units is None:
        return (pick.result or "?").upper()
    return f"{pick.result.upper()} ({pick.pnl_units:+.2f}u)"


def build_review_email(
    sport: str, season: int, week: int, reviews: list[PickReview], picks: dict[str, Pick], games,
    arm_label: str = "", earlier_sent: int = 0, season_picks: list[Pick] | None = None,
    rerun_note: str = "", previous: dict[str, PickReview] | None = None,
) -> tuple[str, str, str]:
    """
    The review email for one week: (subject, plain-text body, HTML body).

    Args:
        reviews: The reviews to include (kickoff order is applied here).
        picks: The week's picks by pick ID.
        games: The week's analyzed-game records (for headings with rankings).
        arm_label: 'Control' or 'Self-Improving'.
        earlier_sent: How many of this week's reviews were already emailed
            (a later batch says so in its subject).
        season_picks: The season's picks through this week, for the
            season-to-date row (default: just this week's).
        rerun_note: For picks reviewed again (e.g. under a new review
            prompt): the subject says "Re-reviews" and this explanation
            heads the email.
        previous: Each pick's earlier review, shown next to the new verdict
            (with rerun_note).
    """
    label = SPORT_NAMES.get(sport, sport.upper()) + (f" {arm_label}" if arm_label else "")
    ordered = sorted(reviews, key=lambda r: (picks[r.pick_id].commence_time.isoformat()
                                             if picks[r.pick_id].commence_time else "", picks[r.pick_id].home_team))
    previous = previous or {}
    more = " (more)" if earlier_sent else ""
    kind = "Re-reviews" if rerun_note else f"Reviews{more}"
    subject = (f"[{label}] {kind} — Week {week}, {season}: {len(ordered)} pick(s) — "
               f"{_verdict_tally(ordered)}")
    changed = [r for r in ordered if r.pick_id in previous and previous[r.pick_id].verdict != r.verdict]
    rerun_text = ""
    if rerun_note:
        rerun_text = rerun_note + (f" Verdicts changed on {len(changed)} of {len(ordered)} pick(s) this week."
                                   if previous else "")

    def earlier_line(r: PickReview) -> str:
        old = previous.get(r.pick_id)
        if not rerun_note or old is None:
            return ""
        return (f"Earlier review ({old.prompt_version}): {old.verdict} ({old.confidence or 'n/a'})"
                + (" — changed" if old.verdict != r.verdict else " — same verdict"))
    intro = ("Each review judges the decision, not the outcome. 'Surprise' compares the result with the deep "
             "dive's fair line (or the closing line where there was none); within 1 SD is ordinary noise.")

    # --- plain text ---
    lines = [f"{label} After-Action {'Re-reviews' if rerun_note else 'Reviews'} — Week {week}, {season}", "=" * 50, ""]
    if rerun_text:
        lines += ["RE-REVIEW: " + rerun_text, ""]
    lines += [f"{len(ordered)} pick(s) reviewed: {_verdict_tally(ordered)}."]
    if earlier_sent:
        lines.append(f"({earlier_sent} earlier review(s) this week were in an earlier email.)")
    lines += ["", intro, "", "AT A GLANCE"]
    for r in ordered:
        p = picks[r.pick_id]
        lines.append(f"  {_glance_pick(p)} — {_result_text(p)} — CLV {format_clv_pct(p.clv_pct_same_book)} / "
                     f"{format_clv_pct(p.clv_pct_consensus)} / {_pinnacle(p)} — {r.verdict}")
    totals = _total_rows(week, list(picks.values()), season_picks if season_picks is not None else list(picks.values()))
    for row_label, record, clv, pinnacle in totals:
        lines.append(f"  {row_label} — {record} — CLV {clv} / {pinnacle} (unit-weighted average)")
    for r in ordered:
        p = picks[r.pick_id]
        sd = f"{r.surprise_sd:+.1f} SD vs the {r.surprise_basis}" if r.surprise_sd is not None else "n/a"
        lines += ["", "-" * 50, f"{_matchup(p, games)} — {p.selection}", "",
                  f"Result:   {_result_text(p)} — final {p.away_team} {p.away_score}, {p.home_team} {p.home_score}",
                  f"Bet:      {p.selection} ({p.bet_type}) at {p.bookmaker} {p.odds:+d}, {p.unit_size:g}u [{p.confidence}]",
                  f"CLV:      {format_clv_pct(p.clv_pct_same_book)} at its book / {format_clv_pct(p.clv_pct_consensus)} vs median"
                  f" / {_pinnacle(p)} vs Pinnacle fair",
                  f"Surprise: {sd}",
                  f"Verdict:  {r.verdict} — {VERDICTS.get(r.verdict, '')} (confidence: {r.confidence or 'n/a'})",
                  *([f"          {earlier_line(r)}"] if earlier_line(r) else []),
                  "", r.summary or "(no summary)", "", "Key evidence:", *[f"  - {e}" for e in r.key_evidence],
                  "", f"What would have changed the decision: {r.would_have_changed or 'n/a'}"]
        if r.verdict == "missed_information" or (r.pre_pick_sources and r.pre_pick_sources.lower() != "none"):
            lines += ["", f"Sources from before the pick: {r.pre_pick_sources}"]
        if r.flags:
            lines += ["", "Flags: " + " ".join(r.flags)]
    lines += ["", "-" * 50, "— CFB Betting Analysis Agent"]
    text_body = "\n".join(lines)

    # --- HTML ---
    # One line per row: every cell stays on one line (the table scrolls sideways on a narrow phone)
    cell = "padding:6px 7px;border-bottom:1px solid #eee;vertical-align:top;white-space:nowrap;"
    head = "".join(f"<th style='{cell}text-align:left;color:#666;font-weight:600;'>{h}</th>"
                   for h in ("Pick", "Final", "Result", "CLV % book / median", "Pinnacle", "Verdict"))
    rows = ""
    for r in ordered:
        p = picks[r.pick_id]
        result = (p.result or "?").upper() + (f" {p.pnl_units:+.2f}u" if p.pnl_units is not None else "")
        rows += (f"<tr><td style='{cell}'>{escape(_glance_pick(p))}</td>"
                 f"<td style='{cell}color:#555;'>{escape(_final_text(p))}</td>"
                 f"<td style='{cell}color:{RESULT_COLORS.get(p.result or '', '#333')};font-weight:600;'>{escape(result)}</td>"
                 f"<td style='{cell}'>{format_clv_pct(p.clv_pct_same_book)} / {format_clv_pct(p.clv_pct_consensus)}</td>"
                 f"<td style='{cell}color:#666;'>{_pinnacle(p)}</td>"
                 f"<td style='{cell}'>{escape(r.verdict.replace('_', ' '))}</td></tr>")
    for i, (row_label, record, clv, pinnacle) in enumerate(totals):
        top = "border-top:2px solid #ccc;" if i == 0 else ""
        rows += (f"<tr style='font-weight:600;background:#f7f7f7;'><td style='{cell}{top}'>{escape(row_label)}</td>"
                 f"<td style='{cell}{top}'></td><td style='{cell}{top}'>{escape(record)}</td>"
                 f"<td style='{cell}{top}'>{clv}</td><td style='{cell}{top}'>{escape(pinnacle)}</td>"
                 f"<td style='{cell}{top}'></td></tr>")
    totals_note = (" The bottom rows cover every graded pick (this week, and the season through this week), "
                   "with CLV % as the unit-weighted average.") if totals else ""
    totals_note += " 'Final' is the picked team's margin, or the combined score for a total."
    cards = []
    for r in ordered:
        p = picks[r.pick_id]
        sd = f"{r.surprise_sd:+.1f} SD vs the {r.surprise_basis}" if r.surprise_sd is not None else "n/a"
        facts = [
            ("Result", f"{_result_text(p)} — final {p.away_team} {p.away_score}, {p.home_team} {p.home_score}"),
            ("Bet", f"{p.selection} ({p.bet_type}) at {p.bookmaker} {p.odds:+d}, {p.unit_size:g}u [{p.confidence}]"),
            ("CLV", f"{format_clv_pct(p.clv_pct_same_book)} at its book / {format_clv_pct(p.clv_pct_consensus)} vs median"
                    f" / {_pinnacle(p)} vs Pinnacle fair"),
            ("Surprise", sd),
        ]
        facts_html = "".join(f"<div style='font-size:13px;color:#555;'><b>{k}:</b> {escape(v)}</div>" for k, v in facts)
        evidence = "".join(f"<li style='margin:2px 0;'>{escape(e)}</li>" for e in r.key_evidence)
        extra = ""
        if r.verdict == "missed_information" or (r.pre_pick_sources and r.pre_pick_sources.lower() != "none"):
            extra += f"<p style='font-size:13px;'><b>Sources from before the pick:</b> {escape(r.pre_pick_sources)}</p>"
        if r.flags:
            extra += f"<p style='font-size:13px;color:#a15c00;'><b>Flags:</b> {escape(' '.join(r.flags))}</p>"
        cards.append(f"""
    <div style="border-top:2px solid #e3e8ee;margin-top:18px;padding-top:12px;">
        <div style="font-weight:600;font-size:15px;">{escape(_matchup(p, games))}</div>
        <div style="font-size:14px;margin:2px 0 6px 0;">{escape(p.selection)}</div>
        {facts_html}
        <div style="margin:8px 0;padding:8px 10px;background:#f0f4f8;border-radius:6px;font-size:14px;">
            <b>{escape(r.verdict.replace('_', ' '))}</b> — {escape(VERDICTS.get(r.verdict, ''))}
            <span style="color:#777;">(confidence: {escape(r.confidence or 'n/a')})</span>
            {f"<div style='font-size:12.5px;color:#666;margin-top:3px;'>{escape(earlier_line(r))}</div>" if earlier_line(r) else ""}
        </div>
        <p style="font-size:14px;line-height:1.45;">{escape(r.summary or '(no summary)')}</p>
        <div style="font-size:13px;font-weight:600;">Key evidence</div>
        <ul style="font-size:13px;line-height:1.4;padding-left:18px;margin:4px 0;">{evidence}</ul>
        <p style="font-size:13px;"><b>What would have changed the decision:</b> {escape(r.would_have_changed or 'n/a')}</p>
        {extra}
    </div>""")
    earlier = (f"<p style='font-size:13px;color:#777;'>{earlier_sent} earlier review(s) this week were in an earlier email.</p>"
               if earlier_sent and not rerun_note else "")
    if rerun_text:
        earlier = (f"<div style='margin:0 0 12px 0;padding:10px 12px;background:#fff6e0;border-left:4px solid #e0a800;"
                   f"border-radius:4px;font-size:14px;line-height:1.45;'><b>Re-review.</b> {escape(rerun_text)}</div>")
    html_body = f"""\
<!DOCTYPE html>
<html>
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"></head>
<body style="font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;max-width:760px;margin:0 auto;padding:16px;color:#333;">
    <h2 style="margin:0 0 4px 0;">{escape(label)} After-Action {'Re-reviews' if rerun_note else 'Reviews'}</h2>
    <p style="margin:0 0 12px 0;color:#777;font-size:14px;">Week {week}, {season} · {len(ordered)} pick(s): {escape(_verdict_tally(ordered))}</p>
    {earlier}
    <div style="overflow-x:auto;"><table style="border-collapse:collapse;width:100%;font-size:12.5px;">
        <thead><tr>{head}</tr></thead><tbody>{rows}</tbody></table></div>
    <p style="font-size:12px;color:#888;margin-top:8px;">{escape(intro + totals_note)}</p>
    {''.join(cards)}
    <p style="margin-top:24px;color:#aaa;font-size:12px;">— CFB Betting Analysis Agent</p>
</body>
</html>"""
    return subject, text_body, html_body


def send_review_emails(
    config: dict,
    season: int,
    sport: str = "ncaaf",
    arm_label: str = "",
    db_path: Path | None = None,
    results_dir: Path | None = None,
    week: Optional[int] = None,
    dry_run: bool = False,
    sender: Callable = send_email,
    rerun_note: str = "",
) -> list[str]:
    """
    Email every review not emailed yet, one email per week, for weeks whose
    results email has already gone out.

    Args:
        week: Only this week (default: every week from FIRST_EMAILED_WEEK on).
        dry_run: Print each email instead of sending it; nothing is recorded.
        sender: The email sender (tests pass a fake).
        rerun_note: For a batch of re-reviews: the emails say "Re-reviews",
            open with this explanation and show each pick's earlier verdict.

    Returns:
        One line per week saying what was sent, held back, or printed.
    """
    messages: list[str] = []
    reviews = get_reviews(sport, season, week, db_path)
    by_week: dict[int, list[PickReview]] = {}
    for r in reviews.values():
        if r.week >= FIRST_EMAILED_WEEK.get(season, 0):
            by_week.setdefault(r.week, []).append(r)

    for wk in sorted(by_week):
        marker = _marker(sport, wk, season, results_dir)
        emailed = _emailed_keys(marker)
        pending = [r for r in by_week[wk] if _review_key(r) not in emailed]
        if not pending:
            continue
        if not post_mortem_sent(sport, wk, season, results_dir):
            messages.append(f"Week {wk}: {len(pending)} review(s) held until that week's results email has gone out.")
            continue
        picks = {p.pick_id: p for p in get_picks(sport=sport, season=season, week=wk, db_path=db_path)}
        pending = [r for r in pending if r.pick_id in picks]     # archived picks are left out
        if not pending:
            continue
        earlier = len({k.split("@")[0] for k in emailed})
        season_picks = [p for p in get_picks(sport=sport, season=season, db_path=db_path) if p.week <= wk]
        subject, text, html = build_review_email(sport, season, wk, pending, picks,
                                                 get_analyzed_games(sport, season, wk, db_path),
                                                 arm_label=arm_label, earlier_sent=earlier, season_picks=season_picks,
                                                 rerun_note=rerun_note,
                                                 previous=get_previous_reviews(sport, season, wk, db_path)
                                                 if rerun_note else None)
        if dry_run:
            print(f"\n--- review email (not sent) ---\nSubject: {subject}\n\n{text}\n")
            messages.append(f"Week {wk}: review email printed (dry run): {subject}")
            continue
        if sender(subject, text, html, config):
            _record_send(marker, pending, subject)
            messages.append(f"Week {wk}: review email sent: {subject}")
        else:
            messages.append(f"Week {wk}: email is turned off in config.yaml, so the review email was not sent.")
    return messages
