"""
Odds table formatter for prompt injection.

Takes a single game's odds data from The-Odds-API and produces
a clean markdown table suitable for embedding in analysis prompts.
"""

from typing import Any


def format_odds_table(game: dict[str, Any]) -> str:
    """
    Format a single game's odds into a markdown table.

    Groups by market (spread, total, moneyline) with one column per book.

    Args:
        game: A single game dict from OddsClient.fetch_odds().

    Returns:
        Markdown table string.
    """
    bookmakers = game.get("bookmakers", [])
    if not bookmakers:
        return "(No odds available from configured bookmakers)"

    # Collect data keyed by bookmaker
    # Structure: {bm_title: {market: {outcome_name: (point, price)}}}
    book_data: dict[str, dict[str, dict[str, tuple]]] = {}
    book_names: list[str] = []

    for bm in bookmakers:
        bm_title = bm.get("title", bm.get("key", "???"))
        book_names.append(bm_title)
        book_data[bm_title] = {}

        for market in bm.get("markets", []):
            market_key = market.get("key", "")
            book_data[bm_title][market_key] = {}

            for outcome in market.get("outcomes", []):
                name = outcome.get("name", "")
                point = outcome.get("point")
                price = outcome.get("price")
                book_data[bm_title][market_key][name] = (point, price)

    home = game.get("home_team", "???")
    away = game.get("away_team", "???")

    # Build header
    header = "| Market |"
    separator = "|--------|"
    for bn in book_names:
        header += f" {bn} |"
        separator += f"{'---' * max(3, len(bn) // 3 + 1)}|"

    rows = []

    # Spread rows
    for team in [home, away]:
        cells = []
        for bn in book_names:
            spreads = book_data.get(bn, {}).get("spreads", {})
            data = spreads.get(team)
            if data and data[0] is not None and data[1] is not None:
                point = data[0]
                sign = "+" if point > 0 else ""
                cells.append(f"{_short_name(team)} {sign}{point} ({data[1]:+d})")
            else:
                cells.append("—")
        row = f"| Spread |"
        for c in cells:
            row += f" {c} |"
        rows.append(row)

    # Total rows
    for side in ["Over", "Under"]:
        cells = []
        for bn in book_names:
            totals = book_data.get(bn, {}).get("totals", {})
            data = totals.get(side)
            if data and data[0] is not None and data[1] is not None:
                cells.append(f"{side} {data[0]} ({data[1]:+d})")
            else:
                cells.append("—")
        row = f"| Total  |"
        for c in cells:
            row += f" {c} |"
        rows.append(row)

    # Moneyline rows
    for team in [home, away]:
        cells = []
        for bn in book_names:
            h2h = book_data.get(bn, {}).get("h2h", {})
            data = h2h.get(team)
            if data and data[1] is not None:
                cells.append(f"{_short_name(team)} ({data[1]:+d})")
            else:
                cells.append("—")
        row = f"| ML     |"
        for c in cells:
            row += f" {c} |"
        rows.append(row)

    return "\n".join([header, separator] + rows)


def _short_name(team_name: str) -> str:
    """
    Shorten a team name for table display.

    'Illinois Fighting Illini' → 'Illinois'
    'Houston Cougars' → 'Houston'
    'St. John's Red Storm' → 'St. John's'
    """
    # Common suffixes to strip
    suffixes = [
        "Fighting Illini", "Cougars", "Blue Devils", "Red Storm",
        "Crimson Tide", "Wolverines", "Spartans", "Huskies",
        "Volunteers", "Cyclones", "Boilermakers", "Wildcats",
        "Razorbacks", "Longhorns", "Cornhuskers", "Hawkeyes",
        "Mountaineers", "Bluejays", "Scarlet Knights", "Tigers",
        "Redbirds", "Golden Gophers", "Golden Hurricane", "Lobos",
        "Cardinal", "Bears", "Sooners", "Buffaloes", "Bulldogs",
        "Gamecocks", "Commodores", "Rebels", "Aggies", "Demon Deacons",
        "Seminoles", "Yellow Jackets", "Cardinals", "Hurricanes",
        "Wolfpack", "Tar Heels", "Panthers", "Mustangs", "Orange",
        "Cavaliers", "Hokies", "Hoosiers", "Terrapins", "Badgers",
        "Nittany Lions", "Ducks", "Trojans", "Bruins", "Jayhawks",
        "Horned Frogs", "Knights", "Utes", "Red Raiders", "Cowboys",
        "Bearcats", "Beavers", "Cougars", "Sun Devils",
        "Lady Vols", "Gamecocks", "Huskies",
    ]
    name = team_name.strip()
    for suffix in suffixes:
        if name.endswith(suffix):
            shortened = name[: -len(suffix)].strip()
            if shortened:
                return shortened
    # Fallback: return first word(s) up to ~15 chars
    if len(name) > 18:
        parts = name.split()
        result = parts[0]
        for p in parts[1:]:
            if len(result) + len(p) + 1 > 15:
                break
            result += " " + p
        return result
    return name
