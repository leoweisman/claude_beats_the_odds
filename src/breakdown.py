"""
CLV breakdown by category, for the season report.

For each category (favourite or underdog, home or road, spread size, ...)
and each label within it, shows how many picks there were and how they
did against the closing price — CLV % at the pick's book and against the
median of books, weighted by units — plus ROI and a rough likely range.

Small groups are marked so they aren't over-read: with ~10 picks a week,
splitting a season many ways will always turn up a group that looks
great by chance. The likely range shows how uncertain each average is.
"""

import math
from dataclasses import dataclass
from typing import Optional

from src.data_models import AnalyzedGame, Pick
from src.exports import find_game, pick_categories
from src.grading import format_clv_pct
from src.results_job import EmailSection, EmailTable
from src.self_improving.reruns import is_rerun

# Groups smaller than this are marked "too few to judge"
MIN_GROUP = 10

# (category key, heading). Labels come from src/exports.py:pick_categories.
CATEGORIES = [
    ("bet_type", "Bet type"),
    ("favorite_or_underdog", "Favorite or underdog (spreads and moneylines)"),
    ("venue", "Home, road, or neutral (spreads and moneylines)"),
    ("venue_and_role", "Venue and role"),
    ("side", "Over or under (totals)"),
    ("spread_band", "Spread size"),
    ("game_total_band", "Game total"),
    ("price_band", "Price"),
    ("confidence", "Confidence"),
    ("scan", "Scan flag"),
    ("run", "Run (main run vs. Thursday follow-up)"),
    ("ranked_matchup", "Ranked matchup (picked team vs opponent)"),
    ("picked_team_tier", "Picked team's tier"),
    ("conference_game", "Conference game"),
    ("kickoff_slot", "Kickoff (Eastern)"),
]


@dataclass
class GroupStats:
    """How one label's picks did."""

    label: str
    picks: int
    units: float
    clv_pct_same_book: Optional[float]
    clv_pct_consensus: Optional[float]
    roi_pct: Optional[float]
    # Rough 95% range for the consensus CLV % (None with fewer than 2 picks)
    low: Optional[float] = None
    high: Optional[float] = None

    @property
    def too_few(self) -> bool:
        return self.picks < MIN_GROUP


def _weighted_mean_and_range(rows: list[tuple[float, float]]) -> tuple[Optional[float], Optional[float], Optional[float]]:
    """Unit-weighted mean of (units, value) pairs with a rough 95% range."""
    total = sum(u for u, _ in rows)
    if not rows or total == 0:
        return None, None, None
    mean = sum(u * v for u, v in rows) / total
    if len(rows) < 2:
        return round(mean, 4), None, None
    # Standard error of a weighted mean
    spread = math.sqrt(sum((u * (v - mean)) ** 2 for u, v in rows)) / total
    return round(mean, 4), round(mean - 1.96 * spread, 4), round(mean + 1.96 * spread, 4)


def group_stats(label: str, picks: list[Pick]) -> GroupStats:
    """Stats for one group of picks."""
    same = [(p.unit_size, p.clv_pct_same_book) for p in picks if p.clv_pct_same_book is not None]
    consensus = [(p.unit_size, p.clv_pct_consensus) for p in picks if p.clv_pct_consensus is not None]
    graded = [p for p in picks if p.result is not None]
    risked = sum(p.unit_size for p in graded)
    pnl = sum(p.pnl_units or 0.0 for p in graded)
    mean, low, high = _weighted_mean_and_range(consensus)
    return GroupStats(
        label=label,
        picks=len(picks),
        units=round(sum(p.unit_size for p in picks), 2),
        clv_pct_same_book=_weighted_mean_and_range(same)[0],
        clv_pct_consensus=mean,
        roi_pct=round(pnl / risked * 100, 1) if risked else None,
        low=low,
        high=high,
    )


def breakdown(picks: list[Pick], games: list[AnalyzedGame]) -> list[tuple[str, list[GroupStats]]]:
    """
    CLV by category.

    Returns:
        (heading, groups) for each category that has at least one labelled
        pick; groups are sorted by number of picks, largest first.
    """
    labelled = [(p, pick_categories(p, find_game(p, games))) for p in picks]
    sections = []
    categories = list(CATEGORIES)
    if len({labels["prompt_version"] for _, labels in labelled if labels["prompt_version"]}) > 1:
        categories.append(("prompt_version", "Deep-dive prompt version"))
    for key, heading in categories:
        groups: dict[str, list[Pick]] = {}
        for pick, labels in labelled:
            if key == "side" and pick.bet_type != "total":
                continue
            if labels[key]:
                groups.setdefault(str(labels[key]), []).append(pick)
        if groups:
            stats = [group_stats(label, members) for label, members in groups.items()]
            sections.append((heading, sorted(stats, key=lambda s: (-s.picks, s.label))))
    return sections


