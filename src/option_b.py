"""
The Option B test (the operator's design, Nov 24, 2026): a separate test arm that runs the Self-Improving
analysis on the same games, with the same lessons and cards, but also shows the analyst Pinnacle's current
main lines and the vig-adjusted chance of each side.

Everything else about the arm is the Self-Improving arm's code with its own folder (data/option_b/, the
OPTION_B arm in src/arms.py): its own database, picks, transcripts, re-runs and results, never mixed into the
Self-Improving or Control numbers. It doesn't build lessons or cards of its own.

This module turns a line-path checkpoint (which holds Pinnacle) into the text the Option B prompt shows. The
job scripts call it and pass the text in, so the deep-dive modules still never read the line path. The
Self-Improving and Control arms never get it.
"""

from datetime import datetime
from typing import Any, Optional

from src.game_filter import EASTERN
from src.grading import american_to_probability

BENCHMARK_BOOK = "pinnacle"


def _fmt_point(point: float) -> str:
    return f"{point:+g}"


def _pair(outcomes: list[dict], first: str, second: str) -> Optional[tuple[dict, dict]]:
    by_name = {o.get("name"): o for o in outcomes}
    if first in by_name and second in by_name:
        return by_name[first], by_name[second]
    return None


def _chances(a: dict, b: dict) -> tuple[float, float]:
    pa, pb = american_to_probability(a["price"]), american_to_probability(b["price"])
    return pa / (pa + pb), pb / (pa + pb)


def pinnacle_table(game: dict[str, Any], as_of: Optional[datetime] = None) -> str:
    """
    Pinnacle's main spread, total and moneyline for one game, with the vig-adjusted chance of each side,
    as plain lines for the prompt. Says so plainly when Pinnacle has no price.
    """
    home, away = game.get("home_team", ""), game.get("away_team", "")
    pinnacle = next((b for b in game.get("bookmakers", []) if b.get("key") == BENCHMARK_BOOK), None)
    when = f" (as of {as_of.astimezone(EASTERN):%a %b %-d, %-I:%M %p} ET)" if as_of else ""
    if pinnacle is None:
        return f"Pinnacle had no price for this game at the moment{when}; it often posts college lines late."
    lines = []
    markets = {m.get("key"): m.get("outcomes", []) for m in pinnacle.get("markets", [])}
    spread = _pair(markets.get("spreads", []), home, away)
    if spread:
        h, a = spread
        ch, ca = _chances(h, a)
        lines.append(f"- Spread: {home} {_fmt_point(h['point'])} ({h['price']:+d}) / {away} {_fmt_point(a['point'])} "
                     f"({a['price']:+d}); vig-adjusted chance {ch:.1%} / {ca:.1%}")
    total = _pair(markets.get("totals", []), "Over", "Under")
    if total:
        o, u = total
        co, cu = _chances(o, u)
        lines.append(f"- Total: Over {o['point']:g} ({o['price']:+d}) / Under {u['point']:g} ({u['price']:+d}); "
                     f"vig-adjusted chance {co:.1%} / {cu:.1%}")
    ml = _pair(markets.get("h2h", []), home, away)
    if ml:
        h, a = ml
        ch, ca = _chances(h, a)
        lines.append(f"- Moneyline: {home} {h['price']:+d} / {away} {a['price']:+d}; "
                     f"vig-adjusted chance {ch:.1%} / {ca:.1%}")
    if not lines:
        return f"Pinnacle had no two-sided price for this game at the moment{when}."
    return f"Pinnacle's prices{when}:\n" + "\n".join(lines)


def pinnacle_tables(checkpoint: Optional[dict[str, Any]]) -> dict[str, str]:
    """Each game's Pinnacle text from one checkpoint ({game_id: text}); empty if there is no checkpoint."""
    if not checkpoint:
        return {}
    return {g.get("id"): pinnacle_table(g, checkpoint.get("as_of")) for g in checkpoint.get("games", [])}


def pinnacle_for_run(client, config: dict, week: int, season: int, label: str,
                     now: Optional[datetime] = None) -> dict[str, str]:
    """
    Each game's Pinnacle text for an Option B run: from the run's own line-path checkpoint (taken just before
    the run's pull, so the prices are from the same moment as the odds table), else, if that checkpoint
    wasn't taken (a dry run, a failed pull), from a live pull of our books plus Pinnacle that is saved nowhere.
    """
    from datetime import timezone
    from src.config_loader import get_bookmakers
    from src.line_path import load_checkpoint
    from src.results_job import closing_books
    checkpoint = load_checkpoint(week, season, label)
    if checkpoint is None:
        games = client.fetch_odds("ncaaf", bookmakers=closing_books(get_bookmakers(config)), save_snapshot=False)
        checkpoint = {"as_of": now or datetime.now(timezone.utc), "games": games}
    return pinnacle_tables(checkpoint)
