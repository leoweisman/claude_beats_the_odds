# HANDOFF — current state

Loaded into every session through `CLAUDE.md`. Holds only what changes week to week; standing rules live in `CLAUDE.md`. Rewritten as work happens (see "Session handoff" in `CLAUDE.md`); earlier versions are in git history.

*Last updated: Sat Oct 31, 2026 (evening).*

## Pending changes (as of Sat Oct 31 evening)

Done Oct 31 on the test branch `si-totals-test` only (the operator's OK; Option A and the email-only check, as recommended), 636 tests pass, prompt tags unchanged (`38547e24` / `800b0429`; the pack isn't part of the tag):
1. **Refined drive rule** (`0d7ea63`): adds a previous-drive check and takes a touchdown's extra point from the next drive's start. Weeks 1–8: 7 team-games 1–3 points over the final (was 9), 1 more than 14 short (New Mexico Wk 5, +15; was 3). Teams with negative "points not scored by the offense": 2, both −0.17 (Oregon State, UCF). Plus a **drive-vs-final check** in the picks email's run notes every week (never in the pack).
2. **SP+ line** (`0d7ea63`): pack section 1 says what SP+ offense, defense and overall mean and gives CFBD's national averages (offense 26.5, defense 25.9).
3. **Parser fix** (`0c3d3fa`): FAIR_LINE fields written as a markdown list or bold are read. Every saved write-up (79 Control, 93 Self-Improving, 65 test) reads exactly as before, except the one variance-test run it was for.

