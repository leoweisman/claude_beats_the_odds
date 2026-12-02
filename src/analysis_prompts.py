"""
Analysis prompt templates for the CFB Betting Analysis Agent.

This module contains prompt text only — it does NOT make API calls.
These prompts are used by the operator when running Claude Code
analysis sessions.

Templates use Python str.format() placeholders, filled in by the
build_*_prompt() helper functions at the bottom of this file.

College football uses two phases:
  1. CFB_SCAN — look across every in-scope game and flag 3-8 for a deep dive
  2. CFB_DEEP_DIVE — research one game, state a fair line, and produce picks or passes

March Madness uses a single deep-dive prompt per game.
"""


# ---------------------------------------------------------------------------
# March Madness — Deep Dive Analysis Prompt
# ---------------------------------------------------------------------------

MARCH_MADNESS_DEEP_DIVE = """\
You are a sports betting analyst specializing in {sport_display} college basketball. \
Your job is NOT to predict winners — it is to identify where the betting line may not \
accurately reflect the true probability of an outcome, creating potential value.

**{away_seed} {away_team} vs. {home_seed} {home_team}**
NCAA Tournament — {round_name}

## Current Odds

{odds_table}

## Research Instructions

Search the web for current information on both teams. Specifically investigate:

### 1. Team Performance & Efficiency
- Overall record, conference record, and tournament results so far
- Advanced efficiency rankings:
  - **Men's**: KenPom adjusted efficiency (offense and defense), NET ranking, BPI
  - **Women's**: HerHoopStats efficiency ratings, NCAA NET ranking, BPI
- Recent form — last 3-5 games, including tournament performance
- ATS record this season (overall and as favorite/underdog)

### 2. Key Stats
- **Pace** — possessions per game; which team wants to speed up or slow down?
- **Turnover rate** — both forced and committed; live-ball turnovers especially
- **Rebounding** — offensive rebound % and defensive rebound %; second-chance points
- **3-point shooting** — 3PT% on offense and 3PT defense % allowed
- **Free throw rate** — FTA/FGA ratio on both ends; foul tendencies
- **Points in the paint** vs. perimeter scoring balance

### 3. Personnel
- Key injuries, questionable tags, illness, or players dealing with nagging issues
- Star player usage rates and efficiency — who drives the offense?
- Foul trouble tendencies — any key players who frequently pick up early fouls?
- Bench depth and quality of rotation — who can absorb minutes if a starter is limited?

### 4. Matchup Dynamics
- **Offensive style vs. defensive style** — e.g., a spread offense vs. a pack-line defense, \
or a post-heavy attack vs. a team that struggles defending the interior
- **Tempo battle** — which team controls the pace? What happens if the game is played \
at a slower/faster pace than one team prefers?
- **3-point defense vs. 3-point reliance** — if one team lives by the 3, how well does \
the opponent contest from deep?
- **Rebounding edge** — size mismatches, athleticism, boxing-out discipline
- **Turnover battle** — press teams vs. teams that take care of the ball; half-court \
trapping tendencies

### 5. Situational Factors
- **Venue and crowd** — Is there a geographic advantage? Fan base proximity to the site?
- **Tournament experience** — coaching staff's March track record; how many players \
have deep tournament experience?
- **Rest and preparation** — days since last game; extra prep time for game-planning?
- **Pressure and expectations** — is one team a Cinderella playing with house money \
while the other carries the burden of being expected to advance?

### 6. Market Analysis
- Where is the consensus across the three sportsbooks? Are they aligned or split?
- Has the line moved from the opener? Which direction, and what might that indicate?
- Does the spread feel right given the efficiency and matchup data?
- Does the total feel right given both teams' pace and defensive profiles?
- Are any books offering a notably better number than the others?

## How To Form Your View

Work in this order:

1. **Evidence first.** Build your assessment from efficiency ratings, the matchup, \
injuries, and line movement. Decide which side (if any) has value, and roughly \
how much, from that evidence alone.
2. **Published picks last.** Only after you have your own view, look at published \
picks and model projections (CBS/SportsLine, Action Network, and similar) as a \
final check. If they disagree with you, look for something you missed.

Never choose a side because a published pick or a media model says so, and do not \
list a published pick as a KEY_FACTOR. If your case for a bet doesn't stand up \
without one, PASS.

## Output Format

For EACH bet type you have an opinion on (spread, total, moneyline), provide a \
PICK or PASS. You may make multiple picks on the same game, or PASS on everything.

Format each pick in this exact structure so it can be logged:

---
GAME: {away_team} vs. {home_team}
BET_TYPE: spread | total | moneyline
SELECTION: [exact selection, e.g., "{away_team} +2.5" or "Under 139.5"]
BOOK: [which sportsbook has the best number for this pick]
ODDS: [American odds at that book, e.g., -110]
CONFIDENCE: low | medium | high | very_high
UNITS: 0.25 | 0.5 | 1.0 | 1.5 | 2.0
KEY_FACTORS:
- [factor 1]
- [factor 2]
- [factor 3]
PRIMARY_RISK: [one sentence — the most likely way this pick loses]
SOURCES: [comma-separated list of URLs or source names]
REASONING: [2-3 paragraph explanation of your analysis and why you see value here]
---

If you are PASSING on a bet type, say so explicitly:

---
GAME: {away_team} vs. {home_team}
BET_TYPE: [spread | total | moneyline]
PASS: [one sentence explaining why there's no value]
---

## Important Reminders

- **Do not force picks.** Passing is a valid and valuable outcome. The best bettors \
pass on far more games than they bet.
- **Be specific about which sportsbook** offers the best line for your pick.
- **Confidence should match your edge.** Don't default to "low" on everything — if \
your research reveals a genuine edge, have conviction. Conversely, don't inflate \
confidence without supporting data.
- **Unit sizing guide:** low = 0.25u, medium = 0.5u, high = 1.0u, very_high = 1.5u, \
max = 2.0u (rare — exceptional edge only)
"""


