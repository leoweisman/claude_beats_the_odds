"""
Pass outcomes — what each pass's lean would have been worth (the operator's design, Nov 3, 2026)

Every pass (both arms) where the deep dive's fair line leaned one way is
treated as a stand-in 1-unit bet on the side it leaned: at the most common
main number our New York books posted at the decision's line-path checkpoint
(the pick moment: the Tuesday pull, a Thursday follow-up or a re-run), at the
best price any of them offered there. That stand-in is then measured exactly
as a pick is, with the same code: its EV against Pinnacle's fair price at
each checkpoint (the `pass_path` table, like `clv_path` for picks), its CLV %
against our books' median and against Pinnacle's fair price at the close,
and its result (the `pass_outcomes` table).

These are derived numbers for the pass reviews and the lessons builder. They
are written only by this module (run by the results job and
scripts/pass_outcomes.py) and never change a pick or an analyzed-game record.
A pass whose fair line matched the market has no lean and no stand-in; it is
kept as a row with lean "none". Moneyline leans compare the fair win chance
with our books' no-vig moneyline.

The side comes from the deep dive's own stated LEAN whenever it names one (the
operator's choice, Dec 2, 2026): before then the stand-in always took the side
the fair line favored at the market's main number, which on about 1 pass in 10
(mostly moneylines and Novig-only edges) was the opposite of the side the
analysis said it leaned. The fair-line side is the fallback when there is no
stated lean (the Control, weeks before Week 10, a stated "none"). A side taken
from the stated lean has no lean size when the fair line favored the other side
or matched the market; the row's note says so. The number and price are chosen
the same way either way: our books' most common main number on that side, at
the best price.

From Week 10, 2026 the Self-Improving deep dives also state their own lean on
every pass (LEAN, LEAN_PRICE, LEAN_WIN_PROB, HELD_BACK_BY, prompt
si-deep-dive-05938496); those are read from the saved write-up and stored
next to the stand-in, which stays the same for every week and both arms so
the numbers are comparable.
"""

import json
import logging
import re
import sqlite3
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Optional

from src.config_loader import PROJECT_ROOT, get_bookmakers
from src.data_models import AnalyzedGame, Pick
from src.game_log import get_analyzed_games
from src.grading import (ALT_MARKET_KEYS, GradingError, american_to_decimal, american_to_probability,
                         find_benchmark_price, find_closing_prices, grade_pick, needs_alternate_lines)
from src.line_path import (BENCHMARK_BOOK, closing_snapshot_times, recorded_close, PathRow, _as_pick, is_rerun_label, load_checkpoint, load_week_checkpoints,
                           path_rows)
from src.odds_client import CLOSING_SNAPSHOTS_DIR
from src.results_job import closing_books
from src.schedule_check import espn_kickoff_corrections
from src.results_scorer import calculate_pnl
from src.team_names import match_strength

logger = logging.getLogger(__name__)

SPORT = "ncaaf"
MARKETS = {"spread": "spreads", "total": "totals", "moneyline": "h2h"}
STATED_FIELDS = ("LEAN", "LEAN_PRICE", "LEAN_WIN_PROB", "HELD_BACK_BY")


# ---------------------------------------------------------------------------
# Which passes, and their leans
# ---------------------------------------------------------------------------

def decision_label(record: AnalyzedGame) -> str:
    """The line-path checkpoint that is a decision's moment (as for a pick)."""
    if is_rerun_label(record.pull_timing):
        return record.pull_timing
    return "thu_pull" if record.pull_timing == "followup" else "tue_pull"


def main_timing(by_timing: dict[str, Any]) -> Optional[str]:
    """
    The pull timing of a game's main decision: the weekly run's 'standard', or (from the 2026 postseason)
    the earliest postseason run's own label ('pre_...'). None if the game has neither.
    """
    if "standard" in by_timing:
        return "standard"
    post = sorted(t for t in by_timing if str(t).startswith("pre_"))
    return post[0] if post else None


def _decision(record: AnalyzedGame, bet_type: str) -> str:
    return (getattr(record, f"{bet_type}_decision") or "").split(":")[0].strip()


