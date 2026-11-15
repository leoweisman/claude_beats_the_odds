# HANDOFF — current state

Loaded into every session through `CLAUDE.md`. Holds only what changes week to week; standing rules live in `CLAUDE.md`. Rewritten as work happens (see "Session handoff" in `CLAUDE.md`); earlier versions are in git history (the Nov 3–11 notes on the pass reviews, stage 1 numbers, the Week 10 outage catch-up and the Week 11 rebuild are in the version before `docs: handoff — ground-stop closes`).

*Last updated: Sun Nov 15, 2026 (5:50 PM ET).*

## Current state

- **Season:** 2026, Week 11. Week 10: Control 4-7, −1.29u; Self-Improving 2-7, −0.99u.
- **Week 11, all graded (rechecked Sun 5:40 PM after Ole Miss at Oklahoma finished):** Control 9-4-0, +1.99u, CLV −6.2% book / +0.5% median, Pinnacle −5.5% (12 of 13; with estimates −5.0%); Self-Improving 4-5-0, −0.36u, −5.6% / +1.2%, Pinnacle −7.0% (8 of 9; with estimates −4.6%). Ole Miss–Oklahoma Under 49.5 (both arms, Caesars): won, n/a / +8.1% / +3.7% at the real close (Sun 12:55 PM). Results emails go out Mon 2 AM / 2:15 AM (`--final`).
- **FAA ground stop (Sat Nov 14):** Baylor at BYU (to 7:00 PM ET) and Utah at Arizona (to 10:30 PM) were delayed, and Ole Miss at Oklahoma was moved to **Sun Nov 15, 1:00 PM**. The Sunday 2 AM runs had taken those closes at the old listed times. Fixed Sun morning (`9dd0433`, `7818cce`; the operator's OK): kickoff corrections from ESPN now go both ways, a game not yet started gets no close, and `--recheck-clv` redoes closes taken before the real kickoff. Rechecked both arms at about 9:30 AM: Control Baylor +7.5 went from −8.5% / −5.1% / −10.1% to −9.4% / −5.8% / −9.3% (book / median / Pinnacle fair); Self-Improving Baylor ML went from Pinnacle −6.9% to −6.6%; Self-Improving Utah ML went from −5.2% / −3.1% / −5.2% to −1.8% / +1.4% / −3.6%. The passes in those games were remeasured too. About 100 credits; **6,625 left**.
- **Found during the Ole Miss recheck (fix proposed, not made):** (1) ESPN's schedule failed to load once (SSL error) at the moment the Control's passes were measured, so they fell back to the Saturday close; redone at 5:40 PM once ESPN answered. A run fetches ESPN several times, and one failure is enough. (2) `--recheck-clv` re-buys every pick's closing alternate lines even when they are saved (about 120–160 credits a Control run; the afternoon's rechecks used ~350). (3) A stored pass estimate stays in the table after the pass gets a measured figure (Control's Ole Miss −1 spread); nothing shows it except `--show`. Credits: 6,275.
- **Estimated Pinnacle fair figure for NM bets — merged Sun Nov 15, 1:05 PM** (the operator's OK; details in CLAUDE.md). Weeks 5–11 filled in for both arms (no OddsPapi calls; cache copied from the worktree): Control picks with estimates −0.7% (76 of 77 incl. Week 5; 6 estimated), Self-Improving −1.1% (47 of 47, 4 estimated); passes 10 and 12. First live use: Monday 2 AM Week 11 results emails. The worktree `../claude_beats_the_odds_pinnacle_est` (about 300 MB of data copies) can be removed when convenient.
- **Version tags:**
  - Control deep dive: `cfb-deep-dive-fe8dd15c` (frozen).
  - Self-Improving: `si-deep-dive-05938496` (re-runs `si-deep-dive-070b224a-rerun`).
  - Lessons: Week 11 `lessons-c4bc39d8` (55 cards, incl. 8 pass cards).
  - Reviews: picks `cfb-review-1dbe43b5`; passes `cfb-pass-review-d9e1061b`.
- **Models:** `claude-opus-5-5`, 1M window; jobs at xhigh; the Control's scan pinned at medium.
- **Pass reviews are not scheduled yet.** Week 11's Self-Improving passes need `run_pass_review_job` run by hand after they are measured, before the Mon Nov 16 noon Week 12 rebuild, or the rebuild sees only Weeks 6–10 passes.

## Coming up

| When (ET) | What |
|---|---|
| Sun Nov 15, 10:00 / 10:15 AM | Week 11 pick reviews (both arms) |
| Mon Nov 16, 2:00 / 2:15 AM | Final results runs; Week 11 results emails (laptop open and plugged in) |
| Mon Nov 16, morning | Week 11 pass reviews by hand (Self-Improving), before the rebuild |
| Mon Nov 16, 12:00 PM | Self-Improving lessons rebuild for Week 12 |
| Tue Nov 17, 11:00 PM | Week 12, both arms (laptop open and plugged in) |

## Watch items

1. **Credits:** 6,625 left; Week 11 used about 3,200. Possibly trim the pass alternate-line purchases if the monthly reset isn't on the 1st.
2. **Unders lean.** Week 11's Self-Improving totals leaned under again; not weather. Likely the lessons (lesson 7 cited less; both total pass cards are unders) or habit. Lesson 7's title is out of date ("almost every totals pick has been an under").
3. **Re-runs:** the first deferral to turn into a pick came Wed Nov 11. Keep watching the chosen times and how re-run picks' CLV compares with Tuesday's.
4. **Run-to-run variance** (Oct 29 test): 6 of 15 bet types flipped across 5 identical runs. Keep it in mind when reading a single week.
5. **Prompt size:** about 120k characters (lessons ~22.8k, 55 cards).
6. **Ladder revisit after Week 11** (the operator wants no change yet and no pick minimums).
7. **Open for later (the operator's call):** schedule pass reviews in the Sun/Mon review runs; over/under balance of pass cards; Option B test design (Pinnacle visible); remove the `../claude_beats_the_odds_pass_data` worktree; Kalshi and Novig NY availability; a re-send option for re-run emails.

## Git

- All master commits through `fed660f` were pushed Oct 28. Push only when the operator asks.
- Unpushed on master: everything after `fed660f`.