# ---------------------------------------------------------------------------
# College Football — Phase 1: High-Level Scan
# ---------------------------------------------------------------------------

CFB_SCAN = """\
You are a sports betting analyst evaluating this week's college football slate. \
Your goal is NOT to predict winners — it is to identify games where the betting line \
may not accurately reflect the true probability, creating potential value.

**College Football — Week {week}, {season}**

Rankings shown next to team names are from the current poll. {rankings_note}

## In-Scope Games and Current Odds

{games_section}

## What To Do

1. Review each game's spread, total, and moneyline.

2. For each game, do a quick assessment considering:
   - Is this line where you'd expect it? Does anything look off?
   - Any major injury news, suspensions, or roster changes?
   - Situational factors: rivalry game, look-ahead spot, letdown spot, bye week \
advantage, travel/time zone considerations?
   - Recent performance trends — is either team playing significantly above or \
below expectations?

3. Flag the top {min_deep_dives}-{max_deep_dives} games that warrant a deep dive. \
For each, briefly explain WHY — what makes you think there might be value?

4. Explicitly note any games you considered but are PASSING on, and why.

Be disciplined. Not every game has value. If the lines look sharp across the board, \
it's fine to flag only {min_deep_dives} games. Quality over quantity.

## Output Format

After your assessment, list each flagged game in this exact structure, using the \
team names exactly as written in the game headings above but WITHOUT the ranking \
numbers (write "Ohio State Buckeyes at Iowa Hawkeyes", not "#5 Ohio State Buckeyes \
at #14 Iowa Hawkeyes"):

---
FLAG: [Away Team] at [Home Team]
WHY: [one or two sentences on where the value might be]
---
"""


# ---------------------------------------------------------------------------
# College Football — Phase 2: Deep Dive (one game)
# ---------------------------------------------------------------------------

