# Handoff — Perspectives (as of 2026-11-30)

Everything in this file was measured on the local database on 2026-11-30 (stories from the
clustering run `20261201T005759Z`, i.e. the 48 hours up to Nov 30 evening PT). The database itself
is **not** on GitHub (see "Moving to a new machine").

## Update 2026-12-02 (new machine)

**Bug fixed: the app kept showing Nov 30 stories.** The app did read the latest run, but that run was
mostly Nov 30–Dec 1 news: the ingest cap (25 per outlet in any 48-hour window, counting stored
articles) let a burst of 25 articles stored on Nov 30 evening block every new article from The
Guardian, Fox News, The Hill and the Washington Times for 48 hours (Guardian API: HTTP 200, 50
results, 48 new, all dropped by the cap). And the header always printed today's date.
- The cap now applies when clustering picks the window: the 25 newest per outlet from the last 48 h.
- `pipeline.run` prints why a source saved 0 articles (fetch error, empty, commerce, already stored).
- The LLM borderline check is on by default in `pipeline.run` (`--no-llm-check`), ~1¢ per run.
- Every run's stories are kept. The app shows the latest run; `?date=2026-11-30` shows the poster's
  version; the header shows the run's own date.
- Nov 30 run restored: its stories had been wiped (the table used to be rebuilt each run). The 10
  multi-side stories were rebuilt from the article lists stored on that day's framing/summary rows
  (each reproduces its stored story key). Re-clustering on this machine did NOT reproduce them
  (6 of 9), likely small MiniLM similarity drift near 0.70 on new library versions. `?date=2026-11-30`
  now shows **10** stories, not 9: the one held back on Nov 30 (`35eff96a…`) was regenerated in a
  later run and passed (texts are cached by story key, so the page uses the passing version).
- `pipeline.run` writes AI texts only for the top 10 multi-side stories (`--top`), ranked all three
  sides first, then outlets, then recency (`pipeline/rank.py`, the page uses the same ranking), and
  stops before passing `--budget` (default $1.50).
- Today's run (`20261202T201646Z`): 10 stories written, est. **$1.06**; short summaries 7 valid /
  3 held back, so the page shows **7 stories**. Short framings 23/27 valid, full 23/27.
  Screenshot: `docs/screenshots/briefing-2026-12-02.png`.
- Tests: **287 passing**. AI cost logged in `llm_usage` so far: **$3.85**.
- Local backups (gitignored): `data/perspectives.backup-20261202-pre-fix.db`, `...-pre-run.db`.

The rest of this file describes the state on 2026-11-30.

## Status by stage

| # | Stage | Status | Code |
|---|---|---|---|
| 1 | Ingest | Done. NYT + Guardian APIs, 13 RSS feeds; 15 outlets, 5 left / 5 center / 5 right; commerce filter; 25/outlet per 48 h | `pipeline/ingest/` |
| 2 | Cluster | Done. MiniLM + optional Haiku borderline check + strict chaining guard. 338 articles → 225 stories, 10 covered by ≥2 sides | `pipeline/cluster.py` |
| 3 | Frame each side | Done. Short (1 sentence, ~25 words, max 35) + full, own-side citations only, positive claims only, `--recheck` for old rows | `pipeline/tag.py` |
| 4 | Synthesize | Done. Short (≤2 sentences / ~40 words) + full "what happened", topic label | `pipeline/synthesize.py` |
| 5 | Judge | Done. Independent per-claim judge on all four kinds; regenerate once, then flag | `pipeline/judge.py`, `pipeline/checks.py` |
| 6 | Reader app | Done (v3). FastAPI + one HTML page: hero with balance bar, cards with coverage bar, dots, clamped columns, Read more (swap in place), originals, "What's your take?", end card | `api/` |

Tests: **274 passing** (`pytest -q`), no live API calls.
Screenshots: `docs/screenshots/` (`briefing.png` = v1, `briefing-v2*.png`, `briefing-v3.png`, `briefing-v3-mobile.png`).

## Latest numbers (for the poster)

**Judge results, stored rows** (the briefing shows only rows that passed):

| Kind | Items | Shown | Held back | Claims supported |
|---|---|---|---|---|
| Short framing | 24 | 20 | 4 | 87.5% (21/24) |
| Full framing | 24 | 21 | 3 | 92.7% (38/41) |
| Short summary | 10 | 9 | 1 | 93.3% (14/15) |
| Full summary | 10 | 8 | 2 | 95.0% (38/40) |

