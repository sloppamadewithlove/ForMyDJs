"""Application settings shared by the engine, CLI, and HTTP surface."""

import os
from pathlib import Path


VERSION = "0.3.0"
GITHUB_REPO = "sloppamadewithlove/ForMyDJs"

APP_DIR = Path(__file__).resolve().parent
STATIC = APP_DIR / "static"
DEFAULT_OUTPUT = Path.home() / "Downloads" / "ForMyDJ"
CACHE_DIR = Path.home() / "Library" / "Application Support" / "ForMyDJ"
RESTORE_VENV_DIR = CACHE_DIR / "venv"
ACTIVE_METADATA = CACHE_DIR / "metadata-active.jsonl"
UPDATE_CACHE = CACHE_DIR / "update-check.json"

MAX_ACTIVE_JOBS = 3
MAX_KEY_SECONDS = 300
KEY_SAMPLE_RATE = 11025
PROBE_TIMEOUT_SECONDS = 10
ANALYSIS_SAMPLE_RATE = 8000
BPM_ANALYSIS_SECONDS = 90
BPM_SKIP_SECONDS = 30
BPM_MIN = 70
BPM_MAX = 180
BPM_PRIOR_CENTER = 125.0
BPM_PRIOR_SIGMA = 0.32
BPM_KICK_CUTOFF_HZ = 200.0
WAVEFORM_BUCKETS = 64

UPDATE_CHECK_TIMEOUT_SECONDS = 4
UPDATE_CHECK_MAX_AGE_SECONDS = 6 * 60 * 60


def configured_default_output():
    """Return the explicitly configured output folder, if one exists."""
    value = os.environ.get("FORMYDJ_OUTPUT_DIR")
    if not value:
        return None
    return Path(value).expanduser()
