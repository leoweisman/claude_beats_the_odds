# CFB Betting Analysis Agent — Project Specification

## Project Overview

This project builds a **paper-trading sports betting analysis system** for college football. The system uses Claude (via Claude Code) as the analytical engine to evaluate weekly CFB matchups, generate picks against real sportsbook odds, and track performance over time. **No real money is wagered.** All picks are logged with their odds at time of selection, and results are scored after games complete.

The goal is to test whether a frontier LLM can synthesize publicly available data — odds, statistics, injury reports, news, weather, situational factors — into actionable betting insights that outperform the market over a meaningful sample.

---

## System Architecture

### Supported Sports

The system is built primarily for college football but supports multiple sports for testing and future expansion.

| Sport | The-Odds-API Key | Use Case | Scope Filtering |
|-------|-----------------|----------|-----------------|
| CFB | `americanfootball_ncaaf` | Primary — full season analysis | Ranked teams / Power-4 |
| NCAAM | `basketball_ncaab` | Testing (March Madness) + future | All tournament games |
| NCAAW | `basketball_ncaaw` | Testing (March Madness) + future | All tournament games |

The `--sport` CLI flag controls which sport is active. All data models, logs, and queries include a `sport` field so data from different sports is never mixed. The game filter applies CFB-specific logic (ranked teams, Power-4 scope) only when the sport is `ncaaf`; for basketball sports, it defaults to showing all available games.

### High-Level Workflow

```
Thursday/Friday (Weekly Analysis Run)
├── 1. Pull current odds from The-Odds-API
├── 2. Filter games to scope (ranked teams + manual additions)
├── 3. High-level scan of all in-scope games
├── 4. Identify top prospects for deep analysis
├── 5. Deep dive into selected games (web research, stats, etc.)
├── 6. Generate picks with confidence-based unit sizing
├── 7. Log all picks, odds, reasoning, and timestamps
└── 8. Send email notification with picks summary

Saturday Night / Sunday (Post-Mortem Run)
├── 1. Pull game results
├── 2. Pull closing lines for CLV calculation
├── 3. Score all picks (W/L, units +/-)
├── 4. Calculate weekly and season-long P&L
└── 5. Update performance dashboard / logs
```

### Technology Stack

