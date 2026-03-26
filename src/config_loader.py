"""
Configuration loader for the CFB Betting Analysis Agent.

Reads config/config.yaml and provides typed access to settings.
Falls back to config/config.example.yaml for structure reference.
"""

import logging
import os
from pathlib import Path
from typing import Any

import yaml

logger = logging.getLogger(__name__)

# Project root is one level up from src/
PROJECT_ROOT = Path(__file__).parent.parent
CONFIG_PATH = PROJECT_ROOT / "config" / "config.yaml"
EXAMPLE_CONFIG_PATH = PROJECT_ROOT / "config" / "config.example.yaml"


def load_config(config_path: Path | None = None) -> dict[str, Any]:
    """
    Load configuration from YAML file.

    Looks for config/config.yaml first. If not found, prints setup
    instructions and raises an error.

    Args:
        config_path: Optional override path to config file.

    Returns:
        Parsed config dictionary.
    """
    path = config_path or CONFIG_PATH

    if not path.exists():
        msg = (
            f"Config file not found at {path}\n"
            f"To get started:\n"
            f"  1. Copy config/config.example.yaml to config/config.yaml\n"
            f"  2. Add your The-Odds-API key to the file\n"
            f"  3. Run again"
        )
        raise FileNotFoundError(msg)

    with open(path) as f:
        config = yaml.safe_load(f)

    logger.info("Loaded config from %s", path)
    return config


def get_sport_key(config: dict, sport_alias: str) -> str:
    """
    Convert a short sport alias to the full The-Odds-API sport key.

    Args:
        config: Loaded config dictionary.
        sport_alias: Short name like 'ncaaf', 'ncaab', 'ncaaw'.

    Returns:
        Full API sport key like 'americanfootball_ncaaf'.
    """
    sports_map = config["odds_api"]["sports"]
    if sport_alias not in sports_map:
        valid = ", ".join(sports_map.keys())
        raise ValueError(
            f"Unknown sport '{sport_alias}'. Valid options: {valid}"
        )
    return sports_map[sport_alias]


def get_bookmakers(config: dict) -> list[str]:
    """Return the list of bookmaker keys to filter to."""
    return config["odds_api"]["bookmakers"]


def get_markets(config: dict) -> list[str]:
    """Return the list of markets to fetch (spreads, totals, h2h)."""
    return config["odds_api"]["markets"]
