# CLAUDE.md — CFB Betting Analysis Agent

## Project Summary

This is a college football betting analysis system that uses Claude (via Claude Code) to evaluate weekly matchups, generate picks against real sportsbook odds, and track performance. No real money is wagered — all picks are paper-traded and logged for research purposes.

The operator (user) is not a professional software developer. They have limited Python experience in a data science context. Code should be clean, well-commented, and easy to follow. Error messages should be descriptive and actionable.

## Working with the operator

Standing rules from the operator (most also appear in context below):

- **Never ask the operator to paste API keys or tokens into chat**, and never print a secret. `config/config.yaml` and `.env` are never committed. The CFBD key never reaches the model.
- **"Answer in here" or "no code changes" means exactly that:** reply in chat and change nothing.
- **Push to GitHub only when the operator asks.** GitHub is a snapshot; local commits are normal.
- **Don't edit files a scheduled job uses while it is running** (check `pgrep -fl scripts/` and the schedule first).
- **Minimize credits** (The-Odds-API and CFBD): estimate before buying, reuse saved data.
- **Remind the operator to keep the laptop open and plugged in on job nights** (Tuesday 11 PM, Thursday 9 PM, Sunday/Monday early morning).
- **Hypotheticals and opinions stay in chat;** they never go into prompts, lessons, cards or data unless the operator approves a change.
- **Don't raise parked ideas unprompted** (`PROJECT_SPEC.md`, "Proposed future updates"), except where an entry states the condition for raising it and that condition is met.

## Session handoff

`HANDOFF.md` holds the current state: versions in use, what's coming up, watch items, recent decisions, unpushed commits. It is loaded into every session here:

@HANDOFF.md

**Keep it current as work happens, not only at the end of a session:** whenever a decision is made, a piece of work is finished, a watch item is added or resolved, or a run's results come in, rewrite the affected part of `HANDOFF.md` and commit it along with the related change. Keep it to one or two screens, and drop older decisions once they are recorded below or in git. Standing rules go in this file, not in `HANDOFF.md`. After a compaction (a hook adds a reminder), check `HANDOFF.md` against the conversation summary and fill in anything missing.

## Git Discipline

This is critical — the operator is not experienced with version control, so Claude Code must handle git proactively:

- **Initialize git first**, before writing any code
- **Commit after each working milestone** — every module, every passing test suite, every feature addition
- **Write clear commit messages** using conventional commit format: `feat:`, `fix:`, `chore:`, `test:`, `docs:`
- **Never make one giant commit.** Small, incremental commits are the safety net. If something breaks, we need to be able to revert to the last working state cleanly.
- **If a build step breaks something**, explain to the operator what went wrong and offer to revert to the last commit before attempting a fix
- **Before making large refactors**, always commit the current working state first

The operator may not know git commands. If they need to do something with git, tell them the exact command to run or do it for them.

## Tech Stack

