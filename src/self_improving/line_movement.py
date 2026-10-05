"""
Line movement for one game: Sunday noon → Tuesday analysis (→ Thursday follow-up).

Built from our own timestamped Odds API pulls only. For each book it shows
the spread, total and moneylines at each pull, then the median across books
and the score the current median line implies. A book with no line at a
pull says so, and movement is read from the first pull that has one.
"""

from datetime import datetime
from statistics import median
from typing import Any, Optional

from src.game_filter import EASTERN

MARKET_LABELS = {"spreads": "Spread", "totals": "Total", "h2h": "Moneyline"}


def book_lines(game: Optional[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """
    {book title: {'spread': (home point, home price, away price), 'total': (point, over, under),
    'ml': (home price, away price)}} for one game's odds dict. Missing markets are left out.
    """
    if not game:
        return {}
    home, away = game.get("home_team", ""), game.get("away_team", "")
    books: dict[str, dict[str, Any]] = {}
    for book in game.get("bookmakers", []):
        title = book.get("title") or book.get("key", "?")
        entry: dict[str, Any] = {}
        for market in book.get("markets", []):
            outcomes = {o.get("name"): o for o in market.get("outcomes", [])}
            key = market.get("key")
            if key == "spreads" and home in outcomes and away in outcomes:
                entry["spread"] = (outcomes[home].get("point"), outcomes[home].get("price"), outcomes[away].get("price"))
            elif key == "totals" and "Over" in outcomes and "Under" in outcomes:
                entry["total"] = (outcomes["Over"].get("point"), outcomes["Over"].get("price"), outcomes["Under"].get("price"))
            elif key == "h2h" and home in outcomes and away in outcomes:
                entry["ml"] = (outcomes[home].get("price"), outcomes[away].get("price"))
        if entry:
            books[title] = entry
    return books


def find_same_game(game: dict[str, Any], games: list[dict[str, Any]]) -> Optional[dict[str, Any]]:
    """The same game in another pull: same Odds API event id, else the same two team names."""
    for other in games:
        if other.get("id") == game.get("id"):
            return other
    for other in games:
        if {other.get("home_team"), other.get("away_team")} == {game.get("home_team"), game.get("away_team")}:
            return other
    return None


def _price(value: Optional[float]) -> str:
    if value is None:
        return "?"
    value = int(value)
    return f"+{value}" if value > 0 else str(value)


def _point(value: Optional[float]) -> str:
    if value is None:
        return "?"
    return f"{value:+g}" if value else "PK"


def _cell(kind: str, entry: Optional[dict[str, Any]]) -> str:
    if not entry or kind not in entry:
        return "—"
    a, b, *rest = entry[kind]
    if kind == "spread":
        return f"{_point(a)} ({_price(b)})"
    if kind == "total":
        return f"{a:g} (o{_price(b)} / u{_price(rest[0])})" if a is not None else "?"
    return f"{_price(a)} / {_price(b)}"


def _median_point(books: dict[str, dict[str, Any]], kind: str) -> Optional[float]:
    points = [entry[kind][0] for entry in books.values() if kind in entry and entry[kind][0] is not None]
    return median(points) if points else None


def implied_score(home_spread: Optional[float], total: Optional[float]) -> Optional[tuple[float, float]]:
    """(home points, away points) implied by a home spread and a total."""
    if home_spread is None or total is None:
        return None
    return (total - home_spread) / 2, (total + home_spread) / 2


def _stamp(when: datetime) -> str:
    local = when.astimezone(EASTERN)
    return f"{local.strftime('%a %b %d')} {local.strftime('%I:%M %p').lstrip('0')} ET"


def format_line_movement(
    game: dict[str, Any],
    pulls: list[tuple[str, Optional[datetime], Optional[dict[str, Any]]]],
) -> str:
    """
    The line movement section for one game.

    Args:
        game: The game from the current pull (names the teams).
        pulls: In time order, (label, when taken, that pull's dict for this game or None),
            e.g. [("Sunday noon", t1, g1), ("Tuesday", t2, g2)].

    Returns:
        Plain text with one table per market.
    """
    home, away = game.get("home_team", ""), game.get("away_team", "")
    lines_by_pull = [(label, when, book_lines(g)) for label, when, g in pulls]
    titles: list[str] = []
    for _, _, books in lines_by_pull:
        titles += [t for t in books if t not in titles]

    out = [f"Pulls: " + "; ".join(
        f"{label} = {_stamp(when) if when else 'not available'}" for label, when, _ in lines_by_pull)]
    missing = [label for label, when, books in lines_by_pull if when is None or not books]
    if missing:
        out.append(f"No line from: {', '.join(missing)} (movement is measured from the first pull that has one).")

    sections = (("spread", f"Spread ({home}'s number; {away} is the opposite)"),
                ("total", "Total"), ("ml", f"Moneyline ({home} / {away})"))
    for kind, heading in sections:
        out += ["", heading]
        header = ["Book"] + [label for label, _, _ in lines_by_pull]
        rows = [[title] + [_cell(kind, books.get(title)) for _, _, books in lines_by_pull] for title in titles]
        if kind in ("spread", "total"):
            medians = []
            for _, _, books in lines_by_pull:
                value = _median_point(books, kind)
                medians.append("—" if value is None else (_point(value) if kind == "spread" else f"{value:g}"))
            rows.append(["Median"] + medians)
        widths = [max(len(r[i]) for r in [header] + rows) for i in range(len(header))]
        out.append("  ".join(h.ljust(w) for h, w in zip(header, widths)).rstrip())
        out += ["  ".join(c.ljust(w) for c, w in zip(row, widths)).rstrip() for row in rows]

    current = lines_by_pull[-1][2] if lines_by_pull else {}
    score = implied_score(_median_point(current, "spread"), _median_point(current, "total"))
    if score:
        out += ["", f"Implied by the current median line: {home} {score[0]:.1f}, {away} {score[1]:.1f}."]
    return "\n".join(out)