- **Language:** Python 3.11+
- **Odds Data:** The-Odds-API (https://the-odds-api.com)
- **Analysis Engine:** Claude via Claude Code (Path A — subscription-based, manually triggered)
- **Notifications:** Email (SMTP via Gmail app password)
- **Data Storage:** JSON files + SQLite database
- **Scheduling:** Manual trigger via CLI; optional cron job for post-mortem

### Directory Structure

```
cfb-betting-agent/
├── CLAUDE.md                    # Claude Code project instructions
├── PROJECT_SPEC.md              # This file
├── README.md                    # Setup and usage guide
├── requirements.txt             # Python dependencies
├── config/
│   ├── config.yaml              # API keys, notification settings, preferences
│   └── config.example.yaml      # Template (committed to repo, no secrets)
├── src/
│   ├── __init__.py
│   ├── odds_client.py           # The-Odds-API wrapper
│   ├── game_filter.py           # Scope filtering (ranked teams, manual overrides)
│   ├── data_models.py           # Pydantic models for games, picks, results
│   ├── pick_logger.py           # Logging picks to JSON + SQLite
│   ├── results_scorer.py        # Post-mortem scoring and CLV calculation
│   ├── notifier.py              # Email notification sender
│   └── analysis_prompts.py      # Prompt templates for Claude analysis phases
├── scripts/
│   ├── weekly_analysis.py       # Main entry point for weekly analysis run
│   ├── post_mortem.py           # Main entry point for post-game scoring
│   ├── manual_lookup.py         # Ad-hoc game lookup / deep dive
│   └── season_report.py         # Generate season-to-date performance summary
├── data/
│   ├── picks/                   # Weekly pick logs (JSON, one file per week)
│   ├── odds_snapshots/          # Raw odds data snapshots
│   ├── results/                 # Game results and scoring
│   └── cfb_agent.db             # SQLite database (primary data store)
└── tests/
    └── ...                      # Unit tests for core modules
```

---

## Module Specifications

### 1. Odds Client (`src/odds_client.py`)

**Purpose:** Fetch current odds from The-Odds-API.

**Key Functions:**
- `fetch_odds(sport, markets, bookmakers)` — Pull odds for all available games in the given sport
  - Markets: `spreads`, `totals`, `h2h` (moneylines)
  - Bookmakers to filter to: `fanduel`, `draftkings`, `betmgm`, `williamhill_us` (Caesars), `fanatics`
  - The API returns all bookmakers for the `us` region; the client must filter the response to only include the five configured bookmakers
  - The agent uses multi-book data to identify the best available line for each pick
- `fetch_closing_lines(game_ids)` — Pull odds again right before kickoff for CLV comparison
- `get_remaining_credits()` — Check API credit usage

**API Credit Management:**
- The-Odds-API charges credits per request based on the number of markets and regions
- Log credit usage per call
- Warn when credits are running low
- Target: stay within the $30/month tier (20,000 credits)

**Data Format:** Store raw API responses as JSON snapshots in `data/odds_snapshots/` with timestamps.

### 2. Game Filter (`src/game_filter.py`)

**Purpose:** Determine which games are in scope for analysis.

**Filtering Logic (in priority order):**
1. **Manual overrides:** Games explicitly requested by the user are always included
2. **Ranked teams:** Games involving at least one team in the current AP Top 25 or CFP Rankings
3. **Early season fallback (Weeks 0-3):** Expand to all Power-4 conference games, since early rankings are unreliable
4. **Conference championship week / bowl season:** Expand scope as appropriate

**Data Sources for Rankings:**
- The AP poll and CFP rankings are not available via The-Odds-API
- The agent (Claude) should web-search for current rankings during the analysis run
- Cache rankings locally per week to avoid redundant lookups

### 3. Data Models (`src/data_models.py`)

**Purpose:** Define structured data types using Pydantic.

**Core Models:**

```python
class Game:
    game_id: str                    # From The-Odds-API
    sport: str                      # "ncaaf", "ncaab", "ncaaw"
    week: int
    season: int
    home_team: str
    away_team: str
    commence_time: datetime
    odds_snapshot: dict             # Raw odds at time of analysis
    closing_odds: dict | None       # Odds at kickoff (filled in later)

class Pick:
    pick_id: str                    # UUID
    game_id: str
    sport: str                      # "ncaaf", "ncaab", "ncaaw"
    week: int
    season: int
    timestamp: datetime             # When the pick was made
    pull_timing: str                # "standard" or "early_pull" 
    bet_type: str                   # "spread", "total", "moneyline"
    selection: str                  # e.g., "Illinois -3.5", "Over 47.5", "TCU ML"
    odds: int                       # American odds at time of pick (e.g., -110)
    unit_size: float                # 0.25, 0.5, 1.0, 1.5, or 2.0
    confidence: str                 # "low", "medium", "high", "very_high"
    reasoning: str                  # Full text reasoning from Claude
    key_factors: list[str]          # Bullet-point summary of key factors
    data_sources: list[str]         # URLs / sources consulted
    closing_odds: int | None        # Filled in post-mortem
    result: str | None              # "win", "loss", "push" — filled in post-mortem
    pnl_units: float | None         # Profit/loss in units — filled in post-mortem

class WeeklyReport:
    week: int
    season: int
    total_picks: int
    record: str                     # e.g., "5-3-0"
    weekly_pnl: float               # Units
    season_pnl: float               # Cumulative units
    avg_clv: float                  # Average closing line value
    picks: list[Pick]
```

### 4. Pick Logger (`src/pick_logger.py`)

**Purpose:** Persist all picks and analysis data.

**Dual Storage:**
- **JSON files:** One file per week in `data/picks/week_{N}_{season}.json` — human-readable, easy to inspect
- **SQLite database:** `data/cfb_agent.db` — queryable, used for performance analysis

**Logging Requirements:**
- Every pick must include: timestamp, odds at time of pick, unit size, full reasoning text, key factors list, data sources consulted
- Log the pull timing (standard Thursday/Friday vs. early manual pull)
- Log the model version used (e.g., "claude-opus-4-6")
- Never overwrite — append only

### 5. Results Scorer (`src/results_scorer.py`)

**Purpose:** Score picks after games complete, calculate P&L and CLV.

**Key Functions:**
- `fetch_game_results(week)` — Get final scores (can use The-Odds-API scores endpoint or web search)
- `score_picks(week)` — Determine W/L/push for each pick
- `calculate_pnl(pick)` — Convert odds + unit size + result into unit profit/loss
  - Standard juice calculation: a $100 bet at -110 wins $90.91, loses $100
  - Scale by unit size
- `calculate_clv(pick)` — Compare odds at time of pick vs. closing line
- `generate_weekly_summary(week)` — Produce weekly report
- `generate_season_summary()` — Produce season-to-date report

**P&L Calculation Rules:**
- Win at negative odds (e.g., -110): profit = unit_size × (100 / abs(odds))
- Win at positive odds (e.g., +150): profit = unit_size × (odds / 100)
- Loss: loss = -1 × unit_size
- Push: pnl = 0

### 6. Notifier (`src/notifier.py`)

**Purpose:** Send weekly picks summary via email after all picks have been made.

**Email Contents:**
- Subject: "CFB Agent Picks — Week {N}, {Season}"
- Body:
  - Number of games scanned, number of picks made
  - For each pick: game, bet type, selection, odds, unit size, confidence level
  - Brief reasoning summary (2-3 sentences per pick, not the full analysis)
  - Key data points that drove each pick
  - Season-to-date record and P&L (after Week 1)
- Format: Clean plain text or simple HTML — must be readable on mobile

**Configuration:**
- Gmail SMTP with app password (stored in config.yaml, not committed)
- Recipient email address(es) in config

### 7. Analysis Prompts (`src/analysis_prompts.py`)

**Purpose:** Store and manage the prompt templates used when Claude analyzes games.

**This module contains prompt text only — it does NOT make API calls.** These prompts are used by the human operator when interacting with Claude Code during the weekly analysis run.

**Two-Phase Analysis:**

**Phase 1 — High-Level Scan:**
The operator provides Claude with the week's odds data and ranking info, and asks Claude to scan all in-scope games and identify the top prospects. The prompt should instruct Claude to:
- Review the odds for all in-scope games
- Flag games where the line looks off based on available information
- Consider recent performance trends, key injuries, and situational factors
- Identify 3-8 games worthy of deep analysis
- Briefly explain why each flagged game is interesting

**Phase 2 — Deep Dive:**
For each flagged game, the operator asks Claude to conduct thorough research. The prompt should instruct Claude to:
- Search for recent team performance, ATS records, and trends
- Check injury reports and their impact
- Analyze scheme/matchup dynamics
- Consider situational factors: home/away, rivalry, travel, time zone changes, weather forecast, bye weeks, look-ahead spots, letdown spots
- Review the odds relative to the team's actual probability of covering / hitting the total
- Make a pick (or explicitly pass if no edge is found)
- Assign a confidence level and unit size
- Document all sources consulted

---

## CLI Interface

### Weekly Analysis Run

```bash
# Standard Thursday/Friday run (CFB, default)
python scripts/weekly_analysis.py --week 5 --season 2026

# Specify sport explicitly
python scripts/weekly_analysis.py --week 5 --season 2026 --sport ncaab

# Early pull (logged as non-standard timing)
python scripts/weekly_analysis.py --week 5 --season 2026 --early-pull

# Skip notification
python scripts/weekly_analysis.py --week 5 --season 2026 --no-notify
```

**What this script does:**
1. Pulls odds from The-Odds-API and saves snapshot
2. Outputs a formatted summary of in-scope games with current odds
3. Prints the Phase 1 prompt for the operator to use with Claude Code
4. After Claude's Phase 1 analysis, the operator runs Phase 2 prompts for selected games
5. The operator inputs Claude's picks into the system (or the script parses Claude's structured output)
6. Picks are logged to JSON + SQLite
7. Notification is sent

