"""
Pydantic data models for the CFB Betting Analysis Agent.

Defines structured types for games, picks, and weekly reports.
All models include a 'sport' field to support multi-sport analysis.
"""

import uuid
from datetime import datetime, timezone
from typing import Optional

from pydantic import BaseModel, Field


class Game(BaseModel):
    """A single game with odds data from The-Odds-API."""

    game_id: str = Field(description="Unique game ID from The-Odds-API")
    sport: str = Field(description="Sport key: 'ncaaf', 'ncaab', or 'ncaaw'")
    week: int = Field(description="Week number (0 for bowl/tournament games)")
    season: int = Field(description="Season year (e.g., 2026)")
    home_team: str = Field(description="Home team name")
    away_team: str = Field(description="Away team name")
    commence_time: datetime = Field(description="Game start time (UTC)")
    odds_snapshot: dict = Field(
        default_factory=dict,
        description="Raw odds data at time of analysis, keyed by bookmaker",
    )
    closing_odds: Optional[dict] = Field(
        default=None,
        description="Odds at kickoff — filled in during post-mortem",
    )


class Pick(BaseModel):
    """A single betting pick with full reasoning and metadata."""

    pick_id: str = Field(
        default_factory=lambda: str(uuid.uuid4()),
        description="Unique pick ID (UUID)",
    )
    game_id: str = Field(description="References Game.game_id")
    sport: str = Field(description="Sport key: 'ncaaf', 'ncaab', or 'ncaaw'")
    week: int = Field(description="Week number")
    season: int = Field(description="Season year")
    home_team: str = Field(description="Home team name")
    away_team: str = Field(description="Away team name")
    commence_time: Optional[datetime] = Field(
        default=None,
        description="Scheduled kickoff/tip-off (UTC) from The-Odds-API",
    )
    timestamp: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        description="When the pick was made (UTC)",
    )
    pull_timing: str = Field(
        default="standard",
        description="Where the pick came from: 'standard' (weekly run), 'early_pull', or 'on_demand'",
    )
    bet_type: str = Field(description="'spread', 'total', or 'moneyline'")
    selection: str = Field(
        description="Human-readable selection, e.g. 'Illinois -3.5', 'Over 47.5', 'TCU ML'"
    )
    selection_side: Optional[str] = Field(
        default=None,
        description="Which side was picked: 'home', 'away', 'over', or 'under'",
    )
    line: Optional[float] = Field(
        default=None,
        description="The number picked: spread points (e.g. -3.5) or the total (e.g. 47.5). None for moneylines",
    )
    odds: int = Field(description="American odds at time of pick (e.g., -110, +150)")
    paid_odds: Optional[int] = Field(
        default=None, exclude=True,
        description="Never stored: the after-fee price of a Novig pick logged at its quoted price (Dec 1-15, "
                    "2026), set when picks are read; P/L and CLV use it (src/exchange_fees.py)",
    )
    bookmaker: str = Field(
        default="",
        description="Which bookmaker the odds came from (display name, e.g. 'FanDuel')",
    )
    bookmaker_key: str = Field(
        default="",
        description="The-Odds-API key for the bookmaker (e.g. 'fanduel', 'williamhill_us')",
    )
    unit_size: float = Field(description="Bet size in units (0.25 to 2.0)")
    confidence: str = Field(
        description="Confidence level: 'low', 'medium', 'high', 'very_high', or 'max'"
    )
    reasoning: str = Field(description="Full text reasoning from Claude")
    key_factors: list[str] = Field(
        default_factory=list,
        description="Bullet-point summary of key factors",
    )
    data_sources: list[str] = Field(
        default_factory=list,
        description="URLs / sources consulted during analysis",
    )
    scan_flagged: Optional[bool] = Field(
        default=None,
        description=(
            "Did the weekly scan flag this game as worth a look? True/False for the "
            "automated weekly job; None when there was no scan (e.g. an on-demand run). "
            "A label only — every in-scope game gets a deep dive either way"
        ),
    )
    model_version: str = Field(
        default="unknown",
        description="Claude model version used for analysis (recorded from the actual run)",
    )
    effort_level: Optional[str] = Field(
        default=None,
        description="Claude effort level of the deep dive (e.g. 'xhigh'; 'default' = Claude Code's own default)",
    )
    claude_code_version: Optional[str] = Field(
        default=None, description="Claude Code version that ran the deep dive",
    )
    play_to_odds: Optional[int] = Field(
        default=None,
        description=(
            "The worst price the analysis would still take this bet at, at the same line "
            "(e.g. -117 when the pick was made at -110). None if the analysis didn't say"
        ),
    )
    # --- Closing line, same book as the pick — filled in post-mortem ---
    closing_line: Optional[float] = Field(
        default=None,
        description="Closing spread/total at the pick's bookmaker (None for moneylines)",
    )
    closing_odds: Optional[int] = Field(
        default=None,
        description="Closing price at the pick's bookmaker for the side picked",
    )
    clv_same_book: Optional[float] = Field(
        default=None,
        description="CLV vs. the closing line at the pick's bookmaker. Blank if that book had no closing line",
    )
    # --- Consensus closing line (median across all configured books) ---
    consensus_closing_line: Optional[float] = Field(
        default=None,
        description="Median closing spread/total across the configured bookmakers",
    )
    consensus_closing_odds: Optional[float] = Field(
        default=None,
        description="Median closing price across the configured bookmakers for the side picked",
    )
    clv_consensus: Optional[float] = Field(
        default=None,
        description="CLV vs. the median closing line across the configured bookmakers",
    )
    closing_snapshot_time: Optional[datetime] = Field(
        default=None,
        description="Timestamp of the historical odds snapshot the closing lines came from",
    )
    # --- CLV %: the pick's price vs. the closing price at the pick's own line ---
    closing_price_at_line: Optional[int] = Field(
        default=None,
        description="Closing price at the pick's bookmaker for the exact bet (same side and line)",
    )
    clv_pct_same_book: Optional[float] = Field(
        default=None,
        description="Pick's decimal odds / closing_price_at_line's decimal odds - 1 (0.05 = +5%)",
    )
    consensus_price_at_line: Optional[float] = Field(
        default=None,
        description="Median closing price for the exact bet across the configured bookmakers",
    )
    clv_pct_consensus: Optional[float] = Field(
        default=None,
        description="CLV % vs. consensus_price_at_line (0.05 = +5%)",
    )
    clv_pct_books: Optional[int] = Field(
        default=None,
        description="How many bookmakers had a closing price for the exact bet",
    )
    clv_pct_checked_at: Optional[datetime] = Field(
        default=None,
        description="When CLV % was worked out (None = not yet; the results job will try)",
    )
    # --- Pinnacle: a closing benchmark only (never a pick book, never shown to a deep dive) ---
    pinnacle_price_at_line: Optional[int] = Field(
        default=None, description="Pinnacle's closing price for the exact bet (same side and line)",
    )
    pinnacle_other_price: Optional[int] = Field(
        default=None, description="Pinnacle's closing price for the other side at the same line",
    )
    pinnacle_fair_probability: Optional[float] = Field(
        default=None, description="Pinnacle's closing win chance for the pick with its margin removed",
    )
    clv_pct_pinnacle: Optional[float] = Field(
        default=None,
        description="Pick's decimal odds × pinnacle_fair_probability − 1: estimated EV vs. a fair price (0 = break-even)",
    )
    clv_pct_pinnacle_plain: Optional[float] = Field(
        default=None, description="CLV % vs. Pinnacle's closing price as posted (margin left in)",
    )
    pinnacle_checked_at: Optional[datetime] = Field(
        default=None, description="When the Pinnacle comparison was worked out (blank values then mean NM)",
    )
    # --- Result — filled in post-mortem ---
    home_score: Optional[int] = Field(default=None, description="Final home team score")
    away_score: Optional[int] = Field(default=None, description="Final away team score")
    graded_at: Optional[datetime] = Field(
        default=None, description="When the pick was graded (UTC)"
    )
    result: Optional[str] = Field(
        default=None,
        description="'win', 'loss', or 'push' — filled in post-mortem",
    )
    pnl_units: Optional[float] = Field(
        default=None,
        description="Profit/loss in units — filled in post-mortem",
    )


