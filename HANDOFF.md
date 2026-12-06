# HANDOFF — current state

Loaded into every session through `CLAUDE.md`. Holds only what changes week to week; standing rules live in `CLAUDE.md`. Rewritten as work happens (see "Session handoff" in `CLAUDE.md`); earlier versions are in git history (the Nov 3–11 notes on the pass reviews, stage 1 numbers, the Week 10 outage catch-up and the Week 11 rebuild are in the version before `docs: handoff — ground-stop closes`).

*Last updated: Sun Dec 6, 2026.*

## This week (Week 13), as of Wed Nov 25, 1:25 AM

- **Merged Nov 24–25 (the operator's OK):** the code-review fixes (#1 re-run latest slot, #2 two pending weeks, #3 closes for delayed games via `recorded_close`, #4 pass cards carried over / no back-fill, #6 totals tie, #7 email retry, #8 re-run errors, #10 cleanup) and the API changes (A, B live alternates for every game that matters; C live Sunday/Monday 9 PM; E no double Thursday pull; D live closes denied). Not done yet: #9 (passes for weeks with no picks). #5 (decision-time wording on cards): status quo for now, the operator leans to strictly closing values. Two orphaned Week 6 pass cards retired.
- **Option B test arm** (`data/option_b/`, label "Option B test", prompt `si-deep-dive-0dfe4682-optionb`, re-runs `6a410f27-rerun-optionb`): the Self-Improving analysis with Pinnacle's current main lines and vig-adjusted chances (as part of the market, never "fair"); same games, lessons and cards; own picks, re-runs and results; no reviews or lessons. The fair-vs-Pinnacle comparison is to be worked out afterwards (to build before Sunday).
- **Week 13 runs (Wed 12:10–1:17 AM, by hand with `--note`; Control paused this week):** Self-Improving 21 games, 7 picks (1.75u), 2 deferrals (Arizona State game, re-run Thu 9 AM). Option B 21 games, 9 picks (2.25u, all Novig), 2 deferrals (USC–UCLA spread Wed 8:30 PM; Baylor–Houston spread Fri 11 PM). Three picks are identical in both arms. EV vs Pinnacle at the pick: Self-Improving −0.5%, Option B +0.5% (the close decides).
- **Week 13 results (graded Sun Nov 29):** Self-Improving 1-6, CLV +4.4% book / +8.3% median / Pinnacle +3.2% (7 of 7); Option B 2-8, −1.2% / +4.0% / −1.6% (10 of 10). Both Option B deferrals ran after the schedules were installed Fri 6:20 PM (USC–UCLA moved once, then UCLA +4.5 at Sat 2:01 PM; Baylor–Houston passed); SI's Arizona State re-runs passed. The gap is mostly four bets: SI's Utah Under (+11.0%) and UCLA +6.5 (+19.8%), which Option B passed / deferred, and Option B's Miami and Houston Unders (−5.1%, −9.1%), where it leaned on Pinnacle against exchange-led moves that went on to the close. Texas −11.5 review (variance at −9.6% Pinnacle): the operator and I read it as poor_number; no change made.
- **Schedules reinstalled Fri Nov 27, 6:20 PM** (16 jobs, incl. Option B re-runs and results).
- **Dec 1 (the operator's OK):** Week 13 Self-Improving pass reviews run by hand (56 passes, 22 games: 32 right_pass, 9 market_came_to_lean, 9 sound_caution, 6 late_news; none unclear); Week 14 lessons rebuilt with them, `lessons-51fc4d0a` → `lessons-fc7cb654` (82 cards, 2 new pass cards; the Monday build kept in `lessons/superseded/`). Merged: conference championship games and Army–Navy in scope whatever the rankings (`special_scope`); Week 14 scope is the 10 championship games, Army–Navy falls in Week 15.
- **Postseason decisions (Nov 29–Dec 1):** all bowls in scope, labelled by category (to build); bowl/CFP runs on a fixed lead before kickoff, option B (to design; changes the Control's deferral wording, the operator's choice); whether bowl reviews feed the Self-Improving lessons is on hold (the operator will elaborate). Option B test continues for championship week, revisit after. Exchange-lead study saved in `data/research/2026-11-29_exchange_lead/`.
- **Dec 2 (the operator's OK):** the Tue 11 PM runs started at 11:03 PM, then stalled while the laptop slept; stopped at 6:32 AM with nothing logged (Week 14 to be launched by hand Wed). Merged `46bad17`: review prompt `cfb-review-92a1137d` (variance/bad_beat mean sound at the close; worse than about −1% vs Pinnacle fair is never variance, bad_beat or lucky_break; the −1% a guide), pass stand-ins take the side of the stated lean, other games' re-run checkpoints shown as plain checkpoints in reviews. Self-Improving Weeks 10–13 passes re-measured (39 changed: 22 flipped side, 15 newly measured, 2 tie-fix; ~340 credits): the flipped passes were −0.1% vs Pinnacle fair on the fair-line side, −1.6% on the analyst's stated side. Not re-measured: Option B (3 flips, 6 new) and the Control's 3 tie-fix rows. The Week 10–13 pass reviews and the Week 14 lessons (`lessons-fc7cb654`) were made with the old stand-ins.
- **Dec 2, evening (the operator's OK):** Week 14 lessons rebuilt in a test copy with the re-measured pass figures and promoted: `lessons-2076e9ac` (same 82 cards; corrected pass figures, plus an over/under split for passes in lesson 7); `fc7cb654` and `51fc4d0a` in `lessons/superseded/`. The stale Tue 11:03 PM checkpoint moved to `data/archive/2026-12-02_week14_stale_tue_pull/`. Week 14 runs started by hand at 6:47 PM Wed (Self-Improving, Control, Option B; one fresh `tue_pull`; 10 championship games each, 6 of them added by the new scope rule).
- **Week 14 runs done (7:07–7:21 PM Wed, no failures):** Self-Improving 4 picks (1.25u, no deferrals); Option B 4 picks (1u, no deferrals); Control 8 picks (3.5u) and 3 deferrals to its Thu 9 PM follow-up (San Diego State–Boise State spread; North Texas–UTSA spread and total). Every totals pick in all three arms is an under again. EV vs Pinnacle at the pick: Self-Improving +0.4%, Option B +1.7%, Control −0.6%.
- **Totals research (Dec 3–6), saved in `data/research/2026-12-06_totals_lean_study/`:** the Self-Improving blended fair total predicts the close (+0.60 pts per point of lean, p = 0.008; an over bet gains about +3.1% closing value per point); its own number and the plain pack totals don't; the Control's fair total shows nothing. Own totals for Weeks 6–9 recovered from the write-ups. **Pending the operator's OK:** stated-lean stand-ins should take the stated line (and book/price), not just the side (Illinois–UCLA and Boston College–Miami were measured on bets the analyst rejected).
- **Still to do:** schedule pass reviews in the Sun/Mon review jobs; #9; the fair-vs-Pinnacle comparison for Option B; the rolling deep-dive pool; the visual map of the codebase; the full-codebase review (later).

## Current state

- **Season:** 2026, Week 11. Week 10: Control 4-7, −1.29u; Self-Improving 2-7, −0.99u.
- **Week 11, all graded (rechecked Sun 5:40 PM after Ole Miss at Oklahoma finished):** Control 9-4-0, +1.99u, CLV −6.2% book / +0.5% median, Pinnacle −5.5% (12 of 13; with estimates −5.0%); Self-Improving 4-5-0, −0.36u, −5.6% / +1.2%, Pinnacle −7.0% (8 of 9; with estimates −4.6%). Ole Miss–Oklahoma Under 49.5 (both arms, Caesars): won, n/a / +8.1% / +3.7% at the real close (Sun 12:55 PM). Results emails go out Mon 2 AM / 2:15 AM (`--final`).
- **FAA ground stop (Sat Nov 14):** Baylor at BYU (to 7:00 PM ET) and Utah at Arizona (to 10:30 PM) were delayed, and Ole Miss at Oklahoma was moved to **Sun Nov 15, 1:00 PM**. The Sunday 2 AM runs had taken those closes at the old listed times. Fixed Sun morning (`9dd0433`, `7818cce`; the operator's OK): kickoff corrections from ESPN now go both ways, a game not yet started gets no close, and `--recheck-clv` redoes closes taken before the real kickoff. Rechecked both arms at about 9:30 AM: Control Baylor +7.5 went from −8.5% / −5.1% / −10.1% to −9.4% / −5.8% / −9.3% (book / median / Pinnacle fair); Self-Improving Baylor ML went from Pinnacle −6.9% to −6.6%; Self-Improving Utah ML went from −5.2% / −3.1% / −5.2% to −1.8% / +1.4% / −3.6%. The passes in those games were remeasured too. About 100 credits; **6,625 left**.
- **Fixed and merged Mon Nov 16 (the operator's OK):** ESPN's schedule is kept for the rest of a run once read; rechecks and the second arm reuse closing alternates already bought (a Week 11 recheck now buys nothing); every email is tried again after 1, 2 and 4 minutes on a temporary failure. Still open: a stored pass estimate isn't removed when the pass later gets a measured figure (shows only in `--show`).
- **Mon Nov 16:** Gmail refused the 2:15 AM Self-Improving results email (421, Google's side; laptop awake and online), so its 9 Week 11 reviews were held too; both sent by hand at 1:45 PM. The noon lessons rebuild ran while the laptop was closed on battery (11:25 AM–1:18 PM): attempt 1 lost its connection and timed out at 1:25 PM (a timeout doesn't count sleep), attempt 2 finished at 1:40 PM → Week 12 lessons, 66 cards (9 pick + 2 pass new). **It ran without Week 11's pass reviews** (a by-hand step that was missed): the operator wants them in, so run the Week 11 pass reviews, then rebuild Week 12 (`si_rebuild_lessons.py --week 12 --rebuild --reason ...`) before Tue 11 PM.
- **Credits: 6,275 left of 20,000 (resets on the 1st).** Each Sunday results run costs ~3,100–3,400 (about 2,600 of it line-path alternates for picks and pass stand-ins). Projected to Dec 1: ~7,600 needed → ~1,300 short, around Week 13's results (Sun Nov 29). Options put to the operator: (a) on Nov 29 hold back the passes' line-path alternates and buy them after Dec 1 (my suggestion), (b) drop the passes' in-between checkpoints, (c) a bigger plan for a month.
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
