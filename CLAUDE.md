# Perspectives — multi-perspective news feed

A personalized daily news briefing. For each top story, it shows how left, center and right outlets
cover it, plus a neutral AI "what happened". The reader forms their own opinion. That is the point of
the app: AI gathers and sorts, the human judges.

This is a class final project. The grading rubric cares about: (1) sophisticated multi-step /
multi-agent workflows plus well-designed tests, (2) ethics tied to concrete design decisions,
(3) a real personal need. Keep the code simple enough to explain on a poster.

**Current status and next steps: see `docs/HANDOFF.md`.**

## Hard rules (never break these)

- **No paywall bypassing, no scraping article bodies from publisher sites.** Content comes ONLY from
  official APIs and RSS feeds (see Data sources). If a source gives only a headline + abstract,
  that is all we store and show.
- **Always link to the original article.** Every card and every cited claim links to its outlet.
- **Personalization changes which stories appear, never which sides.** Every story shown includes
  all available perspectives; a side that covered a story is never hidden (held-back framings show
  a muted "held back" column, sides that didn't cover it show "Not covered by … outlets in our sources.").
- **Every sentence of AI text must cite the article(s) it came from** (`[article_id]`). No uncited claims.
- **Flagged (valid = 0) AI text is never shown.**
- Never commit API keys, the database or the venv. Keys live in `.env` (gitignored); `.env.example`
  lists the names. `data/*.db` and `.venv/` are gitignored.

## Architecture: 6 stages

```
sources → 1 ingest → 2 cluster → 3 frame each side → 4 synthesize → 5 judge → 6 reader app
```

1. **Ingest** (`pipeline/ingest/`): NYT + Guardian APIs and RSS (`data/feeds.yaml`), one module per
   source returning the same `Article`. Commerce/shopping posts dropped, already-stored URLs skipped;
   a source that saves 0 prints why. 15 outlets, 5 left / 5 center / 5 right
   (`data/outlet_ratings.csv`, AllSides).
2. **Cluster** (`pipeline/cluster.py`): MiniLM (`all-MiniLM-L6-v2`, local) cosine similarity of
   "title. abstract" over the last 48 h, **at most the 25 newest articles per outlet**
   (`db.window_articles`); >= 0.70 same event, 0.50–0.70 borderline (merged only if the Haiku
   "same event?" check says yes; on by default in `pipeline.run`, `--no-llm-check`), strict chaining
   guard. Never uses outlet lean. **Every run's stories are kept** (by `run_id`); the pipeline and
   the app use the latest run. AI outputs are keyed by a **stable story key** (sha1 of sorted
   member article ids, `pipeline/tag.py: story_key`).
   `pipeline.run` writes AI texts only for the **top 10 multi-side stories** the page will show
   (`pipeline/rank.py`) and stops before its estimated cost passes `--budget` (default $1.50).
3. **Frame** (`pipeline/tag.py`, `prompts/framing.md`, `prompts/framing_short.md`): for stories
   covered by >= 2 sides, each side gets a **short** framing (1 sentence, aim ~25 words, hard max 35)
   and a **full** framing (a few sentences). Framings see and cite **only their own side's articles**
   and make only **positive, verifiable claims** ("focuses on", "highlights", "quotes"). No absence or
   comparison claims ("doesn't mention", "leaves out", "unlike other outlets", "instead", …): absence
   can't be verified from headline + summary data, and readers compare the columns themselves.
   The model is never told the side's lean label.
4. **Synthesize** (`pipeline/synthesize.py`, `prompts/synthesize.md`, `prompts/synthesize_short.md`):
   neutral "what happened" in **short** (<= 2 sentences / ~40 words) and **full** (<= 5 sentences)
   versions, citing articles from all sides. The short call also returns a topic label from a fixed
   list (`config.TOPICS`).
5. **Judge** (`pipeline/judge.py`, `prompts/judge.md`; owned by the evaluator, keep it independent):
   one call per text checks each sentence ONLY against the articles it cites: supported /
   partially_supported / not_supported. Partial does not count as supported; a text passes only if
   every claim is supported. All four kinds (short/full × summary/framing) are judged.
   **Every AI text goes through:** citation check + banned meta-phrases ("excerpt", "summary",
   "text provided", "headline", …) + absence phrases (framings) + length limits (`pipeline/checks.py`)
   + judge. On failure: regenerate ONCE with the reasons as feedback, then store flagged (valid = 0).
   Per-claim verdicts and reasons are stored in `judgments`.
6. **Reader app** (`api/main.py` + `api/templates/briefing.html`): **FastAPI serving one plain
   HTML/CSS page** (Jinja2, minimal JS; no Next.js — the user chose this). Latest run by default;
   `?date=2026-11-30` shows the last run of that day; the header shows the run's date. Up to 10
   multi-side stories with a valid short summary, ranked by all three sides first, then outlet
   count, then recency (`pipeline/rank.py`, never lean). Card: story number,
   topic, serif headline, coverage bar, short "What happened" with superscript citation numbers and
   **who-reported-what dots** (one dot per side whose articles a sentence cites; sourcing only, never
   agreement or truth; legend once in the hero), three side columns (clamped to 3 lines), "Read more"
   swaps short → full in place, "Read the originals (N)", "What's your take?" (saved only in the
   reader's browser, localStorage). Ends with "You're caught up ✓". `GET /api/briefing` = same data as JSON.

LLM calls happen in ONE place: `pipeline/llm.py: call_json` (prompt file + Pydantic schema; invalid
JSON retried once, then logged and skipped). Every call's tokens and estimated cost go to `llm_usage`.

## Data sources

- NYT Developer APIs: Top Stories, Article Search (headline, abstract, URL only). Key: `NYT_API_KEY`
- Guardian Open Platform: full text OK (non-commercial). Key: `GUARDIAN_API_KEY`
- RSS feeds listed in `data/feeds.yaml`, each tagged with its outlet name
- Claude API: `ANTHROPIC_API_KEY`

## Stack and conventions

- Python 3.12 (venv via `uv`), FastAPI + Jinja2, SQLite (stdlib `sqlite3`), `feedparser`, `httpx`, `pytest`
- Claude API via the `anthropic` SDK. `claude-haiku-5-5` for cheap yes/no checks (clustering),
  `claude-sonnet-5-5` for framing, synthesis and judging. Models, limits, phrase lists and prices
  live in `pipeline/config.py`.
- All prompts live in `prompts/*.md`, not inline in code, so we can show them on the poster.
- DB schema version 2 (`pipeline/db.py`): `summaries` (story_key, length), `framings`
  (story_key, side, length), `story_topics`, `judgments` (story_key, kind, side, length, attempt, claim).

## Repo layout

```
pipeline/   ingest/, cluster.py, tag.py, synthesize.py, judge.py, checks.py, citations.py,
            llm.py, db.py, config.py, ratings.py, rank.py, balance.py, run.py
prompts/    cluster_check.md, framing.md, framing_short.md, synthesize.md, synthesize_short.md, judge.md
api/        main.py, templates/briefing.html
data/       feeds.yaml, outlet_ratings.csv   (perspectives.db is local only, gitignored)
tests/      unit tests (+ fixtures/, fakes.py) and evals/ (labeled data, eval scripts, results.md)
docs/       design_decisions.md (ethics log), HANDOFF.md, mockup.png, screenshots/
```

## Commands

- `python -m pipeline.run` — ingest + cluster + frame + synthesize/judge once
  (`--no-llm-check`, `--skip-ingest`, `--skip-framing`, `--skip-synthesis`, `--top 10`, `--budget 1.50`)
- `python -m pipeline.cluster [--llm-check] [--as-of 2026-12-01T00:57:59Z]` — cluster only; `--as-of`
  rebuilds a past run from the articles fetched by then
- `python -m pipeline.tag` — framing only on stored stories (cached by story key; flagged ones retried)
- `python -m pipeline.tag --recheck [--dry-run]` — re-check stored VALID framings against today's
  rules and regenerate the ones that now fail (rules are not grandfathered)
- `python -m pipeline.synthesize` — summaries + judge only on stored stories
- `python -m pipeline.balance` — left/center/right article share over the last 48 h
- `uvicorn api.main:app --reload` — reader app on http://127.0.0.1:8000 (`?expand=first` opens card 1)
- `pytest -q` — unit tests, no live API calls (must pass before any commit)
- `python -m tests.evals.cluster_eval [--llm-check]` — clustering precision/recall on frozen labeled pairs
- `python -m tests.evals.judge_spot_check --n 20 --seed 0` — export judged claims for hand checks

## Evaluations (these go on the poster — keep them working)

- Clustering: `tests/evals/cluster_pairs.csv` (100 hand-labeled pairs, dev set) → `results.md`.
  A held-out set is planned (`tests/evals/README.md`).
- Faithfulness: judge scores per kind (stored on each row) + 20 human spot-checks (`spot_checks.md`).
- Order neutrality and feed balance: not built yet (see HANDOFF.md).

## Working style

- Build one stage at a time; each gets unit tests with saved fixture data in `tests/fixtures/`
  and mocked LLM clients (`tests/fakes.py`). No live API calls in unit tests.
- Prefer small, readable code over clever code. We have to explain it.
- Back up `data/perspectives.db` before any live run that rewrites AI outputs.
- Commit and push after each finished step.
- When a design choice has an ethical angle (what to show, how to rank, what claims AI may make),
  add a one-line note to `docs/design_decisions.md`. That file feeds the ethics section of the poster.
