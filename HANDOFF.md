# HANDOFF — current state

Loaded into every session through `CLAUDE.md`. Holds only what changes week to week; standing rules live in `CLAUDE.md`. Rewritten as work happens (see "Session handoff" in `CLAUDE.md`); earlier versions are in git history (the long Oct 25–31 notes on the Week 8 fix-up, the Week 9 tests, the totals investigation and the variance test are in the version before `merge: Self-Improving deferrals choose their own re-run time`).

*Last updated: Mon Nov 2, 2026 (1:45 PM).*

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
  - Self-Improving: Week 9 ran `si-deep-dive-2dfa8e1c` (follow-up `488d1b5d`). **Week 10 runs `si-deep-dive-5f216a3a`** (re-runs `si-deep-dive-e098c291-rerun`) = test-branch `38547e24` (never live) plus the re-run deferral section.
  - Lessons: Week 9 `lessons-df3fbece`; Week 10 is rebuilt Mon Nov 2, 12 PM.
  - Review prompt: `cfb-review-195ce0c6` (line path + EV vs Pinnacle fair) from Nov 1 (Self-Improving Weeks 6–9 re-reviewed; both arms from Week 10). Week 9 Control reviews: `cfb-review-2df126af`.
- **Models:** `claude-opus-5-5`, 1M window; jobs at xhigh; the Control's scan pinned at medium.
- **Test worktree removed** Sun Nov 1 (links unlinked first; real data checked unchanged); merged branches `si-totals-test` and `si-reruns` deleted.
- **Reviewer update (the operator's OK, Nov 1):** review prompt `cfb-review-195ce0c6` (EV vs Pinnacle fair at each line-path checkpoint) merged; both arms use it from Week 10. Tested first with `scripts/si_review_test.py` (results in `data/self_improving/review_tests/2026-11-01_cfb-review-195ce0c6/`). The Self-Improving arm's 29 graded Weeks 6–9 picks were re-reviewed under it for real (one review lost to a connection drop was redone; 4 verdicts changed). The 10:15 AM Mon review job emailed them as ordinary "Reviews (more)" (the operator wanted them marked as re-reviews; `review_job.py --email-only --rerun-note` now exists for next time).
- **Not finished:** the Mon noon rebuild ran before the Weeks 6–8 cards were retired, so Week 10's lessons use new Week 9 cards but old Weeks 6–8 cards. To finish (needs the operator's go-ahead): `si_rebuild_lessons.py --retire-cards-week 6/7/8 --reason ...`, then `si_rebuild_lessons.py --week 10 --rebuild --reason ...` (noon file goes to `lessons/superseded/`). Must be done before Tue 11 PM.
- **Watch (reviews):** 14 of the 29 new reviews say "checking Pinnacle's fair price" would have changed the decision, which the analyst can't do by design (the lessons builder is told this). Of the 7 picks that were +EV vs Pinnacle fair when placed, 2 closed positive; of the 21 at or below 0, 12 did.

## Coming up

| When (ET) | What |
|---|---|
| Sun Nov 1, 2:00 / 2:15 AM | Week 9 results, both arms (laptop open and plugged in) |
| Sun Nov 1, 10:00 / 10:15 AM | Week 9 reviews (first with the line path) |
| Mon Nov 2, 12:00 PM | Self-Improving lessons rebuild for Week 10. Open beforehand: re-review Weeks 6–8 with the line path? (the operator's call) |
| Mon Nov 2, afternoon | Dry-run rehearsal of the Week 10 Self-Improving run and a re-run (plan above) |
| Tue Nov 3, 11:00 PM | Week 10, both arms (laptop open and plugged in) |
| From Wed Nov 4 | Self-Improving re-runs at their chosen times; Control follow-up Thu 9 PM if it deferred |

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