def breakdown_lines(picks: list[Pick], games: list[AnalyzedGame]) -> list[str]:
    """The breakdown as Markdown tables for the season report."""
    lines = [
        f"CLV % weighted by units. 'Likely range' is a rough 95% range for the consensus CLV %. "
        f"Groups under {MIN_GROUP} picks are marked — too few to judge.",
        "",
    ]
    for heading, groups in breakdown(picks, games):
        lines += [
            f"### {heading}", "",
            "| Group | Picks | Units | CLV % (our book) | CLV % (median of books) | Likely range | ROI |",
            "|---|---|---|---|---|---|---|",
        ]
        for g in groups:
            likely = f"{format_clv_pct(g.low)} to {format_clv_pct(g.high)}" if g.low is not None else "n/a"
            roi = f"{g.roi_pct:+.1f}%" if g.roi_pct is not None else "n/a"
            label = f"{g.label} (too few)" if g.too_few else g.label
            lines.append(
                f"| {label} | {g.picks} | {g.units:g}u | {format_clv_pct(g.clv_pct_same_book)} | "
                f"{format_clv_pct(g.clv_pct_consensus)} | {likely} | {roi} |"
            )
        lines.append("")
    return lines


@dataclass
class TotalLean:
    """How the deep dives' fair totals sit against the market total (a check for a lean to one side)."""
    games: int
    below: int
    above: int
    same: int
    average: Optional[float]        # fair total minus market total, signed; negative leans to unders


def total_lean(games: list[AnalyzedGame]) -> TotalLean:
    """
    Fair total minus market total over the main runs' analyzed games (passes
    included; Thursday follow-up and re-run rows left out, since the game
    already has a Tuesday row). Near zero, with below and above roughly even, is what an
    unbiased process looks like.
    """
    gaps = [g.fair_total - g.market_total for g in games
            if g.pull_timing != "followup" and not is_rerun(g.pull_timing) and g.fair_total is not None and g.market_total is not None]
    return TotalLean(
        games=len(gaps),
        below=sum(1 for d in gaps if d < 0),
        above=sum(1 for d in gaps if d > 0),
        same=sum(1 for d in gaps if d == 0),
        average=sum(gaps) / len(gaps) if gaps else None,
    )


def format_total_lean(lean: TotalLean) -> str:
    """'-0.9 pts (below 38, above 11, same 3)', or 'n/a' with no fair totals."""
    if lean.average is None:
        return "n/a"
    return f"{lean.average:+.1f} pts (below {lean.below}, above {lean.above}, same {lean.same})"


TOTAL_LEAN_NOTE = ("Fair total minus market total, over every game the deep dives analyzed (passes included). "
                   "Negative means the fair totals sit below the market, which leans the picks to unders; "
                   "near zero, with below and above roughly even, is what an unbiased process looks like.")


def total_lean_section(week: int, week_games: list[AnalyzedGame],
                       season_games: list[AnalyzedGame]) -> EmailSection | None:
    """The results email's fair-total check: this week and the season to date (None if no fair totals)."""
    season_games = [g for g in season_games if g.week <= week]
    rows = []
    for label, games in ((f"Week {week}", week_games), ("Season to date", season_games)):
        lean = total_lean(games)
        if lean.average is not None:
            rows.append([label, str(lean.games), f"{lean.average:+.1f} pts",
                         str(lean.below), str(lean.above), str(lean.same)])
    if not rows:
        return None
    return EmailSection("Fair total vs. market", [
        EmailTable(["", "Games", "Fair − market", "Below", "Above", "Same"], rows),
        TOTAL_LEAN_NOTE,
    ])