### Manual Game Lookup

```bash
# Deep dive a specific game regardless of ranking filters
python scripts/manual_lookup.py "Memphis" "Tulane" --week 5 --season 2026

# Look up an NCAAM tournament game
python scripts/manual_lookup.py "St. Johns" "Duke" --sport ncaab --week 0 --season 2026

# Just pull odds for a specific game
python scripts/manual_lookup.py "Memphis" "Tulane" --odds-only
```

### Post-Mortem

```bash
# Score all picks for a completed week
python scripts/post_mortem.py --week 5 --season 2026

# Also fetch closing lines for CLV
python scripts/post_mortem.py --week 5 --season 2026 --with-clv
```

### Season Report

```bash
# Full season-to-date summary
python scripts/season_report.py --season 2026

# Output as markdown file
python scripts/season_report.py --season 2026 --output report.md
```

---

## Configuration

### `config/config.example.yaml`

```yaml
# Copy this to config.yaml and fill in your values
# DO NOT commit config.yaml to version control

odds_api:
  api_key: "YOUR_API_KEY_HERE"
  base_url: "https://api.the-odds-api.com/v4"
  sports:
    ncaaf: "americanfootball_ncaaf"
    ncaab: "basketball_ncaab"
    ncaaw: "basketball_ncaaw"    # Verify this key exists — may need adjustment
  default_sport: "ncaaf"
  markets:
    - "spreads"
    - "totals"
    - "h2h"
  bookmakers:
    - "fanduel"
    - "draftkings"
    - "betmgm"
    - "williamhill_us"   # This is the API key for Caesars Sportsbook
    - "fanatics"
  # NOTE: williamhill_us (Caesars) and fanatics require a paid The-Odds-API subscription.
  # They are NOT available on the free tier. The $30/month tier includes them.
  bookmaker_regions: "us"   # Required API parameter — "us" covers all five books above
  odds_format: "american"

analysis:
  default_scan_scope: "ranked"  # "ranked", "power4", "all"
  early_season_expanded_scope: true  # Use power4 scope for weeks 0-3
  max_deep_dives: 8
  min_deep_dives: 3

betting:
  unit_sizes:
    low: 0.25
    medium: 0.5
    high: 1.0
    very_high: 1.5
    max: 2.0
  max_unit_size: 2.0
  default_juice: -110

notifications:
  email:
    enabled: true
    smtp_server: "smtp.gmail.com"
    smtp_port: 587
    sender_email: "your.email@gmail.com"
    sender_password: "YOUR_APP_PASSWORD"  # Gmail app password
    recipient_emails:
      - "your.email@gmail.com"

logging:
  log_model_version: true
  log_full_reasoning: true
  log_data_sources: true

season:
  year: 2026
  week_0_start: "2026-08-29"  # Approximate — update when schedule is published
```

