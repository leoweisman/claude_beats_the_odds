"""
Line path — CFB Betting Analysis Agent

How each pick's price compared with the market at fixed moments through the
week, not just at the pick and at kickoff (the operator's design, October
2026). Each moment is a "checkpoint": one odds pull of every game, at all
our books plus Pinnacle, saved under data/odds_snapshots/line_path/.

  Checkpoint   When (Eastern)                     How
  sun_noon     Sunday 12:00 PM                    live, with the Sunday-lines job
  sun_9pm      Sunday 9:00 PM                     live (scheduled job; from Week 13, 2026)
  mon_9pm      Monday 9:00 PM                     live (scheduled job; from Week 13, 2026)
  tue_pull     the moment of the Tuesday pull     live, just before each weekly run
  wed_9pm      Wednesday 9:00 PM                  live (scheduled job)
  thu_pull     the moment of the Thursday pull    live, only if something was deferred
  thu_9pm      Thursday 9:00 PM                   live (scheduled job)
  fri_9pm      Friday 9:00 PM                     live (scheduled job)
  rerun_...    each Self-Improving re-run         live, just before the re-run's own pull
               (e.g. rerun_20261105T2015)         (from Week 10, 2026; the re-run's pick moment)
  (close)      kickoff                            the results job, as before

A live checkpoint that was missed (laptop asleep, a failed pull) is bought
from the historical endpoint by the results job, at the checkpoint's time.
Alternate lines are added for every game where some book (or Pinnacle) is
on a different number from a bet (picks and the passes' stand-in bets), so
each is priced at its own line. Live checkpoints also pull both alternate
markets for every game that matters at the time (Nov 24, 2026, from the API
audit; 1 credit per market live against 10 afterwards): the games either arm
analyzed this week once the Tuesday runs have made them, and before that the
games the scope rules predict (both arms' saved rankings plus ESPN's latest
poll, read but never saved). Anything a live pull missed is still bought
afterwards (10 credits per market) by the results job.

For each pick and checkpoint before its kickoff, the same CLV % numbers the
results job works out at the close are worked out against that moment's
prices (book, median, Pinnacle fair). Rising left to right means the market
moved toward our side. Before the pick that means the price had been better
earlier; after the pick it means the market came to us. The values are kept
in each arm's own database (table clv_path), written only by this module.

PINNACLE IS NEVER SHOWN TO A DEEP DIVE. These pulls are separate requests,
saved only in the line_path folder, which no deep-dive code reads. The one
use for a deep dive (the operator's design, October 2026): a Self-Improving
re-run sees our books' lines at the week's earlier checkpoints, through
our_books_boards, which removes Pinnacle; the re-run job script passes them
on, so the deep-dive modules still never read this folder.

Also here: the analysis-free benchmark. At the Tuesday pull, every in-scope
bet where a NY book's price beat Pinnacle's fair price at the same line, and
how those bets did at the close (CLV vs. Pinnacle fair, median) and on the
scoreboard: a price-shopping baseline the analysis has to beat.
"""

import json
import logging
import sqlite3
import statistics
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

from src.exchange_fees import fee_adjust_game, fee_adjust_games
from src.config_loader import PROJECT_ROOT, get_bookmakers
from src.data_models import AnalyzedGame, Pick
from src.game_context import short_matchup, short_selection
from src.game_filter import EASTERN
from src.game_log import get_analyzed_games
from src.grading import (
    ALT_MARKET_KEYS,
    BENCHMARK_BOOK,
    GradingError,
    american_to_decimal,
    american_to_probability,
    find_benchmark_price,
    find_closing_prices,
    grade_pick,
    needs_alternate_lines,
)
from src.odds_client import CLOSING_SNAPSHOTS_DIR, OddsAPIError
from src.pick_logger import get_picks
from src.results_job import EmailSection, EmailTable, closing_books
from src.results_scorer import calculate_pnl

logger = logging.getLogger(__name__)

LINE_PATH_DIR = PROJECT_ROOT / "data" / "odds_snapshots" / "line_path"

# The first week with line-path data (Weeks 6 and 7 were bought afterwards)
FIRST_WEEK = {2026: 6}

# (key, short name for tables), in time order
CHECKPOINTS = [
    ("sun_noon", "Sun noon"),
    ("sun_9pm", "Sun 9p"),
    ("mon_9pm", "Mon 9p"),
    ("tue_pull", "Tue"),
    ("wed_9pm", "Wed 9p"),
    ("thu_pull", "Thu f/u"),
    ("thu_9pm", "Thu 9p"),
    ("fri_9pm", "Fri 9p"),
]
CHECKPOINT_NAMES = dict(CHECKPOINTS)
RERUN_PREFIX = "rerun_"           # a Self-Improving re-run's checkpoint (and its picks' pull timing)
POSTSEASON_PREFIX = "pre_"        # a postseason run's own checkpoint and pull timing (from Week 16, 2026)
TIMED_PREFIXES = (RERUN_PREFIX, POSTSEASON_PREFIX)


def is_rerun_label(label: Optional[str]) -> bool:
    """
    A timed checkpoint: a re-run's, or (from the 2026 postseason) a postseason run's. Either is its own
    picks' moment, named by its time rather than a fixed weekday.
    """
    return bool(label) and str(label).startswith(TIMED_PREFIXES)


def is_postseason_label(label: Optional[str]) -> bool:
    return bool(label) and str(label).startswith(POSTSEASON_PREFIX)


def _label_time(label: str) -> Optional[datetime]:
    prefix = next((p for p in TIMED_PREFIXES if label.startswith(p)), "")
    try:
        return datetime.strptime(label[len(prefix):], "%Y%m%dT%H%M").replace(tzinfo=EASTERN)
    except ValueError:
        return None


def checkpoint_order(label: str, as_of: datetime) -> tuple:
    """
    Sort key for checkpoints in time order. Checkpoints in the same minute keep
    the fixed order (Week 9, 2026's Thursday pull and Thursday 9 PM were seconds
    apart), with any re-run last.
    """
    fixed = [name for name, _ in CHECKPOINTS]
    return (as_of.astimezone(timezone.utc).replace(second=0, microsecond=0),
            fixed.index(label) if label in fixed else len(fixed))


def checkpoint_name(label: str) -> str:
    """Short name for tables: 'Tue', 'Fri 9p', 'Re-run Thu 8:15p', or 'Run Mon 11:00p' (a postseason run)."""
    if is_rerun_label(label):
        when = _label_time(label)
        kind = "Run" if is_postseason_label(label) else "Re-run"
        return f"{kind} {when:%a} {when.strftime('%I:%M').lstrip('0')}{when.strftime('%p')[0].lower()}" if when else kind
    return CHECKPOINT_NAMES.get(label, label)

# Fixed checkpoints: (days after the week's Sunday, Eastern time)
_FIXED = {
    "sun_noon": (0, time(12, 0)),
    "sun_9pm": (0, time(21, 0)),
    "mon_9pm": (1, time(21, 0)),
    "wed_9pm": (3, time(21, 0)),
    "thu_9pm": (4, time(21, 0)),
    "fri_9pm": (5, time(21, 0)),
}
# The scheduled live job counts as "on time" this long after its checkpoint;
# later than that (the Mac woke up late) it leaves the checkpoint to be bought
# afterwards at the right time
LIVE_WINDOW = timedelta(minutes=90)
# A live checkpoint's alternate lines are pulled live only this soon after it
_LIVE_ALT_WINDOW = timedelta(minutes=20)