def decided_passes(week: int, season: int, db_path: Path | None = None) -> list[tuple[AnalyzedGame, str, bool]]:
    """
    Every pass of a week: (the record of the run that decided it, bet type,
    whether it was deferred first). A deferred bet counts with the follow-up or
    re-run that settled it; one still undecided is left out.
    """
    games: dict[str, dict[str, AnalyzedGame]] = {}
    for g in get_analyzed_games(sport=SPORT, season=season, week=week, db_path=db_path):
        games.setdefault(g.game_id, {})[g.pull_timing] = g
    out = []
    for by_timing in games.values():
        main = main_timing(by_timing)
        if main is None:
            continue
        for bet_type in MARKETS:
            record, deferred = by_timing[main], False
            if _decision(record, bet_type) == "defer":
                deferred = True
                later = [by_timing["followup"]] if "followup" in by_timing else []
                later += [by_timing[t] for t in sorted(by_timing) if is_rerun_label(t)]
                record = next((r for r in later if _decision(r, bet_type) in ("pick", "pass")), None)
                if record is None:
                    continue
            if _decision(record, bet_type) == "pass":
                out.append((record, bet_type, deferred))
    return sorted(out, key=lambda x: (x[0].commence_time or datetime.min.replace(tzinfo=timezone.utc),
                                      x[0].home_team, x[1]))


def lean_of(record: AnalyzedGame, bet_type: str) -> Optional[tuple[str, float]] | str:
    """
    (side, size) of the deep dive's lean: a team or Over/Under, and the gap in
    points (spreads, totals) or win-chance points (moneylines). "none" when the
    fair line matches the market; None when the record lacks the numbers.
    """
    if bet_type == "spread":
        if record.market_home_spread is None or record.fair_home_spread is None:
            return None
        gap = record.fair_home_spread - record.market_home_spread
        if gap == 0:
            return "none"
        return (record.home_team if gap < 0 else record.away_team), abs(gap)
    if bet_type == "total":
        if record.market_total is None or record.fair_total is None:
            return None
        gap = record.fair_total - record.market_total
        if gap == 0:
            return "none"
        return ("Under" if gap < 0 else "Over"), abs(gap)
    if None in (record.market_home_ml, record.market_away_ml, record.fair_home_win_pct):
        return None
    home, away = american_to_probability(record.market_home_ml), american_to_probability(record.market_away_ml)
    gap = record.fair_home_win_pct / 100 - home / (home + away)
    if abs(gap) < 0.0005:
        return "none"
    return (record.home_team if gap > 0 else record.away_team), abs(gap) * 100


def _our_books(config: dict) -> list[str]:
    return [b for b in get_bookmakers(config) if b != BENCHMARK_BOOK]


def _best_offer(game: dict, market: str, name: str, point: Optional[float], books: list[str]):
    """The best price among our books for this side at exactly this number (main markets): (book, price)."""
    best = None
    for b in game.get("bookmakers", []):
        if b.get("key") not in books:
            continue
        for m in b.get("markets", []):
            if m.get("key") != market:
                continue
            for o in m.get("outcomes", []):
                if o.get("name") == name and o.get("point") == point and o.get("price"):
                    if best is None or american_to_decimal(o["price"]) > american_to_decimal(best[1]):
                        best = (b["key"], o["price"])
    return best


def _main_number(game: dict, market: str, name: str, books: list[str], side: str) -> Optional[float]:
    """Our books' most common main number for this side (ties: the one better for the side)."""
    points = [o.get("point") for b in game.get("bookmakers", []) if b.get("key") in books
              for m in b.get("markets", []) if m.get("key") == market
              for o in m.get("outcomes", []) if o.get("name") == name and o.get("point") is not None]
    if not points:
        return None
    counts = Counter(points)
    top = max(counts.values())
    # Better for the side: a higher total for an Under, a lower one for an Over, a higher spread for any team
    # (totals were the wrong way round before Nov 24, 2026)
    if market == "totals":
        better = (lambda p: p) if side == "Under" else (lambda p: -p)
    else:
        better = lambda p: p
    return max((p for p, c in counts.items() if c == top), key=better)


@dataclass
class PassBet:
    """One pass: its lean and, when it has one, the stand-in bet on that side."""

    pass_id: str
    record: AnalyzedGame
    bet_type: str
    deferred: bool
    lean: str                                   # "lean", "none" or "missing"
    side: Optional[str] = None
    lean_size: Optional[float] = None
    pick: Optional[Pick] = None                 # the stand-in bet (None without a lean or a price)
    note: str = ""
    stated: dict[str, str] = field(default_factory=dict)


