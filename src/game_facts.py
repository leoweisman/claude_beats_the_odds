"""
Game facts for the after-action reviewer.

Turns CFBD data for one game into a short, consistent text summary: the
final score by quarter, each book's opening and closing lines, the actual
weather at kickoff, the main box-score numbers, advanced stats (EPA per
play, success rate, explosiveness, havoc, points per scoring opportunity,
field position), every drive, and how the win probability moved.

Also works out how surprising the result was for a pick: the margin (or
total) the deep dive's fair line expected against what happened, in points
and in rough standard deviations. College football margins vary by about
15-16 points around the spread and totals by about 14, so a result within
one SD is ordinary noise.

Pure code: no API calls (the review job fetches the data).
"""

from datetime import datetime
from typing import Any, Optional

from src.data_models import AnalyzedGame, Pick
from src.team_names import match_strength, normalize_name

# Rough spread of college football results around the expected number
MARGIN_SD = 15.5
TOTAL_SD = 14.0

# CFBD school names that don't start The-Odds-API name
CFBD_ALIASES = {"massachusetts": "umass"}

# Box-score lines worth showing, in order (CFBD category -> label)
BOX_CATEGORIES = [
    ("totalYards", "Total yards"), ("netPassingYards", "Passing yards"), ("completionAttempts", "Comp-att"),
    ("yardsPerPass", "Yards per pass"), ("rushingYards", "Rushing yards"), ("rushingAttempts", "Rushes"),
    ("yardsPerRushAttempt", "Yards per rush"), ("firstDowns", "First downs"), ("thirdDownEff", "Third downs"),
    ("fourthDownEff", "Fourth downs"), ("turnovers", "Turnovers"), ("interceptions", "Interceptions thrown"),
    ("fumblesLost", "Fumbles lost"), ("sacks", "Sacks (by)"), ("totalPenaltiesYards", "Penalties-yards"),
    ("possessionTime", "Possession"),
]


# ---------------------------------------------------------------------------
# Matching an odds-data game to CFBD
# ---------------------------------------------------------------------------

def _names_match(cfbd_school: str, odds_name: str) -> bool:
    school = CFBD_ALIASES.get(normalize_name(cfbd_school), cfbd_school)
    return match_strength(school, odds_name) >= 2


def find_cfbd_game(home: str, away: str, kickoff: Optional[datetime], games: list[dict]) -> Optional[dict]:
    """
    Find a game in CFBD's list by team names (CFBD uses school names,
    e.g. 'Georgia' for 'Georgia Bulldogs') and kickoff time.

    Both teams must match (either way round, for neutral sites), or one team
    must match with the kickoff within 15 minutes and no other candidate.
    """
    def kickoff_gap(game: dict) -> float:
        try:
            start = datetime.fromisoformat(game.get("startDate", "").replace("Z", "+00:00"))
        except ValueError:
            return float("inf")
        return abs((start - kickoff).total_seconds()) if kickoff else 0.0

    both, one = [], []
    for game in games:
        h, a = game.get("homeTeam", ""), game.get("awayTeam", "")
        if (_names_match(h, home) and _names_match(a, away)) or (_names_match(h, away) and _names_match(a, home)):
            both.append(game)
        elif _names_match(h, home) or _names_match(a, away) or _names_match(h, away) or _names_match(a, home):
            if kickoff_gap(game) <= 15 * 60:
                one.append(game)
    if both:
        return min(both, key=kickoff_gap)
    return one[0] if len(one) == 1 else None


# ---------------------------------------------------------------------------
# How surprising was the result?
# ---------------------------------------------------------------------------

