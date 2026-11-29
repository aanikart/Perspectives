# Perspectives — multi-perspective news feed

A personalized daily news briefing. For each top story, it shows how left, center and right outlets
cover it, plus a neutral AI summary. The reader forms their own opinion. That is the point of the
app: AI gathers and sorts, the human judges.

This is a class final project. The grading rubric cares about: (1) sophisticated multi-step /
multi-agent workflows plus well-designed tests, (2) ethics tied to concrete design decisions,
(3) a real personal need. Keep the code simple enough to explain on a poster.

## Hard rules (never break these)

- **No paywall bypassing, no scraping article bodies from publisher sites.** Content comes ONLY from
  official APIs and RSS feeds (see Data sources). If a source gives only a headline + abstract,
  that is all we store and show.
- **Always link to the original article.** Every card and every summary claim links to its outlet.
- **Personalization changes which stories appear, never which sides.** Every story shown includes
  all available perspectives.
- **Every sentence in an AI summary must cite the article(s) it came from.** No uncited claims.
- Never commit API keys. Keys live in `.env` (gitignored); `.env.example` lists the names.

## Architecture

```
sources → 1. ingest → 2. cluster → 3. tag perspectives → 4. synthesize + judge → 5. feed app
```

1. **Ingest** (`pipeline/ingest/`): pulls from APIs/RSS on a schedule, normalizes into the
   `articles` table. One module per source, all returning the same `Article` dataclass.
2. **Cluster** (`pipeline/cluster.py`): embeds headline+abstract with sentence-transformers
   (`all-MiniLM-L6-v2`, runs locally), finds candidate groups by cosine similarity, then asks an
   LLM "same event? yes/no" to confirm borderline pairs. Output: `stories` table.
3. **Tag** (`pipeline/tag.py`): outlet lean comes from `data/outlet_ratings.csv` (hand-made,
   cite AllSides). A framing agent per side writes 1–2 sentences: what this coverage emphasizes
   or omits.
4. **Synthesize + judge** (`pipeline/synthesize.py`, `pipeline/judge.py`): the synthesizer writes a
   neutral summary with inline citations `[article_id]`. A separate judge call checks each claim
   against the cited sources and stores a faithfulness score. Summaries that fail are regenerated
   once, then flagged.
5. **App**: FastAPI backend (`api/`) serves the feed; Next.js frontend (`web/`) renders it.

## Data sources

- NYT Developer APIs: Top Stories, Article Search (headline, abstract, URL only). Key: `NYT_API_KEY`
- Guardian Open Platform: full text OK (non-commercial). Key: `GUARDIAN_API_KEY`
- RSS feeds listed in `data/feeds.yaml`, each tagged with its outlet name
- GDELT DOC API (no key) for extra coverage of a story

## Stack and conventions

- Python 3.11+, FastAPI, SQLite (via `sqlite3` or SQLModel), `feedparser`, `httpx`, `pytest`
- Claude API via the `anthropic` SDK. `claude-haiku-5-5` for cheap yes/no checks (clustering),
  `claude-sonnet-5-5` for framing, synthesis and judging. Model names live in `pipeline/config.py`.
- All prompts live in `prompts/*.md`, not inline in code, so we can show them on the poster.
- Every LLM step returns JSON validated with Pydantic; on invalid JSON, retry once, then log and skip.
- Next.js + TypeScript + Tailwind in `web/`.

## Repo layout

```
pipeline/   ingest/, cluster.py, tag.py, synthesize.py, judge.py, config.py, run.py
prompts/    cluster_check.md, framing.md, synthesize.md, judge.md
api/        main.py (FastAPI)
web/        Next.js app
data/       feeds.yaml, outlet_ratings.csv
tests/      unit tests + evals/ (labeled data and evaluation scripts)
```

## Commands

- `python -m pipeline.run` — run the whole pipeline once
- `uvicorn api.main:app --reload` — backend on :8000
- `cd web && npm run dev` — frontend on :3000
- `pytest` — unit tests (must pass before any merge)
- `python -m tests.evals.run_all` — evaluation suite; writes `tests/evals/results.md`

## Evaluations (these go on the poster — keep them working)

- `tests/evals/cluster_pairs.csv`: ~50 hand-labeled article pairs (same event: yes/no). Report precision/recall.
- Faithfulness: judge scores across all summaries + 20 hand spot-checks in `tests/evals/spot_checks.md`.
- Order neutrality: summarize each story twice with shuffled source order; compare.
- Feed balance: left/center/right share in our feed vs. a chronological feed.

## Working style

- Build one pipeline stage at a time; each stage gets unit tests with saved fixture data in
  `tests/fixtures/` (no live API calls in unit tests).
- Prefer small, readable code over clever code. We have to explain it.
- When a design choice has an ethical angle (what to show, how to rank), add a one-line note to
  `docs/design_decisions.md`. That file feeds the ethics section of the poster.
