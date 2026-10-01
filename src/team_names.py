"""
Team-name matching helpers.

Different sources write team names differently: The-Odds-API uses full
names ("Georgia Bulldogs"), polls use short ones ("Georgia"), and an
analyst may write either. These helpers compare names in a forgiving
but unambiguous way.
"""

import re
import unicodedata
from typing import Optional


def normalize_name(name: str) -> str:
    """
    Lowercase a name and strip accents, punctuation, and extra spaces.

    "St. John's Red Storm" -> "st johns red storm"
    "San José State"       -> "san jose state"
    "Texas A&M Aggies"     -> "texas am aggies"
    """
    ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    cleaned = re.sub(r"[^a-z0-9 ]", "", ascii_name.lower())
    return re.sub(r"\s+", " ", cleaned).strip()


def match_strength(text: str, full_name: str) -> int:
    """
    Score how well a piece of text names a team.

    Args:
        text: What someone wrote, e.g. "Georgia" or "Georgia Bulldogs".
        full_name: The team's full name, e.g. "Georgia Bulldogs".

    Returns:
        3 = exact match, 2 = the full name starts with the text
        ("Georgia" -> "Georgia Bulldogs"), 1 = the text appears somewhere
        in the full name ("Bulldogs"), 0 = no match.
    """
    t, full = normalize_name(text), normalize_name(full_name)
    if not t:
        return 0
    if t == full:
        return 3
    if full.startswith(t + " "):
        return 2
    if f" {t} " in f" {full} ":
        return 1
    return 0


def pick_side(text: str, home_team: str, away_team: str) -> Optional[str]:
    """
    Decide whether a piece of text refers to the home or the away team.

    Args:
        text: What someone wrote, e.g. "Auburn" or "Auburn Tigers".
        home_team: Full home team name.
        away_team: Full away team name.

    Returns:
        'home' or 'away', or None if the text matches neither team or
        matches both equally well (e.g. "Miami" when Miami plays Miami (OH)).
    """
    home_score = match_strength(text, home_team)
    away_score = match_strength(text, away_team)
    if home_score > away_score:
        return "home"
    if away_score > home_score:
        return "away"
    return None
