"""
Analysis prompt templates for the CFB Betting Analysis Agent.

This module contains prompt text only — it does NOT make API calls.
These prompts are used by the operator when running Claude Code
analysis sessions.

Templates use Python str.format() placeholders:
  {away_team}, {home_team}, {away_seed}, {home_seed},
  {round_name}, {sport_display}, {odds_table}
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
# Helper function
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
