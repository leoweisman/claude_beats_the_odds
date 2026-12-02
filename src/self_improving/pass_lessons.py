"""
Passes in the lessons (the operator's design, Nov 10, 2026)

The lessons builder used to learn about passes from one number: how often the
close moved toward the analysis's fair line, in points. That overstated the
cost of caution (half a point often doesn't cover the price). From the Week 11
rebuild it gets instead:

  - pass_findings(): what a bet on each pass's lean would have been worth at
    the close against Pinnacle's fair price (src/pass_outcomes.py), next to the
    picks' own closing value, split by bet type, by the EV the pass stated and
    by over/under; and what the pass reviews found (src/pass_review.py), by
    verdict and by what held the pass back.
  - a few pass case cards, chosen here by fixed rules so the builder can't
    pick only the examples that suit its lessons: 8 at the first build
    (3 market_came_to_lean, 2 late_news decided by a scheduled release,
    2 where caution was right, 1 missed_information or missed_value), then 2
    for each new week (one where the pass left value, one where it was right).

Pinnacle appears only as the fair-price EV figure at the close, as on the pick cards (never its value at the
decision, which the analyst never sees).
"""

import re
import statistics
from pathlib import Path
from typing import Optional

from src.arms import SELF_IMPROVING
from src.grading import format_clv_pct
from src.pass_outcomes import get_outcomes
from src.pass_review import PASS_VERDICTS, get_pass_reviews, pass_reasons
from src.pick_logger import get_picks
from src.self_improving.lessons import PASS_SOURCE

EV_RE = re.compile(r"([+\-−]?\d+(?:\.\d+)?)\s*%\s*\)?\s*EV|EV\s*([+\-−]?\d+(?:\.\d+)?)\s*%", re.I)
VALUE_LEFT = ("market_came_to_lean", "missed_value", "missed_information", "late_news")
CAUTION_RIGHT = ("sound_caution", "right_pass")


def stated_ev(reason: str, stated_win_prob: Optional[str]) -> Optional[float]:
    """The EV (in %) the pass stated for its best price: its LEAN_WIN_PROB line (from Week 10), else the
    highest EV its one-line reason gives (never the ladder's "1% EV step" itself)."""
    for text in (stated_win_prob or "", reason or ""):
        values = []
        for m in EV_RE.finditer(text):
            after = text[m.end():m.end() + 12].lower()
            before = text[max(0, m.start() - 12):m.start()].lower().rstrip()
            if "step" in after or "threshold" in after or before.endswith(("the", "a", "clear", "clears", "than")):
                continue
            values.append(float((m.group(1) or m.group(2)).replace("−", "-")))
        if values:
            return max(values)
    return None


def _avg(values: list[float]) -> str:
    return "—" if not values else f"{statistics.mean(values) * 100:+.1f}% ({sum(v > 0 for v in values)} of {len(values)} positive)"


def _rows(week: int, season: int, db_path: Path, picks_dir: Path) -> list[dict]:
    """Every measured pass before `week`, with its review and stated EV."""
    reviews = get_pass_reviews(season, db_path=db_path)
    out = []
    for w in sorted({o["week"] for o in get_outcomes(season, db_path=db_path) if o["week"] < week}):
        reasons = pass_reasons(w, season, picks_dir)
        for o in get_outcomes(season, w, db_path):
            row = dict(o)
            row["review"] = reviews.get(o["pass_id"])
            row["reason"] = reasons.get((o["game_id"], o["bet_type"]), "")
            row["stated_ev"] = stated_ev(row["reason"], o.get("stated_win_prob"))
            out.append(row)
    return out