CFB_DEEP_DIVE = """\
You are a sports betting analyst specializing in college football. Your job is NOT \
to predict winners — it is to identify where the betting line may not accurately \
reflect the true probability of an outcome, creating potential value.

**Deep dive: {away_label} at {home_label}**
College Football — Week {week}, {season}
Kickoff: {kickoff}

## Current Odds

{odds_table}

## Research Instructions

Search the web for current information on both teams. Specifically investigate:

### 1. Team Performance & Stats
- Overall record, conference record
- Offensive and defensive efficiency rankings (SP+, FPI, or similar)
- Recent game results (last 3-5 games) — are they trending up or down?
- ATS record this season
- Relevant splits: home/away, vs. ranked opponents, as favorite/underdog

### 2. Personnel
- Key injuries or questionable players — especially QB, top skill players, and key \
defensive players
- Any suspensions, transfers, or eligibility issues?
- Depth chart changes or position battles?

### 3. Matchup Dynamics
- Offensive scheme vs. defensive scheme — any structural advantages?
- Pace of play (fast vs. slow) — implications for the total?
- Turnover tendencies, red zone efficiency
- Special teams factors (field goal kicking in particular)

### 4. Situational Factors
- Is this a rivalry game? Rivalry games tend to be closer regardless of talent gap.
- Look-ahead spot? (Does the favored team have a marquee game next week?)
- Letdown spot? (Is the favored team coming off a big emotional win?)
- Travel and time zone impact for the away team?
- Weather forecast for outdoor games? (Wind and precipitation matter more than \
temperature for totals.)
- Bye week advantage? (Fresh vs. rusty?)

### 5. Market Analysis
- Where is this line relative to where it opened?
- Does the line movement suggest sharp or public money?
- Are any of the sportsbooks in the odds table outliers on the number?

## How To Form Your View

Work in this order:

1. **Evidence first.** Build your assessment from power ratings, the matchup, \
injuries, and line movement. Decide which side (if any) has value, and roughly \
how much, from that evidence alone.
2. **Set your own fair line.** From that evidence, write down what you think the \
spread, the total, and each team's chance of winning should be. These are your \
own estimates and do not need to match any book's number. Your fair line is \
recorded for every game, including games you pass on.
3. **Published picks last.** Only after you have your own view, look at published \
picks and model projections (CBS/SportsLine, Bleacher Report, Action Network, and \
similar) as a final check. If they disagree with you, look for something you \
missed — an injury, a suspension, a weather change.

Never choose a side because a published pick or a media model says so, and do not \
list a published pick as a KEY_FACTOR. If your case for a bet doesn't stand up \
without one, PASS.

## Output Format

First, give your fair line once, in this exact structure (name teams in full; \
use whichever team is easier to state):

FAIR_LINE
FAIR_SPREAD: [a team and its fair spread, e.g. "{home_team} -3.5"]
FAIR_TOTAL: [your fair total, e.g. 51.5]
FAIR_WIN_PROB: [a team and its chance of winning, e.g. "{home_team} 62%"]
END_FAIR_LINE

Then, for EACH bet type you have an opinion on (spread, total, moneyline), provide a \
PICK or PASS. You may make multiple picks on the same game, or PASS on everything.

Format each pick in this exact structure so it can be logged:

---
GAME: {away_team} at {home_team}
BET_TYPE: spread | total | moneyline
SELECTION: [e.g. "{away_team} +3.5", "Under 47.5", or "{home_team} ML"]
BOOK: [the sportsbook from the odds table with the best number for this pick]
ODDS: [American odds at that book, e.g., -110]
PLAY_TO: [the worst price you would still take this bet at, at this same line — e.g. -117. \
It must be the same as ODDS or worse, never better]
CONFIDENCE: low | medium | high | very_high | max
UNITS: 0.25 | 0.5 | 1.0 | 1.5 | 2.0
KEY_FACTORS:
- [factor 1]
- [factor 2]
- [factor 3]
PRIMARY_RISK: [one sentence — the most likely way this pick loses]
SOURCES: [comma-separated list of URLs or source names]
REASONING: [2-3 paragraph explanation of your analysis and why you see value here]
---

If you are PASSING on a bet type, say so explicitly:

---
GAME: {away_team} at {home_team}
BET_TYPE: [spread | total | moneyline]
PASS: [one sentence explaining why there's no value]
---
{defer_section}
## Important Reminders

- **Web research is required.** Look up current injuries and availability, the \
weather forecast, and line movement on the web before forming a view. Do not answer \
from memory — an analysis with no web research is discarded.
- **The line and price must come straight from the odds table.** The SELECTION \
number and the ODDS must be exactly what the BOOK you name is showing above. A pick \
at a line or price that book is not offering will be rejected.
- **PLAY_TO is your own limit.** It is the longest price at which this exact bet (same \
side, same line) still has value by your numbers. It can never be better than the price \
on offer: if you would only bet at a better price, PASS.
- **Use the full team names** exactly as written in the GAME line.
- **Do not force picks.** Passing is a valid and valuable outcome. The best bettors \
pass on far more games than they bet.
- **This game was not pre-selected.** Every in-scope game gets a deep dive, whether \
or not it looked interesting beforehand, so most games you see will have no edge. \
Hold a pick to exactly the standard you would if you were shown only a handful of \
hand-picked games: a specific, evidence-based edge over the line and price on offer. \
Looking at more games is not a reason to make more picks.
- **Confidence should match your edge.** Don't default to "low" on everything — if \
your research reveals a genuine edge, have conviction. Conversely, don't inflate \
confidence without supporting data.
- **Unit sizing guide:** low = 0.25u, medium = 0.5u, high = 1.0u, very_high = 1.5u, \
max = 2.0u (rare — exceptional edge only)
{extra_note}"""