SPORT = "ncaaf"

CREATE_TABLE = """
CREATE TABLE IF NOT EXISTS clv_path (
    pick_id TEXT NOT NULL,
    checkpoint TEXT NOT NULL,
    as_of TEXT NOT NULL,
    source TEXT NOT NULL,
    price_at_book INTEGER,
    clv_pct_same_book REAL,
    consensus_price REAL,
    clv_pct_consensus REAL,
    books INTEGER,
    pinnacle_price INTEGER,
    pinnacle_other INTEGER,
    clv_pct_pinnacle REAL,
    note TEXT,
    computed_at TEXT NOT NULL,
    PRIMARY KEY (pick_id, checkpoint)
)
"""


# ---------------------------------------------------------------------------
# When each checkpoint is
# ---------------------------------------------------------------------------

def week_sunday(config: dict, week: int) -> date:
    """The Sunday that starts a football week (week 0's Saturday is season.week_0_start)."""
    saturday = date.fromisoformat(str(config["season"]["week_0_start"])) + timedelta(days=7 * week)
    return saturday - timedelta(days=6)


def _pull_time(week: int, season: int, db_paths: Iterable[Path | None], timing: str) -> Optional[datetime]:
    """When a weekly run (timing 'standard') or follow-up ('followup') pulled its odds, from its game records."""
    times = [
        g.market_snapshot_time for db in db_paths for g in get_analyzed_games(SPORT, season, week, db)
        if g.pull_timing == timing and g.market_snapshot_time is not None
    ]
    if not times:
        return None
    return min(t if t.tzinfo else t.replace(tzinfo=timezone.utc) for t in times)


def checkpoint_time(label: str, week: int, season: int, config: dict,
                    db_paths: Iterable[Path | None] = (None,)) -> Optional[datetime]:
    """
    When a checkpoint is (timezone-aware), or None if it doesn't apply this
    week (thu_pull when nothing was deferred).
    """
    sunday = week_sunday(config, week)
    if label in _FIXED:
        days, clock = _FIXED[label]
        return datetime.combine(sunday + timedelta(days=days), clock, tzinfo=EASTERN)
    db_paths = list(db_paths)
    if label == "tue_pull":
        return (_pull_time(week, season, db_paths, "standard")
                or datetime.combine(sunday + timedelta(days=2), time(23, 0), tzinfo=EASTERN))
    if label == "thu_pull":
        return _pull_time(week, season, db_paths, "followup")
    if is_rerun_label(label):
        return _pull_time(week, season, db_paths, label) or _label_time(label)
    raise ValueError(f"Unknown checkpoint '{label}'")


def rerun_labels(week: int, season: int, db_paths: Iterable[Path | None] = (None,),
                 directory: Path | None = None) -> list[str]:
    """The week's re-run checkpoints: from the arms' game records and the saved files, in time order."""
    labels = {g.pull_timing for db in db_paths for g in get_analyzed_games(SPORT, season, week, db)
              if is_rerun_label(g.pull_timing)}
    prefix = f"{SPORT}_{season}_week_{week}_"
    for timed in TIMED_PREFIXES:
        labels |= {p.stem[len(prefix):] for p in (directory or LINE_PATH_DIR).glob(f"{prefix}{timed}*.json")}
    return sorted(labels)


def week_labels(week: int, season: int, db_paths: Iterable[Path | None] = (None,),
                directory: Path | None = None) -> list[str]:
    """Every checkpoint label that can apply to a week: the fixed ones, then any re-runs."""
    return [label for label, _ in CHECKPOINTS] + rerun_labels(week, season, list(db_paths), directory)


def load_week_checkpoints(week: int, season: int, db_paths: Iterable[Path | None] = (None,),
                          directory: Path | None = None) -> dict[str, dict[str, Any]]:
    """Every saved checkpoint of a week, by label."""
    return {label: data for label in week_labels(week, season, db_paths, directory)
            if (data := load_checkpoint(week, season, label, directory)) is not None}


def live_label_for(now: datetime, config: dict) -> Optional[tuple[int, str]]:
    """
    For the scheduled 9 PM job (Sunday to Friday; Sunday and Monday from
    Week 13, 2026): (week, checkpoint) when `now` is within LIVE_WINDOW after
    that day's 9 PM checkpoint, else None. Sunday and Monday belong to the
    coming Saturday's week.
    """
    local = now.astimezone(EASTERN)
    label = {6: "sun_9pm", 0: "mon_9pm", 2: "wed_9pm", 3: "thu_9pm", 4: "fri_9pm"}.get(local.weekday())   # Monday = 0
    if label is None:
        return None
    week_zero = date.fromisoformat(str(config["season"]["week_0_start"]))
    saturday = local.date() + timedelta(days=(5 - local.weekday()) % 7)
    week = max(0, (saturday - week_zero).days // 7)
    due = datetime.combine(local.date(), time(21, 0), tzinfo=EASTERN)
    return (week, label) if due <= now <= due + LIVE_WINDOW else None


# ---------------------------------------------------------------------------
# Checkpoint files
# ---------------------------------------------------------------------------

def checkpoint_path(week: int, season: int, label: str, directory: Path | None = None) -> Path:
    return (directory or LINE_PATH_DIR) / f"{SPORT}_{season}_week_{week}_{label}.json"


def load_checkpoint(week: int, season: int, label: str, directory: Path | None = None) -> Optional[dict[str, Any]]:
    """A saved checkpoint ({'as_of': datetime, 'source', 'games', 'alternates', 'alt_markets'}), or None."""
    path = checkpoint_path(week, season, label, directory)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text())
        data["as_of"] = datetime.fromisoformat(str(data["as_of"]).replace("Z", "+00:00"))
    except (OSError, ValueError, KeyError) as e:
        logger.warning("Unreadable line-path checkpoint %s: %s", path.name, e)
        return None
    data.setdefault("alternates", {})
    data.setdefault("alt_markets", {})
    # Files saved before the Novig fee fix (Dec 15, 2026) hold Novig's quoted prices: add the fee here
    data["games"] = fee_adjust_games(data.get("games", []), data["as_of"])
    data["alternates"] = {gid: fee_adjust_games(games, data["as_of"]) for gid, games in data["alternates"].items()}
    return data


def save_checkpoint(data: dict[str, Any], directory: Path | None = None) -> Path:
    path = checkpoint_path(data["week"], data["season"], data["label"], directory)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = dict(data, as_of=data["as_of"].astimezone(timezone.utc).isoformat())
    path.write_text(json.dumps(payload, indent=2, default=str))
    return path


def _new_checkpoint(week: int, season: int, label: str, as_of: datetime, source: str,
                    games: list[dict], books: list[str]) -> dict[str, Any]:
    return {
        "sport": SPORT, "season": season, "week": week, "label": label,
        "as_of": as_of, "source": source,            # 'live' or 'historical'
        "bookmakers_requested": books,
        "games": games,
        "alternates": {},                            # game_id -> [game dicts with alternate markets]
        "alt_markets": {},                           # game_id -> markets already pulled
    }


