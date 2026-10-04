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