def stated_side(record: AnalyzedGame, bet_type: str, stated: dict[str, str]) -> Optional[str]:
    """
    The side the deep dive's stated LEAN names: a team name (as in the game record), "Over" or "Under".
    None for "none", a missing LEAN, or text that doesn't name exactly one side.
    """
    text = (stated or {}).get("lean", "").strip().strip("*").strip()
    if not text or text.lower().startswith("none"):
        return None
    if bet_type == "total":
        low = text.lower()
        return "Over" if low.startswith("over") else "Under" if low.startswith("under") else None
    teams = [record.home_team, record.away_team]
    full = [t for t in teams if text.lower().startswith(t.lower())]
    if len(full) == 1:
        return full[0]
    # A shorter name ("Nebraska +4.5", "Nebraska ML"): drop the line or ML and match the name
    name = re.sub(r"\s+(?:ML|moneyline|[+-]?\d+(?:\.\d+)?|pk|pick'?em)\s*$", "", text, flags=re.IGNORECASE).strip()
    hits = [t for t in teams if match_strength(name, t) >= 2]
    return hits[0] if len(hits) == 1 else None


def default_deep_dives_dir(db_path: Path | None) -> Path:
    """An arm's deep-dive folder from its database path (every arm keeps both in its data folder)."""
    return (db_path.parent if db_path is not None else PROJECT_ROOT / "data") / "deep_dives"


def pass_id_for(record: AnalyzedGame, bet_type: str) -> str:
    return f"pass:{record.game_id}:{bet_type}:{record.pull_timing}"


def pass_bets(week: int, season: int, config: dict, db_path: Path | None = None,
              directory: Path | None = None, deep_dives_dir: Path | None = None) -> list[PassBet]:
    """
    Every pass of a week with its lean and stand-in bet (needs the decision's saved checkpoint). The deep
    dives' stated leans are read from `deep_dives_dir` (default: the arm's own folder, found from db_path),
    so every caller prices the same stand-in.
    """
    books = _our_books(config)
    deep_dives_dir = deep_dives_dir or default_deep_dives_dir(db_path)
    checkpoints: dict[str, Optional[dict]] = {}
    out = []
    for record, bet_type, deferred in decided_passes(week, season, db_path):
        bet = PassBet(pass_id_for(record, bet_type), record, bet_type, deferred, "missing")
        bet.stated = stated_lean(record, bet_type, deep_dives_dir)
        lean = lean_of(record, bet_type)
        named = stated_side(record, bet_type, bet.stated)
        if named is not None and (not isinstance(lean, tuple) or lean[0] != named):
            # The deep dive's own lean decides the side (the fair line favored the other side or matched the market)
            bet.lean, bet.side, bet.lean_size = "lean", named, None
            why = ("its fair line favored the other side" if isinstance(lean, tuple)
                   else "its fair line matched the market" if lean == "none" else "no fair line on record")
            bet.note = f"side from the deep dive's stated lean ({why})"
        elif lean is None:
            out.append(bet)
            continue
        elif lean == "none":
            bet.lean = "none"
            out.append(bet)
            continue
        else:
            bet.lean, (bet.side, size) = "lean", lean
            bet.lean_size = round(size, 2)
        label = decision_label(record)
        if label not in checkpoints:
            checkpoints[label] = load_checkpoint(week, season, label, directory)
        data = checkpoints[label]
        game = next((g for g in (data or {}).get("games", []) if g.get("id") == record.game_id), None)
        if game is None:
            bet.note = f"no {label} checkpoint for this game"
            out.append(bet)
            continue
        market = MARKETS[bet_type]
        point = None if bet_type == "moneyline" else _main_number(game, market, bet.side, books, bet.side)
        offer = None if (bet_type != "moneyline" and point is None) else _best_offer(game, market, bet.side, point, books)
        if offer is None:
            bet.note = "; ".join(filter(None, [bet.note, "no New York price on the lean side at the decision"]))
            out.append(bet)
            continue
        stand_in = _as_pick(record, bet_type, bet.side, point, offer[0], offer[1])
        bet.pick = stand_in.model_copy(update={
            "pick_id": bet.pass_id, "pull_timing": record.pull_timing,
            "timestamp": record.analyzed_at, "reasoning": "stand-in bet on a pass's lean"})
        out.append(bet)
    return out