def week_picks(week: int, season: int, db_paths: Iterable[Path | None]) -> list[Pick]:
    """Every arm's picks for a week (a pick both arms made appears once per arm)."""
    return [p for db in db_paths for p in get_picks(sport=SPORT, season=season, week=week, db_path=db)]


def _needed_alternates(data: dict[str, Any], picks: list[Pick], books: list[str]) -> dict[str, list[str]]:
    """Alternate markets still to pull: games where some book is off a pick's number, for picks open at the checkpoint."""
    games = {g.get("id"): g for g in data["games"]}
    needed: dict[str, set[str]] = {}
    for pick in picks:
        if pick.commence_time is None or pick.commence_time <= data["as_of"]:
            continue
        if needs_alternate_lines(pick, games.get(pick.game_id), books):
            market = ALT_MARKET_KEYS[pick.bet_type]
            if market not in data["alt_markets"].get(pick.game_id, []):
                needed.setdefault(pick.game_id, set()).add(market)
    return {gid: sorted(markets) for gid, markets in needed.items()}


def _add_alternates(client, data: dict[str, Any], picks: list[Pick], books: list[str], live: bool) -> int:
    """
    Pull the alternate lines the picks need into a checkpoint. Returns the
    number of markets pulled. A game whose request fails (e.g. the API's
    HTTP 502 on Wed Nov 4, 2026, which used to lose the whole checkpoint) is
    skipped and not marked as pulled, so a later fill buys it; the rest of the
    checkpoint is kept. The failures are listed in data["alt_failures"].
    """
    pulled = 0
    for game_id, markets in _needed_alternates(data, picks, books).items():
        try:
            if live:
                game = client.fetch_event_odds(SPORT, game_id, markets, bookmakers=books)
            else:
                game = client.fetch_historical_event_odds(SPORT, game_id, data["as_of"], markets,
                                                          bookmakers=books, save_snapshot=False).get("game")
        except OddsAPIError as e:
            logger.warning("Alternate lines for game %s at %s not pulled (%s); a later fill buys them.",
                           game_id, data.get("label", "checkpoint"), e)
            data.setdefault("alt_failures", {})[game_id] = str(e)[:200]
            continue
        data["alt_markets"].setdefault(game_id, []).extend(markets)   # recorded even if empty: not bought twice
        pulled += len(markets)
        if game:
            data["alternates"].setdefault(game_id, []).append(game)
    return pulled


ALL_ALT_MARKETS = sorted(set(ALT_MARKET_KEYS.values()))       # alternate spreads and totals
COPY_WINDOW = timedelta(minutes=2)       # a live checkpoint this close to another is copied, not pulled again


def _add_game_alternates(client, data: dict[str, Any], game_ids: Iterable[str], books: list[str]) -> int:
    """
    Pull both alternate markets live for each of these games (games on the board that haven't kicked off),
    skipping markets already pulled. Recorded in alt_markets even when nothing comes back, so they are never
    bought twice; a failed game is left for the results job, as in _add_alternates. Returns markets pulled.
    """
    board = {g.get("id"): g for g in data["games"]}
    pulled = 0
    for game_id in sorted(set(game_ids)):
        game = board.get(game_id)
        kickoff = (datetime.fromisoformat(str(game["commence_time"]).replace("Z", "+00:00"))
                   if game and game.get("commence_time") else None)
        if game is None or game_id in data.get("alt_failures", {}) or (kickoff is not None and kickoff <= data["as_of"]):
            continue
        markets = [m for m in ALL_ALT_MARKETS if m not in data["alt_markets"].get(game_id, [])]
        if not markets:
            continue
        try:
            result = client.fetch_event_odds(SPORT, game_id, markets, bookmakers=books)
        except OddsAPIError as e:
            logger.warning("Alternate lines for game %s at %s not pulled (%s); a later fill buys them.",
                           game_id, data.get("label", "checkpoint"), e)
            data.setdefault("alt_failures", {})[game_id] = str(e)[:200]
            continue
        data["alt_markets"].setdefault(game_id, []).extend(markets)
        pulled += len(markets)
        if result:
            data["alternates"].setdefault(game_id, []).append(result)
    return pulled


def analyzed_game_ids(week: int, season: int, db_paths: Iterable[Path | None] = (None,)) -> set[str]:
    """Every game either arm analyzed this week (any run: Tuesday, follow-up, re-run)."""
    return {g.game_id for db in db_paths for g in get_analyzed_games(SPORT, season, week, db)}


def predicted_scope(games: list[dict[str, Any]], config: dict, week: int, now: datetime) -> set[str]:
    """
    The games the scope rules would put in this week's runs, before the runs have made them: ranked teams
    from both arms' saved rankings plus ESPN's latest poll (read in memory, never saved; if ESPN can't be
    read, the saved files alone). A game added later (a newly ranked team) is bought afterwards as before.
    """
    from src.arms import ARMS
    from src.game_filter import filter_by_window, filter_games, load_rankings
    from src.rankings import fetch_espn_rankings
    rankings: list[Any] = []
    for arm in ARMS.values():
        path = None if arm.is_control else arm.data_dir / "rankings.json"
        try:
            rankings += load_rankings(path)
        except (OSError, ValueError, KeyError) as e:
            logger.warning("Rankings for %s not read for the predicted scope (%s)", arm.label, e)
    try:
        rankings += fetch_espn_rankings().get("teams", [])
    except Exception as e:                      # the saved rankings are enough
        logger.warning("ESPN rankings not read for the predicted scope (%s: %s)", type(e).__name__, e)
    in_window = filter_by_window(games, SPORT, now=now)
    from src.game_filter import special_scope
    from src.schedule_check import load_espn_games
    always_in = special_scope(in_window, load_espn_games(now)[0])
    return {g.get("id") for g in filter_games(in_window, sport=SPORT, week=week, config=config, rankings=rankings,
                                              always_in=always_in)}


def _recent_live_checkpoint(week: int, season: int, label: str, now: datetime, db_paths,
                            directory: Path | None) -> Optional[dict[str, Any]]:
    """Another of this week's live checkpoints taken within COPY_WINDOW of now (e.g. thu_pull at 9 PM), or None."""
    for other, data in load_week_checkpoints(week, season, db_paths, directory).items():
        if other != label and data.get("source") == "live" and abs(data["as_of"] - now) <= COPY_WINDOW:
            return data
    return None