- **Python 3.11+** — all code is Python
- **Pydantic** — data validation and models
- **SQLite** — primary data store (via Python's built-in sqlite3)
- **PyYAML** — configuration management
- **Requests** — HTTP calls to The-Odds-API
- **smtplib** — email notifications (built-in)

## Architecture

See `PROJECT_SPEC.md` for the full specification. Key points:

- The weekly analysis is **manually triggered** by the operator via CLI
- Claude Code serves as the analytical engine (the operator runs Claude Code and feeds it odds data + prompts)
- All odds data comes from The-Odds-API (https://the-odds-api.com)
- Picks are logged to both JSON files and a SQLite database
- A separate post-mortem script scores picks after games complete

## Key Design Principles

1. **Append-only logging** — a logged pick's decision is never changed or deleted (see "What append-only covers" below)
2. **Fail gracefully** — if the API is down or a parse fails, log the error and continue with available data
3. **Credit-conscious** — The-Odds-API has limited monthly credits; minimize redundant calls
4. **Human-readable output** — CLI output, JSON logs, and email notifications should all be easy to read
5. **Extensible** — this will eventually support multiple seasons and potentially other sports

### What append-only covers

- **The pick decision is append-only, with no exceptions:** the game, the side, the line, the price and book, the play-to price, the units and confidence, and when the pick was made. Never change these on a logged pick, by any means.
- **Post-mortem fields** (result, score, closing lines, CLV) are filled in afterwards, only by `post_mortem.py` and `grade_pick.py`.
- **Analyzed-game context** (rankings, ratings, conferences, market, fair line) is recorded once when the game is analyzed and never edited; only its closing lines and final score are filled in later, by the results job.
- **Metadata corrections are allowed only for a known bug, and only through the audited command.** Metadata means fields that describe how a pick was produced, not what was picked — currently `model_version`, `scan_flagged`, `effort_level` and `claude_code_version`. For the Self-Improving arm, a pick's `pattern_check` and `est_win_prob` (in `si_pick_extras`) can also be corrected, with `--arm self_improving`; their new value is always read from the pick's own saved deep-dive write-up, never typed in (the operator's OK, October 2026). The same command, with `--games-week`, can fill in `effort_level` and `claude_code_version` on a week's analyzed-game records (logged in `game_corrections`). Use `scripts/correct_pick_metadata.py`, which refuses every other field, requires a reason, and records the old value, new value, reason and time in the `pick_corrections` table, in `data/archive/corrections_log.md`, and in the JSON pick log. Get the operator's OK first, and never edit the database directly.
- **Archiving** (`scripts/archive_picks.py`) moves picks out of the live log without deleting them; do it only when the operator asks.

```bash
# Correct a metadata field a known bug recorded wrongly (audited; decision fields are refused)
python scripts/correct_pick_metadata.py --field model_version --value claude-opus-5-5 \
    --pick-id <full pick id> --reason "What was wrong and why"
```

## File Locations

- Config: `config/config.yaml` (never commit — contains API keys)
- Config template: `config/config.example.yaml` (commit this)
- Pick logs: `data/picks/`
- Odds snapshots: `data/odds_snapshots/`
- Rankings: `data/rankings.json` (current), `data/rankings/` (dated copies)
- Results: `data/results/` (graded weeks, raw score pulls, post-mortem sent markers)
- Closing odds snapshots: `data/odds_snapshots/closing/`
- Line-path checkpoints (both arms, with Pinnacle; never read by deep-dive code): `data/odds_snapshots/line_path/`
- Past results for the estimated Pinnacle figures: `data/reference/cfb_results_2014_2025.json`; OddsPapi response cache: `data/oddspapi/`
- SP+ ratings: `data/ratings/` (dated copies); name table in `config/sp_plus_team_names.json`
- Deep-dive transcripts: `data/deep_dives/`
- Self-Improving re-run schedule (Week 10, 2026 on): `data/self_improving/reruns/` (one file per week; written only by `src/self_improving/reruns.py`)
- Database backups: `data/backups/` (last 8 dated copies, made by the results job)
- Archive: `data/archive/` (picks and files moved out of the live log, plus a database copy from before each archive; `corrections_log.md` lists every metadata correction; `backfill_log.md` lists rows added after the fact to tables that didn't exist when a week ran)
- After-action reviews: `data/reviews/{sport}_week_{week}_{season}.md` (session streams in `data/reviews/sessions/`); CFBD response cache: `data/cfbd/`
- CSV exports: `data/exports/{sport}_{season}_picks.csv` and `_games.csv` (rewritten from the database after every weekly and results run)
- SQLite DB: `data/cfb_agent.db` (tables: `picks`, `games_analyzed`, plus `*_archive` and `pick_corrections`)
- **Self-Improving arm** (everything it produces, never mixed with the above): `data/self_improving/` — its own `cfb_agent.db` (same tables, plus `si_game_extras` and `si_pick_extras`), `picks/`, `deep_dives/` (with each game's `*_cfbd_lookups.jsonl`), `data_packs/` (the exact CFBD pack each deep dive saw), `odds_snapshots/` (`sunday/` holds the Sunday-noon opening lines), `lessons/` (`cards.json` and `ncaaf_2026_week_N.json`), `reviews/`, `results/`, `backups/`, `exports/`, `rankings.json`, `ratings/`, `cfbd/` (cache), and `drafts/` (the operator-approved prompt, lessons and cards)

## Commands

```bash
# Install dependencies
pip install -r requirements.txt

# --- March Madness / Tournament Analysis (primary workflow) ---

# Pull odds and generate analysis plan for tonight's games
python scripts/run_analysis.py --sports ncaab ncaaw --round "Sweet 16" --season 2026

# With seeds file
python scripts/run_analysis.py --sports ncaab --round "Sweet 16" --season 2026 --seeds data/seeds.json

# --- Email ---

# Preview pick summary email (dry run)
python scripts/send_picks_email.py --week 0 --season 2026 --sport ncaab --round "Sweet 16" --dry-run

# Send pick summary email
python scripts/send_picks_email.py --week 0 --season 2026 --sport ncaab --round "Sweet 16"

# --- Manual game lookup ---
python scripts/manual_lookup.py "St. Johns" "Duke" --sport ncaab --odds-only

# --- College football weekly analysis ---

# Refresh the AP Top 25 from ESPN (free; run_analysis.py also does this itself)
python scripts/update_rankings.py

# Pull odds, keep this week's ranked-team games, write scan + deep-dive prompts
python scripts/run_analysis.py --sports ncaaf --week 5 --season 2026

# Same, also including a game outside the ranked-team filter
python scripts/run_analysis.py --sports ncaaf --week 5 --season 2026 --include "Memphis"

# Older interactive version (type picks in by hand)
python scripts/weekly_analysis.py --week 5 --season 2026

# --- Headless deep dives on named games (asks before logging) ---
python scripts/deep_dive_run.py --week 5 --season 2026 --teams "Colorado" "Houston"

# --- Results job: grade finished picks, closing lines + CLV, post-mortem email ---

# Normal run (scheduled Sunday 2 AM ET; sends the week's one email only once every pick is graded)
python scripts/post_mortem.py

# Preview on a temporary copy of the database, no email
python scripts/post_mortem.py --dry-run

# Last run of the week (scheduled Monday 2 AM ET): stops at once if the email already went out;
# otherwise finishes the week and sends it, listing anything still ungraded
python scripts/post_mortem.py --final

# Grade a flagged game by hand (same grading and CLV code as the job), then re-send
python scripts/grade_pick.py --team "Iowa" --home-score 20 --away-score 27
python scripts/post_mortem.py --week 5 --resend

# Fill in anything missing for an already-sent week (e.g. CLV %) without emailing
python scripts/post_mortem.py --week 5 --resend --no-email

# Work a week's CLV % and Pinnacle numbers out again after a fix (prints before/after;
# --dry-run previews on a temporary copy). Only post-mortem fields change.
python scripts/post_mortem.py --week 6 --recheck-clv --no-email
```

**CLV % is the main CLV number** (the operator chose this, October 2026): the pick's price vs. the closing price for the same bet at the same line, with no margin adjustment — decimal odds ÷ closing decimal odds − 1, at the pick's book and as the median across books, averaged weighted by units. When some book closed on a different number, the job pulls that game's closing alternate lines (10 credits per market per game). Caesars has no alternate lines in The-Odds-API (live or historical), so a Caesars pick whose line moved has no same-book CLV % — expected, so the results email notes it under the results table rather than as a "needs attention" item (`NO_ALTERNATES_BOOKS` in `src/results_job.py`; the operator's choice, October 2026); DraftKings leaves its main line out of its alternates, so main and alternate markets are merged. The points-based line move is kept as detail. **Kickoff times are checked against ESPN** before the closing line is taken (`espn_kickoff_corrections` in `src/schedule_check.py`): if ESPN has a game starting more than 15 minutes earlier or later than The-Odds-API's listed time, the close is taken at ESPN's time, so it can't be a live in-game price (Kansas at Utah, Week 6 2026, was listed 10:15 PM ET and kicked off at 8:00) or a price from before a delay (the FAA ground stop of Nov 14, 2026 delayed Baylor at BYU and Utah at Arizona and moved Ole Miss at Oklahoma to Sunday 1 PM). A game whose real kickoff hasn't come yet gets no close and isn't graded; pass measurements use the same times, and `--recheck-clv` redoes any close taken before a game's real kickoff. Each day's ESPN schedule, once read, is kept for the rest of the run (`fetch_espn_day_kept`), so one dropped connection in a later step can't undo an earlier correction (Nov 15, 2026: an SSL error sent the Control's Ole Miss passes back to Saturday's close; redone). **Closing alternate lines already bought at a kickoff are reused** (`saved_closing_alternates` in `src/results_job.py`): a recheck, or the Self-Improving run after the Control's, buys only markets not already saved (files record the books asked for; before Nov 16, 2026 each Control recheck re-bought about 120-160 credits' worth). **Alternate-line markets are screened one line at a time** (`screen_prices`), so one empty far-off line doesn't drop a book's whole ladder (before Oct 12, 2026 it did, blanking Novig's same-book CLV; Week 6 was rechecked).

**Sportsbooks (8, from Week 6, 2026; the operator's choice, October 2026):** FanDuel, DraftKings, BetMGM, Caesars, Fanatics, BetOnline.ag, Kalshi and Novig, for both arms. Only books available to a bettor in New York State are used (the operator is in NY); other exchanges (Polymarket, ProphetX, BetOpenly) were considered and left out. **Novig prices include its pregame taker fee from Dec 1, 2026** (0.03 × P × (1 − P) per contract, charged to the hundred-thousandth of a dollar; before Dec 1 pregame straights had no fee): The-Odds-API leaves it out (checked Dec 15, 2026: its Novig prices sit on Novig's half-cent contract steps before and after Dec 1), so `src/exchange_fees.py` adds it to prices taken from Dec 1, 12:00 AM ET on, by each pull's own time (+100 → −103). Saved files from before the fix get it when read (`fee_adjust_games`; `fee_adjusted` stops it being added twice). The 22 Novig picks logged Dec 1–15 at the quoted price keep it (append-only); their P/L and CLV use the after-fee price (`Pick.paid_odds`, never stored), noted under the results table (the operator's OK, Dec 15, 2026). Each odds request names these books rather than a region (up to 10 named books cost the same as one region, and Kalshi is in the exchange region). **Kalshi prices include its taker fee** — 0.07 × P × (1 − P) per contract, rounded up to the cent on a 100-contract order (`src/exchange_fees.py`) — added once when odds come in, so odds tables, picks, play-to prices and CLV all use the after-fee price; the quoted price is kept as `quoted_price` in the snapshots. **Prices that aren't real are dropped before anything sees them** (`screen_prices`): any book's −100000 (the API's "nobody is offering this side"), and for Kalshi and Novig a side at 2¢/98¢ or beyond (+4900/−4900), a one-sided market, or two sides adding to more than 15% vig (an empty order book). Each dropped market is listed under the book's `dropped_markets` with the reason; saved Sunday-noon files are screened as they're loaded.

**Pinnacle is a benchmark only** (the operator's choice, October 2026). It isn't available in New York, so it is never a pick book, never in any odds a deep dive sees, and its prices and lines are never shown to a deep dive, review, lesson or case card. The one exception (the operator's choice, October 2026): after a game, reviews and the Self-Improving case cards get the pick's Pinnacle fair CLV % — an EV figure for a finished game, never a Pinnacle price or line (tests enforce this); from review prompt `cfb-review-195ce0c6` (the operator's choice, Nov 1, 2026) reviews also get the bet's EV against Pinnacle's fair price at each line-path checkpoint, the same kind of figure. It is recorded only in the closing pulls and in the line path's separate pulls (below). The results job names it as one more book in the closing and closing-alternate requests (`closing_books()` in `src/results_job.py`; no extra credits while our books plus Pinnacle are 10 or fewer), and our CLV %, consensus and game records ignore it. Each pick gets `clv_pct_pinnacle`: its price against Pinnacle's closing price with the margin removed (both sides at the pick's line), i.e. estimated EV vs. a fair price — a different scale from the other CLV % numbers (0 is break-even; an unmoved −110 bet shows about −4.5%). The plain version is kept as `clv_pct_pinnacle_plain`. No Pinnacle price at the pick's line (main or alternate), or only one side, is NM. It's a secondary number shown with its coverage ("8 of 9 picks"); the headline stays CLV % at our book / median. Circa was considered (via OddsPapi) and left out: closing lines mostly converge, so it would add little beyond Pinnacle.

**Estimated Pinnacle fair figure for NM bets** (`src/pinnacle_estimate.py`, the operator's design and OK, Nov 15, 2026; research in `data/research/2026-11-15_pinnacle_estimate/`): NM mostly means the line moved more than about 2 points (Pinnacle's alternate ladder in The-Odds-API reaches only about ±2 points from its main number), so leaving NM bets out dropped the biggest moves. For each NM spread or total pick, and each NM leaned pass's stand-in bet, the figure is estimated from Pinnacle's nearest posted line at the close: its no-vig chance there plus (or minus) the chance of the results in between (spreads: the margins of 2014-2025 games whose closing spread was within 2 points, from CFBD, saved in `data/reference/cfb_results_2014_2025.json`; totals: a bell curve that widens with the total; pushes taken out as two-sided prices take them out), at most 3.5 points from that line (beyond it, NM). If Pinnacle had no price for the market at the close (it took the game down before kickoff, or The-Odds-API never carried it), Pinnacle's last price before kickoff from OddsPapi's price history (within 6 hours, labelled with how long before kickoff), else Circa's closing line (OddsPapi; one line at -110, no alternates; `src/oddspapi_client.py`, key `ODDSPAPI_API_KEY` in `.env`, free plan, responses cached in `data/oddspapi/`). Moneylines stay NM. Tested against 1,375 saved Pinnacle ladders and on our own picks with the exact line hidden: typical error about 0.8% EV at half a point, 2.5% at 2 points, 4% at 3-3.5, no lean either way. Stored in each arm's `pinnacle_estimates` table (derived data, written only by that module; picks and pass rows are never touched; redone if the close is retaken), worked out by the results job (picks as the email is built, passes after they are measured). Shown marked "est." — in the results table in place of NM, as a "with est." average under each Pinnacle headline, in the season report (its own section), `compare_arms.py` and the picks CSV (`clv_pct_pinnacle_est` and source columns) — never mixed into the measured figure. Never shown to a deep dive (a test checks the deep-dive, review and Self-Improving modules never use it); not yet given to reviews, lessons or cards (the operator's call later). Weeks 6-11, 2026 were filled in with `scripts/pinnacle_estimate.py --fill`.

**Fair total vs. market** (`total_lean` in `src/breakdown.py`, the operator's request, October 2026): the signed average of each analyzed game's fair total minus the market total (main runs, passes included), with counts below / above / same — a check for a lean to unders or overs. Shown in both arms' results emails (week and season to date) and the season report. Weeks 6–8, 2026: Control about −1.0 pts, Self-Improving about −0.3.

**Line path** (`src/line_path.py`, the operator's design, October 2026): each pick's CLV at fixed checkpoints through the week, not just at the pick and the close — Sunday noon, Sunday 9 PM, Monday 9 PM, the Tuesday pull (the pick moment), Wednesday 9 PM, the Thursday follow-up pull (only if something was deferred; the pick moment for follow-up picks), Thursday 9 PM and Friday 9 PM (Eastern). Each checkpoint is one pull of every game at our books plus Pinnacle, saved in `data/odds_snapshots/line_path/` (shared by both arms). Sunday noon and the Tuesday/Thursday pulls are taken live by those jobs, as a **separate request** just before the job's own pull, so Pinnacle never enters the odds the deep dives see (a test fails if any deep-dive module reads the line path); Sun/Mon/Wed/Thu/Fri 9 PM are taken live by `scripts/line_path.py` (scheduled; Sunday and Monday from Week 13, 2026; does nothing if run more than 90 minutes late; if one game's alternate-lines request fails, that game is skipped and the rest of the checkpoint is kept, the results job buying the missing lines later — before Nov 5, 2026 one API error lost the whole checkpoint, as on Wed Nov 4); **Every live checkpoint also pulls both alternate markets for every game that matters** (from Week 13, 2026, the API audit; the operator's OK): before the Tuesday runs (Sunday noon, Sunday/Monday 9 PM, the Tuesday pull) the games the scope rules predict (`predicted_scope`: both arms' saved rankings plus ESPN's latest poll, read but never saved), afterwards (follow-up, re-run and Wed/Thu/Fri checkpoints) every game either arm analyzed (`analyzed_game_ids`) and the pass stand-ins, at 1 credit per market instead of 10 bought afterwards; a checkpoint taken within two minutes of another (the Control's Thursday follow-up and the 9 PM job) is copied under its label, not pulled again. The results job (`line_path_step` in `post_mortem.py`) buys any checkpoint that is missing (30 credits) and the alternate lines each pick needs at each checkpoint (10 credits per market; 1 when taken live), then works out each pick's book / median / Pinnacle-fair CLV % at every checkpoint before its kickoff into the arm's `clv_path` table (derived data, written only by `src/line_path.py`; never touches a pick). Shown as a "Line path" section in the results email (EV vs Pinnacle fair per checkpoint; shopping edge at the pick vs. movement from pick to close), in the season report and in `{sport}_{season}_clv_path.csv`. Rising left to right means the market moved toward our side. Pinnacle has posted few college lines by Sunday noon, so that column is mostly the median only. Weeks 6 and 7, 2026 were bought afterwards (about 1,720 credits). Roughly 500 credits a week before Week 13 (about 3,350 in Week 12, with six re-runs, before the live-alternates change).

**Pass outcomes** (`src/pass_outcomes.py`, the operator's design, Nov 3, 2026; both arms): every pass whose fair line leaned one way becomes a stand-in 1-unit bet on that side, at our books' most common main number and best price at the decision's line-path checkpoint (the Tuesday pull, a follow-up, or a re-run), and is measured exactly as a pick is: EV against Pinnacle's fair price at every checkpoint (`pass_path` table, like `clv_path`) and CLV % vs our median and Pinnacle fair at the close, plus the lean side's result (`pass_outcomes` table; derived data written only by this module, never touching a pick or game record). Moneyline leans compare the fair win chance with our books' no-vig moneyline; a pass whose fair line matched the market is kept with lean "none". **The side comes from the deep dive's stated LEAN whenever it names one** (the operator's choice, Dec 2, 2026; `stated_side` in `src/pass_outcomes.py`): the fair-line side had been the opposite of the stated lean on 22 Self-Improving passes in Weeks 10–13 (mostly moneylines and Novig-only edges), and 15 passes with a stated lean had no stand-in. The fair-line side stays the fallback (no stated lean, a stated "none", the Control); a side taken from the stated lean has no lean size and a note saying why. Every caller finds the arm's write-ups from its database path, so the line path, pass path and close price the same stand-in. The Self-Improving Weeks 10–13 rows were re-measured Dec 2 (stale Pinnacle estimates cleared with `forget_estimates`); their pass reviews were written against the old stand-ins. From Week 10 the Self-Improving arm's stated LEAN / LEAN_PRICE / LEAN_WIN_PROB / HELD_BACK_BY are stored next to it. The results job does it every week (`line_path_step` passes the stand-ins to `fill_week` for their alternate lines; `pass_outcomes_step` buys any closing alternates after grading); `scripts/line_path.py` buys their live alternates at the Wed/Thu/Fri 9 PM checkpoints (1 credit a market). Roughly 700–1,100 credits a week. Weeks 6–9 were backfilled Nov 3 (about 5,900 credits; every pick's line-path and closing numbers were checked unchanged). Results emails are unchanged.

**Pass reviews** (`src/pass_review.py`, the operator's design, Nov 3–10, 2026; Self-Improving arm only): every measured pass is reviewed, one headless session per GAME covering all its passes, with the whole write-up, the research list, each pass's one-line reason and stated lean, the stand-in bet's EV path and closing value (from `pass_outcomes`), and CFBD game facts. Verdicts: right_pass, sound_caution, missed_value, market_came_to_lean (no news; the market moved to the lean, so the read was right and the pass left value), late_news (value from news after the decision), missed_information; plus HELD_BACK_BY (the reviewer's reading of what held it back), RELEASE_DECIDED (yes if a release the analysis knew was due moved the market) and the Option A rule. Prompt `cfb-pass-review-d9e1061b`; stored in the arm's `pass_reviews` table and `reviews/ncaaf_week_N_2026_passes.md`. Weeks 6–9 were staged, audited and moved in exactly as audited; Week 10 reviewed Nov 10. **Not yet scheduled:** the Sunday/Monday review jobs don't run it yet (run `run_pass_review_job` by hand until they do). **Passes in the lessons** (`src/self_improving/pass_lessons.py`, from the Week 11 rebuild): the builder's section on passes is now what a bet on each pass's lean would have been worth at the close against Pinnacle's fair price (by bet type, stated-EV band and over/under), next to the picks', plus the pass-review counts by verdict and by what held the pass back; the points-only "close moved toward the fair line" statistic was dropped (it overstated caution's cost). Pass cards are chosen by fixed rules (8 at the first build: 3 market_came_to_lean, 2 late_news decided by a scheduled release, 2 caution-right, 1 missed; then 2 a week) — from Nov 24, 2026 only for weeks after the newest one that already has pass cards, and every pass card made stays in use through later rebuilds, as pick cards do; `si_rebuild_lessons.py --retire-card ID ... --reason` retires named cards (the two unintended Week 6 pass cards, the operator's OK) and written by the builder; analyst-facing figures are closing values only, never Pinnacle at the decision. Each lesson's own count is the only "(n of m)" checked.

**Analysis-free benchmark** (same file, the operator's request): at the Tuesday pull, every in-scope bet where a NY book's price beat Pinnacle's fair price at the same line (main lines; best book per side), with its CLV at the close and its record at 1 unit each — a price-shopping baseline the analysis has to beat. Shown in both arms' results emails and the season report.

```bash
# --- Automation ---

# Unattended weekly run (scheduled Tuesday 11 PM ET): scan, then a deep dive on EVERY
# in-scope game via headless Claude (4 at a time, safety cap 25), logs, emails
python scripts/weekly_job.py

# Rehearsal on a temporary copy of the database, email printed instead of sent
python scripts/weekly_job.py --dry-run --max-deep-dives 2

# How far along a weekly run is: a bar of deep dives done, what's running, an estimated finish (read only; both arms)
python scripts/progress.py --watch
python scripts/progress.py --log <log file>     # a run started by hand, logged outside logs/

# Rehearse a scheduled run on another day (dry runs only)
python scripts/weekly_job.py --dry-run --max-deep-dives 2 --as-of 2026-10-06T23:00-04:00

# Thursday follow-up (scheduled Thursday 9 PM ET, after the SEC and Big Ten 8 PM availability-report deadline; moved from 8 PM for both arms, the operator's choice, October 2026): decides what Tuesday deferred;
# does nothing at all (no API calls, no email) if nothing was deferred
python scripts/followup_job.py
python scripts/followup_job.py --dry-run          # rehearsal
python scripts/followup_job.py --rerun            # after a failure

# Re-send the Thursday follow-up picks email
python scripts/send_picks_email.py --week 6 --season 2026 --sport ncaaf --followup

# Season report: record, P/L, CLV % by category, fair lines vs. market, outliers (no API calls)
python scripts/season_report.py --season 2026

# After-action reviews of graded picks (scheduled Sun & Mon 10 AM ET). Each run emails the new
# reviews once that week's results email is out; also in data/reviews/ncaaf_week_N_2026.md
python scripts/review_job.py
python scripts/review_job.py --email-only          # send any review email that is due (--dry-run prints it)
python scripts/review_job.py --week 5 --rerun     # review a week again (older reviews kept)

# Rewrite the season's CSV exports by hand (the jobs already do this)
python scripts/export_data.py --season 2026

# Line path: each pick's CLV through the week (both arms), and filling gaps by hand (--estimate spends nothing)
python scripts/line_path.py --show --week 7
python scripts/line_path.py --fill --week 7 --estimate
python scripts/line_path.py --fill --week 7

# Estimated Pinnacle fair figures for NM picks and passes (the results job does this weekly)
python scripts/pinnacle_estimate.py --build-history          # once: 2014-2025 results with closing lines (CFBD, 12 calls)
python scripts/pinnacle_estimate.py --fill --weeks 10 11     # by hand (add --arm self_improving)
python scripts/pinnacle_estimate.py --show --week 11

# Pass outcomes: what each pass's lean would have been worth (both arms; the results job does this weekly)
python scripts/pass_outcomes.py --show
python scripts/pass_outcomes.py --week 7 --fill --estimate
python scripts/pass_outcomes.py --week 7 --fill

# Scheduled jobs (launchd): show / install / check / remove (13 jobs: 5 Control, 7 Self-Improving, 1 both — the Sun/Mon/Wed/Thu/Fri 9 PM line checkpoints)
python scripts/install_schedules.py --show
python scripts/install_schedules.py --install
python scripts/install_schedules.py --status
python scripts/install_schedules.py --uninstall

# After a failed weekly run (e.g. a usage limit): only games with no completed deep dive
python scripts/weekly_job.py --retry
python scripts/si_weekly_job.py --retry

# --- Self-Improving arm (see "Two arms" below) ---
python scripts/sunday_lines.py                          # Sunday-noon opening line (scheduled Sun 12:00 PM ET)
python scripts/sunday_lines.py --historical             # buy it afterwards if the pull was missed (30 credits)
python scripts/si_weekly_job.py                         # Tuesday run (scheduled Tue 11 PM ET, alongside the Control)
python scripts/si_weekly_job.py --dry-run --max-deep-dives 2 --as-of 2026-10-13T23:00-04:00
python scripts/si_weekly_job.py --dry-run --send-test-email --as-of 2026-10-13T23:00-04:00   # emails unlogged test picks
python scripts/si_weekly_job.py --note "why"                       # (and weekly_job.py) a note about the run, e.g. a delayed start: saved in the arm's run_notes table and shown in the picks email
python scripts/si_rerun_job.py                          # deferral re-runs that are due (scheduled every 15 min, Week 10 on; nothing if none due)
python scripts/si_rerun_job.py --show                   # this season's re-runs: time, status, result
python scripts/si_rerun_job.py --dry-run --as-of 2026-11-05T20:15-05:00 --root <a Tuesday dry run's temp folder>
python scripts/si_followup_job.py                       # Thursday follow-up (Weeks 6-9, 2026 only; replaced by the re-runs)
python scripts/si_rebuild_lessons.py                    # lessons and case cards (scheduled Mon 12:00 PM ET)
python scripts/si_rebuild_lessons.py --retire-cards-week 6 --reason "why"   # re-make a week's cards at the next rebuild (operator's OK)
python scripts/si_rebuild_lessons.py --week 9 --rebuild --reason "why"      # rebuild a week's lessons again with no new reviews (operator's OK; old file to lessons/superseded/)
# (a second run with nothing new reviewed keeps the week's built lessons, e.g. the Monday job after a rebuild by hand)
python scripts/si_review_test.py --weeks 6 7 8 9 --lessons-week 10 --baseline   # try a review prompt on the arm in temporary copies: re-review, then lessons and cards (and a baseline from the current reviews); comparison.md
python scripts/si_promote_review_test.py --root <test folder> --lessons-week 10 --reason "why" --dry-run   # then without --dry-run: move an audited test's reviews, cards and lessons into the arm exactly as audited (operator's OK)
python scripts/review_job.py --arm self_improving --email-only --rerun-note "why"   # email re-reviews marked as such, with each pick's earlier verdict
python scripts/install_schedules.py --rehearse-si-weekly --as-of 2026-10-13T23:00-04:00

# The shared scripts take --arm self_improving (default: control)
python scripts/post_mortem.py --arm self_improving      # scheduled Sun/Mon 2:15 AM ET (after the Control's)
python scripts/review_job.py --arm self_improving       # scheduled Sun/Mon 10:15 AM ET
python scripts/season_report.py --arm self_improving
python scripts/export_data.py --arm self_improving
python scripts/send_picks_email.py --arm self_improving --week 6 --season 2026 --sport ncaaf
python scripts/grade_pick.py --arm self_improving --team "Iowa" --home-score 20 --away-score 27

# The two arms side by side (no API calls); CLV % is the main measure. Includes each arm's closing value split into
# the price at the pick and the market's movement from the pick to the close (Pinnacle fair and median, from the line path)
python scripts/compare_arms.py

# Current CLV of upcoming picks, both arms listed separately: what CLV % (book / median) and the Pinnacle
# fair number would be if each game kicked off now. Nothing is logged or saved; 3 credits plus 1 per
# game and market whose alternate lines are needed (--no-alternates: 3 flat)
python scripts/current_clv.py
python scripts/current_clv.py --arm self_improving --week 7

# Prompt size, context and token use of each deep dive (no API calls; prompts saved from Week 7, 2026)
python scripts/token_usage.py --week 7 --arm self_improving
```

The weekly job signs in to Claude with the token in `.env` (`CLAUDE_CODE_OAUTH_TOKEN`, from `claude setup-token`; see `.env.example`). Headless runs may use web search and web fetch only (Self-Improving deep dives also get the read-only CFBD lookup tool). Job logs are in `logs/`.

**Every analyzed game is recorded, passes included** (`games_analyzed` table, `src/game_log.py`): rankings and poll at the time, SP+ ratings and implied spread, conferences/tier and neutral site (ESPN), the market when analyzed, the deep dive's fair line (spread, total, win %), its decision per bet type, the deep-dive prompt version, and — filled in by the results job — the closing spread/total/moneylines and final score. Picks join to it on `game_id` + `pull_timing`. Rows are written once and never changed except those closing/result fields. Interactive runs (`deep_dive_run.py`) record them only after the operator OKs logging. Week 5, 2026 was backfilled from that week's saved inputs (no fair lines). The category labels used by the season report and CSVs are defined once, in `src/exports.py`.

**Picks email layout:** counts line and any warnings; a "picks at a glance" table (kickoff as 'Friday 9:00 PM ET', short matchup with rankings like '#2 Georgia @ #7 Alabama', pick, book, odds, play-to, units), earliest kickoff first; rejected picks; then every analyzed game in kickoff order with its market/fair line/SP+ line, picks in full, and passes; run notes and the other sections last.

**Results email layout:** this week's record, units, P/L (ROI), CLV % (our book / median) and the Pinnacle fair-price number with its coverage, a divider, the same for the season; any "needs attention" items; a results table in kickoff order (matchup with rankings and the final score, pick, odds, units, result, P/L, CLV % book / median, Pinnacle or NM); then the scan comparison (week and season). Line move in points is not in the email (it's in the database, CSV and season report). One results email per week. **Every email is tried again on a temporary failure** (`RETRY_WAITS` in `src/notifier.py`: after 1, 2 and 4 minutes, for a 4xx reply, a dropped connection or no network; never for a 5xx reply, a bad password or another SMTP error without a code, and never once the server has accepted the message), after Gmail refused the Self-Improving Week 11 results email at 2:15 AM, Nov 16, 2026 with a 421 and nothing ran again (sent by hand that afternoon, with its held reviews).

**After-action reviews** (`src/review_job.py`, the operator's design, October 2026): every graded pick — wins, losses and pushes — gets a headless Opus review at the deep-dive effort level, with the pick log, the deep dive's full write-up and research list, the game record, CLV, and CollegeFootballData.com game facts (`src/cfbd_client.py`, `src/game_facts.py`; key in `.env` as `CFBD_API_KEY`, Tier 1). Verdicts come from a fixed list (variance, bad_beat, lucky_break, news_after_pick, missed_information, misjudged, poor_number; `unclear` if no valid block after one retry). Hindsight rules: missed_information must cite a source published before the pick; CLV is the anchor — the reviewer gets all three CLV % numbers with how each is worked out, and judges +EV by the Pinnacle fair number (stated as an assumption: Pinnacle's close is the fair price), using book / median for the shopping edge and line movement (from prompt `cfb-review-bfd7d913`, Week 7 2026 re-run; earlier reviews used `cfb-review-4d23fccd`). From `cfb-review-2df126af` (Week 9, 2026 reviews on; the operator's choice, Oct 27) the reviewer also gets the **line path** (`line_path_text` in `src/review_job.py`): at each checkpoint before kickoff, our books' median main line and the bet's price and CLV % at its exact line, at its book and as the median, with the close's CLV %, and is told to use it, not news reports, to time moves against the pick and the news. From `cfb-review-195ce0c6` (the operator's choice, Nov 1, 2026, after a test on the Self-Improving arm's Weeks 6–9 with `scripts/si_review_test.py`) the line path also has an **EV vs Pinnacle fair** column: the bet's price as made against Pinnacle's fair price at that checkpoint, at its exact line (the stored `clv_path` figure), and at the close, so the reviewer can tell a bet with no edge when placed from one the market moved against afterwards. Pinnacle's prices and lines are filtered out of it (a test plants Pinnacle prices in a checkpoint and fails if any reach a review; only the EV figure may). From `cfb-review-1dbe43b5` ("Option A", the operator's choice, Nov 3, 2026; both arms' reviews from Week 10) the reviewer is also told that **the analysis never sees Pinnacle** (not available in New York), so missed information, WOULD_HAVE_CHANGED and any advice must name something the analysis could see or find, never a check against Pinnacle; under `195ce0c6`, 14 of 29 reviews had advised exactly that. The lessons builder is told the same. From `cfb-review-92a1137d` (the operator's choice, Dec 2, 2026; both arms' reviews from Week 14) "sound" in variance and bad_beat means sound at the close: a bet that closed worse than about −1% against Pinnacle's fair price (or clearly negative against the median where Pinnacle is NM) is poor_number, news_after_pick, missed_information or misjudged (never variance, bad_beat or lucky_break; the −1% is a guide the reviewer may cross only with a stated reason), however good its EV at the pick (Texas −11.5, Week 13, had been called variance at −9.6%). In each review's line path, a re-run checkpoint taken for another game or arm is shown as a plain timed "Checkpoint", never "Re-run" (from Dec 2, 2026; Week 13 pass reviews had assumed re-runs that never happened in their game). The Self-Improving arm's Weeks 6–9 were re-reviewed under it in a staging copy (`si_review_test.py`), audited by the operator, and moved in exactly as audited with `scripts/si_promote_review_test.py` (reviews added as the newest, cards for Weeks 6–9 remade, Week 10 lessons `lessons-529a4979`; the earlier versions are kept, in the reviews table, `cards_retired.json` and `lessons/superseded/`). Whether to show the analysts Pinnacle's live line ("Option B") is being tested separately first (the operator's choice, Nov 3); `review_job.py` is the one module outside the results code allowed to read the line path, and the deep-dive and Self-Improving modules still may not; the result is sized against the fair line (or closing line) in SD. Stored in `pick_reviews` and `data/reviews/`; summarized in the season report and CSV. **Review email** (`src/review_email.py`, the operator's request, October 2026): a separate "[CFB Control] Reviews" / "[CFB Self-Improving] Reviews" email with the same content as the weekly file, sent by each review run for reviews not yet emailed, and only after that week's results email has gone out (earlier reviews wait for the next run); recorded in `{sport}_week_{week}_{season}_reviews_emailed.json` in the arm's results folder so nothing goes twice. Weeks before Week 6, 2026 are never sent. **Reviews are never given to the Control's deep dives** — no code path may pass them on. The Self-Improving arm is the one exception, and only through its lessons and case cards (see "Two arms").

**Deep dives run at an explicit effort level** (`analysis.deep_dive_effort` in config.yaml, default `xhigh`; the operator chose xhigh, October 2026) so a Claude Code update can't silently change how hard they think. Each pick and analyzed game records its `effort_level` and `claude_code_version`; Week 5, 2026 (run before this) is recorded as `default` / `2.1.287`. The Control's scan is pinned at `medium` (`SCAN_EFFORT` in `src/weekly_job.py`, from Week 9, 2026; the operator's choice, October 2026). Weeks 6–8 ran unpinned, on the operator's default of medium. Every Claude call a job makes sets its effort explicitly, so the operator's own `/effort` default (saved in `~/.claude/settings.json`) never reaches a job.

**Each pick carries a play-to price** (`PLAY_TO`: the worst price the deep dive would still take that exact bet at, same line). One better than the price on offer rejects the pick; a missing one leaves it blank with a note.

**The deep dive states a fair line** (FAIR_LINE block) after the evidence and before published picks. A missing or inconsistent fair line, or a pick on the wrong side of its own fair line, is noted in the picks email and never blocks a pick. Changing the deep-dive prompt changes its version tag (`cfb-deep-dive-<hash>`), so results from different prompt versions can be compared rather than mixed.

**Weekly timing: Tuesday 11 PM ET, with a Thursday follow-up** (the operator's choice, October 2026). Tuesday comes after both the AP poll (Sunday) and the CFP rankings (Tuesday evening); a warning goes at the top of the picks email if the poll in use is more than 6 days old. In the Tuesday run only, a deep dive may DEFER a bet type — and only when specific news expected by Thursday would decide it: player availability (injury, suspension, eligibility) or weather that would significantly affect the bet. General uncertainty or a close call is a PICK or PASS. A deferral must give DEFER (the question), WAITING_FOR and PICK_IF (the condition and the bet), or it is treated as a pass. The Thursday follow-up (`src/followup_job.py`) re-runs the deep dive on only those games, with Tuesday's reason, condition and fair line; it must PICK or PASS on only the deferred bet types. Follow-up picks and analyzed-game rows use pull timing `followup`; the Tuesday email lists deferrals, and the Thursday email goes out only if something was deferred. One results email per week covers both.

**The scan is a label, not a gate.** The weekly job deep-dives every in-scope game. Whether the scan flagged a game is recorded on each pick (`scan_flagged`) and pass, and the post-mortem and season reports compare flagged with not-flagged games. Deep dives are not told what the scan flagged or what was picked in other games, and the pick standard is the same however many games are analyzed — more games must not mean more picks.

```bash
# Move a week's picks and files to the archive so it can be run fresh (nothing is deleted)
python scripts/archive_picks.py --target ncaaf:2026:5 --label some-label --reason "why"
python scripts/archive_picks.py --arm self_improving --target ncaaf:2026:8 --label some-label --reason "why"
```

Archived picks live in the `picks_archive` table and under `data/archive/`; they no longer appear in reports or the results job.

**Never edit the picks database by hand.** Results and closing lines are written only by `post_mortem.py` and `grade_pick.py`.

## Two arms: Control and Self-Improving (from Week 6, 2026)

The operator's experiment (October 2026): two weekly processes run side by side on the same in-scope games, compared mainly on CLV %, game by game (`scripts/compare_arms.py`). Settings live in `src/arms.py`; Self-Improving code is in `src/self_improving/`.

- **Control** — the original method: everything described above, frozen for the season. **Never change the Control's deep-dive prompt, tools or folders.** `tests/test_control_freeze.py` fails if anything alters them; never update its expected values unless the operator decides to change the Control. Shared code may gain optional settings only if the Control's behaviour stays identical. Its emails say "[CFB Control]".
- **Self-Improving** — same scope, timing, model, xhigh effort, unit scale and deferral rules, and no scan. Its pick standard differs (the operator's change, October 2026): a **sizing ladder** by expected value — under 1% EV pass; 1–4% a 0.25u lean (a pick, not a pass); 4–7% 0.5u; 7–11% 1u; 11–15% 1.5u; above 15% 2u — with each pick's EST_WIN_PROB recorded. Uncertainty lowers the estimate rather than forcing a pass, and a lesson's "pass" is read as a reason to lower the estimate. From prompt `si-deep-dive-3f233df0` (Week 8, 2026, the operator's change after the first Week 8 run made 1 pick) the ladder is binding: lessons pointing at the same risk lower the estimate once, together, and a stated EV of 1% or more is always a pick. From `si-deep-dive-d36c1a0b` (Week 9, 2026, the operator's change after both arms' totals picks ran almost all unders) the analyst sizes what pushes a total up as carefully as what pushes it down (injuries on either side of the ball, garbage-time scoring either way), compares each offense and each defense with similar opponents while remembering the line already accounts for opponent strength, the format example shows both an Over and an Under, the pack's NWS forecast is the primary weather source (the web only for anything issued after it), the analyst confirms each team's expected starting quarterback from a current source (the pack's QB log shows who has started, not who will), and the pack lists when each team's official availability reports are due (`availability.py`: each conference's 2026 policy — SEC, Big Ten, Big 12, ACC, Pac-12, Mountain West; conference games only; the schedule, not the reports themselves). From `si-deep-dive-a3cc188d` (Week 9, 2026, the operator's change after a full Week 9 test run made 1 pick in 18 games, with its own totals about 1.3 points under the market before blending): the analyst writes its own number first, then blends toward the market once with a stated weight chosen for that game (no standard weight; a lesson that mentions one describes past analyses); that blend is the one adjustment for uncertainty and for the lessons, with a further cut only for a risk the blend didn't cover; line movement is evidence to weigh, not a verdict; EV at the best available price is real EV (no book's or exchange's no-vig price is the fair probability); and totals count every point (overtime, defensive and return touchdowns, points off turnovers), set aside high-scoring games as flukes only if low-scoring ones get the same treatment, and compare each offense with defenses of this opponent's quality, not only the better ones it has faced. From `si-deep-dive-2dfa8e1c` (Week 9, 2026, the operator's choice the evening before the run; follow-up `si-deep-dive-488d1b5d-followup`) the opening no longer says the analyst's "starting assumption is that the line is roughly right": the line is "a strong estimate and your benchmark", and the analyst makes its own estimate from specific evidence and compares it with the price (`a3cc188d` never ran). From `si-deep-dive-38547e24` (tested on Week 9 games, branch `si-totals-test`; live from Week 10, 2026 as `si-deep-dive-05938496` (`5f216a3a` plus every pass stating its lean, below; `5f216a3a` itself ran only in rehearsals), which also has the re-run deferral section below; the operator's OK, Oct 31, after a dry run and a variance test): the analyst states its own number before blending, as OWN_SPREAD and OWN_TOTAL in the FAIR_LINE block (stored in `si_game_extras` as `own_home_spread` / `own_total`), and takes each team's scoring level from pack **section 3b** (every point counted: points scored and allowed, game total, drives and points per drive, points not scored by the offense; FBS games, garbage time and overtime included). Pack section 1 says what SP+ offense, defense and overall mean and gives CFBD's SP+ national averages (the analysts had assumed 27–28.5 points a team). **Drive points** (sections 3 and 3b) are cross-checked, because CFBD's drive start/end scores are wrong on about 2% of drives (`drive_points` in `data_pack.py`), and every Tuesday run notes in the picks email how well the drive points add up to final scores (`drive_score_check`; never shown to the analyst). The pack isn't part of the prompt tag; each deep dive's pack is saved in `data_packs/`. FAIR_LINE fields written as a markdown list or in bold are read (`fair_line_field` in `pick_parser.py`, shared; every earlier write-up of both arms reads the same). **Every pass states its lean** (from Week 10, 2026; `si-deep-dive-05938496`, re-run `si-deep-dive-070b224a-rerun`; the operator's OK, Nov 3): each PASS block also gives LEAN (the side its fair line favors at the market's main number, or "none"), LEAN_PRICE, LEAN_WIN_PROB (chance and EV at that price) and HELD_BACK_BY (a few words), for the pass reviews; the ladder is unchanged and the parser still reads only the PASS line. **Deferrals choose their own re-run time** (from Week 10, 2026; re-run prompt now `si-deep-dive-070b224a-rerun`; the operator's design, Oct 27–31; `src/self_improving/reruns.py`): a DEFER block also gives RERUN_AT, a time in Eastern on :00/:15/:30/:45, no later than 90 minutes before kickoff, no earliest limit, one per bet type, chosen from when the release it waits for is due (WAITING_FOR names the release; the analyst may search). A missing, unreadable, off-grid or out-of-range time means Thursday 9:00 PM ET (or the latest allowed time, if earlier), noted in the email. `scripts/si_rerun_job.py` runs every 15 minutes and does nothing (no API calls, no email) unless a re-run is due; due re-runs run side by side, each taking a live line-path checkpoint `rerun_YYYYMMDDTHHMM` as its pick moment (the picks' and game records' pull timing is the same label), and see our books' lines at the week's earlier checkpoints (`our_books_boards` in `src/line_path.py` removes Pinnacle; the job script passes them in, so the deep-dive modules still never read the line path; a test plants Pinnacle prices and checks none get through). The first re-run may PICK, PASS, or move the re-run once (same block format; the new time is in that re-run's email); the second must PICK or PASS. A re-run that fails is tried again at the next quarter hour, and after two failures is left undecided. If the laptop is asleep at the time, launchd runs the job on waking; if nothing has run by 90 minutes before kickoff (plus 5 minutes' start-up grace, `too_late` in `reruns.py`: before Nov 24, 2026 a re-run due at exactly its latest slot was always marked missed), the bet is a pass. If a batch fails after deciding some bets, only the undecided ones go back on the schedule. One picks email per re-run time ("— Re-run Thu Nov 5, 8:15 PM ET"); the Tuesday email lists each deferral with its re-run time first. The Self-Improving Thursday 9 PM follow-up job was retired (`si_followup_job.py` does nothing from Week 10); the Control keeps its Thursday follow-up unchanged. Lessons count a deferred bet with the re-run that decided it; the line-path tables add a "Re-run" column (a re-run pick's own moment). Each deep dive also gets: the line movement from our own Sunday-noon odds pull (`sunday_lines.py`, chosen to come before the AP poll; CFBD opening lines are not used) to Tuesday (and Thursday); a CFBD data pack (`data_pack.py`: five ratings, opponent-adjusted and FBS-only no-garbage-time efficiency with FBS ranks, drives, pace, game log against the closing line, QB log, key players, kicking, and weather — the National Weather Service's hourly forecast at the stadium for the kickoff hour and the next three, with gusts and forecast rain, from `nws_weather.py` (api.weather.gov: free, no key; stadium locations and roofs from CFBD's venue list; CFBD's forecast is the fallback, and the pack says why), the operator's choice after the two Week 8 runs found different forecasts for Pitt–Miami; the Thursday follow-up rebuilds the pack, so it gets a fresh forecast); a read-only CFBD lookup tool (`cfbd_tool.py`, an MCP server; 9 lookups, 15 per deep dive, every call logged, key never shown to the model); lessons and case cards; and its own prompt (`prompts.py`, tag `si-deep-dive-<hash>`) with a MARKET_READ block and a PATTERN_CHECK line on each pick. Its emails say "[CFB Self-Improving]".
- **Everything is separate:** database, pick log, transcripts, reviews, results markers, backups, exports, rankings copy, emails, schedules, logs (`logs/self_improving_*.log`). Shared only: plumbing that must be identical (odds, grading, CLV, email/report builders) and public market data. The Self-Improving results job runs 15 minutes after the Control's and reuses the closing odds the Control's run saved.
- **What the Self-Improving arm learns from:** the operator-approved Week 5 lessons and cards (the seed; Week 6 uses them word for word and is never rebuilt), plus every review of its OWN earlier picks. Never the Control's reviews from Week 6 on (`rebuild_lessons` reads only the Self-Improving database; a test enforces this). The Control never sees lessons, cards or reviews. Cards leave out win/loss and the final score. Lessons are framed both ways (what went wrong and what worked), and the builder must keep the list balanced — at least two lessons on what the picks with closing-line support did well, cautions naming where the same setup worked — and never treat a book or exchange the analyst can see as the fair price (the operator's change, October 2026); from the Week 9, 2026 rebuild it also says when a lesson's examples lean heavily to one side of the total, with the count each way and how each side did against the close. From the Week 9 rebuild again (Oct 27, 2026, the operator's OK) the builder also gets **how the market closed on every bet the arm analyzed, picks and passes** (`market_outcomes` in `lessons.py`, replaced from the Week 11 rebuild by the value-based pass findings and removed from the code Nov 24, 2026: from the arm's own `games_analyzed`, whether the close moved toward the deep dive's fair line from the market it analyzed, in points, median of our books, never Pinnacle; spreads and totals, a deferred bet counted with its Thursday decision, moneylines left out); a lesson recommending caution must say how the passes closed next to the picks; a habit becomes advice only if the picks or passes that followed it closed better than those that didn't; and no lesson may set a blend weight or any other fixed weight, cut or threshold beyond the sizing ladder. The Week 8, 2026 lessons were edited by hand once with the operator's OK (lesson 6 rewritten with the arm's full Novig record, lesson 8 restated as patterns to repeat; `lessons-94b92d1f` → `lessons-52891e49`, the built version kept in `lessons/superseded/`). **Week 8, 2026 was run twice:** the first Self-Improving run (Oct 20, 11 PM; 1 pick, 1 deferral) was archived with `archive_picks.py --arm self_improving` (in `data/self_improving/archive/2026-10-20_week8-rerun-after-lessons-fix/`) and re-run at midnight, before any game, with the new prompt and lessons (4 picks); its picks' Tuesday line-path checkpoint is the 11 PM pull. Cards are written once and kept; the one exception is `si_rebuild_lessons.py --retire-cards-week N --reason ...` (operator's OK only), which moves a week's cards to `lessons/cards_retired.json` so the next rebuild writes them again from that week's newest reviews — used for Week 6, 2026 after its reviews were re-run under `cfb-review-bfd7d913` (the operator's choice, October 2026). The Week 5 seed cards are never retired, so they are the only cards with two CLV % numbers. If the Monday rebuild fails twice, last week's lessons are kept, plain cards are made from the reviews, and the picks email says so.
- **The Self-Improving prompt and lessons were drafted with the operator** (`data/self_improving/drafts/`). Change either only with the operator's OK; a prompt change gets a new version tag.

## Postseason (bowls and the CFP, from the 2026 postseason)

The operator's design (Dec 11–13, 2026; `src/postseason.py`, `scripts/postseason_job.py`):
- **Who runs:** the Self-Improving arm and the Option B test only. The Control is paused indefinitely; its jobs (and the Self-Improving Tuesday run and the Monday lessons rebuild) are listed under `schedules.paused` in `config.yaml`, which `install_schedules.py --install` honours, so a reinstall never switches them back on.
- **Categories (from ESPN's schedule, saved in `data/postseason/`):** `cfp` when ESPN's name includes "College Football Playoff" (it wins: a quarterfinal played as the Rose Bowl is CFP), else `bowl`; regular-season games are `championship`, `army_navy` or `regular`. Stored per analyzed postseason game in each arm's `postseason_facts` table.
- **What runs when:** a nightly job (`com.cfbagent.si-postseason` 11:00 PM, `optionb-postseason` 11:01 PM) analyzes every bowl kicking off within 96 hours (4 days, as Tuesday was to Saturday) and every CFP game from its round's run date (`CFP_RUN_DATES`: first round Dec 13 by hand, quarterfinals Dec 20, semifinals Jan 2, title game Jan 16) once both teams are on the board; each game once per arm, never within 2 hours of kickoff. Nothing due: no API calls beyond the board check, no email. `--list-only` shows what a run would analyze.
- **Each run:** its own checkpoint and pull timing `pre_YYYYMMDDTHHMM` (a timed label like `rerun_`; the pick moment; `main_timing` in `pass_outcomes.py` treats it as a game's main decision), taken for each week a due game falls in; each game is recorded under its own week. Lessons frozen at Week 15 (`lessons-0db85c90`); line movement from the most recent Sunday-noon pull; the data pack finds the game among CFBD's postseason games (and their weather) and adds each team's postseason results and days off.
- **Prompt (tags ending `-post`, `-rerun-post`, `-post-optionb`; the regular tags unchanged):** a "Game Type" note (bowls: "Rosters can change before bowls (opt-outs, transfer portal, coaching changes); confirm availability from current sources"), the real run timing in place of "Tuesday night", availability now including opt-outs and transfers, a re-run default of 24 hours before kickoff, and for CFP games two allowances: a weather deferral when no forecast covers kickoff yet, and a re-run that may be moved twice (`max_attempts` 3). A POSTSEASON_FACTS block (head-coach change, announced opt-outs/portal departures) is recorded with the days off in `postseason_facts`.
- **After the title game:** separate lesson sets for the CFP and for non-playoff bowls, built from the postseason reviews and kept for the 2027 postseason.

## Multi-Sport Support

The system supports multiple sports via The-Odds-API sport keys:
- `ncaaf` → `americanfootball_ncaaf` (primary — college football)
- `ncaab` → `basketball_ncaab` (men's college basketball)
- `ncaaw` → `basketball_ncaaw` (women's college basketball)

All data models, logs, and database tables include a `sport` field. Game filtering logic is sport-aware: CFB uses ranked-team scoping; basketball shows all available games.

**What "in scope" means for college football:** every game with at least one ranked team that hasn't kicked off when the job runs and starts before Monday 6 AM Eastern. Ranked means the AP Top 25 until the CFP rankings are released, then the CFP rankings instead (never both). **Also in scope whatever the rankings** (the operator's choice, Nov 29, 2026): every conference championship game and Army–Navy (`special_scope` in `src/game_filter.py`, matched to ESPN's schedule, whose notes name each championship; if ESPN can't be read, only Army–Navy is recognised). Both weekly jobs and the line path's predicted scope use it; the picks email lists these games. The optional early-season rule (weeks 0-3: also every Power-4 game) is off; `analysis.early_season_expanded_scope: true` in `config/config.yaml` turns it on.

## March Madness Analysis Workflow

When the operator asks you to analyze tonight's March Madness games (or similar), follow this end-to-end workflow. You are the analyst — you do the research and make the picks.

### Step 1: Pull odds and generate the analysis plan

Run the orchestration script. Include `ncaaw` if the operator wants women's games too. The operator will tell you the round name and which sports to include. If they provide a seeds file, pass it with `--seeds`.

```bash
source venv/bin/activate
python scripts/run_analysis.py --sports ncaab ncaaw --round "Sweet 16" --season 2026
```

This pulls live odds, filters to today's games, and writes `data/analysis_plan.md` with a full prompt for each game. Read that file — it contains the games and odds tables.

### Step 2: Analyze each game

Read `data/analysis_plan.md`. For each game listed:

1. **Use web search** to research both teams — recent performance, injuries, advanced stats (KenPom/NET for men's, HerHoopStats/NET for women's), tournament results so far.
2. **Work through the analysis framework** in the prompt: team performance, key stats, personnel, matchup dynamics, situational factors, and market analysis.
3. **Produce a PICK or PASS** for each bet type (spread, total, moneyline) using the exact structured output format:

```
---
GAME: Away Team vs. Home Team
BET_TYPE: spread | total | moneyline
SELECTION: Team +2.5
BOOK: FanDuel
ODDS: -110
CONFIDENCE: low | medium | high | very_high
UNITS: 0.25 | 0.5 | 1.0 | 1.5 | 2.0
KEY_FACTORS:
- factor 1
- factor 2
- factor 3
PRIMARY_RISK: one sentence
SOURCES: url1, url2
REASONING: 2-3 paragraph explanation
---
```

For passes:
```
---
GAME: Away Team vs. Home Team
BET_TYPE: spread | total | moneyline
PASS: One sentence explaining why there's no value.
---
```

**Important analysis guidelines:**
- Do NOT force picks. Passing is valid and valuable.
- Be specific about which sportsbook has the best line.
- Reference the actual odds from the odds table — don't guess.
- Max 2.0 units per pick. Unit sizing: low = 0.25u, medium = 0.5u, high = 1.0u, very_high = 1.5u, max = 2.0u.
- Judge each game on its own. There is no weekly limit on total units or on the number of high-confidence picks, and a pick is never sized or skipped because of picks on other games.

### Step 3: Parse the picks, get the operator's OK, then log

**Ask before logging.** In any interactive or on-demand run, parse the picks, show the operator a table of them (game, selection, book, odds, units, one-line reason) plus any rejected picks, and wait for their OK before calling `log_picks` or sending the email. Picks are append-only, so a logged pick can't be taken back. If the OK comes much later than the odds pull, pull odds again and re-parse against the new snapshot first. Only the scheduled weekly job logs without confirmation.

After completing all analyses, collect ALL the structured pick/pass blocks from your analysis output and parse them:

```python
import json
from src.pick_parser import parse_analysis
from src.pick_logger import log_picks, log_session

# Paste or reference all structured output blocks
analysis_text = """..."""  # All --- delimited blocks

# The odds snapshot this session's analysis plan was built from
# (its path is on the "Odds snapshot:" line at the top of data/analysis_plan.md)
games = json.load(open("data/odds_snapshots/<snapshot file>.json"))["games"]

result = parse_analysis(
    analysis_text,
    sport="ncaab",  # or "ncaaw" / "ncaaf" — parse each sport separately
    week=0,
    season=2026,
    games=games,                 # ties each pick to the real game and checks its odds
    model_version="<model id>",  # the Claude model actually doing the analysis
)

# STOP HERE: show result.picks and result.errors to the operator and wait for their OK.

logged = log_picks(result.picks)

# Record passes and rejected picks so the email can show them (once, after the final parse)
log_session("ncaab", 0, 2026, result.passes, result.errors)
```

Always pass `games`. Each pick is then matched to the real The-Odds-API game (ID and kickoff time) and checked against the snapshot: the book must have odds for that game, and the line and price must be exactly what that book was offering. Picks that fail are left out of `result.picks` and explained in `result.errors` — fix the block (never the snapshot) and parse again. Any rejection still standing at the final parse must be passed to `log_session` so it is listed in the picks email with its reason; rejected picks are never dropped silently. Logging the same game and bet type twice is skipped automatically, so re-running is safe.

Do this for each sport analyzed. Confirm to the operator how many picks were logged, and report any `result.errors`.

### Step 4: Send the email

```bash
python scripts/send_picks_email.py --week 0 --season 2026 --sport ncaab --round "Sweet 16"
```

If the operator hasn't configured email yet, use `--dry-run` to show them the formatted summary instead.

If both men's and women's picks were logged, send separate emails per sport or inform the operator and let them choose.

### Quick-start one-liner for the operator

The operator can trigger this entire workflow by telling you something like:

> "Analyze tonight's Sweet 16 games — men's and women's. Pull the odds, research each game, make picks, and email me the summary."

You should then execute Steps 1-2 autonomously, checking in with the operator only if you need seeds or if there are ambiguities about which games to analyze. Stop before logging (Step 3) to get the operator's OK on the picks, then log and send the email.

## Code Style

- Use type hints throughout
- Use Pydantic models for all data structures
- Keep functions focused and well-documented with docstrings
- Use logging module (not print statements) for operational output
- Print statements are acceptable for CLI user-facing output only
- Handle all API errors gracefully with retries where appropriate

## Testing

- Unit tests in `tests/` directory
- Test P&L calculations thoroughly — this math must be correct
- Mock API calls in tests (don't burn real credits)

## Git

- `.gitignore` must include: `config/config.yaml`, `data/`, `*.db`, `__pycache__/`, `.env`
- Commit `config/config.example.yaml` as a template
- Commit `data/.gitkeep` files to preserve directory structure
