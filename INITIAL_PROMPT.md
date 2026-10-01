# Initial Claude Code Prompt

Copy and paste the following prompt into Claude Code after navigating to the project directory. Claude Code will automatically read CLAUDE.md for context.

---

## Prompt

Read PROJECT_SPEC.md thoroughly before doing anything. This is the full specification for the project we're building.

**IMPORTANT — Git discipline throughout this build:**
- Initialize a git repo first, before writing any code.
- Make a commit after each major step below is complete and working (e.g., "feat: add data models", "feat: add odds client with credit tracking").
- Write clear, descriptive commit messages.
- If something breaks, we will use git to revert. This is our safety net.
- Do NOT make one giant commit at the end. Commit incrementally so we can roll back to any working state.

Then, build Phase 1 of the project — the core infrastructure. Specifically:

1. **Set up the project scaffolding:**
   - Initialize git repo with an initial commit
   - Create the full directory structure as specified in PROJECT_SPEC.md
   - Create requirements.txt with all needed dependencies
   - Create config/config.example.yaml from the spec
   - Create a proper .gitignore (make sure config/config.yaml, data/, *.db, __pycache__/, .env are all ignored)
   - Create .gitkeep files in data subdirectories
   - Commit: "chore: project scaffolding"

2. **Build the data models** (`src/data_models.py`):
   - Implement the Game, Pick, and WeeklyReport Pydantic models as specified
   - Include all fields with proper types and defaults
   - The `sport` field must be included on Game and Pick models — this system supports multiple sports (see the sports configuration in PROJECT_SPEC.md)
   - Commit after this works

3. **Build the odds client** (`src/odds_client.py`):
   - Implement the The-Odds-API wrapper
   - The client must accept a `sport` parameter — it should NOT be hardcoded to CFB
   - The-Odds-API sport keys we need:
     - `americanfootball_ncaaf` — college football (primary)
     - `basketball_ncaab` — men's college basketball
     - `basketball_ncaaw` — women's college basketball (verify this key exists in the API docs — if not, we'll work around it)
   - Support fetching odds for spreads, totals, and moneylines (h2h)
   - Use region `us` in API requests, then **filter the response** to only include these five bookmakers:
     - `fanduel` (FanDuel)
     - `draftkings` (DraftKings)
     - `betmgm` (BetMGM)
     - `williamhill_us` (Caesars — this is the correct API key, NOT "caesars")
     - `fanatics` (Fanatics)
   - NOTE: `williamhill_us` and `fanatics` require a paid The-Odds-API subscription (free tier won't return them)
   - The bookmaker list should be configurable via config.yaml so we can add/remove books later
   - Include credit usage tracking and logging
   - Save raw API responses as JSON snapshots with timestamps
   - Handle errors gracefully (network issues, API errors, rate limits)
   - Commit after this works

4. **Build the game filter** (`src/game_filter.py`):
   - Implement filtering logic: manual overrides > ranked teams > early-season Power-4 fallback
   - For now, ranking data can be loaded from a simple JSON file that I'll update manually each week, or the system can prompt me to input the current rankings
   - Include the early-season expanded scope logic (weeks 0-3) — this only applies to CFB
   - For basketball, the filter should default to showing all available tournament games (since we'll only use basketball during March Madness)
   - Commit after this works

5. **Build the pick logger** (`src/pick_logger.py`):
   - Implement dual storage: JSON files + SQLite
   - JSON: one file per week per sport, human-readable formatting
   - SQLite: create tables on first run, append-only
   - Include a `sport` column in all tables and JSON structures
   - Include functions to query historical picks (filterable by sport)
   - Commit after this works

6. **Build P&L calculation** (in `src/results_scorer.py`):
   - Implement the P&L math for American odds (both positive and negative)
   - Implement CLV calculation
   - Include functions for weekly and season summaries (filterable by sport)
   - Write unit tests for the P&L math — this must be correct
   - Commit after this works AND tests pass

7. **Build the basic CLI** for `scripts/weekly_analysis.py`:
   - Accept --week, --season, --sport (default: "ncaaf"), --early-pull, --no-notify flags
   - --sport should accept short aliases: "ncaaf", "ncaab", "ncaaw" that map to the full API sport keys
   - Pull odds, filter games, display in-scope matchups with current lines
   - For now, the "analysis" step can be a placeholder that outputs instructions for the operator
   - Log picks when entered
   - Commit after this works

8. **Build the manual lookup script** (`scripts/manual_lookup.py`):
   - Accept two team names + --week, --season, --sport flags
   - Pull odds for that specific matchup
   - Display the odds in a clean format
   - --odds-only flag to skip any analysis prompt

After building all of this, run the tests to make sure the P&L calculations are correct, and show me how to configure my API key and do a test odds pull. Use `--sport ncaab` for the test pull since there are active NCAA tournament games right now (late March 2026).

Do NOT build the notification system or post-mortem runner yet — those are Phase 2/3. Focus on getting the core data pipeline working end to end.