def take_live_checkpoint(client, config: dict, week: int, season: int, label: str,
                         db_paths: Iterable[Path | None] = (None,), now: datetime | None = None,
                         directory: Path | None = None, extra: Iterable[Pick] = (),
                         games: Iterable[str] | Callable[[list[dict[str, Any]]], Iterable[str]] = ()) -> str:
    """
    Take a checkpoint now: every game at our books plus Pinnacle (3 credits),
    and live alternate lines for the picks already logged that need them
    (1 credit per market). Does nothing if this checkpoint already exists.
    `extra`: more bets to pull alternates for (the passes' stand-in bets,
    src/pass_outcomes.py). `games`: game ids (or a function of the board
    giving them) to pull both alternate markets for, whatever the bets.
    If another live checkpoint of the week was taken within two minutes
    (the Control's Thursday follow-up pull and the 9 PM job, both at 9 PM),
    it is copied under this label rather than pulled again.

    Returns:
        A one-line message for the job's log.
    """
    if load_checkpoint(week, season, label, directory) is not None:
        return f"Line-path checkpoint {label} (Week {week}) already taken; nothing pulled."
    now = now or datetime.now(timezone.utc)
    db_paths = list(db_paths)
    books = closing_books(get_bookmakers(config))
    recent = _recent_live_checkpoint(week, season, label, now, db_paths, directory)
    if recent is not None:
        data = {**recent, "label": label, "copied_from": recent.get("label"),
                "alternates": {k: list(v) for k, v in recent.get("alternates", {}).items()},
                "alt_markets": {k: list(v) for k, v in recent.get("alt_markets", {}).items()}}
        board = data["games"]
    else:
        board = client.fetch_odds(SPORT, bookmakers=books, save_snapshot=False)
        data = _new_checkpoint(week, season, label, now, "live", board, books)
    markets = _add_alternates(client, data, week_picks(week, season, db_paths) + list(extra), books, live=True)
    try:
        wanted = games(board) if callable(games) else games
        markets += _add_game_alternates(client, data, wanted, books)
    except Exception as e:                      # the bets' own alternates are already in; the rest is bought later
        logger.warning("Game-level alternate lines at %s not pulled (%s: %s)", label, type(e).__name__, e)
    path = save_checkpoint(data, directory)
    failed = len(data.get("alt_failures", {}))
    copied = f" (copied from {data['copied_from']}, taken {abs(now - data['as_of']).seconds}s earlier)" \
        if data.get("copied_from") else ""
    return (f"Line-path checkpoint {label} (Week {week}) taken live{copied}: {len(board)} games"
            + (f", alternate lines for {markets} market(s)" if markets else "")
            + (f"; {failed} game(s)' alternate lines failed and will be bought by the results job" if failed else "")
            + f". Saved to {path.name}.")


# ---------------------------------------------------------------------------
# Filling gaps afterwards (the results job)
# ---------------------------------------------------------------------------

@dataclass
class FillReport:
    boards_bought: int = 0
    alt_markets_bought: int = 0
    estimated_credits: int = 0
    messages: list[str] = field(default_factory=list)


def fill_week(client, config: dict, week: int, season: int, db_paths: Iterable[Path | None],
              now: datetime | None = None, estimate: bool = False, directory: Path | None = None,
              extra: Iterable[Pick] = ()) -> FillReport:
    """
    Make the week's line path complete: buy any checkpoint that is missing
    (30 credits each) and any alternate lines the picks still need (10 credits
    per market). Only checkpoints that are past and come before at least one
    pick's kickoff are filled. Files that exist are never pulled again.

    Args:
        estimate: Count what would be bought (and the credits) without buying.
        extra: More bets the alternate lines are bought for (the passes'
            stand-in bets, src/pass_outcomes.py).
    """
    now = now or datetime.now(timezone.utc)
    db_paths = list(db_paths)
    report = FillReport()
    if week < FIRST_WEEK.get(season, 0):
        return report
    picks = week_picks(week, season, db_paths) + list(extra)
    if not picks:
        return report
    books = closing_books(get_bookmakers(config))
    for label in week_labels(week, season, db_paths, directory):
        when = checkpoint_time(label, week, season, config, db_paths)
        if when is None or when > now:
            continue
        open_picks = [p for p in picks if p.commence_time is not None and p.commence_time > when]
        if not open_picks:
            continue
        data = load_checkpoint(week, season, label, directory)
        if data is None:
            report.boards_bought += 1
            report.estimated_credits += 30
            if estimate:
                markets = {(p.game_id, p.bet_type) for p in open_picks if p.bet_type in ALT_MARKET_KEYS}
                report.estimated_credits += 10 * len(markets)    # at most; usually fewer are needed
                report.messages.append(f"{label}: would buy the board and up to {len(markets)} alternate market(s)")
                continue
            result = client.fetch_historical_odds(SPORT, when, bookmakers=books, save_snapshot=False)
            taken = datetime.fromisoformat(str(result.get("timestamp") or when.isoformat()).replace("Z", "+00:00"))
            data = _new_checkpoint(week, season, label, taken, "historical", result.get("games", []), books)
            report.messages.append(f"{label}: bought the board ({taken.astimezone(EASTERN):%a %-I:%M %p} ET)")
        needed = _needed_alternates(data, open_picks, books)
        if estimate:
            count = sum(len(m) for m in needed.values())
            if count:
                report.estimated_credits += 10 * count
                report.messages.append(f"{label}: would buy {count} alternate market(s)")
            continue
        live = data["source"] == "live" and now - data["as_of"] <= _LIVE_ALT_WINDOW
        data.pop("alt_failures", None)                  # this run's failures only
        markets = _add_alternates(client, data, open_picks, books, live=live)
        if data.get("alt_failures"):
            report.messages.append(f"{label}: alternate lines for {len(data['alt_failures'])} game(s) failed; "
                                   "the next run tries again")
        if markets:
            report.alt_markets_bought += markets
            report.estimated_credits += markets * (1 if live else 10)
            report.messages.append(f"{label}: added alternate lines for {markets} market(s)")
        save_checkpoint(data, directory)
    return report


# ---------------------------------------------------------------------------
# Each pick's CLV at each checkpoint
# ---------------------------------------------------------------------------

@dataclass
class PathRow:
    pick_id: str
    checkpoint: str
    as_of: datetime
    source: str
    price_at_book: Optional[int] = None
    clv_pct_same_book: Optional[float] = None
    consensus_price: Optional[float] = None
    clv_pct_consensus: Optional[float] = None
    books: int = 0
    pinnacle_price: Optional[int] = None
    pinnacle_other: Optional[int] = None
    clv_pct_pinnacle: Optional[float] = None
    note: str = ""


def pick_moment(pick: Pick) -> str:
    """The checkpoint that is the moment the pick was made (a re-run's own checkpoint for a re-run pick)."""
    if is_rerun_label(pick.pull_timing):
        return pick.pull_timing
    return "thu_pull" if pick.pull_timing == "followup" else "tue_pull"