---

## Bet Types and Sizing

### Supported Bet Types

| Bet Type | Example | Description |
|----------|---------|-------------|
| Spread | Illinois -3.5 (-110) | Team must win by more than the spread |
| Total (Over/Under) | Over 47.5 (-110) | Combined score over/under the number |
| Moneyline | TCU +150 | Team to win outright |
| Team Total | Illinois Over 27.5 (-110) | Single team's score over/under (future addition) |

### Unit Sizing Guidelines

The agent assigns unit sizes based on confidence:

| Confidence | Unit Size | When to Use |
|------------|-----------|-------------|
| Low | 0.25u | Slight lean, minimal edge perceived |
| Medium | 0.5u | Reasonable edge, some uncertainty |
| High | 1.0u | Strong conviction backed by multiple factors |
| Very High | 1.5u | Significant edge with strong data support |
| Max | 2.0u | Rare — exceptional edge with high confidence |

**Rules:**
- Max 2.0 units per pick (hard cap)
- There is no weekly limit on total units or on the number of high-confidence picks.
  Each game is judged on its own. Total units and the count of Very High / Max picks
  are reported in the picks email and the season report for information only.

---

## Analyzed Games and Categories (built, October 2026)

Every deep-dived game — pick or pass — gets one row in the `games_analyzed` table with its context at the time of analysis: AP/CFP rank of each team, SP+ ratings and implied spread, conference and tier (Power 4 / Group of 5 / FCS) and neutral site from ESPN, the median market spread/total/moneylines, the deep dive's own fair line (spread, total, win probability), its decision per bet type, the scan label, and the deep-dive prompt version. The results job adds the closing numbers and final score.