Not yet in master: the live Week 10 run uses master, so none of 1–3 reaches a real deep dive until the merge (4) or a separate copy to master (the operator's call).

Still awaiting the operator's OK:
4. **Merge the test branch into master:** C (section 3b, every point counted) and D (OWN_SPREAD / OWN_TOTAL), with 1–3; test prompt `38547e24` / follow-up `800b0429` vs master `2dfa8e1c`. New prompt tag; update CLAUDE.md.
5. **Deferral timing** (Self-Improving, Week 10 on): the operator's design below, held until after Thursday's follow-up (now passed).

Open for later: re-review Weeks 6–8 with the line path before the Week 10 rebuild (Mon Nov 2, 12 PM); Pinnacle-fair EV per checkpoint for reviewers; a 2 AM retry after a short wake (watch item 8); a CFBD data check re-run every few weeks.

**Current CLV, Sat Oct 31, 2:43 AM** (14 credits, 13,785 left): Control 12 picks +2.3% book / +5.8% median / +1.0% Pinnacle fair; Self-Improving 5 picks +0.7% / +5.3% / −0.1%.

## Current state

- **Season:** 2026, Week 8 graded; both arms' results and review emails sent. Week 9 runs Tue Oct 27.
  - Control: 5-5-0, −0.24u (10 picks).
  - Self-Improving: 1-3-0, −0.74u (4 picks, from the re-run). The first run (1 pick, 1 deferral) was archived in `data/self_improving/archive/2026-10-20_week8-rerun-after-lessons-fix/`.
  - Neither arm deferred anything, so there were no Week 8 follow-ups.
- **Week 8 results fix-up (Oct 25, by hand, the operator's OK):**
  - At 2 AM, The-Odds-API timed out on the noon games' closing pull, so 5 Control picks had no closing lines and the Control email was held.
  - The line-path step timed out in both arms.
  - The Friday 9 PM checkpoint was missed: the laptop had no internet at 9 PM.
  - The Control's 10 AM reviews ran without CLV on those 5 picks. They weren't emailed.
  - Evening, in this order: `line_path.py --fill --week 8` (~440 credits), `post_mortem.py` (70 credits; email sent), `review_job.py --week 8 --rerun` (10 new reviews; only the new ones were emailed).
  - The re-run changed 3 verdicts: LSU −7.5 variance → poor_number; BYU–UCF Under 43.5 poor_number → misjudged; Pitt–Miami Under 50.5 confidence low → medium.
  - Credits left: 13,912.
  - The Self-Improving results email went out before the line path was filled; it was re-sent complete on Oct 27 (subject "[Resend]", bold note at the top, no API calls).
  - **Cause (from the Mac's power log):** the laptop was asleep on battery both times, so the jobs ran only during brief dark wakes. Fri 9 PM: the checkpoint ran at 9:13 in a 2-second wake with no network (DNS failure). Sun 2 AM: requests hung for 16–21 minutes while asleep, then all failed at 2:39 AM when a charger was plugged in and the Mac fully woke; everything after that worked at once. It wasn't The-Odds-API.
- **Version tags:**
  - Control deep dive: `cfb-deep-dive-fe8dd15c` (frozen).
  - Self-Improving deep dive: Week 8 ran on `si-deep-dive-3f233df0`. **Week 9 will run on `si-deep-dive-2dfa8e1c`** (follow-up `si-deep-dive-488d1b5d-followup`), made Oct 27 evening: `a3cc188d` (the caution fix) plus a new opening line, the line as "a strong estimate and your benchmark" instead of "starting assumption is that the line is roughly right" (the operator's choice). `a3cc188d` never ran. `d36c1a0b` ran only in the Oct 26 full test (dry run, nothing logged). The intermediate tags `7c263d35`, `273d5da3` and `916f4360` never ran.
  - Week 8 lessons: `lessons-52891e49` (hand-edited). Week 9 lessons: **`lessons-df3fbece`** (rebuilt again Oct 27 with the new builder rules, 8 lessons, 33 cards); `lessons-b13c6ebd` (built Oct 26) is in `lessons/superseded/`.
  - Review prompt: `cfb-review-bfd7d913`; Week 9 reviews onward use `cfb-review-2df126af` (adds the line path).
- **New for Week 9 (Self-Improving only):**
  - **Totals sized both ways:** defensive injuries count too, offenses and defenses are compared with similar opponents in both directions, and the garbage-time note is neutral.
  - **Format example** shows both an Over and an Under.
  - **Weather:** the NWS hourly forecast at the stadium is in pack section 8, with CFBD as the fallback, and the prompt names it as the primary source.
  - **Availability:** pack section 9 lists when each team's availability reports are due, and the prompt asks the analyst to confirm the starting QB from a current source.
  - **Lessons builder:** flags when a lesson's examples lean to one side of the total. First used at the Monday Oct 26 rebuild.
- **Week 9 test run and the caution fix (Oct 26–27):**
  - **The test:** a full Self-Improving dry run on `d36c1a0b` (Mon Oct 26, current lines, emailed as a rehearsal to both recipients) made 1 pick in 18 games: Under 44.5 in Nevada–UCLA, 0.25u. It had 51 passes and 2 deferrals.
  - **Its fair totals:** −0.36 below the market on average (12 below, 1 above, 5 the same).
  - **The test files:** `/private/tmp/claude-501/…/scratchpad/si_test_week9/`, a temporary folder.
  - **What the write-ups showed (the operator's request):**
    - The analysts' own totals ran about 1.3 points under the market before a 65–80% blend toward the market. They compared offenses with "decent defenses" only, used regulation-only scores, set aside high-scoring games as flukes, and left defensive and return points out of drive-by-drive estimates.
    - Caution came from layered adjustments: the blend (which the lessons had turned into a 60–80% rule), then further pattern cuts, line movement read as a reason to pass in every direction, and edges available only at low-margin books discounted.
    - 18 passed bets stated EV between +0.1% and +0.8%.
  - **The fix (the operator's OK):** prompt `si-deep-dive-a3cc188d` (see CLAUDE.md). The Control is unchanged.
  - **The operator's goal:** about 7+ picks a week arrived at naturally, with no quota of any kind.
  - **Done Tue Oct 27 morning (the operator's OK):**
    - **Parser fix** (`73f131f`): a typographic minus or en dash in FAIR_LINE is read as a minus. "Notre Dame −30" had been read as +30 in the test. None of the 117 real fair lines saved so far used one.
    - **Lessons builder** (`7c04bf2`): sees how the market closed on every analyzed bet, picks and passes; may not set a blend weight; a habit becomes advice only if the record supports it. New `--rebuild --reason` option.
    - **What the pass outcomes show (Weeks 6–8):** where the fair line differed from the market, the close moved toward it on 30 of 55 passes (8 away; about +0.6 pts on average) but on only 7 of 22 picks (9 away; about −0.1). Totals with the fair total above the market moved toward it 7 of 10 times.
    - **Week 9 lessons rebuilt again:** `lessons-df3fbece`. The first attempt hit Claude's output limit; Claude Code continued it in a second message, which the builder couldn't read. Fixed in `fead2c5` (the runner keeps all text; only the builder uses it). The second attempt succeeded. No deep dive or review has ever hit this limit.
    - **The new lessons:** the "60–80%" blend is now described as a habit that hasn't shown an effect (picks whose cards describe a blend: 6 positive / 5 negative vs. 5 / 7 without). Pass outcomes are cited in most cautionary lessons (passes moved toward the fair line 30 of 55, picks 7 of 22). Lesson 7 names the unders lean. Two lessons on what worked (2 and 8).
  - **Second full test (Oct 27, 9:36–10:15 PM, `2dfa8e1c` + `lessons-df3fbece`, dry run, emailed):** 5 picks in 18 games (yesterday 1), all 0.25u at Novig at stated EV +2.8% to +3.6%: Unders 36.5 (Wisconsin–Iowa), 44.5 (Nevada–UCLA), 50.5 (Mississippi State–Texas), and Northwestern +3.5 and ML at Oregon (one view, two bets). 1 deferral (USC–Ohio State rain), 48 passes. Fair totals −0.28 (11 below / 5 same / 2 above; yesterday −0.36, 12/5/1). Positive-EV passes 15 (6 between +0.5% and +1%; yesterday 19 and 10). No ladder violations, no heavy-favourite moneylines. The analysts still chose 60–80% blend weights unprompted. Files: scratchpad `si_test_week9_oct27/`.
  - **Real Week 9 runs (Oct 27, 11 PM):** Control 12 picks; Self-Improving 5 picks (same five as the test; Northwestern +3.5 and Under 50.5 now 0.5u) and 1 deferral (Virginia–Wake Forest total, Thursday 9 PM).
- **Totals test, Wed Oct 28 after midnight (the operator's OK):** C and D from the totals discussion, on branch `si-totals-test` in a separate worktree (`../claude_beats_the_odds_totals_test`, with `data/`, `config.yaml`, `.env` and `venv` linked to this folder), so this folder and Thursday's real follow-up are untouched.
  - C: data pack section 3b, scoring with every point counted (points per game, game total, drives, points per drive, non-offensive points; FBS games, garbage time and overtime included); the prompt says to take scoring levels from it.
  - D: OWN_SPREAD / OWN_TOTAL in the FAIR_LINE block, stored in `si_game_extras` (`own_home_spread`, `own_total`).
  - Prompt `si-deep-dive-38547e24` (follow-up `800b0429`). Dry run of all 18 games, 9 at a time, emailed with an explanatory note. Merge into master only after Thursday's follow-up, and only with the operator's OK after the results.
  - **Result (12:25–12:46 AM, 21 minutes at 9 at a time):** 3 picks (Wisconsin +3.5, Under 36.5 Wisconsin–Iowa, Under 50.5 Mississippi State–Texas) and 1 deferral (Northwestern–Oregon); Nevada–UCLA passed. OWN_SPREAD and OWN_TOTAL were stated in all 18. Own totals −1.04 vs the market (12 below / 3 same / 3 above), about the same as the Oct 27 test (about −1.0), so section 3b showed no effect; fair totals −0.26 (10 / 7 / 1). Files: scratchpad `si_totals_test_oct28/`.
  - **Test-setup flaw:** the dry run's database copy already held the real Week 9 records, so its game records and two duplicate picks were skipped, and the email's picks table listed the 5 real picks plus the test's one new pick (its game-by-game sections were the test's own). Future dry runs in a week that already ran need that week's rows removed from the temporary copy first.
- **Deferral timing, the operator's design (Oct 27–28; build after Thursday's follow-up, for Week 10 on; Self-Improving only):**
  - The deferral names the release it waits for (the analyst may search) and a re-run time on :00/:15/:30/:45, Eastern. No earliest limit; latest 90 minutes before kickoff. One time per bet type; a game's bet types may re-run at different times.
  - The deferral wording changes from "news expected by Thursday" to news expected before the chosen time.
  - The re-run sees the line path up to that moment (our books only, never Pinnacle) and gets a live line-path checkpoint as its pick moment.
  - The first re-run may pick, pass, or reschedule once; the reschedule is emailed at once. The second re-run must pick or pass (still ambiguous = pass).
  - One picks email per re-run. Re-run times must be obvious in the Tuesday email.
  - Laptop asleep at the time: run as soon as it wakes; pass if nothing has run by the latest time. Missing, invalid or off-grid time: Thursday 9:00 PM, noted in the email.
  - Re-runs at the same time run in parallel (cap high enough that they rarely queue). The Control keeps its fixed Thursday 9 PM follow-up.
  - **Open for later:** how the fair total is built (from scratch vs. from the market-implied total; drive-by-drive).
- **Arm comparison split (Oct 28, `98775f9`, the operator's OK):** `compare_arms.py` now splits each arm's closing value into the price at the pick and the market's move from pick to close (Pinnacle fair and median, from the line path). Weeks 6–8, Pinnacle fair: Control −1.5% at pick / −0.3% at close / +1.0% move (14 toward, 16 away); Self-Improving −1.0% / +0.1% / +1.2% (13 / 10). Report only; no job or deep dive sees it.
- **Current CLV, Self-Improving Week 9 (Wed Oct 28, 3:55 AM, 7 credits, 13,884 left):** unit-weighted +0.4% at book, +4.9% median, −0.3% Pinnacle fair.
- **How the totals test built its totals (Oct 28 read of all 18 write-ups):** section 3b was used in at least 8. A plain 3b total (each offense's points averaged with the opponent's points allowed) runs +1.6 above the market on average (11 of 18 above), but the analysts' own totals ran −1.0, so the lean comes in after the data. The SP+-based totals the analysts work out ran below the market in most games that stated one. Regulation-only scoring or discounted overtime is still in 3 write-ups, despite the prompt.
- **SP+ totals check (Oct 28, offline, no credits; scratchpad `sp_totals_check.py`):** the analysts turn SP+ into a total assuming a national average of 27–28.5 points a team (9 of 9 games checked). The pack doesn't give one, and SP+'s own centre is 26.5 (real 2026 FBS scoring 26.2), so their SP+ totals run 2–4 points low. Done correctly, SP+ runs +2.1 above the market (50 of 70 games, Weeks 6–9) but shows no information: the close moved −0.04 of the gap (17 toward / 20 away), and finals landed on the wrong side 37 of 52. Final scores ran 1.5 under the market in Weeks 6–8 (52 games; noise is about ±2). So B can't simply be SP+.
- **CFBD data audit (Oct 29, scratchpad `cfbd_audit.py` / `cfbd_audit_report.md`; cache plus ESPN, no credits):** final scores match ESPN in 448 of 448 FBS games and our graded scores in 119 of 119. Closing lines in the game log match our own closes (mean gap 0.15 pts spread, 0.21 total; one 1.5-point spread gap). SP+ matches our cfbupdate copy exactly. No impossible values in box scores, advanced stats, havoc, passing or usage. Every FBS team is in every rating. The only real problem is the drive scores (2.0% of drives). A refined rule, tested offline and not yet applied, leaves 7 team-games 1–3 points over and 1 gap over 14 (was 9 and 3). Apply it to the test branch after the variance test. CFBD's SP+ feed has a `nationalAverages` row (offense 26.5, defense 25.9) the pack doesn't show; it's the fix for the analysts' SP+ conversion.
- **Variance test (Oct 29, 12:13–1:35 PM; the operator's design):** 5 games × 5 runs, test-branch prompt `38547e24` with the drive fix, odds 12:12 PM (3 credits), no deferral section, nothing logged or emailed. 24 of 25 runs completed; Northwestern–Oregon run 2 hung when the laptop slept on battery and was stopped. Run-to-run spread (SD): own total about 0.75 pts, blended fair total about 0.2, fair spread 0–0.2, win % 0–0.3. Own totals were below the market in 21 of 24 runs (Boise State–Texas State the exception); game averages −0.1 to −3.1. Decisions: 6 of the 15 bet types flipped between pick and pass across runs (Nevada–UCLA Under 2/5, Wisconsin–Iowa Under 3/5, Wisconsin ML 2/5, Mississippi State–Texas Under 1/5, Nevada +22.5 1/5, Northwestern–Oregon Under 1/4). Northwestern +3.5 and ML were picked 4/4, at varying units. Boise State passed 5/5. One Wisconsin–Iowa run wrote FAIR_LINE as a bulleted, bold list and the parser read nothing from it (a parser fix for master, needs the operator's OK). Scratchpad `variance_runs.py`, `variance_oct29/results.json`.
- **Data bug found (not fixed; needs the operator's OK):** CFBD's drive records have a wrong start or end score on about 2% of drives (346 of 1,036 games), so points worked out by subtracting them are off. Section 3b (test branch only) shows impossible negative "points not scored by the offense" (6 of 36 teams), and two analysts misread them (Ohio State–USC added 1 point for it). The live pack's "points per trip inside the 40" (section 3, Self-Improving only, since Week 6) uses the same subtraction: about 0 on average, but 46 of 267 teams are off by 0.25 or more and 12 by 0.5 or more. The Control is unaffected.
- **Totals to revisit (Oct 28 afternoon):** merging D (recommended) and C from `si-totals-test`, after Thursday's follow-up only. Ideas offered: a totals-only test prompt, no-web replays of Weeks 6–8, measuring run-to-run noise.
- **New for both arms:**
  - The "Fair total vs. market" check is in the results emails and season report.
  - Thursday follow-ups moved to **9:00 PM ET** (launchd reinstalled Oct 22).
- **Models:** every agent runs `claude-opus-5-5` with the 1M window (the default; verified in the session logs). Jobs run at xhigh effort. Claude Code auto-updated to 2.1.309 (Week 8 reviews onward; Week 8 picks ran on 2.1.299). Each pick and review records its version.
  - **The Control's scan is now pinned at medium** (Oct 22). The operator changed their own default to high, and the scan was the only call without an explicit effort. Deep dives, follow-ups, reviews and the lessons rebuild were already pinned at xhigh.

## Coming up

| When (ET) | What |
|---|---|
| Mon Oct 26 | Done: final results runs and review runs had nothing to do (as expected). Lessons rebuilt at 12:15 PM: `lessons-b13c6ebd`, 8 lessons, 4 new cards (33 in total), with the new over/under counts. |
| Tue Oct 27, 11:00 PM | Done: Week 9, both arms. Control 12 picks (email 11:33 PM); Self-Improving 5 picks, 1 deferral (email 11:42 PM) |
| Thu Oct 29, after 12:00 PM | **Raise with the operator in the first session after noon:** deferrals choosing their own re-run time (PROJECT_SPEC "Proposed future updates") |
| Thu Oct 29, 9:00 PM | Follow-ups, only if something was deferred (Self-Improving: Virginia–Wake Forest total) |

## Watch items

1. **Unders lean.** In the Week 9 Self-Improving results, the fair-total average should move toward 0 without "above" outnumbering "below." The Control's baseline is about −1.0 pts (39 below / 11 above); the Self-Improving arm's was −0.3 (27 / 10). **Week 9 real run (at analysis): Self-Improving −0.42 (14 below / 0 above / 4 same), not better; Control −1.60 (17 / 1).** Significance check (Oct 29, scratchpad `total_bias_test.py`): below the market is certain in both arms (p < 0.001, every week). Below the close: Control yes (−0.91, p ≈ 0.001); Self-Improving not shown (−0.26, p ≈ 0.16). Against final scores nothing can be shown: about ±4 pts of noise with 52 games, and a 1-point bias would need about 850 games.
2. **Lesson 6.** Week 8 results test it: the Control's Novig-only picks against Pinnacle fair.
3. **Week 9 Self-Improving deep dives.**
   - The NWS weather section is present with no fallback notes in the picks email.
   - Section 9 and the QB line are used.
   - The pick count and over/under mix, on the second run of the binding ladder.
   - Does section 9 change how the analysts research availability? That decides a parked idea: see PROJECT_SPEC "Proposed future updates", which carries the operator's condition.
4. **Archived Pitt–Miami pick** (Self-Improving Under 50.5, Novig −106). The operator may want its closing CLV noted, outside the database. The Control holds the same bet at Caesars −106, so the Control's Pinnacle figure is effectively the same.
5. **Prompt size.** Week 9 is estimated at about 90k characters (about 22–25k tokens). Confirm with `python scripts/token_usage.py --week 9 --arm self_improving`.
6. **Card count.** Revisit around Weeks 10–11; each reviewed pick adds about 1.3k characters.
7. **Kalshi and Novig** NY availability.
8. **Odds-API timeouts at 2 AM** (Oct 25): caused by the laptop sleeping on battery (see above). A retry could still help after a short wake; needs the operator's OK. Also, the job's "waiting for the remaining games" message showed when every pick was graded but closing lines were missing, so it was misleading.
9. **Line path for reviewers:** built Oct 27 (review prompt `cfb-review-2df126af`, both arms, from Sunday's Week 9 reviews). Our books only; Pinnacle filtered out. Open: whether to re-review Weeks 6–8 with it before the Week 10 rebuild, and whether to add the Pinnacle-fair EV per checkpoint (the operator's call).

## Recent decisions (Oct 19–22)

- **Week 8 Self-Improving rework:** lesson 6 rewritten, lesson 8 restated, the ladder made binding, and the lessons builder now has to keep the list balanced. The Week 8 run was archived and re-run.
- **Unders investigation.** The finding: the deep dives' own fair totals sit below the market (Control about −1.0, Self-Improving about −0.3). Book prices are symmetric, and the lean showed no predictive value. Fixes went in the Self-Improving prompt and builder, and the monitor in both arms. The Control stays frozen.
- **Line-by-line review of the Self-Improving prompt.** Reviews track Pinnacle CLV, not results: 9 of 9 positive-CLV picks were rated sound, 10 of 10 negative were rated flawed. The main loop risk is that only picks get reviewed, never passes. A fix that reviews passes is possible later, but needs code.
- **Weather now comes from the NWS API** (free, no key). CFBD's dome list has two errors, overridden: Hinchliffe and Orlando City / Inter&Co.
- **Conference availability reports.** No feed of the reports themselves will be built: six different sites, and nothing is out by Tuesday night. Only the report schedule goes in the pack.
- **Session handoff:** this file, the update-as-we-go rule, and an after-compaction reminder hook (all Oct 22).

## Git

- All commits through `7ed121d` were pushed Oct 22.
- All master commits through `fed660f` were pushed Oct 28 (the operator's request). The `si-totals-test` branch (worktree `../claude_beats_the_odds_totals_test`) is local only and not merged. Push only when the operator asks.
- Unpushed on master: `cb0d101`, `98775f9` (compare_arms split), and the handoff commits after it (`cbcb03d` through this one). Branch `si-totals-test` has `e600084` and `7f59f37` (drive fix), local only.