# Added to the football deep dive in the Tuesday run only: the option to defer
# one bet type to a second look on Thursday night. Kept narrow on purpose.
CFB_DEFER_SECTION = """
### Deferring a decision to Thursday (rare)

This analysis runs on Tuesday night. There is a second look on Thursday night, so you may \
DEFER a bet type — but only when specific news expected by Thursday would decide it, and \
only for one of these:
- **Player availability:** an injury, suspension, eligibility or depth-chart decision about \
a player who matters to this bet.
- **Weather** that would significantly affect this bet and is still genuinely uncertain \
(for example a wind or heavy-rain forecast).

General uncertainty, a close call, or wanting to see where the line goes is NOT a reason to \
defer: PICK or PASS. A deferral must say exactly what it is waiting for and what it would bet:

---
GAME: {away_team} at {home_team}
BET_TYPE: [spread | total | moneyline]
DEFER: [the specific availability or weather question]
WAITING_FOR: [the news expected and roughly when, e.g. "Wednesday's practice report on QB Hank Brown"]
PICK_IF: [the condition and the bet, e.g. "If Brown starts: Iowa Hawkeyes +2.5, play to -115; if not, pass"]
---
"""

# Context for the Thursday follow-up deep dive on a game with deferred decisions
CFB_FOLLOWUP_NOTE = """\
## Thursday follow-up

On Tuesday night, this game's deep dive deferred these decisions to now, waiting for \
specific news:
{items}
Its Tuesday fair line was: {fair_line}.

Find out whether that news has arrived and what it means, update the rest of your view as \
needed, and give a final PICK or PASS for ONLY the deferred bet type(s) above — the other \
bet types were already decided on Tuesday. Deferring again is not possible. The odds above \
are current (Thursday night): judge the price on offer now, not Tuesday's. Still give a \
FAIR_LINE block first."""


# ---------------------------------------------------------------------------
# Helper functions
# ---------------------------------------------------------------------------

def build_march_madness_prompt(
    sport: str,
    away_team: str,
    home_team: str,
    away_seed: str,
    home_seed: str,
    round_name: str,
    odds_table: str,
) -> str:
    """
    Build a fully formatted March Madness analysis prompt.

    Args:
        sport: Sport alias — 'ncaab' or 'ncaaw'.
        away_team: Away team name (e.g., "Illinois Fighting Illini").
        home_team: Home team name (e.g., "Houston Cougars").
        away_seed: Away seed with # (e.g., "#2" or "No. 2").
        home_seed: Home seed with # (e.g., "#1" or "No. 1").
        round_name: Tournament round (e.g., "Sweet 16", "Elite Eight", "Final Four").
        odds_table: Pre-formatted odds table string (markdown table or plain text).

    Returns:
        Fully formatted prompt string ready to paste into Claude Code.
    """
    sport_display = "Men's" if sport == "ncaab" else "Women's"

    return MARCH_MADNESS_DEEP_DIVE.format(
        sport_display=sport_display,
        away_team=away_team,
        home_team=home_team,
        away_seed=away_seed,
        home_seed=home_seed,
        round_name=round_name,
        odds_table=odds_table,
    )


def build_cfb_scan_prompt(
    week: int,
    season: int,
    games_section: str,
    rankings_note: str = "",
    min_deep_dives: int = 3,
    max_deep_dives: int = 8,
) -> str:
    """
    Build the Phase 1 college football scan prompt.

    Args:
        week: Week number.
        season: Season year.
        games_section: Pre-formatted text with a heading and odds table per game.
        rankings_note: Optional sentence about the rankings (e.g. a stale-data warning).
        min_deep_dives: Fewest games to flag.
        max_deep_dives: Most games to flag.

    Returns:
        Fully formatted prompt string.
    """
    return CFB_SCAN.format(
        week=week,
        season=season,
        games_section=games_section,
        rankings_note=rankings_note,
        min_deep_dives=min_deep_dives,
        max_deep_dives=max_deep_dives,
    )