Picks are labelled by category (favorite/underdog, home/road/neutral, spread size, game total, price band, confidence, scan flag, ranked matchup, tier, conference game, kickoff slot, and edges vs. SP+ and the fair line). The weekly results email shows CLV % per pick and the unit-weighted week; the season report breaks CLV % down by every category, compares fair lines with the market and the close, and lists outliers. Two CSVs (picks, games) are rewritten after every run for ad-hoc analysis.

## Two-Arm Experiment: Control vs. Self-Improving (built, October 2026)

From Week 6, 2026, two weekly processes analyze the same in-scope games, each with its own database, pick log, emails, schedules, reviews and reports:

- **Control:** the original method and prompt, frozen for the season as the baseline (`tests/test_control_freeze.py` guards it).
- **Self-Improving:** no scan; each deep dive gets the line movement since a Sunday-noon odds pull (taken before the AP poll), a CollegeFootballData.com data pack (ratings, opponent-adjusted and FBS-only efficiency with FBS ranks, drives, pace, game log against the close, QB log, key players, kicking, weather), a read-only CFBD lookup tool (15 lookups per deep dive), and lessons and case cards from reviews: the operator-approved Week 5 seed plus reviews of its own earlier picks only. From prompt `si-deep-dive-b8a98059` (Oct 5, 2026) it sizes picks with an expected-value ladder: 1–4% EV is a 0.25u lean, 4–7% 0.5u, 7–11% 1u, 11–15% 1.5u, above 15% 2u, under 1% a pass; each pick records its estimated win chance. Its prompt (approved by the operator) adds six fixed steps — read the market, team-quality baseline, adjustments sized in points and checked for "already priced", fair line, then price and book shopping, then a pattern check against the lessons — and asks for a market read on every game and a pattern check on every pick.

Grading, CLV and the reviewer are identical for both arms. They are compared mainly on CLV %, game by game, with `scripts/compare_arms.py`. Schedules: Sunday 12:00 PM opening line; Tuesday 11 PM runs (both arms at once); Thursday 9 PM follow-ups (8 PM before Week 9, 2026); results Sunday 2:00/2:15 AM and Monday 2:00/2:15 AM; reviews Sunday and Monday 10:00/10:15 AM; Self-Improving lessons rebuilt Monday 12:00 PM. A full-scale rehearsal (Oct 5, 2026: 19 games, 2 picks, 2 deferrals, 53 passes) showed the arm is very selective.

## Closing Line Value (CLV) Tracking

CLV measures whether the agent is getting better numbers than the market's final assessment.

**Process (built, October 2026):**
1. Record the line, price, and book at the time of the pick
2. After kickoff, the results job reads the closing odds from The-Odds-API's historical data (the last snapshot before kickoff)
3. **CLV % (the main number, same for every bet type):** the pick's price compared with the closing price for the same bet at the same line, with no adjustment for the bookmaker's margin: pick's decimal odds ÷ closing decimal odds − 1. Where some book closed on a different number, the closing price at the pick's line comes from that game's closing alternate lines (one extra historical call per game). Recorded at the pick's book and as the median across the configured books; averages are weighted by units
4. **Line move (detail):** the points the line moved in the pick's favour (spreads/totals), or the change in implied probability (moneylines)