def path_rows(picks: list[Pick], checkpoints: dict[str, dict[str, Any]], config: dict) -> list[PathRow]:
    """Each pick's CLV % numbers at every checkpoint that came before its kickoff."""
    books = get_bookmakers(config)
    rows = []
    for label, data in sorted(checkpoints.items(), key=lambda kv: checkpoint_order(kv[0], kv[1]["as_of"])):
        games = {g.get("id"): g for g in data["games"]}
        for pick in picks:
            if pick.commence_time is None or pick.commence_time <= data["as_of"]:
                continue
            row = PathRow(pick.pick_id, label, data["as_of"], data["source"])
            game = games.get(pick.game_id)
            if game is None:
                row.note = "game not on the board"
                rows.append(row)
                continue
            snapshot = [game, *data["alternates"].get(pick.game_id, [])]
            prices = find_closing_prices(pick, snapshot, books)
            bench = find_benchmark_price(pick, snapshot)
            row.price_at_book, row.clv_pct_same_book = prices.same_book_price, prices.clv_pct_same_book
            row.consensus_price, row.clv_pct_consensus = prices.consensus_price, prices.clv_pct_consensus
            row.books = len(prices.books_used)
            row.pinnacle_price, row.pinnacle_other = bench.price, bench.other_price
            row.clv_pct_pinnacle = None if bench.clv_pct is None else round(bench.clv_pct, 4)
            row.note = "; ".join(prices.notes + ([bench.note] if bench.note else []))
            rows.append(row)
    return rows


def _connect(db_path: Path | None) -> sqlite3.Connection:
    from src.pick_logger import DB_PATH
    path = db_path or DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute(CREATE_TABLE)
    return conn


def store_rows(rows: list[PathRow], db_path: Path | None = None) -> None:
    """Save path rows (worked out from the saved checkpoints, so re-working them replaces the old ones)."""
    if not rows:
        return
    stamp = datetime.now(timezone.utc).isoformat()
    with _connect(db_path) as conn:
        for r in rows:
            values = asdict(r)
            values["as_of"] = r.as_of.astimezone(timezone.utc).isoformat()
            values["computed_at"] = stamp
            conn.execute(
                f"INSERT OR REPLACE INTO clv_path ({', '.join(values)}) VALUES ({', '.join('?' * len(values))})",
                list(values.values()),
            )


def get_path(db_path: Path | None = None, pick_ids: Iterable[str] | None = None) -> dict[str, dict[str, PathRow]]:
    """Saved path rows: {pick_id: {checkpoint: PathRow}}."""
    with _connect(db_path) as conn:
        rows = conn.execute("SELECT * FROM clv_path").fetchall()
    wanted = set(pick_ids) if pick_ids is not None else None
    out: dict[str, dict[str, PathRow]] = {}
    for row in rows:
        if wanted is not None and row["pick_id"] not in wanted:
            continue
        values = {k: row[k] for k in row.keys() if k != "computed_at"}
        values["as_of"] = datetime.fromisoformat(values["as_of"])
        values["note"] = values["note"] or ""
        out.setdefault(row["pick_id"], {})[row["checkpoint"]] = PathRow(**values)
    return out


def update_arm(week: int, season: int, config: dict, db_path: Path | None = None,
               directory: Path | None = None) -> int:
    """Work out and save one arm's path rows for a week from the saved checkpoints. Returns how many."""
    picks = get_picks(sport=SPORT, season=season, week=week, db_path=db_path)
    checkpoints = load_week_checkpoints(week, season, [db_path], directory)
    rows = path_rows(picks, checkpoints, config)
    store_rows(rows, db_path)
    return len(rows)


# ---------------------------------------------------------------------------
# Summaries for the results email and season report
# ---------------------------------------------------------------------------

def _pct(value: Optional[float]) -> str:
    return "NM" if value is None else f"{round(value * 100, 1) + 0.0:+.1f}%"


def _weighted(pairs: list[tuple[Optional[float], float]]) -> tuple[Optional[float], int]:
    have = [(v, u) for v, u in pairs if v is not None]
    units = sum(u for _, u in have)
    return (sum(v * u for v, u in have) / units if units else None), len(have)


def _at(pick: Pick, path: dict[str, PathRow], label: str, kind: str) -> Optional[float]:
    """
    A pick's CLV value at a checkpoint ('close' reads the pick itself; 'rerun'
    is a re-run pick's own re-run checkpoint). kind: 'pinnacle' or 'consensus'.
    """
    if label == "close":
        return pick.clv_pct_pinnacle if kind == "pinnacle" else pick.clv_pct_consensus
    if label == "rerun":
        if not is_rerun_label(pick.pull_timing):
            return None
        label = pick.pull_timing
    row = path.get(label)
    if row is None:
        return None
    return row.clv_pct_pinnacle if kind == "pinnacle" else row.clv_pct_consensus


def _split_values(picks: list[Pick], paths: dict[str, dict[str, PathRow]]) -> list[tuple[str, tuple, tuple, tuple]]:
    """For Pinnacle fair and the median: (name, at the pick, at the close, pick to close), each (value, count)."""
    out = []
    for kind, name in (("pinnacle", "Pinnacle fair"), ("consensus", "median")):
        at_pick, at_close, moved = [], [], []
        for p in picks:
            path = paths.get(p.pick_id, {})
            start, end = _at(p, path, pick_moment(p), kind), _at(p, path, "close", kind)
            at_pick.append((start, p.unit_size))
            at_close.append((end, p.unit_size))
            moved.append((None if start is None or end is None else end - start, p.unit_size))
        out.append((name, _weighted(at_pick), _weighted(at_close), _weighted(moved)))
    return out


def split_lines(picks: list[Pick], paths: dict[str, dict[str, PathRow]]) -> list[str]:
    """Shopping edge (at the pick) vs. what the market did afterwards (pick to close)."""
    return [f"vs {name}: at the pick {_pct(a)} ({na} of {len(picks)}), at the close {_pct(c)} "
            f"({nc} of {len(picks)}); pick to close {_pct(m)} ({nm} with both)"
            for name, (a, na), (c, nc), (m, nm) in _split_values(picks, paths)]


def split_cells(picks: list[Pick], paths: dict[str, dict[str, PathRow]]) -> tuple[list[str], list[list[str]]]:
    """The same as split_lines, as a table: (header, rows)."""
    header = ["Measured against", "At the pick", "At the close", "Pick to close"]
    rows = [[name[0].upper() + name[1:], f"{_pct(a)} ({na} of {len(picks)})", f"{_pct(c)} ({nc} of {len(picks)})",
             f"{_pct(m)} ({nm} with both)"]
            for name, (a, na), (c, nc), (m, nm) in _split_values(picks, paths)]
    return header, rows


def kickoff_order(picks: list[Pick]) -> list[Pick]:
    """Picks in kickoff order (the line-path table's row order)."""
    return sorted(picks, key=lambda x: (x.commence_time or datetime.max.replace(tzinfo=timezone.utc), x.selection))


def path_cells(picks: list[Pick], paths: dict[str, dict[str, PathRow]],
               kind: str = "pinnacle") -> tuple[list[str], list[list[str]], list[str]]:
    """
    The line-path table as cells: (header, one row per pick in kickoff order,
    the unit-weighted average row). '*' marks the pick moment; '·' no data.
    """
    labels = [label for label, _ in CHECKPOINTS
              if label != "thu_pull" or any("thu_pull" in paths.get(p.pick_id, {}) for p in picks)]
    # Re-run picks (Self-Improving, from Week 10, 2026) get one column: their own re-run checkpoint
    if any(is_rerun_label(p.pull_timing) for p in picks):
        labels.append("rerun")
    header = ["Pick"] + [CHECKPOINT_NAMES.get(label, "Re-run") for label in labels] + ["Close"]
    cells = []
    for p in kickoff_order(picks):
        path = paths.get(p.pick_id, {})
        row = [short_selection(p)[:24]]
        for label in labels:
            own = pick_moment(p) if label == "rerun" else label       # the column's checkpoint for this pick
            if (label == "rerun" and not is_rerun_label(p.pull_timing)) or own not in path:
                row.append("·")
            else:
                row.append(_pct(_at(p, path, label, kind)) + ("*" if own == pick_moment(p) else ""))
        row.append(_pct(_at(p, path, "close", kind)))
        cells.append(row)
    average = ["Average (by units)"]
    for label in labels + ["close"]:
        value, n = _weighted([(_at(p, paths.get(p.pick_id, {}), label, kind), p.unit_size) for p in picks])
        average.append(_pct(value) if n else "·")
    return header, cells, average