def stand_ins(bets: Iterable[PassBet]) -> list[Pick]:
    """The stand-in bets (for the line path's alternate lines and path rows)."""
    return [b.pick for b in bets if b.pick is not None]


def all_stand_ins(week: int, season: int, config: dict, db_paths: Iterable[Path | None],
                  directory: Path | None = None) -> list[Pick]:
    """Every arm's stand-in bets for a week (the line path covers both arms)."""
    out = []
    for db in db_paths:
        try:
            out += stand_ins(pass_bets(week, season, config, db, directory))
        except Exception as e:          # never stops the caller
            logger.warning("Pass stand-ins for Week %d not worked out (%s: %s)", week, type(e).__name__, e)
    return out


# ---------------------------------------------------------------------------
# The deep dive's own stated lean (Self-Improving, from Week 10, 2026)
# ---------------------------------------------------------------------------

def parse_stated_leans(text: str) -> dict[str, dict[str, str]]:
    """LEAN, LEAN_PRICE, LEAN_WIN_PROB and HELD_BACK_BY of each PASS block, by bet type."""
    out: dict[str, dict[str, str]] = {}
    for block in (text or "").split("---"):
        if not re.search(r"^\**PASS\**\s*:", block, re.MULTILINE):
            continue
        bet = re.search(r"^\**BET_TYPE\**\s*:\s*\**\s*([a-z]+)", block, re.MULTILINE | re.IGNORECASE)
        if not bet:
            continue
        values = {}
        for name in STATED_FIELDS:
            m = re.search(rf"^\s*(?:[-*•]\s+)?\**{name}\**\s*:\s*(.+?)\s*$", block, re.MULTILINE)
            if m:
                values[name.lower()] = m.group(1).strip()
        if values:
            out[bet.group(1).lower()] = values
    return out


def stated_lean(record: AnalyzedGame, bet_type: str, deep_dives_dir: Path) -> dict[str, str]:
    """The deep dive's own stated lean for this pass, if its write-up has one."""
    folder = deep_dives_dir / f"{SPORT}_week_{record.week}_{record.season}"
    slug = re.sub(r"[^a-z0-9]+", "_", f"{record.away_team} at {record.home_team}".lower()).strip("_")
    cutoff = (record.analyzed_at + timedelta(minutes=5)).astimezone(timezone.utc).strftime("%Y%m%d_%H%M%S")
    texts = sorted(p for p in folder.glob(f"*_{slug}.md") if p.name[:15] <= cutoff)
    if not texts:
        return {}
    return parse_stated_leans(texts[-1].read_text()).get(bet_type, {})


# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------

CREATE_OUTCOMES = """
CREATE TABLE IF NOT EXISTS pass_outcomes (
    pass_id TEXT PRIMARY KEY, game_id TEXT, season INTEGER, week INTEGER, pull_timing TEXT,
    bet_type TEXT, deferred INTEGER, lean TEXT, side TEXT, lean_size REAL, line REAL, book TEXT, odds INTEGER,
    ev_at_decision REAL, clv_pct_consensus REAL, clv_pct_pinnacle REAL, result TEXT, pnl_units REAL,
    stated_lean TEXT, stated_price TEXT, stated_win_prob TEXT, held_back_by TEXT, note TEXT, computed_at TEXT
)"""

CREATE_PATH = """
CREATE TABLE IF NOT EXISTS pass_path (
    pick_id TEXT, checkpoint TEXT, as_of TEXT, source TEXT,
    price_at_book INTEGER, clv_pct_same_book REAL, consensus_price REAL, clv_pct_consensus REAL, books INTEGER,
    pinnacle_price INTEGER, pinnacle_other INTEGER, clv_pct_pinnacle REAL, note TEXT, computed_at TEXT,
    PRIMARY KEY (pick_id, checkpoint)
)"""


def _connect(db_path: Path | None) -> sqlite3.Connection:
    from src.pick_logger import DB_PATH
    path = db_path or DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute(CREATE_OUTCOMES)
    conn.execute(CREATE_PATH)
    return conn