**Example:**
- Agent picks Illinois -3.5 at -110 on Thursday
- Line closes at Illinois -5.0 (-110); Illinois -3.5 is then an alternate line priced -145
- Line move: +1.5 points. CLV %: 1.909 ÷ 1.690 − 1 = +13.0%

Alternate lines carry a bigger margin than main lines, so CLV % flatters picks whose line moved a little.

**Why this matters:** Consistently beating the closing line is the single best predictor of long-term profitability, more reliable than short-term win/loss records. Even in a small sample season, CLV data is meaningful.

---

## Proposed future updates (parked)

Ideas discussed and deliberately put off. Kept here so they can be reviewed when wanted; not to be raised unprompted.

- **Free Thursday line check on Tuesday's passes** (proposed 2026-10-04). Every analyzed game has a fair line on record, so on Thursday compare current lines with Tuesday's fair lines (no new deep dives) and flag, or briefly re-examine, games where the market has moved past the fair line by a set margin — passes that may have turned into value. Shelved to let the Tuesday/Thursday change settle first.
- **Re-evaluate deferrals after a few weeks of data** (2026-10-04). Concern: news a deferral waits for may already be priced in by Thursday. Compare CLV and ROI of Thursday follow-up picks with main-run picks (season report "Run" category) before changing anything.
- **Deep dives of every FBS game each week** (2026-10-04). Outside current scope: Claude usage, API credits, and doubt about the value of analysis on lower-tier FBS games. Would also bring midweek (Tuesday/Wednesday MAC) games into a separate window.
- **Fewer closing-line calls** (2026-10-04). Treat kickoff times a few minutes apart as one historical call (the data is snapshotted every 5 minutes, so nothing is lost); would trim the ~150-200 extra credits a week spent on passed games' closing lines.
- ~~**Review the deep-dive analysis logic** (2026-10-04).~~ Taken up as the Self-Improving arm (2026-10-04/05); the Control stays unchanged for comparability.
- **Improvements to the Self-Improving arm, proposed 2026-10-05** (to weigh after a few weeks of Week 6+ data; each prompt or reviewer change gets a new version tag):
  - *Score every game, not only picks:* did the market move from Tuesday toward our fair line by kickoff? About 19 data points a week per arm instead of a few picks; a headline number in the comparison report. Uses data already recorded (fair and closing lines for every analyzed game).
  - *Learn from passes too:* review passes where the market later moved strongly toward our fair line, so lessons include missed value, not only mistakes (counters the cautionary bias behind the low pick rate).
  - *An explicit betting threshold* (estimated probability vs. break-even with a set minimum edge per unit size) instead of "pass if your estimate could move by as much as your edge".
  - *A computed baseline number* from CFBD data (adjusted efficiency to points, plus pace for totals) so the fair line starts from the same reproducible number and the agent focuses on adjustments; reduces run-to-run noise.
  - *Timing:* test how decisions would have scored against Sunday-noon prices (openers are softer; by Tuesday most moves have happened).
  - *Consensus on close calls:* run near-threshold games two or three times and bet only when the runs agree (costs usage).
- **Alternate lines at the numbers other books post as their main line** (proposed 2026-10-07; **the operator asked for this to be raised again in the first conversation after the Week 6 after-action reviews are done**, to decide if, when and how; target Week 7 or 8). When books disagree on a spread or total (e.g. split between O/U 50 and 50.5), pull each book's alternate-line prices at those numbers only — never numbers no book posts as its main line (no 49.5 or 51 in that example) — so a deep dive can compare, say, 50.5 at Novig with 50 elsewhere. Decisions so far:
  - *Both arms* (Control and Self-Improving): it changes the prices available, not the analysis — the same reasoning as adding books.
  - *Pre-pulled, not a tool:* the numbers are known before the deep dive starts, so every deep dive sees the same complete table, saved with the odds snapshot; no agent calls, no extra turns, and the Control keeps the same tools.
  - *Cost:* live alternate lines are about 1 credit per market per game with the books named (roughly 40 credits a week).
  - To build: rows in the odds table clearly labeled as alternate lines with a note that they usually carry more vig; both sides at each number; the same price screen and Kalshi fee as main lines; the pick checker must accept alternate-line prices (CLV and grading already handle them); a version tag on the odds table so weeks before and after can be told apart.
  - To check first (about 2 credits): which of our books post live alternate lines at all — Caesars had none in the historical data, and if Novig has none much of the benefit goes. Kalshi's off-market main lines (e.g. +13.5 when others are +12.5) would trigger extra pulls under this rule; that's intended.
