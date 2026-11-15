#!/usr/bin/env python3
"""
Compare the arms — Control vs. Self-Improving (no API calls)

Season and week-by-week numbers for each arm side by side; each arm's
closing value split into the price at the pick and the market's movement
after it (from the line path); then a game-by-game comparison on the games
both arms analyzed: what each picked (or passed), and how each pick did
against the closing line. CLV % is the main measure: results on a few dozen
picks are mostly noise.

Usage:
  python scripts/compare_arms.py
  python scripts/compare_arms.py --week 6
  python scripts/compare_arms.py --output data/self_improving/compare.md
"""

import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path

# Add project root to path
sys.path.insert(0, str(Path(__file__).parent.parent))

from src.arms import CONTROL, SELF_IMPROVING, Arm
from src.config_loader import load_config
from src.data_models import Pick
from src.game_log import get_analyzed_games
from src.grading import format_clv_pct
from src.line_path import PathRow, get_path, pick_moment, split_cells
from src.pick_logger import get_picks
from src.pinnacle_estimate import estimates_line, stored_for
from src.results_job import pinnacle_summary, summarize

SPORT = "ncaaf"


def _db(arm: Arm):
    return None if arm.is_control else arm.db_path


def _summary_row(name: str, picks: list[Pick], db_path=None) -> str:
    s = summarize(picks)
    est = estimates_line(picks, stored_for(picks, db_path))
    roi = f"{s['roi_pct']:+.1f}%" if s["roi_pct"] is not None else "n/a"
    return (f"| {name} | {s['picks']} | {s['units']:g}u | {s['record']} | {s['pnl']:+.2f}u | {roi} | "
            f"{format_clv_pct(s['clv_pct_same_book'])} | {format_clv_pct(s['clv_pct_consensus'])} | "
            f"{pinnacle_summary(s) or 'n/a'}{f'; with est. {est}' if est else ''} |")


def _pick_text(p: Pick) -> str:
    result = f", {p.result.upper()}" if p.result else ""
    return (f"{p.selection} {p.odds:+d} {p.unit_size:g}u (CLV {format_clv_pct(p.clv_pct_same_book)} / "
            f"{format_clv_pct(p.clv_pct_consensus)}{result})")


def _moves(picks: list[Pick], paths: dict[str, dict[str, PathRow]], kind: str) -> str:
    """How many picks the market moved toward / away from between the pick and the close."""
    toward = away = 0
    for p in picks:
        row = paths.get(p.pick_id, {}).get(pick_moment(p))
        start = None if row is None else (row.clv_pct_pinnacle if kind == "pinnacle" else row.clv_pct_consensus)
        end = p.clv_pct_pinnacle if kind == "pinnacle" else p.clv_pct_consensus
        if start is not None and end is not None:
            toward += end > start
            away += end < start
    return f"{toward} / {away}"


def movement_section(picks: dict[str, list[Pick]], first: int) -> list[str]:
    """
    Each arm's closing value split in two: the price at the pick (the shopping
    and timing edge) and the market's movement from the pick to the close (the
    test of the read). Graded picks only; unit-weighted, like the results email.
    """
    lines = ["## Price at the pick vs. what the market did after it", "",
             "At the pick: the price against the market at the moment of the pick (mostly shopping and timing). "
             "Pick to close: how far the market moved toward the pick afterwards (whether it came to our view). "
             "Graded picks, weighted by units; the line path starts in Week 6.", "",
             "| Arm | Measured against | At the pick | At the close | Pick to close | Moved toward / away |",
             "|---|---|---|---|---|---|"]
    for arm in (CONTROL, SELF_IMPROVING):
        graded = [p for p in picks[arm.key] if p.week >= first and p.result is not None]
        paths = get_path(_db(arm), [p.pick_id for p in graded])
        _, rows = split_cells(graded, paths)
        for (name, at_pick, at_close, moved), kind in zip(rows, ("pinnacle", "consensus")):
            lines.append(f"| {arm.label} | {name} | {at_pick} | {at_close} | {moved} | {_moves(graded, paths, kind)} |")
    return lines + [""]


