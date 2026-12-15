"""
Estimated Pinnacle fair price where Pinnacle had no price at a bet's line
(the operator's design, Nov 15, 2026; research in
data/research/2026-11-15_pinnacle_estimate/)

A pick's (or a pass's stand-in bet's) Pinnacle fair CLV % is NM when Pinnacle
closed with no two-sided price at its exact line. That happens mostly when the
line moved more than 2 points, since Pinnacle posts alternate lines only
about 2 points either side of its main number, so leaving those bets out drops
the biggest moves. This module estimates the figure instead, and keeps it
apart from the measured one:

  - From Pinnacle's nearest posted line at the close: its no-vig chance there,
    plus (or minus) the chance of the results in between. For Boise State
    -14.5 when Pinnacle's nearest line was -15.5, that's Pinnacle's chance at
    -15.5 plus the chance Boise wins by exactly 15. The in-between chances
    come from 2014-2025 results (CFBD): for spreads, the margins of past games
    whose closing spread was within 2 points of this one; for totals, a bell
    curve whose width grows with the total. Pushes are taken out the way
    Pinnacle's two-sided prices take them out.
  - If Pinnacle had no price for the market at all at the close (it took the
    game down before kickoff, or never priced it in The-Odds-API), its last
    price before kickoff from OddsPapi's price history, labelled with how long
    before kickoff that was; failing that, Circa's closing line (OddsPapi).
  - Only up to MAX_DISTANCE points from the line it starts from; beyond that
    the bet stays NM. Moneylines stay NM (their NMs are one-sided prices).

Tested against 1,375 saved Pinnacle ladders and on our own picks with the
exact line hidden: typical error 0.8% EV at half a point, about 2.5% at 2
points, 4% at 3-3.5 points, with no lean either way.

Results go in each arm's pinnacle_estimates table (derived data, written only
by this module; picks and pass rows are never touched). The results email,
season report, compare_arms.py and the CSV exports show them marked "est."
next to the measured figures, never mixed into them. They are never shown to
a deep dive, and (for now) not to reviews, lessons or cards.
"""

import json
import logging
import math
import sqlite3
import statistics
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Optional

from src.config_loader import PROJECT_ROOT
from src.data_models import Pick
from src.grading import american_to_decimal
from src.odds_client import CLOSING_SNAPSHOTS_DIR
from src.pick_logger import DB_PATH

logger = logging.getLogger(__name__)

METHOD_VERSION = "pinnacle-est-1"
MAX_DISTANCE = 3.5                       # points from the line the estimate starts from
HISTORY_PATH = PROJECT_ROOT / "data" / "reference" / "cfb_results_2014_2025.json"
HISTORY_SEASONS = range(2014, 2026)
LOCAL_WIDTH = 2.0                        # spreads: past games with a closing spread within this many points
LOCAL_MIN_GAMES = 300                    # ...widened half a point at a time until there are this many
LATEST_WINDOW = timedelta(minutes=60)    # Pinnacle's lines refreshed within an hour of its last update
MAX_STALE = timedelta(hours=6)           # an earlier Pinnacle price must be within 6 hours of kickoff

# Book names in the CFBD lines (projection sites left out)
CFBD_BOOKS = {"consensus", "Bovada", "ESPN Bet", "William Hill (New Jersey)", "DraftKings", "Caesars",
              "Caesars Sportsbook (Colorado)", "SugarHouse", "Caesars (Pennsylvania)"}
SOURCES = {
    "close": "from Pinnacle's nearest line at the close",
    "pinnacle_earlier": "from Pinnacle's last price before it took the game down",
    "circa": "from Circa's closing line (Pinnacle had no price)",
}


# ---------------------------------------------------------------------------
# Past results (built once from CFBD; see build_history)
# ---------------------------------------------------------------------------

