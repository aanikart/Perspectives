"""Central configuration: API keys (from .env), database path, model names."""
import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

NYT_API_KEY = os.getenv("NYT_API_KEY", "")
GUARDIAN_API_KEY = os.getenv("GUARDIAN_API_KEY", "")
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")

DB_PATH = Path(os.getenv("PERSPECTIVES_DB", ROOT / "data" / "perspectives.db"))

# Cheap yes/no checks (clustering) vs. framing, synthesis and judging.
MODEL_CHEAP = "claude-haiku-5-5"
MODEL_MAIN = "claude-sonnet-5-5"

HTTP_TIMEOUT = 20.0
FEED_WINDOW_HOURS = 48  # the app shows stories from the last 48 hours
MAX_PER_OUTLET = 25     # max articles per outlet in ANY 48-hour window, counting stored ones
                        # (see docs/design_decisions.md)