class WeeklyReport(BaseModel):
    """Summary of a week's picks and performance."""

    week: int
    season: int
    sport: str = Field(default="ncaaf", description="Sport key")
    total_picks: int = Field(default=0)
    record: str = Field(
        default="0-0-0",
        description="W-L-P record string, e.g. '5-3-0'",
    )
    weekly_pnl: float = Field(default=0.0, description="Profit/loss in units this week")
    season_pnl: float = Field(
        default=0.0, description="Cumulative season profit/loss in units"
    )
    avg_clv: Optional[float] = Field(
        default=None,
        description="Average closing line value for the week",
    )
    picks: list[Pick] = Field(default_factory=list)


class AnalyzedGame(BaseModel):
    """
    One game that got a deep dive, with its context at the time of analysis.

    One row per game per analysis run (weekly or on-demand), whether or not
    it produced a pick — passes are data too. Picks link to it by game_id
    and pull_timing. The context fields are recorded when the game is
    analyzed and never changed; the closing and result fields are filled
    in later by the results job.
    """

    game_id: str = Field(description="Game ID from The-Odds-API")
    sport: str = Field(description="Sport key, e.g. 'ncaaf'")
    season: int
    week: int
    pull_timing: str = Field(default="standard", description="'standard' (weekly job), 'followup' (Thursday look at deferrals), or 'on_demand'")
    home_team: str
    away_team: str
    commence_time: Optional[datetime] = None
    analyzed_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    model_version: str = Field(default="unknown", description="Claude model that ran the deep dive")
    prompt_version: str = Field(default="", description="Which version of the deep-dive prompt was used")
    effort_level: str = Field(default="", description="Claude effort level of the deep dive ('default' = Claude Code's own)")
    claude_code_version: str = Field(default="", description="Claude Code version that ran the deep dive")

    # --- Rankings when analyzed ---
    poll: str = Field(default="", description="'AP' or 'CFP' — the poll in use when analyzed")
    poll_date: str = Field(default="", description="The poll's date, as ESPN gives it")
    home_rank: Optional[int] = Field(default=None, description="Blank if unranked")
    away_rank: Optional[int] = None

    # --- Power ratings (SP+) when analyzed ---
    ratings_date: Optional[datetime] = Field(default=None, description="When the SP+ page was last updated")
    home_sp_rating: Optional[float] = None
    away_sp_rating: Optional[float] = None
    home_sp_rank: Optional[int] = None
    away_sp_rank: Optional[int] = None
    sp_implied_home_spread: Optional[float] = Field(
        default=None, description="Home team's spread implied by SP+ (as shown to the deep dive)"
    )

    # --- Teams and venue (ESPN) ---
    home_conference: str = ""
    away_conference: str = ""
    home_tier: str = Field(default="", description="'Power 4', 'Group of 5', or 'FCS'")
    away_tier: str = ""
    conference_game: Optional[bool] = None
    neutral_site: Optional[bool] = None

    # --- Market when analyzed (median across the configured books) ---
    market_snapshot_time: Optional[datetime] = None
    market_home_spread: Optional[float] = None
    market_total: Optional[float] = None
    market_home_ml: Optional[float] = None
    market_away_ml: Optional[float] = None

    # --- The deep dive's own fair line (blank for games analyzed before it existed) ---
    fair_home_spread: Optional[float] = None
    fair_total: Optional[float] = None
    fair_home_win_pct: Optional[float] = Field(default=None, description="0-100")

    # --- What the deep dive decided ---
    scan_flagged: Optional[bool] = None
    spread_decision: str = Field(default="", description="'pick: <selection>', 'pass', 'defer', or '' if not stated")
    total_decision: str = ""
    moneyline_decision: str = ""

    # --- Filled in by the results job ---
    closing_snapshot_time: Optional[datetime] = None
    closing_home_spread: Optional[float] = None
    closing_total: Optional[float] = None
    closing_home_ml: Optional[float] = None
    closing_away_ml: Optional[float] = None
    home_score: Optional[int] = None
    away_score: Optional[int] = None