def result_surprise(pick: Pick, game: Optional[AnalyzedGame]) -> dict[str, Any]:
    """
    Compare the result with what the deep dive's fair line expected (or, if
    there's no fair line, the closing line).

    Returns:
        {"basis": "fair line"|"closing line"|"", "expected": float|None,
         "actual": float|None, "difference": float|None, "sd": float|None,
         "text": one plain sentence}. Margins are from the picked team's side;
        totals are combined points. Difference > 0 means better for the pick.
    """
    empty = {"basis": "", "expected": None, "actual": None, "difference": None, "sd": None,
             "text": "No final score or expected number to compare."}
    if pick.home_score is None or pick.away_score is None:
        return empty

    if pick.bet_type == "total":
        expected, basis = (game.fair_total, "fair line") if game and game.fair_total is not None else (
            (game.closing_total, "closing line") if game and game.closing_total is not None else (None, ""))
        if expected is None:
            return empty
        actual = pick.home_score + pick.away_score
        difference = (actual - expected) * (1 if pick.selection_side == "over" else -1)
        sd = round(difference / TOTAL_SD, 2)
        text = (f"The {basis} expected {expected:g} total points; the game had {actual:g} "
                f"({abs(actual - expected):g} {'more' if actual > expected else 'fewer'}), "
                f"{abs(sd):.1f} SD {'in the pick’s favour' if difference > 0 else 'against the pick'}.")
        return {"basis": basis, "expected": expected, "actual": actual, "difference": round(difference, 1),
                "sd": sd, "text": text}

    if pick.selection_side not in ("home", "away"):
        return empty
    home_spread, basis = (game.fair_home_spread, "fair line") if game and game.fair_home_spread is not None else (
        (game.closing_home_spread, "closing line") if game and game.closing_home_spread is not None else (None, ""))
    if home_spread is None:
        return empty
    side_spread = home_spread if pick.selection_side == "home" else -home_spread
    expected = -side_spread                        # expected winning margin for the picked team
    actual = (pick.home_score - pick.away_score) * (1 if pick.selection_side == "home" else -1)
    difference = actual - expected
    sd = round(difference / MARGIN_SD, 2)
    team = pick.home_team if pick.selection_side == "home" else pick.away_team

    def margin(m: float) -> str:
        return f"win by {m:g}" if m > 0 else (f"lose by {-m:g}" if m < 0 else "tie")

    text = (f"The {basis} expected {team} to {margin(expected)}; they {margin(actual).replace('win', 'won').replace('lose', 'lost')} "
            f"— {abs(difference):g} points {'better' if difference > 0 else 'worse'} than expected, "
            f"{abs(sd):.1f} SD.")
    return {"basis": basis, "expected": expected, "actual": actual, "difference": round(difference, 1),
            "sd": sd, "text": text}


# ---------------------------------------------------------------------------
# The game summary
# ---------------------------------------------------------------------------

def _fmt(value: Any, digits: int = 2) -> str:
    if value is None:
        return "n/a"
    if isinstance(value, float):
        return f"{value:.{digits}f}"
    return str(value)


def _by_team(rows: list[dict], team: str) -> dict:
    return next((r for r in rows or [] if r.get("team") == team), {})