def pass_findings(week: int, season: int, db_path: Path | None = None, picks_dir: Path | None = None) -> str:
    """The builder's section on how the passes did, in value at the close, and what their reviews found."""
    db_path = db_path or SELF_IMPROVING.db_path
    picks_dir = picks_dir or SELF_IMPROVING.picks_dir
    rows = _rows(week, season, db_path, picks_dir)
    if not rows:
        return "No passes have been measured yet."
    lean = [r for r in rows if r["lean"] == "lean"]
    close = lambda rs: [r["clv_pct_pinnacle"] for r in rs if r.get("clv_pct_pinnacle") is not None]
    picks = [p for p in get_picks(sport="ncaaf", season=season, db_path=db_path)
             if p.week < week and p.week >= min(r["week"] for r in rows) and p.clv_pct_pinnacle is not None]
    weeks = f"Weeks {min(r['week'] for r in rows)}–{max(r['week'] for r in rows)}"
    lines = [
        f"{len(rows)} passes in {weeks}, {len(lean)} with a lean (their fair line differed from the market). For each, "
        "the stand-in is a bet on the lean at the best New York price when the analysis decided; its value is "
        "against Pinnacle's fair price, like the Pinnacle figure on the cards.",
        f"- All leaned passes, at the close: {_avg(close(lean))}.",
        f"- The picks in the same weeks, at the close: {_avg([p.clv_pct_pinnacle for p in picks])}.",
    ]
    for bet_type in ("spread", "total", "moneyline"):
        lines.append(f"- {bet_type.capitalize()} passes at the close: {_avg(close([r for r in lean if r['bet_type'] == bet_type]))}.")
    bands = [("stated EV of 0.5% to under 1% (just under the ladder's step)", lambda e: e is not None and 0.5 <= e < 1),
             ("stated EV under 0.5%", lambda e: e is not None and e < 0.5), ("no EV stated", lambda e: e is None)]
    for name, test in bands:
        lines.append(f"- Passes with a {name}: {_avg(close([r for r in lean if test(r['stated_ev'])]))}.")
    for side in ("Over", "Under"):
        lines.append(f"- Total passes leaning {side.lower()}: "
                     f"{_avg(close([r for r in lean if r['bet_type'] == 'total' and r['side'] == side]))}.")
    reviewed = [r for r in rows if r["review"]]
    if reviewed:
        lines += ["", f"Pass reviews ({len(reviewed)}): each judged why the analysis passed and whether that was sound."]
        for verdict in PASS_VERDICTS:
            rs = [r for r in reviewed if r["review"]["verdict"] == verdict]
            if not rs:
                continue
            extra = ""
            if verdict == "late_news":
                extra = f"; {sum(r['review'].get('release_decided') == 'yes' for r in rs)} decided by a release that was due (an availability report or forecast)"
            lines.append(f"- {verdict} ({PASS_VERDICTS[verdict].lower()}): {len(rs)}; at the close {_avg(close(rs))}{extra}.")
        lines.append("By what held the pass back:")
        held = {}
        for r in reviewed:
            held.setdefault(r["review"]["held_back_by"] or "other", []).append(r)
        for reason, rs in sorted(held.items(), key=lambda kv: -len(kv[1])):
            split = {}
            for r in rs:
                split[r["review"]["verdict"]] = split.get(r["review"]["verdict"], 0) + 1
            parts = ", ".join(f"{n} {v}" for v, n in sorted(split.items(), key=lambda kv: -kv[1]))
            lines.append(f"- {reason}: {len(rs)} ({parts}); at the close {_avg(close(rs))}.")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Pass case cards
# ---------------------------------------------------------------------------

def _best(rows: list[dict], verdicts: tuple[str, ...], count: int, used_games: set[str],
          extra=lambda r: True, key=lambda r: -(r.get("clv_pct_pinnacle") or 0)) -> list[dict]:
    rank = {"high": 0, "medium": 1, "low": 2}
    pool = [r for r in rows if r["review"] and r["review"]["verdict"] in verdicts and extra(r)
            and r["game_id"] not in used_games]
    pool.sort(key=lambda r: (rank.get(r["review"]["confidence"], 3), key(r)))
    chosen = []
    for r in pool:
        if r["game_id"] in used_games:
            continue
        chosen.append(r)
        used_games.add(r["game_id"])
        if len(chosen) == count:
            break
    return chosen