def fair_line_lines(picks: list[Pick], games: list[AnalyzedGame]) -> list[str]:
    """How the deep dives' fair lines compare with the market and the close."""
    with_fair = [g for g in games if g.fair_home_spread is not None or g.fair_total is not None]
    if not with_fair:
        return ["No fair lines recorded yet (they start with the first run after Week 5)."]

    def average_gap(pairs: list[tuple[float, float]]) -> str:
        return f"{sum(abs(a - b) for a, b in pairs) / len(pairs):.1f} pts" if pairs else "n/a"

    spread_pairs = [(g.fair_home_spread, g.market_home_spread) for g in with_fair
                    if g.fair_home_spread is not None and g.market_home_spread is not None]
    total_pairs = [(g.fair_total, g.market_total) for g in with_fair
                   if g.fair_total is not None and g.market_total is not None]
    near = sum(1 for a, b in spread_pairs if abs(a - b) <= 0.5)

    def toward(fair, opening, closing) -> Optional[str]:
        if fair is None or opening is None or closing is None or fair == opening:
            return None
        if closing == opening:
            return "no move"
        return "toward" if abs(fair - closing) < abs(fair - opening) else "away"

    def tally(values: list[Optional[str]]) -> str:
        counted = [v for v in values if v]
        if not counted:
            return "no closing lines yet"
        return ", ".join(f"{name} {sum(1 for v in counted if v == name)}" for name in ("toward", "away", "no move"))

    lines = [
        f"- Games with a fair line: {len(with_fair)} (passes included)",
        f"- Average gap between fair line and market: spread {average_gap(spread_pairs)}, "
        f"total {average_gap(total_pairs)}",
        f"- Fair spread within half a point of the market: {near} of {len(spread_pairs)} "
        f"(a high share means the fair line mostly echoes the market)",
        f"- Did the market move toward the fair spread by kickoff? "
        f"{tally([toward(g.fair_home_spread, g.market_home_spread, g.closing_home_spread) for g in with_fair])}",
        f"- Did the market move toward the fair total by kickoff? "
        f"{tally([toward(g.fair_total, g.market_total, g.closing_total) for g in with_fair])}",
        f"- Fair total minus market total (signed average; negative leans to unders): "
        f"{format_total_lean(total_lean(with_fair))}",
    ]

    # Picks grouped by how far their own fair line was from the line taken
    groups: dict[str, list[Pick]] = {}
    for pick in picks:
        edge = pick_categories(pick, find_game(pick, games))["fair_edge_pts"]
        if edge is None:
            continue
        label = "fair line 3+ pts better than the line taken" if edge >= 3 else \
                "fair line 0 to under 3 pts better" if edge >= 0 else "fair line disagreed with the pick"
        groups.setdefault(label, []).append(pick)
    if groups:
        lines += ["", "| Picks by fair-line edge | Picks | CLV % (median of books) | ROI |", "|---|---|---|---|"]
        for label, members in sorted(groups.items()):
            g = group_stats(label, members)
            roi = f"{g.roi_pct:+.1f}%" if g.roi_pct is not None else "n/a"
            lines.append(f"| {label}{' (too few)' if g.too_few else ''} | {g.picks} | "
                         f"{format_clv_pct(g.clv_pct_consensus)} | {roi} |")
    return lines


def outlier_lines(picks: list[Pick], count: int = 3) -> list[str]:
    """The picks that beat (and missed) the close by the most."""
    scored = sorted((p for p in picks if p.clv_pct_consensus is not None), key=lambda p: p.clv_pct_consensus)
    if not scored:
        return ["No CLV % recorded yet."]

    def describe(p: Pick) -> str:
        return (f"- Week {p.week}: {p.selection} ({p.odds:+d}, {p.bookmaker}) — "
                f"{format_clv_pct(p.clv_pct_consensus)}, {p.result or 'not graded'}")

    lines = ["Best against the close:"] + [describe(p) for p in reversed(scored[-count:])]
    lines += ["", "Worst against the close:"] + [describe(p) for p in scored[:count]]
    return lines


def review_lines(picks: list[Pick], reviews: dict) -> list[str]:
    """After-action review verdicts: overall, by result, by bet type, and by CLV."""
    from src.review_log import VERDICTS
    reviewed = [(p, reviews[p.pick_id]) for p in picks if p.pick_id in reviews]
    if not reviewed:
        return ["No picks reviewed yet."]
    verdicts = [v for v in VERDICTS if any(r.verdict == v for _, r in reviewed)]

    def row(label: str, items: list) -> str:
        return f"| {label} | {len(items)} | " + " | ".join(
            str(sum(1 for _, r in items if r.verdict == v)) for v in verdicts) + " |"

    lines = [f"{len(reviewed)} of {len(picks)} pick(s) reviewed. Verdicts judge the decision, not the outcome.", "",
             "| Group | Reviewed | " + " | ".join(verdicts) + " |",
             "|---|---|" + "---|" * len(verdicts),
             row("All", reviewed)]
    for result in ("win", "loss", "push"):
        items = [(p, r) for p, r in reviewed if p.result == result]
        if items:
            lines.append(row(f"Result: {result}", items))
    for bet in ("spread", "total", "moneyline"):
        items = [(p, r) for p, r in reviewed if p.bet_type == bet]
        if items:
            lines.append(row(f"Bet type: {bet}", items))
    for label, test in (("CLV % positive", lambda p: (p.clv_pct_consensus or 0) > 0),
                        ("CLV % zero or negative", lambda p: p.clv_pct_consensus is not None and p.clv_pct_consensus <= 0)):
        items = [(p, r) for p, r in reviewed if test(p)]
        if items:
            lines.append(row(label, items))
    sds = [r.surprise_sd for _, r in reviewed if r.surprise_sd is not None]
    if sds:
        within = sum(1 for x in sds if abs(x) <= 1)
        lines += ["", f"Results within 1 SD of the expected number: {within} of {len(sds)} "
                      f"(about two-thirds is what ordinary noise looks like)."]
    return lines