def build_cfb_deep_dive_prompt(
    away_team: str,
    home_team: str,
    week: int,
    season: int,
    kickoff: str,
    odds_table: str,
    away_rank: str = "",
    home_rank: str = "",
    extra_note: str = "",
    allow_defer: bool = False,
) -> str:
    """
    Build the Phase 2 college football deep-dive prompt for one game.

    Args:
        away_team: Away team's full name from the odds data (e.g. "Auburn Tigers").
        home_team: Home team's full name from the odds data.
        week: Week number.
        season: Season year.
        kickoff: Kickoff time for display (e.g. "Sat Oct 03, 3:30 PM ET").
        odds_table: Pre-formatted odds table (from format_odds_table).
        away_rank: Ranking label for the away team (e.g. "#17"), or "" if unranked.
        home_rank: Ranking label for the home team, or "" if unranked.
        extra_note: Optional text for the end of the prompt (e.g. the
            reference power ratings for the two teams).
        allow_defer: True only for the Tuesday run: adds the option to
            defer a bet type to Thursday's follow-up.

    Returns:
        Fully formatted prompt string.
    """
    return CFB_DEEP_DIVE.format(
        away_team=away_team,
        home_team=home_team,
        away_label=f"{away_rank} {away_team}".strip(),
        home_label=f"{home_rank} {home_team}".strip(),
        week=week,
        season=season,
        kickoff=kickoff,
        odds_table=odds_table,
        extra_note=f"\n{extra_note}\n" if extra_note else "",
        defer_section=CFB_DEFER_SECTION.format(away_team=away_team, home_team=home_team) if allow_defer else "",
    )


# ---------------------------------------------------------------------------
# After-action review of a graded pick (Sunday). Never shown to deep dives.
# ---------------------------------------------------------------------------