def select_pass_cards(cards: dict[str, dict], week: int, season: int, db_path: Path | None = None,
                      picks_dir: Path | None = None) -> list[dict]:
    """The passes to make new cards for: 8 at the first build, then 2 for each week that has none yet."""
    db_path = db_path or SELF_IMPROVING.db_path
    picks_dir = picks_dir or SELF_IMPROVING.picks_dir
    rows = [r for r in _rows(week, season, db_path, picks_dir) if r["pass_id"] not in cards]
    has = {c.get("week") for c in cards.values() if c.get("source") == PASS_SOURCE}
    used: set[str] = set()
    released = lambda r: r["review"].get("release_decided") == "yes"
    near_miss_negative = lambda r: (r["review"]["verdict"] == "sound_caution"
                                    or (r["stated_ev"] is not None and 0.5 <= r["stated_ev"] < 1
                                        and (r.get("clv_pct_pinnacle") or 0) < 0))
    most_negative = lambda r: r.get("clv_pct_pinnacle") if r.get("clv_pct_pinnacle") is not None else 0
    if not has:
        chosen = (_best(rows, ("market_came_to_lean",), 2, used, lambda r: r["review"]["held_back_by"] == "blend toward the market")
                  + _best(rows, ("market_came_to_lean",), 1, used)
                  + _best(rows, ("late_news",), 2, used, released)
                  + _best(rows, ("sound_caution",), 2, used, key=most_negative))
        if len(chosen) < 7:
            chosen += _best(rows, ("right_pass",), 7 - len(chosen), used, near_miss_negative, key=most_negative)
        chosen += _best(rows, ("missed_information", "missed_value"), 1, used)
        return chosen
    chosen = []
    # Only weeks after the newest one that already has pass cards: an earlier week the first build didn't
    # choose from stays without (before Nov 24, 2026 such weeks were filled in later, as Week 6 was)
    for w in sorted(w for w in {r["week"] for r in rows} if w > max(has)):
        week_rows = [r for r in rows if r["week"] == w]
        chosen += _best(week_rows, VALUE_LEFT, 1, used)
        chosen += _best(week_rows, CAUTION_RIGHT, 1, used, near_miss_negative, key=most_negative)
    return chosen


def pass_material(row: dict, game: str) -> str:
    """What the builder gets for one pass to make a card of."""
    r = row["review"]
    by = f"by {row['lean_size']:g}" if row.get("lean_size") is not None else "(its stated lean)"
    lean = (f"leaned {row['side']} {by}; a bet on it at {row['book']} {row['odds']:+d} closed at "
            f"{format_clv_pct(row.get('clv_pct_pinnacle'))} (Pinnacle fair)" if row["lean"] == "lean" and row.get("odds") is not None
            else "its fair line matched the market (no lean)")
    return "\n".join([
        f"PASS ID: {row['pass_id']}",
        f"Game: {game} (Week {row['week']}) — PASS on the {row['bet_type']}",
        f"Its reason: {row['reason'] or '(not recorded)'}",
        f"Its lean: {lean}",
        f"Pass verdict: {r['verdict']} — {PASS_VERDICTS.get(r['verdict'], '')} ({r['confidence']} confidence)",
        f"What held it back (reviewer): {r['held_back_by']} — {r['held_back_detail']}",
        "Key evidence: " + " | ".join(r.get("key_evidence") or []),
        f"What would have changed the decision: {r['would_have_changed']}",
        f"Review summary: {r['summary']}",
    ])


def mechanical_pass_card(row: dict, game: str) -> str:
    """A plain pass card made straight from the review (fallback when the builder fails)."""
    r = row["review"]
    value = f"{format_clv_pct(row.get('clv_pct_pinnacle'))} at the close" if row["lean"] == "lean" else "no lean"
    return "\n".join([
        f"### {game} — PASS on the {row['bet_type']}" + (f" (leaned {row['side']})" if row.get("side") else ""),
        f"- **Its reason:** {row['reason'] or '(not recorded)'}",
        f"- **Pass verdict:** {r['verdict']} — {PASS_VERDICTS.get(r['verdict'], '')} ({r['confidence']} confidence).",
        f"- **What held it back:** {r['held_back_detail'] or r['held_back_by']}",
        f"- **What would have changed the decision:** {r['would_have_changed'] or 'Nothing'}",
        f"- **Value of the lean (Pinnacle fair):** {value}",
    ])
