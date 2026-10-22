# HANDOFF — current state

Loaded into every session through `CLAUDE.md`. Holds only what changes week to week; standing rules live in `CLAUDE.md`. Rewritten as work happens (see "Session handoff" in `CLAUDE.md`); earlier versions are in git history.

*Last updated: Thu Oct 22, 2026 (evening).*

## Current state

- **Season:** 2026, Week 8 picks logged; games Sat Oct 24.
  - Control: 10 picks.
  - Self-Improving: 4 picks, from the re-run. The first run (1 pick, 1 deferral) was archived in `data/self_improving/archive/2026-10-20_week8-rerun-after-lessons-fix/`.
  - Neither arm deferred anything, so there are no Week 8 follow-ups.
- **Version tags:**
  - Control deep dive: `cfb-deep-dive-fe8dd15c` (frozen).
  - Self-Improving deep dive: Week 8 ran on `si-deep-dive-3f233df0`. **Week 9 is the first run on `si-deep-dive-d36c1a0b`.** The intermediate tags `7c263d35`, `273d5da3` and `916f4360` never ran.
  - Week 8 lessons: `lessons-52891e49` (hand-edited).
  - Review prompt: `cfb-review-bfd7d913`.
- **New for Week 9 (Self-Improving only):**
  - **Totals sized both ways:** defensive injuries count too, offenses and defenses are compared with similar opponents in both directions, and the garbage-time note is neutral.
  - **Format example** shows both an Over and an Under.
  - **Weather:** the NWS hourly forecast at the stadium is in pack section 8, with CFBD as the fallback, and the prompt names it as the primary source.
  - **Availability:** pack section 9 lists when each team's availability reports are due, and the prompt asks the analyst to confirm the starting QB from a current source.
  - **Lessons builder:** flags when a lesson's examples lean to one side of the total. First used at the Monday Oct 26 rebuild.
- **New for both arms:**
  - The "Fair total vs. market" check is in the results emails and season report.
  - Thursday follow-ups moved to **9:00 PM ET** (launchd reinstalled Oct 22).
- **Models:** every agent runs `claude-opus-5-5` with the 1M window (the default; verified in the session logs). Jobs run at xhigh effort, on Claude Code 2.1.299.
  - **The Control's scan is now pinned at medium** (Oct 22). The operator changed their own default to high, and the scan was the only call without an explicit effort. Deep dives, follow-ups, reviews and the lessons rebuild were already pinned at xhigh.

## Coming up

| When (ET) | What |
|---|---|
| Thu Oct 22 & Fri Oct 23, 9:00 PM | Line-path checkpoints (both arms); no follow-ups this week |
| Sat Oct 24 | Week 8 games |
| Sun Oct 25, 2:00 / 2:15 AM | Results for both arms (first emails with the fair-total table) |
| Sun Oct 25, 10:00 / 10:15 AM | Reviews |
| Sun Oct 25, 12:00 PM | Sunday-noon lines for Week 9 |
| Mon Oct 26, 12:00 PM | Self-Improving lessons and cards rebuild for Week 9 (4 new cards) |
| Tue Oct 27, 11:00 PM | Week 9, both arms |
| Thu Oct 29, 9:00 PM | Follow-ups, only if something was deferred |

## Watch items

1. **Unders lean.** In the Week 9 Self-Improving results, the fair-total average should move toward 0 without "above" outnumbering "below." The Control's baseline is about −1.0 pts (39 below / 11 above); the Self-Improving arm's was −0.3 (27 / 10).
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

## Recent decisions (Oct 19–22)

- **Week 8 Self-Improving rework:** lesson 6 rewritten, lesson 8 restated, the ladder made binding, and the lessons builder now has to keep the list balanced. The Week 8 run was archived and re-run.
- **Unders investigation.** The finding: the deep dives' own fair totals sit below the market (Control about −1.0, Self-Improving about −0.3). Book prices are symmetric, and the lean showed no predictive value. Fixes went in the Self-Improving prompt and builder, and the monitor in both arms. The Control stays frozen.
- **Line-by-line review of the Self-Improving prompt.** Reviews track Pinnacle CLV, not results: 9 of 9 positive-CLV picks were rated sound, 10 of 10 negative were rated flawed. The main loop risk is that only picks get reviewed, never passes. A fix that reviews passes is possible later, but needs code.
- **Weather now comes from the NWS API** (free, no key). CFBD's dome list has two errors, overridden: Hinchliffe and Orlando City / Inter&Co.
- **Conference availability reports.** No feed of the reports themselves will be built: six different sites, and nothing is out by Tuesday night. Only the report schedule goes in the pack.
- **Session handoff:** this file, the update-as-we-go rule, and an after-compaction reminder hook (all Oct 22).

## Git

- All commits through `7ed121d` were pushed Oct 22.
- Local only: `8c81373` (handoff git note) and the scan-effort pin. Push only when the operator asks.
