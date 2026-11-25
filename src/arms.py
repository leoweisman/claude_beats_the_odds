"""
The two arms of the experiment, and where each keeps its data.

From Week 6, 2026 two weekly processes run side by side on the same games:

  - Control: the original method and prompt, unchanged all season. Its
    data stays where it always has been (data/cfb_agent.db, data/picks/,
    data/deep_dives/, ...).
  - Self-Improving: a new prompt, a CollegeFootballData.com data pack, a
    CFBD lookup tool, and lessons from reviews of its own earlier picks.
    Everything it produces lives under data/self_improving/.

The arms never share a database, pick log, review, email or lesson. They
share only plumbing that must be identical for a fair comparison: odds
fetching, grading, CLV, and the email and report builders. Inputs that are
just market or public data (rankings, SP+, closing odds snapshots) may be
read by both.
"""

from dataclasses import dataclass
from pathlib import Path

from src.config_loader import PROJECT_ROOT

DATA_DIR = PROJECT_ROOT / "data"
LOGS_DIR = PROJECT_ROOT / "logs"


@dataclass(frozen=True)
class Arm:
    """One arm of the experiment and its folders."""

    key: str          # 'control' or 'self_improving' (used on the command line)
    label: str        # 'Control' or 'Self-Improving' (used in email subjects)
    data_dir: Path    # the arm's data root

    @property
    def db_path(self) -> Path:
        return self.data_dir / "cfb_agent.db"

    @property
    def picks_dir(self) -> Path:
        return self.data_dir / "picks"

    @property
    def deep_dives_dir(self) -> Path:
        return self.data_dir / "deep_dives"

    @property
    def reviews_dir(self) -> Path:
        return self.data_dir / "reviews"

    @property
    def results_dir(self) -> Path:
        return self.data_dir / "results"

    @property
    def backups_dir(self) -> Path:
        return self.data_dir / "backups"

    @property
    def exports_dir(self) -> Path:
        return self.data_dir / "exports"

    @property
    def snapshots_dir(self) -> Path:
        return self.data_dir / "odds_snapshots"

    @property
    def is_control(self) -> bool:
        return self.key == "control"

    def log_file(self, name: str) -> Path:
        """e.g. logs/weekly_job.log (Control) or logs/self_improving_weekly_job.log."""
        return LOGS_DIR / (f"{name}.log" if self.is_control else f"{self.key}_{name}.log")


CONTROL = Arm(key="control", label="Control", data_dir=DATA_DIR)
SELF_IMPROVING = Arm(key="self_improving", label="Self-Improving", data_dir=DATA_DIR / "self_improving")

# The Option B test arm (src/option_b.py; the operator's design, Nov 24, 2026): the Self-Improving analysis with
# Pinnacle's current prices shown, kept in its own folder and never mixed into the other two arms' numbers
OPTION_B = Arm(key="option_b", label="Option B test", data_dir=DATA_DIR / "option_b")
ARMS = {arm.key: arm for arm in (CONTROL, SELF_IMPROVING, OPTION_B)}


def get_arm(key: str) -> Arm:
    """Look up an arm by its key ('control' or 'self_improving')."""
    try:
        return ARMS[key]
    except KeyError:
        raise ValueError(f"Unknown arm '{key}' (use one of: {', '.join(ARMS)}).") from None


# Self-Improving-only folders
SI_SUNDAY_SNAPSHOTS_DIR = SELF_IMPROVING.snapshots_dir / "sunday"
SI_DATA_PACKS_DIR = SELF_IMPROVING.data_dir / "data_packs"
SI_LESSONS_DIR = SELF_IMPROVING.data_dir / "lessons"
SI_CFBD_CACHE_DIR = SELF_IMPROVING.data_dir / "cfbd"