- "Supported" = the judge said the cited articles state the claim; partially supported does not count.
- History (also worth showing): before the 35-word cap and positive-only rule, 17/24 short and 13/24
  full framings were held back (70.8% / 70.8% supported). After: 4 and 3.
- The briefing currently shows **9 stories** (the 10th multi-side story's short summary was held back).

**Clustering** (dev set, 100 hand-labeled pairs, `tests/evals/results.md`): precision 1.00, recall
0.70 with the LLM check off, 0.85 with it on (F1 0.82 / 0.92). This set informed design decisions, so
it is a development set; the final number should come from the held-out set (to-do below).

**AI cost so far: about $1.82** — $1.81 logged in `llm_usage` (framing + synthesis + judging, all runs and
re-runs) plus $0.0095 for the clustering eval's LLM run. All costs are estimates from the per-token
prices in `pipeline/config.py`. One full run of all four kinds for 10 stories cost $1.03 (~10¢ per
story); re-runs only pay for new or held-back items because valid rows are cached by story key.

## Moving to a new machine

1. Clone and set up Python 3.12:
   ```
   git clone https://github.com/aanikart/perspectives.git && cd perspectives
   uv venv --python 3.12
   source .venv/bin/activate
   uv pip install -r requirements.txt
   ```
2. Create `.env` (copy `.env.example`) with your own values for:
   `NYT_API_KEY`, `GUARDIAN_API_KEY`, `ANTHROPIC_API_KEY`. Keys are never committed.
3. **Database:** `data/perspectives.db` is gitignored, so it is NOT on GitHub. It holds today's
   stories, all framings/summaries, the per-claim judgments and the `llm_usage` cost log behind the
   numbers above. To keep them, copy that file by hand (USB, AirDrop, cloud drive) into `data/` on the
   new machine. Without it, a fresh run ingests new articles and produces new stories and new numbers.
4. Git identity for this repo: `git config user.name "aanikat07"` and `git config user.email <your email>`,
   and GitHub auth: `brew install gh && gh auth login && gh auth setup-git`.
5. Run:
   ```
   pytest -q                                   # 274 tests, no API calls
   python -m pipeline.run                      # ingest + cluster + frame + summarize + judge (costs ~$1 for ~10 stories)
   python -m pipeline.run --skip-ingest        # re-cluster and process the stored articles only
   python -m pipeline.tag --recheck --dry-run  # list stored framings that fail today's rules
   uvicorn api.main:app --reload               # open http://127.0.0.1:8000
   ```
   The first clustering run downloads the MiniLM model (~90 MB).

## Open to-dos

1. **Spot-check script fix + 20 hand checks.** `tests/evals/judge_spot_check.py` samples the latest
   attempt per `story_key` only; since schema v2 it must group by (story_key, kind, side, length).
   `tests/evals/spot_checks.md` is **stale**: it was generated from the v1 summaries, whose judgments
   were dropped in the v2 migration. Fix the script, regenerate, then fill in the 20 human verdicts →
   human–judge agreement % for the poster.
2. **Held-out clustering set** (plan in `tests/evals/README.md`): ~50 new pairs from a later day's
   articles, frozen and labeled before running clustering; measure once, LLM off and on.
3. **Order-neutrality eval:** summarize each story twice with shuffled source order and compare
   (not built). Feed balance vs. a chronological feed is also not built (`pipeline.balance` only
   reports ingest balance).
4. **Tighter short framings:** 5 short framings sit at exactly 35 words; the target is ~25. The judge
   also often rates "leads with" / "highlights" as only partly supported (a claim about prominence the
   text doesn't state); consider asking framings to say "reports" instead. Do not change the judge.
5. Personalization (topic preferences) is not built yet.

## Prompt to give Claude Code on the new machine

```
I'm continuing the Perspectives project on a new machine. Read CLAUDE.md, docs/HANDOFF.md,
docs/design_decisions.md and tests/evals/README.md to catch up. Then check the setup: confirm
.venv uses Python 3.12, `pytest -q` passes (274 expected), `.env` has the three key names (don't
print the values), and whether data/perspectives.db exists (if not, tell me before running anything
that calls an API). Don't change the pipeline, prompts or judge yet. Then propose a plan for the open
to-dos in HANDOFF.md, starting with fixing tests/evals/judge_spot_check.py and regenerating the 20
spot checks. Commit and push after each finished step, and report real numbers only.
```
