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
BRIEFING_STORIES = 10  # the page shows at most this many stories; the pipeline only writes for these
RUN_BUDGET_USD = 1.50  # pipeline.run stops making AI texts before its estimated cost passes this
BUDGET_ITEM_RESERVE_USD = 0.05  # one text (write + judge + one regeneration) stays under this
MAX_PER_OUTLET = 25     # max articles per outlet in ANY 48-hour window, counting stored ones
                        # (see docs/design_decisions.md)

# --- Clustering (pipeline/cluster.py) ---
# Cosine-similarity bands for all-MiniLM-L6-v2 embeddings of "title. abstract".
# Chosen a priori, NOT tuned on tests/evals (that labeled set is held out for evaluation):
# MiniLM cosine for two paraphrases of the same sentence is usually ~0.7-0.9, for texts on the
# same topic but different content usually ~0.4-0.65, and for unrelated news usually < 0.3.
# So >= 0.70 is treated as "clearly the same event", 0.50-0.70 as "related, unsure" (borderline),
# and < 0.50 as "different". HIGH sits at the top of the related range on purpose: a wrong merge
# mislabels coverage, while a missed merge only shows the story twice.
CLUSTER_LOW = 0.50
CLUSTER_HIGH = 0.70
EMBED_MODEL = "all-MiniLM-L6-v2"
# Ask the cheap LLM "same event?" for borderline pairs. Off by default (costs money); turn on with
# `--llm-check`. When off, borderline pairs are NOT merged.
CLUSTER_LLM_CHECK = False
CLUSTER_MAX_LLM_CALLS = 200   # per run, bounds cost; most similar borderline pairs are asked first

# --- LLM usage / cost (pipeline/llm.py) ---
# USD per million tokens: (input, output). Used only to log an estimated cost per run.
PRICES_PER_MTOK = {
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-sonnet-5-5": (2.00, 10.00),
}
LLM_MAX_TOKENS = 512
LLM_EFFORT = "low"      # default effort for call_json (cheap yes/no checks)
# Per-request timeout for LLM calls, in seconds. The SDK default (10 minutes, retried twice)
# let one hung request stall a whole run for ~30 minutes; a short yes/no check never needs that.
LLM_TIMEOUT_SECONDS = 60
LLM_MAX_RETRIES = 2

# --- Framing (pipeline/tag.py) ---
FRAMING_EFFORT = "medium"     # writing, not a yes/no check
FRAMING_MAX_TOKENS = 4096     # room for thinking + a 1-2 sentence JSON answer
FRAMING_BODY_CHARS = 1500     # Guardian full text is cut to this many characters in the prompt
FRAMING_MAX_SENTENCES = 2

# --- Faithfulness judge (pipeline/judge.py) ---
JUDGE_EFFORT = "medium"       # careful reading, not a quick yes/no
JUDGE_MAX_TOKENS = 4096       # room for thinking + one verdict and reason per claim
JUDGE_BODY_CHARS = 3000       # Guardian full text is cut to this many characters for the judge
# Pass rule: passed = (score >= JUDGE_PASS_MIN_SCORE), where score = supported claims / all claims.
# 1.0 means EVERY claim must be "supported"; one partially_supported or not_supported claim fails
# the summary (it is then regenerated once, then flagged). Partial never counts as supported.
JUDGE_PASS_MIN_SCORE = 1.0

# --- Neutral synthesis (pipeline/synthesize.py) ---
SYNTH_EFFORT = "medium"       # writing, not a yes/no check
SYNTH_MAX_TOKENS = 4096       # room for thinking + a 3-5 sentence JSON answer
SYNTH_BODY_CHARS = 1500       # Guardian full text cut for the writer (the judge sees more, 3000)
SYNTH_MAX_SENTENCES = 5

# --- Layered briefing: short + full versions (pipeline/tag.py, pipeline/synthesize.py) ---
LENGTHS = ("short", "full")
SHORT_SUMMARY_MAX_SENTENCES = 2
SHORT_SUMMARY_MAX_WORDS = 40      # words counted without the [article_id] citations
SHORT_FRAMING_SENTENCES = 1       # exactly one
# The prompt asks for about 25 words; the code only rejects more than 35. Outlet names use up
# words ("The Wall Street Journal and the Christian Science Monitor ..."), so 25 is a target,
# not a limit (see docs/design_decisions.md).
SHORT_FRAMING_TARGET_WORDS = 25   # what prompts/framing_short.md asks for
SHORT_FRAMING_MAX_WORDS = 35      # hard cap enforced in pipeline/checks.py

# Reader-facing text must describe the coverage, not our data. Any of these (case-insensitive,
# whole words) fails the check and triggers the one regeneration. Known cost: legitimate uses
# ("summary judgment", "abstract art", "made headlines") are rejected too and must be reworded.
BANNED_PHRASES = (
    "excerpt", "excerpts", "excerpted",
    "summary", "summaries",
    "text provided", "provided text", "articles provided", "provided articles",
    "abstract", "abstracts",
    "headline", "headlines",
    "snippet", "snippets",
    "short description", "short descriptions", "brief description", "brief descriptions",
    "this group",
)

# Framings make only positive, checkable claims about what a side's coverage emphasizes. Claims
# about absence or comparison ("doesn't mention", "unlike other outlets") can't be verified: we
# store only headline + abstract for most outlets, and the judge sees only the cited articles.
# Readers compare the three columns themselves. Same matching as BANNED_PHRASES (whole words,
# case-insensitive, curly apostrophes count as straight ones); applied to framings only.
# Known cost: a legitimate fact ("the board voted to omit the clause") must be reworded.
ABSENCE_PHRASES = (
    # absence
    "not mention", "doesn't mention", "don't mention", "didn't mention", "no mention",
    "without mentioning", "no reference", "not report", "doesn't report", "don't report",
    "didn't report", "not address", "doesn't address", "don't address", "didn't address",
    "leaves out", "leave out", "left out", "leaving out",
    "omits", "omit", "omitted", "omitting", "omission",
    "ignores", "ignore", "ignored", "ignoring", "overlooks", "overlooked",
    "fails to", "failed to", "silent on", "absent", "absence",
    # comparison with other coverage
    "unlike", "instead", "rather than", "contrast", "contrasts", "contrasting",
    "compared with", "compared to", "whereas",
    "other outlets", "other coverage", "while others", "others do", "others don't",
)

# One topic label per multi-side story, chosen by the short-summary call (no extra cost).
TOPICS = ("World", "U.S. Politics", "Business & Economy", "Crime & Justice", "Science & Health",
          "Technology", "Sports", "Culture")