def store_path_rows(rows: list[PathRow], db_path: Path | None = None) -> None:
    """Save the stand-ins' path rows (worked out again from the checkpoints each time)."""
    stamp = datetime.now(timezone.utc).isoformat()
    with _connect(db_path) as conn:
        for r in rows:
            values = asdict(r)
            values["as_of"] = r.as_of.astimezone(timezone.utc).isoformat()
            values["computed_at"] = stamp
            conn.execute(f"INSERT OR REPLACE INTO pass_path ({', '.join(values)}) VALUES "
                         f"({', '.join('?' * len(values))})", list(values.values()))


def get_outcomes(season: int, week: Optional[int] = None, db_path: Path | None = None) -> list[dict[str, Any]]:
    with _connect(db_path) as conn:
        query, params = "SELECT * FROM pass_outcomes WHERE season = ?", [season]
        if week is not None:
            query += " AND week = ?"
            params.append(week)
        return [dict(r) for r in conn.execute(query + " ORDER BY week, pass_id", params)]


def get_pass_path(db_path: Path | None = None) -> dict[str, dict[str, dict[str, Any]]]:
    with _connect(db_path) as conn:
        out: dict[str, dict[str, dict[str, Any]]] = {}
        for r in conn.execute("SELECT * FROM pass_path"):
            out.setdefault(r["pick_id"], {})[r["checkpoint"]] = dict(r)
        return out


# ---------------------------------------------------------------------------
# The close: buy what is missing, then measure
# ---------------------------------------------------------------------------

def _main_close(game_id: str, closing_dir: Path, kickoff: Optional[datetime] = None,
                snapshot_time: Optional[datetime] = None) -> tuple[Optional[dict], Optional[datetime], list[dict]]:
    """
    A game's main closing snapshot (with Pinnacle), the kickoff moment it was taken for, and its saved
    closing alternates for the same moment, chosen as src/line_path.recorded_close chooses (the recorded
    close first, then ESPN's corrected kickoff, then the game's only pull; never a guess between two).
    """
    main, moment, alternates, markets = recorded_close(game_id, closing_dir, snapshot_time, kickoff)
    if main is None:
        return None, None, []
    return main, moment, [{"markets": sorted(markets)}, *alternates]


@dataclass
class CloseReport:
    stored: int = 0
    alt_markets_bought: int = 0
    estimated_credits: int = 0
    messages: list[str] = field(default_factory=list)