def path_table(picks: list[Pick], paths: dict[str, dict[str, PathRow]], kind: str = "pinnacle") -> list[str]:
    """Fixed-width table: one row per pick, one column per checkpoint plus the close. '*' marks the pick."""
    header, cells, average = path_cells(picks, paths, kind)
    widths = [max(len(c[i]) for c in [header] + cells + [average]) for i in range(len(header))]
    render = lambda c: "  ".join(v.ljust(w) if i == 0 else v.rjust(w) for i, (v, w) in enumerate(zip(c, widths)))
    rule = "  ".join("-" * w for w in widths)
    return [render(header), rule] + [render(c) for c in cells] + [rule, render(average)]


PATH_EXPLANATION = [
    "Each number is the pick's price against the market at that moment: EV vs Pinnacle's fair (no-vig)",
    "price at the pick's line. * = when the pick was made; · = no data (after kickoff, or before the week",
    "had a pull). Rising left to right = the market moving toward our side: before the pick, the price",
    "had been better earlier; after it, the market came to us. NM = no Pinnacle price at the pick's line.",
    "Re-run = a Self-Improving re-run pick's own moment (the time is in the picks email).",
]


# ---------------------------------------------------------------------------
# The analysis-free benchmark: NY books vs. Pinnacle at the Tuesday pull
# ---------------------------------------------------------------------------

@dataclass
class ScreenBet:
    game_id: str
    matchup: str
    bet_type: str
    selection: str
    line: Optional[float]
    book: str
    odds: int
    ev_at_pull: float
    clv_pct_pinnacle: Optional[float] = None     # at the close, vs. Pinnacle fair
    clv_pct_consensus: Optional[float] = None    # at the close, vs. our books' median
    result: Optional[str] = None
    pnl: Optional[float] = None                  # at 1 unit each


_SIDES = {"spreads": "spread", "totals": "total", "h2h": "moneyline"}


def _as_pick(game: AnalyzedGame, bet_type: str, name: str, point: Optional[float], book: str, price: int) -> Pick:
    """A stand-in pick for a screened bet, so the same grading and CLV code can be used."""
    if bet_type == "total":
        side, selection = name.lower(), f"{name} {point}"
    else:
        side = "home" if name == game.home_team else "away"
        selection = f"{name} {point:+g}" if bet_type == "spread" else f"{name} ML"
    return Pick(
        game_id=game.game_id, sport=SPORT, week=game.week, season=game.season,
        home_team=game.home_team, away_team=game.away_team, commence_time=game.commence_time,
        bet_type=bet_type, selection=selection, selection_side=side,
        line=None if bet_type == "moneyline" else point, odds=price, bookmaker=book, bookmaker_key=book,
        unit_size=1.0, confidence="low", reasoning="analysis-free benchmark", model_version="none",
    )


def recorded_close(game_id: str, closing_dir: Path, snapshot_time: Optional[datetime] = None,
                   kickoff: Optional[datetime] = None
                   ) -> tuple[Optional[dict], Optional[datetime], list[dict], set[str]]:
    """
    A game's close: the game from one saved closing pull (with Pinnacle), the kickoff moment that pull was
    asked for, the alternate lines saved for the same moment, and the alternate markets they cover. Chosen,
    in order, by:
      1. `snapshot_time`, the close the results job recorded for the game (closing_snapshot_time);
      2. `kickoff`, the real kickoff when ESPN corrected it;
      3. the game's only closing pull, if it has just one.
    A game with several pulls and nothing to choose between them (a delayed game: a stale pull at the old
    listed time and the real one) gets nothing rather than a guess. One place for this choice (Nov 24, 2026,
    from the code review): the benchmark, and the pass measurements when ESPN couldn't be read, used to take
    the earliest pull, which for a delayed game is the stale one.
    """
    found = []        # (stamp, requested moment, snapshot time, game)
    for path in sorted(closing_dir.glob(f"{SPORT}_closing_*.json")):
        try:
            saved = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if BENCHMARK_BOOK not in saved.get("bookmakers_requested", []):
            continue
        game = next((g for g in saved.get("games", []) if g.get("id") == game_id), None)
        if game is None:
            continue
        parse = lambda v: datetime.fromisoformat(str(v).replace("Z", "+00:00")) if v else None
        found.append((path.name[len(f"{SPORT}_closing_"):][:13], parse(saved.get("requested") or saved.get("timestamp")),
                      parse(saved.get("timestamp")), fee_adjust_game(game, saved.get("timestamp"))))
    choice = None
    if snapshot_time is not None:
        choice = next((f for f in found if f[2] == snapshot_time), None)
    if choice is None and kickoff is not None:
        stamp = kickoff.astimezone(timezone.utc).strftime("%Y%m%d_%H%M")
        choice = next((f for f in found if f[0] == stamp), None)
        if choice is None:
            return None, None, [], set()              # not bought yet at the real kickoff
    if choice is None and snapshot_time is None and len({f[0] for f in found}) == 1:
        choice = found[0]
    if choice is None:
        return None, None, [], set()
    stamp, moment, _, main = choice
    alternates, markets = [], set()
    for path in sorted(closing_dir.glob(f"{SPORT}_closing-alt_{game_id}_{stamp}_*.json")):
        try:
            saved = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        markets |= set(saved.get("markets", []))
        if saved.get("game"):
            alternates.append(fee_adjust_game(saved["game"], saved.get("timestamp") or moment))
    return main, moment, alternates, markets


def closing_snapshot_times(week: int, season: int, db_path: Path | None = None) -> dict[str, datetime]:
    """The close the results job recorded for each of a week's analyzed games (any run's record)."""
    times = {}
    for g in get_analyzed_games(SPORT, season, week, db_path):
        if g.closing_snapshot_time is not None:
            times.setdefault(g.game_id, g.closing_snapshot_time)
    return times


def _closing_games(game_id: str, closing_dir: Path, snapshot_time: Optional[datetime]) -> list[dict]:
    """A game's close (main snapshot with Pinnacle, plus the closing alternates taken with it; see recorded_close)."""
    main, _, alternates, _ = recorded_close(game_id, closing_dir, snapshot_time)
    return [main, *alternates] if main is not None else []