def build_history(cfbd, path: Path = HISTORY_PATH, seasons: Iterable[int] = HISTORY_SEASONS) -> int:
    """
    Save every regular-season game's closing spread and total (the median of
    the books' closing numbers; CFBD's sign: negative = home favoured), home
    margin and total points, from CFBD (one call per season, cached).
    Returns the number of games saved.
    """
    rows = []
    for season in seasons:
        for g in cfbd.get("/lines", year=season, seasonType="regular"):
            if g.get("homeScore") is None or g.get("awayScore") is None:
                continue
            lines = [l for l in g.get("lines") or [] if l.get("provider") in CFBD_BOOKS]
            spreads = [l["spread"] for l in lines if l.get("spread") is not None]
            totals = [l["overUnder"] for l in lines if l.get("overUnder") is not None]
            if spreads or totals:
                rows.append([season, statistics.median(spreads) if spreads else None,
                             statistics.median(totals) if totals else None,
                             g["homeScore"] - g["awayScore"], g["homeScore"] + g["awayScore"]])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"columns": ["season", "spread", "total", "margin", "points"], "rows": rows}))
    return len(rows)


def load_history(path: Path = HISTORY_PATH) -> list[dict]:
    """The saved past games, as dicts with season, spread, total, margin, points."""
    data = json.loads(path.read_text())
    return [dict(zip(data["columns"], row)) for row in data["rows"]]


# ---------------------------------------------------------------------------
# The chance of each exact result
# ---------------------------------------------------------------------------

def _cdf(x: float, mu: float, sd: float) -> float:
    return 0.5 * (1 + math.erf((x - mu) / (sd * math.sqrt(2))))