def close_passes(client, config: dict, week: int, season: int, db_path: Path | None = None,
                 directory: Path | None = None, closing_dir: Path | None = None,
                 deep_dives_dir: Path | None = None, estimate: bool = False,
                 now: datetime | None = None) -> CloseReport:
    """
    Measure a week's passes at the close: buy any closing alternate lines a
    stand-in needs (10 credits per market per game, saved with the other
    closing files), then store each pass's row. Passes whose game hasn't
    closed yet are left for a later run. With `estimate`, nothing is bought
    or stored.
    """
    closing_dir = closing_dir or CLOSING_SNAPSHOTS_DIR
    now = now or datetime.now(timezone.utc)
    report = CloseReport()
    books, close_books = _our_books(config), closing_books(get_bookmakers(config))
    bets = pass_bets(week, season, config, db_path, directory, deep_dives_dir)
    checkpoints: dict[str, Optional[dict]] = {}
    # Real kickoffs (ESPN) for delayed or early games, as the results job uses for the picks
    started = {b.record.game_id: (b.record.game_id, b.record.home_team, b.record.away_team, b.record.commence_time)
               for b in bets if b.record.commence_time is not None and b.record.commence_time <= now}
    kickoffs = espn_kickoff_corrections(list(started.values()))[0] if started else {}
    real = lambda rec: kickoffs.get(rec.game_id, rec.commence_time)
    recorded = closing_snapshot_times(week, season, db_path)     # the closes the results job recorded
    close_of = lambda gid: _main_close(gid, closing_dir, kickoffs.get(gid), recorded.get(gid))

    # What to buy: a closing alternate market per game, when Pinnacle or our books closed off the stand-in's number
    needed: dict[str, set[str]] = {}
    closes: dict[str, tuple] = {}
    for bet in bets:
        if bet.pick is None or bet.pick.commence_time is None or real(bet.record) > now:
            continue
        gid = bet.record.game_id
        if gid not in closes:
            closes[gid] = close_of(gid)
        main, moment, extra = closes[gid]
        if main is None or bet.bet_type not in ALT_MARKET_KEYS:
            continue
        market = ALT_MARKET_KEYS[bet.bet_type]
        if market not in extra[0]["markets"] and needs_alternate_lines(bet.pick, main, close_books):
            needed.setdefault(gid, set()).add(market)
    count = sum(len(m) for m in needed.values())
    report.estimated_credits = 10 * count
    if estimate:
        report.messages.append(f"would buy closing alternate lines for {count} market(s) in {len(needed)} game(s)")
        return report
    for gid, markets in sorted(needed.items()):
        _, moment, _ = closes[gid]
        try:
            client.fetch_historical_event_odds(SPORT, gid, moment, sorted(markets), bookmakers=close_books)
            report.alt_markets_bought += len(markets)
        except Exception as e:      # the row is stored without the figure; a later run buys it
            report.messages.append(f"closing alternate lines for game {gid} not bought ({e})")
        closes[gid] = close_of(gid)
    if count:
        report.messages.append(f"bought closing alternate lines for {report.alt_markets_bought} market(s)")

    stamp = datetime.now(timezone.utc).isoformat()
    rows = []
    for bet in bets:
        rec, pick = bet.record, bet.pick
        if rec.commence_time is not None and real(rec) > now:
            continue                                              # not played yet
        row = dict(pass_id=bet.pass_id, game_id=rec.game_id, season=rec.season, week=rec.week,
                   pull_timing=rec.pull_timing, bet_type=bet.bet_type, deferred=int(bet.deferred), lean=bet.lean,
                   side=bet.side, lean_size=bet.lean_size, line=None, book=None, odds=None, ev_at_decision=None,
                   clv_pct_consensus=None, clv_pct_pinnacle=None, result=None, pnl_units=None,
                   stated_lean=bet.stated.get("lean"), stated_price=bet.stated.get("lean_price"),
                   stated_win_prob=bet.stated.get("lean_win_prob"), held_back_by=bet.stated.get("held_back_by"),
                   note=bet.note, computed_at=stamp)
        if pick is not None:
            row.update(line=pick.line, book=pick.bookmaker, odds=pick.odds)
            label = decision_label(rec)
            if label not in checkpoints:
                checkpoints[label] = load_checkpoint(week, season, label, directory)
            data = checkpoints[label]
            game = next((g for g in (data or {}).get("games", []) if g.get("id") == rec.game_id), None)
            if game is not None:
                row["ev_at_decision"] = find_benchmark_price(
                    pick, [game, *data["alternates"].get(rec.game_id, [])]).clv_pct
            main, _, extra = closes.get(rec.game_id) or close_of(rec.game_id)
            if main is None:
                continue          # its close can't be told yet: left for a later run, never stored blank over a measured row
            snapshot = [main, *extra[1:]]
            row["clv_pct_consensus"] = find_closing_prices(pick, snapshot, books).clv_pct_consensus
            row["clv_pct_pinnacle"] = find_benchmark_price(pick, snapshot).clv_pct
            if rec.home_score is not None and rec.away_score is not None:
                try:
                    row["result"] = grade_pick(pick, rec.home_score, rec.away_score)
                    row["pnl_units"] = round(calculate_pnl(pick.odds, 1.0, row["result"]), 4)
                except GradingError:
                    pass
        rows.append(row)
    with _connect(db_path) as conn:
        for row in rows:
            conn.execute(f"INSERT OR REPLACE INTO pass_outcomes ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
                         list(row.values()))
    report.stored = len(rows)
    return report


def update_pass_path(week: int, season: int, config: dict, db_path: Path | None = None,
                     directory: Path | None = None) -> int:
    """Work out and save the stand-ins' EV path from the saved checkpoints (like update_arm for picks)."""
    picks = stand_ins(pass_bets(week, season, config, db_path, directory))
    checkpoints = load_week_checkpoints(week, season, [db_path], directory)
    rows = path_rows(picks, checkpoints, config)
    store_path_rows(rows, db_path)
    return len(rows)