def game_summary(
    cfbd_game: dict,
    lines: list[dict] | None = None,
    weather: list[dict] | None = None,
    team_stats: list[dict] | None = None,
    box: dict | None = None,
    drives: list[dict] | None = None,
    win_probability: list[dict] | None = None,
) -> str:
    """Build the text summary of one game from whatever CFBD data is available."""
    gid = cfbd_game.get("id")
    home, away = cfbd_game.get("homeTeam", "?"), cfbd_game.get("awayTeam", "?")
    out = [f"{away} at {home}" + (" (neutral site)" if cfbd_game.get("neutralSite") else "")]

    # Score
    hq, aq = cfbd_game.get("homeLineScores") or [], cfbd_game.get("awayLineScores") or []
    out += ["", "FINAL SCORE",
            f"  {away} {cfbd_game.get('awayPoints')} ({'-'.join(str(x) for x in aq) or 'quarters n/a'})",
            f"  {home} {cfbd_game.get('homePoints')} ({'-'.join(str(x) for x in hq) or 'quarters n/a'})"]
    if len(hq) >= 3 and len(aq) >= 3:
        out.append(f"  Halftime: {away} {sum(aq[:2])}, {home} {sum(hq[:2])}; after three quarters: "
                   f"{away} {sum(aq[:3])}, {home} {sum(hq[:3])}")
    if cfbd_game.get("homePostgameWinProbability") is not None:
        out.append(f"  Post-game win expectancy (how often this box score wins): {home} "
                   f"{cfbd_game['homePostgameWinProbability']:.0%}, {away} {cfbd_game.get('awayPostgameWinProbability', 0):.0%}")

    # Lines
    line_game = next((g for g in lines or [] if g.get("id") == gid), None)
    if line_game and line_game.get("lines"):
        out += ["", f"BETTING LINES (CFBD; spread from {home}'s side; open -> close)"]
        for line in line_game["lines"]:
            spread = f"{_fmt(line.get('spreadOpen'), 1)} -> {_fmt(line.get('spread'), 1)}"
            total = f"{_fmt(line.get('overUnderOpen'), 1)} -> {_fmt(line.get('overUnder'), 1)}"
            ml = f"{line.get('homeMoneyline')} / {line.get('awayMoneyline')}"
            out.append(f"  {line.get('provider')}: spread {spread}; total {total}; moneyline (home/away) {ml}")

    # Weather
    w = next((x for x in weather or [] if x.get("id") == gid), None)
    if w:
        if w.get("gameIndoors"):
            out += ["", "WEATHER AT KICKOFF: indoors"]
        else:
            out += ["", "WEATHER AT KICKOFF (actual)",
                    f"  {w.get('weatherCondition') or 'n/a'}, {_fmt(w.get('temperature'), 0)}°F, wind "
                    f"{_fmt(w.get('windSpeed'), 1)} mph, precipitation {_fmt(w.get('precipitation'), 2)} in, "
                    f"humidity {_fmt(w.get('humidity'), 0)}%"]

    # Box score
    stats_game = next((g for g in team_stats or [] if g.get("id") == gid), None)
    if stats_game:
        teams = {t.get("team"): {s["category"]: s["stat"] for s in t.get("stats", [])} for t in stats_game.get("teams", [])}
        out += ["", f"BOX SCORE ({away} / {home})"]
        for key, label in BOX_CATEGORIES:
            a, h = teams.get(away, {}).get(key), teams.get(home, {}).get(key)
            if a is not None or h is not None:
                out.append(f"  {label}: {a if a is not None else 'n/a'} / {h if h is not None else 'n/a'}")

    # Advanced stats
    if box and box.get("teams"):
        t = box["teams"]
        out += ["", f"ADVANCED ({away} / {home})"]
        def pair(rows, path, digits=2):
            vals = []
            for team in (away, home):
                node = _by_team(rows, team)
                for key in path:
                    node = (node or {}).get(key) if isinstance(node, dict) else None
                vals.append(_fmt(node, digits))
            return " / ".join(vals)
        out += [
            f"  EPA per play: {pair(t.get('ppa'), ['overall', 'total'])} (passing {pair(t.get('ppa'), ['passing', 'total'])}; rushing {pair(t.get('ppa'), ['rushing', 'total'])})",
            f"  EPA per play by quarter, {away}: " + ", ".join(_fmt(_by_team(t.get('ppa'), away).get('overall', {}).get(q)) for q in ('quarter1', 'quarter2', 'quarter3', 'quarter4')),
            f"  EPA per play by quarter, {home}: " + ", ".join(_fmt(_by_team(t.get('ppa'), home).get('overall', {}).get(q)) for q in ('quarter1', 'quarter2', 'quarter3', 'quarter4')),
            f"  Success rate: {pair(t.get('successRates'), ['overall', 'total'])} (standard downs {pair(t.get('successRates'), ['standardDowns', 'total'])}; passing downs {pair(t.get('successRates'), ['passingDowns', 'total'])})",
            f"  Explosiveness: {pair(t.get('explosiveness'), ['overall', 'total'])}",
            f"  Havoc rate (by defense): {pair(t.get('havoc'), ['total'])}",
            f"  Scoring opportunities: points per opportunity {pair(t.get('scoringOpportunities'), ['pointsPerOpportunity'])}; opportunities {pair(t.get('scoringOpportunities'), ['opportunities'], 0)}",
            f"  Average drive start, yards from the end zone (lower is better): {pair(t.get('fieldPosition'), ['averageStart'], 1)}",
        ]

    # Drives
    game_drives = [d for d in drives or [] if d.get("gameId") == gid]
    if game_drives:
        out += ["", "DRIVES (quarter, clock, offense: plays, yards -> result)"]
        for d in sorted(game_drives, key=lambda d: d.get("driveNumber") or 0):
            clock = d.get("startTime") or {}
            out.append(f"  Q{d.get('startPeriod')} {clock.get('minutes', 0):02d}:{clock.get('seconds', 0):02d} "
                       f"{d.get('offense')}: {d.get('plays')} plays, {d.get('yards')} yds -> {d.get('driveResult')}")

    # Win probability: the plays that swung it most (CFBD's live model)
    wp = [p for p in win_probability or [] if p.get("homeWinProbability") is not None]
    if len(wp) > 1:
        swings = sorted(
            ((abs(b["homeWinProbability"] - a["homeWinProbability"]), a, b) for a, b in zip(wp, wp[1:])),
            key=lambda x: -x[0],
        )[:4]
        out += ["", f"BIGGEST WIN-PROBABILITY SWINGS ({home}'s chance, CFBD live model)"]
        for change, before, after in swings:
            out.append(f"  {before['homeWinProbability']:.0%} -> {after['homeWinProbability']:.0%} "
                       f"(score {away} {after.get('awayScore')}, {home} {after.get('homeScore')}): "
                       f"{(after.get('playText') or '').strip()[:160]}")
    return "\n".join(out)