class OutcomeModel:
    """
    How likely each whole-number result is, for one market, given where the
    market centres the game. X is the home margin (spreads; centre = minus the
    home spread) or the total points (totals). In 'over' terms throughout: the
    home side at home spread h is 'over' at x = -h.
    """

    def __init__(self, history: list[dict], market: str):
        self.market = market
        self.support = range(-110, 111) if market == "spread" else range(0, 181)
        self.rows = [(-g["spread"], g["margin"]) if market == "spread" else (g["total"], g["points"])
                     for g in history if g[market] is not None]
        if len(self.rows) < 100:
            raise ValueError(f"Too few past games with a {market} to estimate from ({len(self.rows)}).")
        # How wide outcomes are, by the size of the line: sd = a + b * size (fitted on 5-point buckets)
        buckets: dict[int, list[float]] = {}
        for c, x in self.rows:
            b = min(int(abs(c) // 5), 7) if market == "spread" else min(max(int((c - 35) // 5), 0), 8)
            buckets.setdefault(b, []).append(x - c)
        start = 0 if market == "spread" else 35
        pts = [(start + b * 5 + 2.5, math.sqrt(sum(r * r for r in v) / len(v))) for b, v in buckets.items()
               if len(v) > 50]
        if len(pts) < 2:
            pts = [(start, statistics.pstdev([x - c for c, x in self.rows])), (start + 5, None)]
            self.a, self.b = pts[0][1], 0.0
        else:
            mx = sum(p[0] for p in pts) / len(pts)
            my = sum(p[1] for p in pts) / len(pts)
            denom = sum((p[0] - mx) ** 2 for p in pts)
            self.b = sum((p[0] - mx) * (p[1] - my) for p in pts) / denom if denom else 0.0
            self.a = my - self.b * mx
        self._cache: dict[float, dict[int, float]] = {}

    def sd(self, c: float) -> float:
        size = abs(c) if self.market == "spread" else c
        return max(self.a + self.b * size, 5.0)

    def normal_pmf(self, c: float) -> dict[int, float]:
        sd = self.sd(c)
        return {k: _cdf(k + 0.5, c, sd) - _cdf(k - 0.5, c, sd) for k in self.support}

    def pmf(self, c: float) -> dict[int, float]:
        """Totals: the bell curve. Spreads: past games' margins (and mirrored ones) with a similar line."""
        if self.market == "total":
            return self.normal_pmf(c)
        key = round(c, 1)
        if key not in self._cache:
            width, near = LOCAL_WIDTH, []
            while len(near) < LOCAL_MIN_GAMES and width < 30:
                near = [x for cc, x in self.rows if abs(cc - key) <= width]
                near += [-x for cc, x in self.rows if abs(-cc - key) <= width]
                width += 0.5
            counts = Counter(near)
            self._cache[key] = {k: counts[k] / len(near) for k in self.support}
        return self._cache[key]

    @staticmethod
    def over_chance(pmf: dict[int, float], x: float) -> float:
        """P(X > x) given X isn't exactly x: the no-vig chance of the 'over' side at line x."""
        above = sum(p for k, p in pmf.items() if k > x)
        below = sum(p for k, p in pmf.items() if k < x)
        return above / (above + below) if above + below else 0.5

    def centre_for(self, q_anchor: float, anchor: float) -> float:
        """Where the market centres the game, given the 'over' chance q_anchor at line `anchor` (bell curve)."""
        lo, hi = anchor - 60.0, anchor + 60.0
        for _ in range(50):
            mid = (lo + hi) / 2
            if self.over_chance(self.normal_pmf(mid), anchor) < q_anchor:
                lo = mid
            else:
                hi = mid
        return (lo + hi) / 2

    def convert(self, q_anchor: float, anchor: float, target: float) -> float:
        """
        The 'over' chance at `target` from the 'over' chance q_anchor at `anchor`: the anchor's chance plus
        (or minus) the chance of the results in between, pushes taken out as two-sided prices take them out.
        """
        if target == anchor:
            return q_anchor
        pmf = self.pmf(self.centre_for(q_anchor, anchor))
        push_a = pmf.get(int(anchor), 0.0) if float(anchor).is_integer() else 0.0
        over = q_anchor * (1 - push_a)                       # P(X > anchor), pushes at the anchor counted
        if target < anchor:
            over += sum(p for k, p in pmf.items() if target < k <= anchor)
        else:
            over -= sum(p for k, p in pmf.items() if anchor < k <= target)
        push_t = pmf.get(int(target), 0.0) if float(target).is_integer() else 0.0
        return min(max(over / (1 - push_t), 0.0), 1.0)


def models_from(history: list[dict]) -> dict[str, OutcomeModel]:
    return {"spread": OutcomeModel(history, "spread"), "total": OutcomeModel(history, "total")}


# ---------------------------------------------------------------------------
# Ladders: a book's two-sided lines for one market, as {x: 'over' chance}
# ---------------------------------------------------------------------------

_MARKETS = {"spread": ("spreads", "alternate_spreads"), "total": ("totals", "alternate_totals")}


def _chance(price: float) -> float:
    return 100 / (price + 100) if price > 0 else -price / (-price + 100)


def pinnacle_ladder(games: Iterable[Optional[dict]], bet_type: str, book: str = "pinnacle",
                    home_team: Optional[str] = None) -> dict[float, float]:
    """
    A book's two-sided lines for a spread or total in The-Odds-API game dicts (main and alternates). For a
    spread, 'over' is `home_team`'s side when given (the pick's home team, by name: the feed can list a
    neutral-site game the other way round; Dec 15, 2026), else each game dict's own home team.
    """
    sides: dict[float, dict[str, int]] = {}
    for game in games:
        if not game or "bookmakers" not in game:
            continue
        for b in game["bookmakers"]:
            if b.get("key") != book:
                continue
            for m in b.get("markets", []):
                if m.get("key") not in _MARKETS.get(bet_type, ()):
                    continue
                for o in m.get("outcomes", []):
                    if o.get("point") is None or o.get("price") is None:
                        continue
                    if bet_type == "total":
                        x, side = float(o["point"]), "over" if o["name"] == "Over" else "under"
                    elif o["name"] == (home_team if home_team in (game.get("home_team"), game.get("away_team"))
                                       else game.get("home_team")):
                        x, side = -float(o["point"]), "over"
                    else:
                        x, side = float(o["point"]), "under"
                    sides.setdefault(x, {})[side] = o["price"]
    ladder = {}
    for x, s in sides.items():
        if "over" in s and "under" in s:
            po, pu = _chance(s["over"]), _chance(s["under"])
            ladder[x] = po / (po + pu)
    return ladder


def bet_position(pick: Pick) -> Optional[tuple[str, float]]:
    """A spread or total bet as ('over' or 'under', x) in ladder terms, or None."""
    if pick.line is None or pick.selection_side is None:
        return None
    if pick.bet_type == "total":
        return ("over" if pick.selection_side == "over" else "under"), float(pick.line)
    if pick.bet_type == "spread":
        return ("over", -float(pick.line)) if pick.selection_side == "home" else ("under", float(pick.line))
    return None


# ---------------------------------------------------------------------------
# One bet's estimate
# ---------------------------------------------------------------------------

@dataclass
class Estimate:
    """An estimated Pinnacle fair CLV % (None when it couldn't be estimated; `note` says why)."""
    item_id: str
    kind: str                                  # 'pick' or 'pass'
    game_id: str
    season: int
    week: int
    bet_type: str
    closing_snapshot: Optional[str]            # the closing pull it was worked out from (redone if this changes)
    source: Optional[str] = None               # a SOURCES key
    anchor_line: Optional[float] = None        # the line it started from, in the bet's own terms (e.g. -15.5)
    distance: Optional[float] = None           # points from there to the bet's line
    minutes_before_kickoff: Optional[float] = None   # for an earlier Pinnacle price or Circa's line
    fair_probability: Optional[float] = None
    clv_pct: Optional[float] = None
    note: str = ""
    method_version: str = METHOD_VERSION
    computed_at: str = ""

    def label(self) -> str:
        """'est +15.1%' (for the results table), or 'NM'."""
        if self.clv_pct is None:
            return "NM"
        return f"est {self.clv_pct * 100:+.1f}%"

    def describe(self) -> str:
        """'from Pinnacle's nearest line at the close, -15.5 (1 pt away)'."""
        if self.clv_pct is None:
            return self.note
        how = SOURCES.get(self.source or "", self.source or "")
        when = f", {self.minutes_before_kickoff:.0f} min before kickoff" if self.minutes_before_kickoff else ""
        line = f"{self.anchor_line:+g}" if self.bet_type == "spread" else f"{self.anchor_line:g}"
        return f"{how}{when}, {line} ({self.distance:g} pt{'s' if self.distance != 1 else ''} away)"


def _own_terms(pick: Pick, x: float) -> float:
    """A ladder line back in the bet's own terms (the bet's team's spread, or the total)."""
    if pick.bet_type == "spread" and pick.selection_side == "home":
        return -x
    return x


def from_ladder(pick: Pick, ladder: dict[float, float], models: dict[str, OutcomeModel], base: Estimate,
                source: str) -> Estimate:
    """The estimate from one book's two-sided lines (`base` carries the ids)."""
    pos = bet_position(pick)
    est = Estimate(**{**asdict(base), "source": source})
    if pos is None or not ladder:
        est.note = "no line to start from"
        return est
    side, x = pos
    anchor = min(ladder, key=lambda k: (abs(k - x), abs(ladder[k] - 0.5)))
    est.anchor_line, est.distance = _own_terms(pick, anchor), abs(anchor - x)
    if est.distance > MAX_DISTANCE:
        est.note = f"the nearest line was {est.distance:g} points away (estimates go to {MAX_DISTANCE:g})"
        return est
    q = models[pick.bet_type].convert(ladder[anchor], anchor, x)
    fair = q if side == "over" else 1 - q
    est.fair_probability = round(fair, 4)
    est.clv_pct = round(american_to_decimal(pick.paid_odds or pick.odds) * fair - 1.0, 4)
    return est


# ---------------------------------------------------------------------------
# OddsPapi fallback: Pinnacle's last price before it took the game down, then Circa
# ---------------------------------------------------------------------------

def _norm(name: str) -> str:
    return "".join(ch for ch in (name or "").lower() if ch.isalnum())


def _when(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def find_fixture(client, home: str, away: str, kickoff: datetime) -> Optional[dict]:
    """The OddsPapi fixture for a game (same two teams, starting within a day of `kickoff`)."""
    day = kickoff.astimezone(timezone.utc).date()
    teams = {_norm(home), _norm(away)}
    for start, end in ((day, day + timedelta(days=1)), (day - timedelta(days=1), day)):
        for f in client.fixtures(start.isoformat(), end.isoformat()):
            if {_norm(f.get("participant1Name", "")), _norm(f.get("participant2Name", ""))} == teams:
                if abs((_when(f["startTime"]) - kickoff).total_seconds()) <= 86400:
                    return f
    return None


def oddspapi_ladders(history: dict, catalogue: dict[str, dict], fixture: dict, home: str, bet_type: str,
                     cutoff: datetime) -> dict[str, tuple[dict[float, float], Optional[datetime]]]:
    """
    {'pinnacle': (ladder, last update), 'circa': (ladder, last update)} for one market: each line's last
    ACTIVE two-sided price before `cutoff`. Pinnacle keeps only the lines refreshed within LATEST_WINDOW of
    its last update (older ones are stale leftovers); Circa only its latest line (it posts one at a time).
    """
    prefix = "Handicap (incl. overtime)" if bet_type == "spread" else "Total (incl. overtime)"
    p1_home = _norm(fixture.get("participant1Name", "")) == _norm(home)
    out = {}
    for slug, key in (("pinnacle", "pinnacle"), ("circasports", "circa")):
        lines: dict[float, tuple[float, datetime]] = {}
        for market_id, market in ((history.get("bookmakers") or {}).get(slug, {}).get("markets") or {}).items():
            info = catalogue.get(str(market_id), {})
            if info.get("marketName") != prefix or info.get("handicap") is None:
                continue
            names = {str(o["outcomeId"]): o["outcomeName"] for o in info.get("outcomes", [])}
            last: dict[str, tuple[float, datetime]] = {}
            for outcome_id, outcome in (market.get("outcomes") or {}).items():
                rows = [r for r in (outcome.get("players") or {}).get("0", [])
                        if r.get("active") and r.get("price") and _when(r["createdAt"]) < cutoff]
                if rows:
                    r = max(rows, key=lambda r: r["createdAt"])
                    last[names.get(str(outcome_id), str(outcome_id))] = (float(r["price"]), _when(r["createdAt"]))
            if len(last) != 2:
                continue
            h = float(info["handicap"])
            if bet_type == "total":
                if "Over" not in last or "Under" not in last:
                    continue
                po, pu = 1 / last["Over"][0], 1 / last["Under"][0]
                x, over = h, po / (po + pu)
            else:
                if "1" not in last or "2" not in last:
                    continue
                p1, p2 = 1 / last["1"][0], 1 / last["2"][0]
                first = p1 / (p1 + p2)              # participant 1 covering its handicap h
                x, over = (-h, first) if p1_home else (h, 1 - first)
            lines[x] = (over, max(t for _, t in last.values()))
        if not lines:
            out[key] = ({}, None)
            continue
        latest = max(t for _, t in lines.values())
        keep = LATEST_WINDOW if key == "pinnacle" else timedelta(0)
        out[key] = ({x: q for x, (q, t) in lines.items() if t >= latest - keep}, latest)
    return out


def from_oddspapi(pick: Pick, client, models: dict[str, OutcomeModel], base: Estimate) -> Estimate:
    """Pinnacle's last price before kickoff (OddsPapi), else Circa's closing line; NM with a note otherwise."""
    est = Estimate(**asdict(base))
    if client is None or not getattr(client, "available", False):
        est.note = "Pinnacle had no price for this market at the close (OddsPapi not available)"
        return est
    kickoff = pick.commence_time
    if pick.closing_snapshot_time is not None:
        kickoff = min(kickoff, pick.closing_snapshot_time + timedelta(minutes=10)) if kickoff else \
            pick.closing_snapshot_time + timedelta(minutes=5)
    try:
        fixture = find_fixture(client, pick.home_team, pick.away_team, kickoff)
        if fixture is None:
            est.note = "Pinnacle had no price for this market at the close, and OddsPapi doesn't list the game"
            return est
        starts = [_when(fixture[k]) for k in ("startTime", "trueStartTime") if fixture.get(k)]
        cutoff = min(starts + [kickoff])
        ladders = oddspapi_ladders(client.historical_odds(fixture["fixtureId"]), client.markets(), fixture,
                                   pick.home_team, pick.bet_type, cutoff)
    except Exception as e:          # never stops the results job; the bet stays NM
        est.note = f"Pinnacle had no price at the close; OddsPapi failed ({type(e).__name__}: {e})"
        return est
    reasons = []
    for key, source in (("pinnacle", "pinnacle_earlier"), ("circa", "circa")):
        ladder, latest = ladders.get(key, ({}, None))
        if not ladder:
            reasons.append(f"no {key.capitalize()} price in OddsPapi")
            continue
        if cutoff - latest > MAX_STALE:
            reasons.append(f"{key.capitalize()}'s last price was {(cutoff - latest) / timedelta(hours=1):.1f} h "
                           f"before kickoff")
            continue
        result = from_ladder(pick, ladder, models, base, source)
        result.minutes_before_kickoff = round((cutoff - latest) / timedelta(minutes=1))
        if result.clv_pct is not None:
            return result
        reasons.append(result.note)
    est.note = "Pinnacle had no price for this market at the close; " + "; ".join(reasons)
    return est


# ---------------------------------------------------------------------------
# Closing pulls and the stored estimates
# ---------------------------------------------------------------------------

def snapshot_games(game_id: str, snapshot_time: datetime, closing_dir: Path | None = None) -> list[dict]:
    """The game from every saved closing pull (main and alternates) taken at `snapshot_time`."""
    closing_dir = closing_dir or CLOSING_SNAPSHOTS_DIR
    games = []
    for path in sorted(closing_dir.glob("ncaaf_closing*.json")):
        if "closing-alt" in path.name and game_id not in path.name:
            continue
        try:
            saved = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        stamp = saved.get("timestamp")
        if not stamp or _when(stamp) != snapshot_time:
            continue
        for g in ([saved["game"]] if saved.get("game") else saved.get("games", [])):
            if g and g.get("id") == game_id:
                games.append(g)
    return games


CREATE = """
CREATE TABLE IF NOT EXISTS pinnacle_estimates (
    item_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    game_id TEXT NOT NULL,
    season INTEGER NOT NULL,
    week INTEGER NOT NULL,
    bet_type TEXT NOT NULL,
    closing_snapshot TEXT,
    source TEXT,
    anchor_line REAL,
    distance REAL,
    minutes_before_kickoff REAL,
    fair_probability REAL,
    clv_pct REAL,
    note TEXT,
    method_version TEXT,
    computed_at TEXT
)
"""


def _connect(db_path: Path | None) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path or DB_PATH)
    conn.execute(CREATE)
    return conn


def get_estimates(db_path: Path | None = None, kind: Optional[str] = None) -> dict[str, Estimate]:
    """Every stored estimate (optionally only picks or passes), by item id. Read only (no table, none)."""
    path = db_path or DB_PATH
    if not Path(path).exists():
        return {}
    with sqlite3.connect(path) as conn:
        conn.row_factory = sqlite3.Row
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='pinnacle_estimates'").fetchone():
            return {}
        rows = conn.execute("SELECT * FROM pinnacle_estimates" + (" WHERE kind = ?" if kind else ""),
                            (kind,) if kind else ()).fetchall()
    return {r["item_id"]: Estimate(**dict(r)) for r in rows}


def stored_for(picks: Iterable[Pick], db_path: Path | None = None) -> dict[str, Estimate]:
    """The stored estimates that apply to these picks now (NM, same closing pull), without working any out."""
    stored = get_estimates(db_path, "pick")
    return {p.pick_id: stored[p.pick_id] for p in picks
            if _needs_estimate(p) and p.pick_id in stored and stored[p.pick_id].clv_pct is not None
            and stored[p.pick_id].closing_snapshot == p.closing_snapshot_time.isoformat()}


def _store(estimates: list[Estimate], db_path: Path | None) -> None:
    if not estimates:
        return
    stamp = datetime.now(timezone.utc).isoformat()
    with _connect(db_path) as conn:
        for est in estimates:
            est.computed_at = est.computed_at or stamp
            row = asdict(est)
            conn.execute(f"INSERT OR REPLACE INTO pinnacle_estimates ({', '.join(row)}) "
                         f"VALUES ({', '.join('?' * len(row))})", list(row.values()))


def forget_estimates(item_ids: Iterable[str], db_path: Path | None = None) -> int:
    """
    Remove the stored estimates for these items, so the next fill works them out again. For a pass whose
    stand-in bet changed (its side now comes from the deep dive's stated lean, Dec 2, 2026): the stored
    estimate was for the old bet, and estimate_passes would otherwise keep it (same closing pull).
    """
    ids = list(item_ids)
    if not ids or not Path(db_path or DB_PATH).exists():
        return 0
    with _connect(db_path) as conn:
        return conn.execute(f"DELETE FROM pinnacle_estimates WHERE item_id IN ({', '.join('?' * len(ids))})",
                            ids).rowcount


def _needs_estimate(pick: Pick) -> bool:
    return (pick.pinnacle_checked_at is not None and pick.clv_pct_pinnacle is None
            and pick.bet_type in ("spread", "total") and pick.closing_snapshot_time is not None)


def _base(item_id: str, kind: str, pick: Pick, snapshot: Optional[datetime]) -> Estimate:
    return Estimate(item_id=item_id, kind=kind, game_id=pick.game_id, season=pick.season, week=pick.week,
                    bet_type=pick.bet_type, closing_snapshot=snapshot.isoformat() if snapshot else None)


def estimate_one(item_id: str, kind: str, pick: Pick, games: list[dict], models: dict[str, OutcomeModel],
                 oddspapi=None) -> Estimate:
    """One bet: from Pinnacle's lines at the close if it had any for the market, else the OddsPapi fallback."""
    base = _base(item_id, kind, pick, pick.closing_snapshot_time)
    ladder = pinnacle_ladder(games, pick.bet_type, home_team=pick.home_team)
    if ladder:
        return from_ladder(pick, ladder, models, base, "close")
    return from_oddspapi(pick, oddspapi, models, base)


def estimate_picks(picks: Iterable[Pick], db_path: Path | None = None, closing_dir: Path | None = None,
                   oddspapi=None, models: dict[str, OutcomeModel] | None = None) -> dict[str, Estimate]:
    """
    Estimate (and store) every NM spread/total pick that has no estimate yet, or whose closing pull has
    changed since (e.g. after --recheck-clv), then return the usable estimates by pick id. Picks with a
    measured Pinnacle figure are never given one.
    """
    picks = list(picks)
    stored = get_estimates(db_path, "pick")
    todo = [p for p in picks if _needs_estimate(p) and (
        p.pick_id not in stored or stored[p.pick_id].closing_snapshot != p.closing_snapshot_time.isoformat()
        or stored[p.pick_id].method_version != METHOD_VERSION)]
    if todo:
        models = models or models_from(load_history())
        new = [estimate_one(p.pick_id, "pick", p, snapshot_games(p.game_id, p.closing_snapshot_time, closing_dir),
                            models, oddspapi) for p in todo]
        _store(new, db_path)
        stored.update({e.item_id: e for e in new})
    return stored_for(picks, db_path)


def estimate_passes(week: int, season: int, config: dict, db_path: Path | None = None,
                    closing_dir: Path | None = None, oddspapi=None, deep_dives_dir: Path | None = None,
                    models: dict[str, OutcomeModel] | None = None, directory: Path | None = None) -> list[Estimate]:
    """
    Estimate (and store) every measured leaned pass whose stand-in bet is NM at Pinnacle, using the same
    closing pull the pass was measured from. Returns the new estimates.
    """
    from src import pass_outcomes as po          # imported here: pass_outcomes imports the results code

    rows = [o for o in po.get_outcomes(season, week, db_path) if o["lean"] == "lean" and o["clv_pct_pinnacle"] is None
            and o["clv_pct_consensus"] is not None and o["bet_type"] in ("spread", "total")]
    if not rows:
        return []
    stored = get_estimates(db_path, "pass")
    bets = {b.pass_id: b for b in po.pass_bets(week, season, config, db_path, directory, deep_dives_dir)}
    games = {}
    for o in rows:
        b = bets.get(o["pass_id"])
        if b is not None and b.pick is not None:
            games[o["game_id"]] = (o["game_id"], b.record.home_team, b.record.away_team, b.record.commence_time)
    kickoffs = po.espn_kickoff_corrections(list(games.values()))[0] if games else {}   # the real kickoffs
    recorded = po.closing_snapshot_times(week, season, db_path)       # the closes the results job recorded
    new = []
    for o in rows:
        bet = bets.get(o["pass_id"])
        if bet is None or bet.pick is None:
            continue
        main, moment, extra = po._main_close(o["game_id"], closing_dir or CLOSING_SNAPSHOTS_DIR,
                                             kickoffs.get(o["game_id"]), recorded.get(o["game_id"]))
        if main is None:
            continue
        old = stored.get(o["pass_id"])
        if old is not None and old.closing_snapshot == (moment.isoformat() if moment else None) \
                and old.method_version == METHOD_VERSION:
            continue
        pick = bet.pick.model_copy(update={"closing_snapshot_time": moment, "commence_time":
                                           kickoffs.get(o["game_id"], bet.pick.commence_time)})
        models = models or models_from(load_history())
        new.append(estimate_one(o["pass_id"], "pass", pick, [main, *extra[1:]], models, oddspapi))
    _store(new, db_path)
    return new


# ---------------------------------------------------------------------------
# Summaries for the emails and reports
# ---------------------------------------------------------------------------

def with_estimates(picks: list[Pick], estimates: dict[str, Estimate]) -> Optional[tuple[float, int, int, int]]:
    """
    The unit-weighted Pinnacle fair average with estimates filling in NM picks:
    (average, picks covered, picks with a closing check, estimates used); None if no estimate applies.
    """
    checked = [p for p in picks if p.clv_pct_checked_at is not None]
    rows = [(p.unit_size, p.clv_pct_pinnacle) for p in checked if p.clv_pct_pinnacle is not None]
    used = [(p.unit_size, estimates[p.pick_id].clv_pct) for p in checked
            if p.clv_pct_pinnacle is None and p.pick_id in estimates]
    if not used:
        return None
    units = sum(u for u, _ in rows + used)
    return round(sum(u * v for u, v in rows + used) / units, 4), len(rows) + len(used), len(checked), len(used)


def estimates_line(picks: list[Pick], estimates: dict[str, Estimate]) -> str:
    """'-6.2% (9 of 9 picks, 1 estimated)', or '' if no estimate applies."""
    from src.grading import format_clv_pct
    result = with_estimates(picks, estimates)
    if result is None:
        return ""
    average, covered, checked, used = result
    return f"{format_clv_pct(average)} ({covered} of {checked} picks, {used} estimated)"


ESTIMATE_NOTE = ("est. = estimated Pinnacle fair price: Pinnacle had no price at the pick's line, so it is worked out "
                 "from Pinnacle's nearest line (or its last price before it took the game down, or Circa's line) "
                 "and how often games land on the numbers in between. Typical error about 1-2.5% EV.")