class PickReview(BaseModel):
    """
    An after-action review of one graded pick (written Sunday).

    Reviews are for the operator's own study across the season. They are
    never shown to the deep dives that make future picks.
    """

    pick_id: str
    sport: str
    season: int
    week: int
    result: str = Field(description="'win', 'loss' or 'push' at the time of the review")
    verdict: str = Field(description="variance, bad_beat, lucky_break, news_after_pick, missed_information, "
                                     "misjudged, poor_number — or 'unclear' if no valid review could be had")
    confidence: str = Field(default="", description="low, medium or high")
    key_evidence: list[str] = Field(default_factory=list)
    would_have_changed: str = ""
    pre_pick_sources: str = ""
    summary: str = ""
    # How surprising the result was against the fair line (or the closing line)
    surprise_basis: str = ""
    surprise_expected: Optional[float] = None
    surprise_actual: Optional[float] = None
    surprise_sd: Optional[float] = Field(default=None, description="+ = better for the pick than expected")
    clv_pct_consensus: Optional[float] = Field(default=None, description="The pick's CLV % when reviewed")
    flags: list[str] = Field(default_factory=list, description="Rule problems with the review, if any")
    cfbd_game_id: Optional[int] = None
    model_version: str = "unknown"
    effort_level: str = ""
    claude_code_version: str = ""
    prompt_version: str = ""
    research_calls: int = 0
    reviewed_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