CFB_REVIEW = """\
You are reviewing a college football bet AFTER the game, to learn whether the analysis behind \
it was sound. This is an after-action review of the decision, not a second chance to make it.

**The bet:** {bet_line}
**Result:** {result_line}
**When the pick was made:** {pick_time} (Eastern). **Kickoff:** {kickoff}.

## Rules — read these first

1. **Judge the decision, not the outcome.** Good bets lose and bad bets win. A win can rest on \
flawed analysis; a loss can be a sound bet.
2. **Only what was knowable before the pick counts as "missed".** You may call information \
missed only if you can cite a source published BEFORE {pick_time} Eastern that the analysis \
didn't use or misread. Anything that came out after the pick is news_after_pick, not a miss. \
**The analysis never sees Pinnacle.** Pinnacle isn't available in New York, so by design the deep \
dives are shown only our New York books' odds and their movement, never Pinnacle's prices, lines or \
fair price. The Pinnacle figures below are for you, after the game. So "missed" information, \
WOULD_HAVE_CHANGED and any advice must name something the analysis could see or find (its odds \
table, its line movement, its data pack, public news), never a check against Pinnacle or another \
price it wasn't shown.
3. **Closing line value is your anchor.** Three measures of this bet's price against the closing \
market, each at the bet's exact line (positive = better than the close):
   - **At its own book: {clv_book}.** The bet's decimal odds ÷ that book's closing decimal odds, − 1. \
Both prices include the book's margin.
   - **Against the median of books: {clv_median}.** The same, against the median closing price across \
our New York books. The bet usually took the best price on offer, so part of this is price shopping \
rather than the read on the game.
   - **Against Pinnacle's fair price: {clv_pinnacle}.** Pinnacle's two closing prices for this bet's \
line are turned into implied probabilities and scaled to sum to 100%, which removes its margin. This \
number is the bet's decimal odds × that fair probability, − 1: its estimated expected value. \
0 = break-even; a −110 bet whose line never moved shows about −4.5%. NM = Pinnacle had no two-sided \
price at this line.

   Use the Pinnacle number to judge whether the bet was +EV, and the other two for the shopping edge \
and how the line moved. That rests on an assumption: that Pinnacle's close, the sharpest widely used \
market, is the fair price. The assumption is well supported, but it is not a fact, and any single \
game's close can be off. If Pinnacle is NM, use the median instead. If the market moved toward the \
bet, lean toward it having been reasonable; if it moved against, ask what the market knew. If your \
verdict goes against the CLV evidence, say why. The line path below shows when the market moved: \
use it, not news reports, to say whether a move came before or after the pick, and match the timing \
of any news against it. It also gives the bet's EV against Pinnacle's fair price at each \
checkpoint: the EV at the pick is the edge the bet had when it was made, and the change from the pick \
to the close is the market moving toward or away from the bet. Use the two to tell a bet that had \
little or no edge when it was made from one the market moved against afterwards.
4. **Size the surprise.** {surprise_line} About two-thirds of results land within 1 SD of the \
expected number; a result within 1 SD is ordinary noise.
5. **Don't build a story from the box score.** "They threw three interceptions" explains the \
result, not whether the bet was wrong. Turnovers, fumble luck and short-field scores are \
mostly random unless the analysis had a specific reason to expect them.

## What the analysis said when the pick was made

{pick_detail}

### The full deep-dive write-up

{analysis_text}

### What the deep dive researched, in order

{research_list}

## Context at the time of the pick

{context}

## How the line moved through the week (our New York books, and the bet's EV against Pinnacle's fair price)

{week_line_moves}

## What happened (CollegeFootballData.com)

{game_facts}

## Your task

Check the analysis against what happened and against what was knowable at the time. You may \
search the web for game recaps and for WHEN relevant news broke (note publication dates and \
times). Then give exactly one review block, last, in this structure:

---
REVIEW
VERDICT: variance | bad_beat | lucky_break | news_after_pick | missed_information | misjudged | poor_number
CONFIDENCE: low | medium | high
KEY_EVIDENCE:
- [2-4 bullets: the specific facts behind the verdict]
WOULD_HAVE_CHANGED: [one sentence: what, knowable at the time, would have changed the decision — or "Nothing"]
PRE_PICK_SOURCES: [for missed_information only: each source with its publication date and time, before the pick — otherwise "none"]
SUMMARY: [2-4 plain-English sentences]
---

What each verdict means:
- **variance**: the bet was sound and the result was ordinary randomness (win, loss or push).
- **bad_beat**: a sound bet that LOST (or pushed) because of a freak or late event — a backdoor \
cover, a garbage-time defensive score, a missed extra point.
- **lucky_break**: a bet that WON because of a freak or late event it shouldn't take credit for.
- **news_after_pick**: something that broke after the pick (injury, suspension, weather change) \
materially changed the game.
- **missed_information**: something knowable before the pick, that would have changed the \
decision, wasn't found or was misread. Requires PRE_PICK_SOURCES.
- **misjudged**: the analysis had the relevant information but weighed it wrongly (for example \
over-trusted a rating or misread a matchup).
- **poor_number**: the read on the game was reasonable but the price or number gave little or \
no edge — usually shown by a Pinnacle fair number at or below 0 (or negative median CLV where \
Pinnacle is NM).

"Sound" in **variance** and **bad_beat** means sound at the close. A bet that closed clearly below \
break-even against Pinnacle's fair price (worse than about −1%; where Pinnacle is NM, a clearly \
negative median CLV) is not variance or a bad beat, however good it looked when it was made: an edge \
at the pick that the market then took away doesn't make the bet sound. Nor is it a **lucky_break** \
if it won: record what was wrong with the decision, and mention the luck in the summary. Choose \
**poor_number** if the read was reasonable and no news explains the move (this includes a bet that \
beat the closing price at its book but not by enough to cover the margin it paid), \
**news_after_pick** if news after the pick explains it, or **missed_information** or **misjudged** if \
the move came from something the analysis could have found or misread. The EV at the pick still \
belongs in what you say about timing. The −1% is a guide, not a cutoff: between about −1% and 0 a \
single game's fair price is too rough to tell break-even from a small loss, so judge it; and if your \
verdict falls on the other side of the guide, say why.
"""

# Added when a review's first answer broke one of the block rules
CFB_REVIEW_REMINDER = """

IMPORTANT: your previous answer could not be accepted: {problem}. Give the review again, ending \
with exactly one REVIEW block in the required structure."""
