"""
Guards for the Control arm: its prompt and tools must not change.

The Control is the baseline the Self-Improving arm is measured against for
the rest of the 2026 season, so its deep-dive prompt is frozen. If one of
these tests fails, a change has altered what the Control's deep dives see.
Undo that change (or move it to the Self-Improving arm). Never update the
expected values here to make the test pass, unless the operator has
explicitly decided to change the Control.
"""

import hashlib

from src.analysis_prompts import CFB_DEEP_DIVE, CFB_DEFER_SECTION, CFB_FOLLOWUP_NOTE
from src.arms import CONTROL
from src.claude_runner import ALLOWED_TOOLS
from src.deep_dive import DEEP_DIVES_DIR, build_prompt
from src.game_context import deep_dive_prompt_version
from src.pick_logger import DB_PATH, PICKS_DIR
from tests.test_pick_parser import GAMES


def _fingerprint(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def test_control_prompt_version_tags_are_frozen():
    assert deep_dive_prompt_version("main") == "cfb-deep-dive-fe8dd15c"
    assert deep_dive_prompt_version("followup") == "cfb-deep-dive-9628012d-followup"
    assert deep_dive_prompt_version("on_demand") == "cfb-deep-dive-f23dbb8a-on-demand"


def test_control_prompt_text_is_frozen():
    assert _fingerprint(CFB_DEEP_DIVE) == "f23dbb8a1521f82f"
    assert _fingerprint(CFB_DEFER_SECTION) == "38875dd5fe39ef68"
    assert _fingerprint(CFB_FOLLOWUP_NOTE) == "1bd22d3132a8592a"


def test_control_built_prompt_is_frozen():
    """The full prompt for a fixed game, including the odds table formatting."""
    assert _fingerprint(build_prompt(GAMES[0], 6, 2026)) == "d4fac86915628480"
    assert _fingerprint(build_prompt(GAMES[0], 6, 2026, allow_defer=True)) == "9514a607a8c748fd"


def test_control_tools_are_web_only():
    assert ALLOWED_TOOLS == "WebSearch,WebFetch"


def test_control_keeps_its_original_folders():
    assert CONTROL.db_path == DB_PATH
    assert CONTROL.picks_dir == PICKS_DIR
    assert CONTROL.deep_dives_dir == DEEP_DIVES_DIR
