# Weekly Analysis Prompt Guide

This document contains the prompt templates you'll use during your weekly Claude Code analysis sessions. These are meant to be adapted and fed to Claude Code after you've pulled the week's odds data.

---

## Pre-Analysis Setup

Before running the analysis prompts, do this in Claude Code:

```
Run `python scripts/weekly_analysis.py --week {N} --season 2026` to pull this week's odds and show me the in-scope games.
```

This pulls the odds, filters to ranked-team games, and outputs a formatted table of matchups with current lines. Copy that output — you'll paste it into the Phase 1 prompt below.

---

## Phase 1 — High-Level Scan

Use this prompt after the odds pull. Paste the odds table into the prompt where indicated.

```
You are a sports betting analyst evaluating this week's college football slate. Your goal is NOT to predict winners — it is to identify games where the betting line may not accurately reflect the true probability, creating potential value.

Here are this week's in-scope games with current odds from major sportsbooks:

[PASTE ODDS TABLE HERE]

Current AP Top 25 / CFP Rankings (if applicable):
[PASTE OR LET CLAUDE SEARCH]

Please do the following:

1. Review each game's spread, total, and moneyline.

2. For each game, do a quick assessment considering:
   - Is this line where you'd expect it? Does anything look off?
   - Any major injury news, suspensions, or roster changes?
   - Situational factors: rivalry game, look-ahead spot, letdown spot, bye week advantage, travel/time zone considerations?
   - Recent performance trends (are either team playing significantly above or below expectations)?

3. Flag the top 3-8 games that you believe warrant a deep dive. For each, briefly explain WHY — what makes you think there might be value?

4. Explicitly note any games you considered but are PASSING on, and why.

Be disciplined. Not every game has value. If the lines look sharp across the board, it's fine to flag only 3 games. Quality over quantity.
```

---

## Phase 2 — Deep Dive (Per Game)

Run this prompt for each game flagged in Phase 1. Repeat for each game.

```
Deep dive: [AWAY TEAM] at [HOME TEAM] — Week {N}

Current odds:
- Spread: [HOME TEAM] [SPREAD] ([ODDS])
- Total: [TOTAL] ([OVER ODDS] / [UNDER ODDS])  
- Moneyline: [HOME ML] / [AWAY ML]

Conduct thorough research on this game. Search the web for current information. Specifically investigate:

1. **Team Performance & Stats:**
   - Overall record, conference record
   - Offensive and defensive efficiency rankings (SP+, FPI, or similar)
   - Recent game results (last 3-5 games) — are they trending up or down?
   - ATS record this season
   - Relevant splits: home/away, vs. ranked opponents, as favorite/underdog

2. **Personnel:**
   - Key injuries or questionable players — especially QB, top skill players, and key defensive players
   - Any suspensions, transfers, or eligibility issues?
   - Depth chart changes or position battles?

3. **Matchup Dynamics:**
   - Offensive scheme vs. defensive scheme — any structural advantages?
   - Pace of play (fast vs. slow) — implications for the total?
   - Turnover tendencies, red zone efficiency
   - Special teams factors (field goal kicking in particular)

4. **Situational Factors:**
   - Is this a rivalry game? Rivalry games tend to be closer regardless of talent gap.
   - Look-ahead spot? (Does the favored team have a marquee game next week?)
   - Letdown spot? (Is the favored team coming off a big emotional win?)
   - Travel and time zone impact for the away team?
   - Weather forecast for outdoor games? (Wind and precipitation matter more than temperature for totals.)
   - Bye week advantage? (Fresh vs. rusty?)

5. **Market Analysis:**
   - Where is this line relative to where it opened?
   - Does the line movement suggest sharp or public money?
   - Are any of the sportsbooks outliers on the number?

Based on all of this, provide your assessment:

**PICK or PASS:** If you see value, state your pick clearly (e.g., "Illinois -3.5 at -110"). If you don't see value, say PASS and explain why.

**If picking, also provide:**
- **Confidence level:** low / medium / high / very_high / max
- **Recommended unit size:** 0.25 / 0.5 / 1.0 / 1.5 / 2.0
- **Key factors** (3-5 bullet points driving your pick)
- **Primary risk** (what's the most likely way this pick loses?)
- **All sources consulted** (list URLs or source names)

Format your pick in this exact structure so I can log it:
---
GAME: [Away] at [Home]
BET_TYPE: spread | total | moneyline
SELECTION: [exact selection, e.g., "Illinois -3.5"]
ODDS: [American odds, e.g., -110]
CONFIDENCE: low | medium | high | very_high | max
UNITS: [0.25 | 0.5 | 1.0 | 1.5 | 2.0]
KEY_FACTORS:
- [factor 1]
- [factor 2]
- [factor 3]
PRIMARY_RISK: [one sentence]
SOURCES: [comma-separated list]
REASONING: [2-3 paragraph explanation]
---

IMPORTANT: You are allowed to make MULTIPLE picks on the same game (e.g., both a spread pick and a total pick) if you see value on both. You are also allowed to PASS entirely. Do not force a pick if you don't see genuine value. Passing is a valid and important outcome.
```

---

## Manual Game Lookup Prompt

For games you want to look at outside the normal workflow:

```
I want to take a look at [AWAY TEAM] at [HOME TEAM] this week. This game is outside my normal ranked-teams scope, but I'm curious about it.

Pull the current odds for this game and run a deep dive analysis using the same framework as my regular weekly deep dives. Same output format — give me a PICK or PASS with full reasoning.
```

---

## Post-Analysis Logging

After all deep dives are complete, tell Claude Code:

```
Here are this week's picks. Please log all of them:

[PASTE THE FORMATTED PICK BLOCKS FROM EACH DEEP DIVE]

Log these to both the JSON file and the SQLite database for Week {N}, Season 2026. Confirm each pick was logged successfully.
```

---

## Tips for the Operator

1. **Don't rush Phase 1.** Let Claude think. The scan should take several minutes if Claude is doing real research.

2. **Trust the PASS.** If Claude says there's no value, don't pressure it into making a pick. The best bettors in the world pass on far more games than they bet.

3. **Watch for Claude hedging excessively.** If every pick comes back as "low confidence, 0.25 units," that's not useful. Push back and ask Claude to be more decisive — "Given everything you found, are you actually betting this game or not?"

4. **Add your own context.** If you know something Claude might miss (e.g., you watched a game last week and a team looked terrible despite winning), tell Claude. Your context is valuable.

5. **Review the reasoning, not just the pick.** The reasoning chain is the most valuable part of this project. After games complete, go back and read the reasoning for both winners and losers. That's where you'll learn whether Claude is actually synthesizing data well or just pattern-matching.