- **Self-Improving: check each team's most recent official availability report on Tuesday** (proposed 2026-10-22). Week 8's deep dives never opened a conference report page; they got availability from news and beat reporters. One prompt sentence would ask the analyst to check each team's latest official report (its final report before its last conference game) as a baseline. **The operator's condition: add it only if there is evidence that deep dives used incomplete or incorrect availability data** — e.g. a review verdict of missed_information or news_after_pick traced to a status the previous official report already showed, or a write-up that treats a player as available whom that report listed as out. Check after Week 9 whether the new availability-schedule section (data pack section 9) changed how they research it.
- **Deferrals choose their own re-run time** (proposed by the operator 2026-10-27; **the operator asked for this to be raised in the first session after 12:00 PM ET on Thursday Oct 29, 2026**). Instead of every deferred bet re-running at the fixed Thursday 9 PM follow-up, a deferral would also name when the deciding information is released (a specific availability report or weather forecast; the analyst may search the web to find out) and choose its own re-run date and time: late enough that the information is out, early enough not to fall behind sharp money waiting for the same news. Needs: a new field in the DEFER block (e.g. RERUN_AT with the release it waits for), validation (after the pick moment, before kickoff, with limits), a scheduler that runs follow-ups at those times instead of one fixed job, line-path checkpoints at each re-run, and both arms or the Self-Improving arm only to be decided (the Control's deferral rules are frozen). Related: "Re-evaluate deferrals after a few weeks of data" above.

## Development Phases

### Phase 1 — Core Infrastructure (Build First)
- [ ] Project scaffolding and config management
- [ ] The-Odds-API client with credit tracking
- [ ] Data models (Pydantic)
- [ ] Pick logger (JSON + SQLite)
- [ ] Basic CLI for weekly_analysis.py and manual_lookup.py
- [ ] P&L calculation logic

### Phase 2 — Analysis Pipeline
- [ ] Game filter with ranking awareness
- [ ] Analysis prompt templates (Phase 1 scan + Phase 2 deep dive)
- [ ] Structured output parsing from Claude's analysis
- [ ] Integration: odds pull → filter → prompt generation → pick logging

### Phase 3 — Notifications and Post-Mortem
- [ ] Email notification system
- [ ] Post-mortem scoring (results + CLV)
- [ ] Weekly and season summary reports

### Phase 4 — Polish and Iteration
- [ ] Performance dashboards / visualizations
- [ ] Season-over-season comparison (future seasons)
- [ ] Additional sports (future)

---

## Important Notes

1. **No real money is wagered.** This is a research project to evaluate LLM predictive capabilities.
2. **The analysis engine is Claude via Claude Code (Path A).** The weekly analysis is manually triggered by the operator, who runs Claude Code and uses the generated prompts to get Claude's analysis. This is NOT an autonomous API-calling agent — it requires human involvement each week.
3. **API credit conservation matters.** The-Odds-API credits are limited. The system should be efficient about when and how it pulls odds data.
4. **Logging is critical.** Every pick, every odds snapshot, every piece of reasoning must be logged. This data is the entire point of the project.
5. **This is a multi-season project.** Build for extensibility. The 2026 season is a pilot — the infrastructure should support adding new sports, new bet types, and new data sources over time.