def screen_bets(week: int, season: int, config: dict, db_path: Path | None = None,
                directory: Path | None = None, closing_dir: Path | None = None) -> Optional[list[ScreenBet]]:
    """
    Every in-scope bet where a NY book's price beat Pinnacle's fair price at
    the same line at the Tuesday pull (main lines only), best book per side,
    with its CLV at the close and its result where known. None if the week
    has no Tuesday checkpoint.
    """
    data = load_checkpoint(week, season, "tue_pull", directory)
    if data is None:
        return None
    closing_dir = closing_dir or CLOSING_SNAPSHOTS_DIR
    books = get_bookmakers(config)
    records = {g.game_id: g for g in get_analyzed_games(SPORT, season, week, db_path) if g.pull_timing == "standard"}
    bets: list[ScreenBet] = []
    for game in data["games"]:
        record = records.get(game.get("id"))
        if record is None or (record.commence_time and record.commence_time <= data["as_of"]):
            continue
        by_book = {b["key"]: b for b in game.get("bookmakers", [])}
        pinnacle = by_book.get(BENCHMARK_BOOK)
        if pinnacle is None:
            continue
        for market in pinnacle.get("markets", []):
            bet_type = _SIDES.get(market.get("key"))
            outcomes = market.get("outcomes", [])
            if bet_type is None or len(outcomes) != 2:
                continue
            total = sum(american_to_probability(o["price"]) for o in outcomes)
            for o in outcomes:
                fair = american_to_probability(o["price"]) / total
                best: Optional[tuple[float, str, int]] = None
                for key in books:
                    for m in by_book.get(key, {}).get("markets", []):
                        if m.get("key") != market["key"]:
                            continue
                        for b in m.get("outcomes", []):
                            if b.get("name") == o["name"] and b.get("point") == o.get("point") and b.get("price"):
                                ev = american_to_decimal(b["price"]) * fair - 1
                                if best is None or ev > best[0]:
                                    best = (ev, key, b["price"])
                if best is None or best[0] <= 0:
                    continue
                pick = _as_pick(record, bet_type, o["name"], o.get("point"), best[1], best[2])
                bet = ScreenBet(record.game_id, f"{record.away_team} @ {record.home_team}", bet_type,
                                pick.selection, pick.line, best[1], best[2], round(best[0], 4))
                closing = _closing_games(record.game_id, closing_dir, record.closing_snapshot_time)
                if closing:
                    bet.clv_pct_consensus = find_closing_prices(pick, closing, books).clv_pct_consensus
                    bet.clv_pct_pinnacle = find_benchmark_price(pick, closing).clv_pct
                if record.home_score is not None and record.away_score is not None:
                    try:
                        bet.result = grade_pick(pick, record.home_score, record.away_score)
                        bet.pnl = calculate_pnl(pick.odds, 1.0, bet.result)
                    except GradingError:
                        pass
                bets.append(bet)
    return bets


def _screen_numbers(bets: list[ScreenBet]) -> dict:
    """The benchmark's headline numbers (all at 1 unit, so averages are plain averages)."""
    mean = lambda xs: statistics.mean(xs) if xs else None
    pin = [b.clv_pct_pinnacle for b in bets if b.clv_pct_pinnacle is not None]
    med = [b.clv_pct_consensus for b in bets if b.clv_pct_consensus is not None]
    graded = [b for b in bets if b.result]
    by_book: dict[str, int] = {}
    for b in bets:
        by_book[b.book] = by_book.get(b.book, 0) + 1
    record = (f"{sum(b.result == 'win' for b in graded)}-{sum(b.result == 'loss' for b in graded)}-"
              f"{sum(b.result == 'push' for b in graded)}, {sum(b.pnl or 0 for b in graded):+.2f}u")
    return {
        "count": len(bets),
        "books": ", ".join(f"{k} {v}" for k, v in sorted(by_book.items(), key=lambda kv: -kv[1])),
        "ev": _pct(mean([b.ev_at_pull for b in bets])),
        "pin": f"{_pct(mean(pin))} ({len(pin)} of {len(bets)})",
        "med": f"{_pct(mean(med))} ({len(med)} of {len(bets)})",
        "record": record + (f" ({len(bets) - len(graded)} not graded)" if len(graded) < len(bets) else ""),
    }


def _screen_empty(bets: Optional[list[ScreenBet]]) -> Optional[str]:
    if bets is None:
        return "No Tuesday line-path checkpoint for this week, so no benchmark."
    if not bets:
        return "No in-scope bet had a NY book beating Pinnacle's fair price at the Tuesday pull."
    return None


def screen_summary(bets: Optional[list[ScreenBet]]) -> list[str]:
    """A few lines on the benchmark's bets (all at 1 unit, so averages are plain averages)."""
    if (empty := _screen_empty(bets)) is not None:
        return [empty]
    n = _screen_numbers(bets)
    pin, med = n["pin"].replace(" (", " vs Pinnacle fair ("), n["med"].replace(" (", " vs median (")
    return [
        f"{n['count']} bet(s) where a NY book beat Pinnacle's fair price at the Tuesday pull "
        f"(best book each; {n['books']}).",
        f"Average EV at the pull: {n['ev']}. At the close: {pin}, {med}.",
        f"Record at 1 unit each: {n['record']}.",
    ]


def screen_stats(bets: Optional[list[ScreenBet]]) -> Optional[list[tuple[str, str]]]:
    """The benchmark as (name, value) pairs for the results email; None when there is nothing to show."""
    if _screen_empty(bets) is not None:
        return None
    n = _screen_numbers(bets)
    return [
        ("Bets", f"{n['count']} (best NY book each: {n['books']})"),
        ("EV at the pull", f"{n['ev']} vs Pinnacle fair"),
        ("CLV at the close", f"{n['pin']} vs Pinnacle fair"),
        ("", f"{n['med']} vs median"),
        ("Record (1u each)", n["record"]),
    ]


def email_sections(week: int, season: int, picks: list[Pick], config: dict, db_path: Path | None = None,
                   control_db: Path | None = None) -> list[EmailSection]:
    """The results email's line-path and benchmark sections for one arm's week."""
    if week < FIRST_WEEK.get(season, 0) or not picks:
        return []
    paths = get_path(db_path, [p.pick_id for p in picks])
    sections = []
    if paths:
        header, rows, average = path_cells(picks, paths)
        split_header, split_rows = split_cells(picks, paths)
        sections.append(EmailSection("Line path — CLV through the week", [
            "EV vs Pinnacle's fair price at each checkpoint.",
            EmailTable(header, rows, total=average, highlight="*",
                       subtitles=[short_matchup(p.away_team, p.home_team) for p in kickoff_order(picks)]),
            " ".join(PATH_EXPLANATION),
            EmailTable(split_header, split_rows, caption="Shopping edge vs. market movement"),
        ]))
    bets = screen_bets(week, season, config, control_db)
    stats = screen_stats(bets)
    sections.append(EmailSection("Analysis-free benchmark", [
        "Every in-scope bet where a NY book's price beat Pinnacle's fair price at the same line at the "
        "Tuesday pull (main lines; best book per side).",
        stats if stats is not None else _screen_empty(bets),
        "Same for both arms: a price-shopping baseline the analysis has to beat.",
    ]))
    return sections


# ---------------------------------------------------------------------------
# Hooks for the scheduled jobs (a failure here never stops the job)
# ---------------------------------------------------------------------------