def build(season: int, week: int | None = None) -> str:
    picks = {arm.key: get_picks(sport=SPORT, season=season, week=week, db_path=_db(arm)) for arm in (CONTROL, SELF_IMPROVING)}
    games = {arm.key: get_analyzed_games(SPORT, season, week, _db(arm)) for arm in (CONTROL, SELF_IMPROVING)}
    # The comparison starts in Week 6, when the Self-Improving arm began
    first = min((g.week for g in games["self_improving"]), default=None)
    scope = f"Week {week}" if week is not None else f"Season {season}"
    lines = [f"# Control vs. Self-Improving — {scope}", "",
             f"Generated {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}", ""]
    if first is None:
        return "\n".join(lines + ["The Self-Improving arm has no analyzed games yet."])
    control_same = [p for p in picks["control"] if p.week >= first]

    header = ["| Arm | Picks | Units | Record | P/L | ROI | CLV % (book) | CLV % (median) | Pinnacle (fair) |",
              "|---|---|---|---|---|---|---|---|---|"]
    lines += [f"## Totals (from Week {first}, when both arms ran)", ""] + header + [
        _summary_row(CONTROL.label, control_same, _db(CONTROL)),
        _summary_row(SELF_IMPROVING.label, picks["self_improving"], _db(SELF_IMPROVING)), ""]
    lines += ["CLV % is the main measure. With a few dozen picks, record and P/L are mostly luck.", ""]

    weeks = sorted({p.week for p in control_same} | {p.week for p in picks["self_improving"]} | {g.week for g in games["self_improving"]})
    lines += ["## Week by week", ""] + header
    for wk in weeks:
        lines.append(_summary_row(f"Week {wk} Control", [p for p in control_same if p.week == wk], _db(CONTROL)))
        lines.append(_summary_row(f"Week {wk} Self-Improving", [p for p in picks["self_improving"] if p.week == wk],
                                  _db(SELF_IMPROVING)))
    lines.append("")
    lines += movement_section(picks, first)

    # Game by game, on games both arms analyzed (Tuesday runs)
    def by_game(arm_key: str) -> dict[str, list[Pick]]:
        out: dict[str, list[Pick]] = {}
        for p in picks[arm_key]:
            out.setdefault(p.game_id, []).append(p)
        return out

    control_games = {g.game_id: g for g in games["control"] if g.week >= first and g.pull_timing == "standard"}
    si_games = {g.game_id: g for g in games["self_improving"] if g.pull_timing == "standard"}
    shared = sorted(set(control_games) & set(si_games),
                    key=lambda gid: (si_games[gid].week, si_games[gid].commence_time or datetime.min.replace(tzinfo=timezone.utc)))
    control_picks, si_picks = by_game("control"), by_game("self_improving")
    agree = differ = only_c = only_s = neither = 0
    rows = []
    for gid in shared:
        g = si_games[gid]
        c, s = control_picks.get(gid, []), si_picks.get(gid, [])
        c_set, s_set = {(p.bet_type, p.selection_side) for p in c}, {(p.bet_type, p.selection_side) for p in s}
        if not c and not s:
            neither += 1
            continue
        if c and s:
            if c_set & s_set:
                agree += 1
            else:
                differ += 1
        elif c:
            only_c += 1
        else:
            only_s += 1
        rows.append(f"- **Week {g.week}: {g.away_team} at {g.home_team}** — Control: "
                    + ("; ".join(_pick_text(p) for p in c) or "pass")
                    + " | Self-Improving: " + ("; ".join(_pick_text(p) for p in s) or "pass"))
    lines += ["## Game by game (games both arms analyzed)", "",
              f"{len(shared)} shared game(s): both passed on {neither}; same bet on {agree}; both bet but differently on "
              f"{differ}; only the Control bet on {only_c}; only the Self-Improving arm bet on {only_s}.", ""]
    lines += rows or ["- No picks on shared games yet."]
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description="Compare the Control and Self-Improving arms.")
    parser.add_argument("--season", type=int, default=None)
    parser.add_argument("--week", type=int, default=None, help="One week only")
    parser.add_argument("--output", default="", help="Also write the report to this file")
    args = parser.parse_args()
    season = args.season
    if season is None:
        try:
            season = load_config().get("season", {}).get("year")
        except FileNotFoundError:
            season = None
        season = season or datetime.now(timezone.utc).year
    report = build(season, args.week)
    print(report)
    if args.output:
        Path(args.output).write_text(report)
        print(f"Written to {args.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
