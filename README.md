# Claude Beats the Odds

A paper-trading research project: can a frontier LLM, given real sportsbook odds and the open web, find college football bets that beat the closing market? **No real money is wagered.** Every pick is logged at the price available when it was made, then graded and scored against the closing line.

The project was built by a non-developer working with Claude Code, which wrote the code and manages the git history. Feedback on structure, testing, reliability and anything that looks fragile is very welcome.

## How it works

The 2026 season runs on a fixed weekly cycle, scheduled on a Mac with `launchd` (`scripts/install_schedules.py`):

| When (ET) | Job | What it does |
|---|---|---|
| Tue 11 PM | `weekly_job.py` / `si_weekly_job.py` | Pull odds for every game involving a ranked team, run one headless Claude "deep dive" per game (web research, a fair line, then PICK / PASS / DEFER per bet type), parse and validate the picks against the odds snapshot, log them, email a summary |
| Thu 8 PM | `followup_job.py` / `si_followup_job.py` | Re-run only the bets deferred on Tuesday for specific pending news (injury, weather) |
| Sun / Mon 2 AM | `post_mortem.py` | Grade picks from final scores, pull closing lines, compute closing-line value (CLV), email results |
| Sun / Mon 10 AM | `review_job.py` | A headless after-action review of each graded pick, with a verdict from a fixed list (variance, misjudged, poor_number, ...) |
| Mon 12 PM | `si_rebuild_lessons.py` | Self-Improving arm only: turn its own reviews into lessons and case cards for next week |

**The main metric is CLV %**: the pick's decimal odds divided by the closing decimal odds for the same bet, minus 1. It is measured at the pick's own book and against the median across books. Win/loss over one season is mostly noise, so CLV is the signal. Pinnacle's closing price, with the bookmaker margin removed, is a secondary "fair price" benchmark. Only books legal in New York can be picked.

### Two arms

From Week 6 the experiment runs two pipelines side by side on the same games:

- **Control:** the original method, frozen for the season. `tests/test_control_freeze.py` fails if its prompt, tools or folders change.
- **Self-Improving:** the same model and schedule, plus a CollegeFootballData.com data pack, a read-only CFBD lookup tool (an MCP server), its own line-movement history, and lessons and case cards built from reviews of its *own* past picks. It sizes bets from an explicit expected-value ladder.

The two arms share plumbing (odds, grading, CLV, email builders) but nothing else: separate databases, logs, schedules and emails. `src/arms.py` holds the per-arm settings, and `scripts/compare_arms.py` compares them game by game.

## Repository layout

```
src/                  core library
  odds_client.py        The-Odds-API client (credit-conscious)
  exchange_fees.py      Kalshi fee adjustment + screening of fake/empty prices
  game_filter.py        which games are in scope
  deep_dive.py          builds a deep-dive prompt, runs headless Claude, retries
  claude_runner.py      subprocess wrapper around the `claude` CLI
  pick_parser.py        parses the structured PICK/PASS blocks; checks every pick against the odds snapshot
  pick_logger.py        append-only logging to SQLite + JSON
  weekly_job.py         Tuesday orchestration (Control)
  followup_job.py       Thursday deferral re-runs
  results_job.py        grading, closing lines, CLV, results email
  grading.py            win/loss/push and P/L math
  review_job.py         after-action reviews
  corrections.py        the only way to fix a logged pick's metadata (audited)
  exports.py            CSV exports and the category labels used in reports
  self_improving/       everything specific to the Self-Improving arm
scripts/              CLI entry points (each has usage notes in its docstring)
tests/                pytest suite (36 files, all external APIs mocked)
config/               config.example.yaml (the real config.yaml is git-ignored)
```

## Where to start reading

1. **`PROJECT_SPEC.md`**: the original specification. Some details (timing, book list) have since changed; `CLAUDE.md` is current.
2. **`CLAUDE.md`**: the living rules of the project: design decisions, invariants (picks are append-only, the Control is frozen, reviews never reach the Control) and every command. It is written as instructions for Claude Code, so it reads more like a policy document than a guide.
3. **`src/weekly_job.py` → `src/deep_dive.py` → `src/pick_parser.py`**: the path from odds to logged picks.
4. **`src/results_job.py`**: grading and CLV, the most data-sensitive code.
5. **`src/self_improving/prompts.py`** and **`src/analysis_prompts.py`**: the prompts the analysts see.

## Running it

```bash
python -m venv venv && source venv/bin/activate
pip install -r requirements.txt pytest
python -m pytest            # 572 tests, no network or credits needed
```

Real runs need keys this repo doesn't contain: The-Odds-API (paid tier), a CollegeFootballData.com key, a Claude Code login token, and SMTP settings. They go in `config/config.yaml` and `.env`; see `config/config.example.yaml` and `.env.example`. The `data/` folder (databases, picks, transcripts, reviews, results) is git-ignored, so this repo has code and docs only, no results.

Requires Python 3.11+ and the Claude Code CLI for headless runs.
