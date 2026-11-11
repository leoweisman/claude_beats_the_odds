# HANDOFF — current state

Loaded into every session through `CLAUDE.md`. Holds only what changes week to week; standing rules live in `CLAUDE.md`. Rewritten as work happens (see "Session handoff" in `CLAUDE.md`); earlier versions are in git history (the long Oct 25–31 notes on the Week 8 fix-up, the Week 9 tests, the totals investigation and the variance test are in the version before `merge: Self-Improving deferrals choose their own re-run time`).

*Last updated: Tue Nov 10, 2026 (10:10 PM ET).*

## Current state

- **Season:** 2026, Week 9 games finish tonight (Oct 31); results Sun Nov 1, 2:00/2:15 AM. Week 8: Control 5-5-0, −0.24u; Self-Improving 1-3-0, −0.74u.
- **Current CLV, Sat Oct 31, 2:43 AM** (14 credits, 13,785 left): Control 12 picks +2.3% book / +5.8% median / +1.0% Pinnacle fair; Self-Improving 5 picks +0.7% / +5.3% / −0.1%.
- **Week 10 Self-Improving changes, merged Oct 31 evening (the operator's OK; details in CLAUDE.md, "Two arms"):**
  - Totals work (`5941fa4`): pack section 3b (every point counted), OWN_SPREAD / OWN_TOTAL, the refined drive-points rule plus a drive-vs-final check line in the Tuesday email's run notes, the SP+ definitions and national averages (26.5 / 25.9) in pack section 1, and the FAIR_LINE parser fix (bold / bulleted lists). Tested on Week 9 games (dry run and variance test).
  - **Deferrals choose their own re-run time** (`merge: Self-Improving deferrals…`): RERUN_AT in the DEFER block; `scripts/si_rerun_job.py` every 15 minutes; one move allowed; re-run checkpoints `rerun_YYYYMMDDTHHMM` in the line path; our-books-only earlier checkpoints shown to the re-run. **Schedules installed Sun Nov 1, 12:13 AM** (13 jobs; the 15-minute re-run job loaded, the Self-Improving Thursday follow-up removed). Shared outputs (line-path tables, review line paths, exports, fair-total lean) checked identical to the old code on real Weeks 6–9 data, apart from one line of season-report wording.
  - So far every deferral, in both arms, ended in a pass (Weeks 6–9: Control 9 bet types in 9 games, Self-Improving 7 in 5). The operator wants to see whether chosen times lead to picks.
  - **Not rehearsed end to end yet.** Plan: Monday after the new AP poll, a Self-Improving dry run on a few Week 10 games (`si_weekly_job.py --dry-run --max-deep-dives 3`), then `si_rerun_job.py --dry-run --as-of <a re-run time> --root <that run's temp folder>`. It costs a few odds credits and some usage. It covers the totals changes and the re-run path together.
- **Version tags:**
  - Control deep dive: `cfb-deep-dive-fe8dd15c` (frozen; unchanged by all of the above).
  - Self-Improving: Week 9 ran `si-deep-dive-2dfa8e1c` (follow-up `488d1b5d`). **Week 10 runs `si-deep-dive-05938496`** (re-runs `si-deep-dive-070b224a-rerun`) = test-branch `38547e24` plus the re-run deferral section plus every pass stating its lean (added Nov 3, 9 PM; 2-game dry run OK). Also fixed Nov 3: a non-JSON CFBD reply (seen on a game preview) no longer stops a whole run.
  - Lessons: Week 10 `lessons-529a4979` (38 cards); Week 11 `lessons-b92053aa` (47 cards).
  - Review prompt: `cfb-review-1dbe43b5` (both arms from Week 10; Self-Improving Weeks 6–9 re-reviewed under it). Control Weeks 6–9 keep their older reviews (they feed nothing).
- **Models:** `claude-opus-5-5`, 1M window; jobs at xhigh; the Control's scan pinned at medium.
- **Test worktree removed** Sun Nov 1 (links unlinked first; real data checked unchanged); merged branches `si-totals-test` and `si-reruns` deleted.
- **Reviews and lessons (done Nov 3):** review prompt `cfb-review-1dbe43b5` (line path + EV vs Pinnacle fair at each checkpoint + "Option A": the analysis never sees Pinnacle, so advice must be something it could see). The Self-Improving arm's Weeks 6–9 were re-reviewed under it in a staging copy, audited (no Pinnacle advice left; 3 verdicts changed; cards and lessons meet the builder rules) and promoted exactly as audited: all 38 cards remade, Week 10 lessons `lessons-529a4979` (the noon `lessons-11df68c6` is in `lessons/superseded/`). Marked "Re-reviews" emails sent for Weeks 6–9. Staged results kept in `data/self_improving/review_tests/`.
- **Expected effect of these lessons (discussed Nov 3):** somewhat more cautious. 15 of 29 cards' "would have changed" lines say pass or smaller (1 says bigger), and now in terms the analyst can act on; fewer weak unders rather than more overs. Watch tonight's pick count (the arm has made 4–5 a week; the operator's goal is about 7, never mandated). Possible Week 11 builder rule: a card says when its advice would also have cut bets with the same trait that closed with support.
- **Pass reviews, stage 1 done (Nov 3; numbers only; script and per-pass table in `data/self_improving/review_tests/2026-11-03_pass_stage1/`; 450 credits bought closing alternate lines for passed spreads/totals whose line moved, 18,607 credits left).** Weeks 6–9, 181 passes (7 were deferrals): the close moved toward the pass's lean 40 times, away 13 (p ≈ 0.0003); pick leans 8 vs 10. A 1u bet on each lean at the best NY price: −2.0% vs Pinnacle fair at decision, −0.5% at the close (130 measured; spreads +0.3%, totals −0.7%, moneylines −1.0%); picks by the same method +0.1%. Passes whose text stated EV 0.5% to under 1% (24 measured): +2.1% at the close, 16 positive (found after slicing; a lead, not a finding); the rest of the passes −1.2%. Total passes leaning over +1.6% (9), under −1.7% (21). So the lessons' points-based "caution cost value" overstates it.
- **Pass outcomes merged Nov 3, ~10 PM (`src/pass_outcomes.py`, both arms):** the results job now measures every pass's lean like a pick (EV path + close); Weeks 6–9 backfilled (~5,890 credits; 12,731 left). Self-Improving leaned passes: −2.1% at decision, −0.5% at the close (130); Control −1.8% / −1.0% (144). Picks' numbers checked unchanged; results emails identical.
- **Week 10 done (caught up by hand Sun Nov 8 evening; the operator was traveling and the laptop was offline Fri–Sun, so the Fri 9 PM checkpoint, both Sun 2 AM results runs and the Week 11 Sunday-noon pull failed on network errors).** Re-run Sun 7:30–7:45 PM PT: Control 4-7, −1.29u; Self-Improving 2-7, −0.99u (results emails sent); Week 10 line path filled (Sun/Mon/Wed/Fri 9 PM boards bought); pass outcomes measured (Control 37, SI 39); Week 11 Sunday-noon odds bought (`--historical`, 11:55 AM ET); Week 10 pick reviews done for both arms (`cfb-review-1dbe43b5`; review emails sent). ~2,500 credits; 10,206 left. The Mac is on Pacific time while traveling, but launchd kept firing at the Eastern times.
- **Monday Nov 9 jobs all ran on schedule** (the laptop was online): final results runs had nothing to do; review runs had nothing waiting; the Week 11 lessons rebuild ran 12:00–12:18 PM ET → `lessons-b92053aa`, 9 new cards (Week 10 picks), 47 in total, built the current way (pick reviews only; points-based pass statistic). Week 11 runs Tue Nov 10, 11 PM ET.
- **Pass-review work tabled by the operator until Mon/Tue.** Final staged pass reviews (`cfb-pass-review-d9e1061b`, all Weeks 6–9 SI passes, audited clean) are in `data/self_improving/review_tests/2026-11-05_pass_reviews_final/`, not yet merged or moved in. Open: merge + move in, schedule weekly, then the lessons side (value-based pass statistic, pass counts, a few pass cards).
- **Wed Nov 4 9 PM line checkpoint was lost** to an HTTP 502 from The-Odds-API on one game's alternate lines (laptop awake and online; checked). Fixed Nov 5 (one failed game no longer loses the checkpoint); the results job buys the missing board Sunday (~150–250 credits).
- **Pass reviewer** drafted and unit-tested on branch `pass-data` (`src/pass_review.py`, `cfb-pass-review-d243eb7d`; one session per game; verdicts right_pass, sound_caution, missed_value, late_value, missed_information), not merged. **Staged test scheduled to start automatically at 12:45 AM Wed Nov 4** (after the 11 PM jobs finish and the usage window resets): all Weeks 6–9 Self-Improving passes, writing only to a copy in `data/self_improving/review_tests/2026-11-04_pass_reviews_test/` (log `run.log`). Ran 12:45–1:41 AM: 181 passes in 74 game sessions, no failures, no Pinnacle advice; verdicts matched closing values. Audit found "late value" (51) lumped no-news drift to the lean with real late news, excusing passes that picks get credit for; patterns: near-miss passes (stated EV 0.5–1%) left value about half the time vs 1 in 4 below 0.5%; "blend toward the market" held back 43% of late-value passes vs 12% of right passes; spreads and over leans carried most of it. Prompt now `cfb-pass-review-bd07003c` (late_news vs market_came_to_lean; KNOWN_RELEASE field); targeted re-test of the affected games running Nov 4 (log `retest.log`). Worktree `../claude_beats_the_odds_pass_data`.
- **Next (the operator's plan):** **pass reviews**: stage 1 numbers only (each Weeks 6–9 pass with a lean: estimated value at Tuesday's best price vs Pinnacle fair at the close, by pass reason); stage 2 Claude reviews of a balanced sample (missed value and right passes, not only misses); stage 3 into the lessons builder. Then a test of **Option B** (analysts see Pinnacle's live line as supporting data): parallel dry runs with Pinnacle visible, for 1–2 weeks, before any change.

## Coming up

| When (ET) | What |
|---|---|
| Tue Nov 3, afternoon | Dry-run rehearsal of the Week 10 Self-Improving run (3 games), reviewed with the operator |
| Tue Nov 3, 11:00 PM | Week 10, both arms (laptop open and plugged in) |
| From Wed Nov 4 | Self-Improving re-runs at their chosen times; Control follow-up Thu 9 PM if it deferred |
| Sun Nov 8, 2:00 / 2:15 AM; 10:00 / 10:15 AM | Week 10 results, then reviews (first with `cfb-review-1dbe43b5` for both arms) |
| This week | Pass reviews stage 1 (numbers only), then the Option B test design |

## Watch items

1. **Unders lean.** Week 9 at analysis: Self-Improving −0.42 (14 below / 0 above / 4 same), Control −1.60 (17 / 1). Below the market is certain in both arms; below the close, Control yes (−0.91, p ≈ 0.001), Self-Improving not shown (−0.26, p ≈ 0.16); against finals nothing can be shown (about 850 games for a 1-point bias). Week 10 is the first run with 3b, OWN numbers and the SP+ averages.
2. **Re-runs (Week 10):** whether deferrals choose sensible times (soon after the named release), how often the default is used, whether any re-run picks, and how re-run picks' CLV compares with Tuesday's.
3. **Run-to-run variance** (Oct 29 test): 6 of 15 bet types flipped between pick and pass across 5 identical runs; own totals SD about 0.75 pts. Keep in mind when reading a single week.
4. **Archived Pitt–Miami pick** (Self-Improving Under 50.5, Novig −106): the operator may want its closing CLV noted outside the database.
5. **Prompt size and card count.** Week 9 about 90k characters; each reviewed pick adds about 1.3k. Revisit around Weeks 10–11.
6. **Kalshi and Novig** NY availability.
7. **2 AM jobs and sleep:** the Oct 25 timeouts were the laptop asleep on battery. A retry after a short wake is possible (the operator's OK needed).
8. **Open for later (the operator's call):** a CFBD data check every few weeks; a re-send option for re-run emails (`send_picks_email.py` has `--followup` only).

## Git

- All master commits through `fed660f` were pushed Oct 28. Push only when the operator asks.
- Unpushed on master: everything after `fed660f`, including the merges of `si-totals-test` (`5941fa4`) and `si-reruns`.