def arm_db_paths() -> list[Path]:
    """Both arms' databases (the line path covers both arms' picks)."""
    from src.arms import ARMS
    return [arm.db_path for arm in ARMS.values()]


def checkpoint_before_run(client, config: dict, week: int, season: int, label: str,
                          now: datetime | None = None) -> str:
    """
    Take a pick-moment checkpoint (tue_pull, thu_pull) or the Sunday-noon one
    just before a job's own odds pull. Returns a message; never raises.
    """
    now = now or datetime.now(timezone.utc)
    if label == "sun_noon":
        due = checkpoint_time("sun_noon", week, season, config)
        if not due <= now <= due + LIVE_WINDOW:
            return "Line-path Sunday-noon checkpoint not taken live (too late); the results job will buy it."
    dbs = arm_db_paths()
    if label in ("sun_noon", "tue_pull"):        # before the runs: the games the scope rules predict
        games = lambda board: predicted_scope(board, config, week, now)
    else:                                         # follow-ups and re-runs: every game either arm analyzed
        games = analyzed_game_ids(week, season, dbs)
    try:
        from src.pass_outcomes import all_stand_ins   # (imported here: pass_outcomes imports this module)
        extra = all_stand_ins(week, season, config, dbs) if label not in ("sun_noon", "tue_pull") else []
    except Exception as e:
        logger.warning("Pass stand-ins not added to checkpoint %s (%s)", label, e)
        extra = []
    try:
        return take_live_checkpoint(client, config, week, season, label, dbs, now, extra=extra, games=games)
    except Exception as e:
        logger.warning("Line-path checkpoint %s not taken: %s", label, e)
        return f"Line-path checkpoint {label} not taken ({type(e).__name__}); the results job will buy it."


def followup_will_run(week: int, season: int) -> bool:
    """
    Has either arm deferred something this week whose Thursday follow-up
    hasn't run yet? (From Week 10, 2026 the Self-Improving arm's deferrals go
    to re-runs, which take their own checkpoints, so only the Control counts.)
    """
    from src.arms import ARMS
    from src.pick_logger import get_latest_session, has_session
    from src.self_improving.reruns import uses_reruns
    for name, arm in ARMS.items():
        if name != "control" and uses_reruns(week, season):      # the Self-Improving arm and the Option B test
            continue
        if (get_latest_session(SPORT, week, season, arm.picks_dir, stage="main")["deferrals"]
                and not has_session(SPORT, week, season, "followup", arm.picks_dir)):
            return True
    return False


def our_books_boards(week: int, season: int, config: dict, before: datetime,
                     db_paths: Iterable[Path | None] = (None,), directory: Path | None = None
                     ) -> list[tuple[str, datetime, list[dict]]]:
    """
    For a Self-Improving re-run: the week's checkpoints after the Tuesday pull
    and before `before`, with ONLY our books' prices (Pinnacle and anything
    else removed), as (name, when, games) in time order. The Sunday and
    Tuesday pulls are left out: the re-run has its own copies of those.
    """
    ours = {b for b in get_bookmakers(config) if b != BENCHMARK_BOOK}
    skip = {"sun_noon", "sun_9pm", "mon_9pm", "tue_pull"}
    boards = []
    for label, data in load_week_checkpoints(week, season, db_paths, directory).items():
        if label in skip or data["as_of"] >= before:
            continue
        games = [dict(g, bookmakers=[b for b in g.get("bookmakers", []) if b.get("key") in ours])
                 for g in data["games"]]
        boards.append((checkpoint_name(label), data["as_of"], games))
    return sorted(boards, key=lambda b: b[1])


def season_lines(picks: list[Pick], season: int, config: dict, db_path: Path | None = None) -> list[str]:
    """The season report's line-path section (markdown)."""
    picks = [p for p in picks if p.week >= FIRST_WEEK.get(season, 0)]
    paths = get_path(db_path, [p.pick_id for p in picks])
    if not picks or not paths:
        return ["No line-path data yet."]
    columns = [label for label, _ in CHECKPOINTS] + (["rerun"] if any(is_rerun_label(p.pull_timing) for p in picks) else [])
    lines = ["Average CLV at each checkpoint, weighted by units (each column covers the picks with data there; "
             "the pick's own moment is Tue, Thu f/u for follow-up picks, or Re-run for re-run picks).", "",
             "| | " + " | ".join(CHECKPOINT_NAMES.get(label, "Re-run") for label in columns) + " | Close |",
             "|---|" + "---|" * (len(columns) + 1)]
    for kind, name in (("pinnacle", "vs Pinnacle fair"), ("consensus", "vs median")):
        cells = []
        for label in columns + ["close"]:
            value, n = _weighted([(_at(p, paths.get(p.pick_id, {}), label, kind), p.unit_size) for p in picks])
            cells.append(f"{_pct(value)} ({n})" if n else "·")
        lines.append(f"| {name} | " + " | ".join(cells) + " |")
    lines += ["", "Shopping edge vs. market movement:", ""] + [f"- {line}" for line in split_lines(picks, paths)]
    bets = [b for week in sorted({p.week for p in picks})
            for b in (screen_bets(week, season, config) or [])]
    lines += ["", "Analysis-free benchmark (NY book beats Pinnacle's fair price at the Tuesday pull; "
              "same for both arms):", ""] + [f"- {line}" for line in screen_summary(bets if bets else None)]
    return lines


def export_rows(picks: list[Pick], db_path: Path | None = None) -> list[dict[str, Any]]:
    """One CSV row per pick and checkpoint (the close is in the picks CSV)."""
    by_id = {p.pick_id: p for p in picks}
    rows = []
    for pick_id, path in get_path(db_path, by_id).items():
        pick = by_id[pick_id]
        for label, row in sorted(path.items(), key=lambda kv: checkpoint_order(kv[0], kv[1].as_of)):
            rows.append({
                "pick_id": pick_id, "week": pick.week, "selection": pick.selection, "book": pick.bookmaker_key,
                "odds": pick.odds, "units": pick.unit_size, "checkpoint": label,
                "is_pick_moment": label == pick_moment(pick),
                "as_of": row.as_of.astimezone(EASTERN).strftime("%Y-%m-%d %H:%M ET"), "source": row.source,
                "price_at_book": row.price_at_book, "clv_pct_same_book": row.clv_pct_same_book,
                "consensus_price": row.consensus_price, "clv_pct_consensus": row.clv_pct_consensus,
                "books": row.books, "pinnacle_price": row.pinnacle_price, "pinnacle_other": row.pinnacle_other,
                "clv_pct_pinnacle": row.clv_pct_pinnacle, "note": row.note,
            })
    return sorted(rows, key=lambda r: (r["week"], r["pick_id"]))       # stable: each pick's rows stay in time order


EXPORT_COLUMNS = ["pick_id", "week", "selection", "book", "odds", "units", "checkpoint", "is_pick_moment", "as_of",
                  "source", "price_at_book", "clv_pct_same_book", "consensus_price", "clv_pct_consensus", "books",
                  "pinnacle_price", "pinnacle_other", "clv_pct_pinnacle", "note"]
