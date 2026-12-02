"""Stage 2: group articles about the same event into stories.

    python -m pipeline.cluster [--llm-check] [--as-of 2026-12-01T00:57:59Z]

How it works:
1. Take the articles published in the last FEED_WINDOW_HOURS (48) hours, at most MAX_PER_OUTLET
   (25) per outlet, its newest ones (`db.window_articles`), so long feeds can't dominate.
2. Embed "title. abstract" with all-MiniLM-L6-v2 (runs locally). Vectors are normalized, so
   cosine similarity is a dot product.
3. Put every pair of articles in a band:
     similarity >= HIGH        -> same story
     LOW <= similarity < HIGH  -> borderline
     similarity < LOW          -> different stories
4. Borderline pairs are merged only if the LLM check is on AND the LLM says "same event".
   (On by default in `pipeline.run`, off by default here.) With the check off, they are not merged: two separate stories are better
   than one story that mixes two events and mislabels who covered what.
5. Stories = connected groups of merged pairs (union-find).
6. Chaining guard: A~B and B~C could pull A and C into one story even when A and C are
   unrelated. So every pair inside a story must be at least related (similarity >= LOW).
   While a pair isn't, the article least similar to the story's centroid is split off into
   its own story. This is strict on purpose: a wrong merge is worse than a missed one for
   this app (a looser "match the main article" rule was tried and rejected; see
   docs/design_decisions.md).
7. Save `stories` and `story_articles` under this run's id (earlier runs are kept), plus how many outlets per side covered each story.
   Outlet lean is only counted for display; it is never used to group or drop articles.
   Every LLM verdict (with its reason) goes to `cluster_checks`, and every article the guard
   takes out goes to `cluster_splits`, so each grouping decision can be explained.

`cluster_articles()` does steps 2-6 without touching the database (used by the evaluation);
`run()` adds steps 1 and 7.

Articles from the same outlet may be grouped (e.g. a live blog and a report on the same event).
"""
import argparse
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable

import numpy as np
from pydantic import BaseModel

from pipeline import config, db, llm
from pipeline.ratings import BUCKETS, load_ratings

log = logging.getLogger("pipeline.cluster")

Embedder = Callable[[list[str]], np.ndarray]   # texts -> one vector per text
# A pair check returns a SameEvent (verdict + reason), None (no valid answer), or a plain bool
# (handy in tests; stored with an empty reason).
PairCheck = Callable[[dict, dict, llm.Usage], "SameEvent | bool | None"]


# ---------- embedding ----------

_model = None


def minilm_embedder(texts: list[str]) -> np.ndarray:
    """Real embedder: sentence-transformers all-MiniLM-L6-v2 (downloaded once, runs locally)."""
    global _model
    if _model is None:
        from sentence_transformers import SentenceTransformer
        _model = SentenceTransformer(config.EMBED_MODEL)
    return _model.encode(texts, normalize_embeddings=True)


def article_text(a: dict) -> str:
    return f"{a['title']}. {a.get('abstract') or ''}".strip()


def normalize(vectors) -> np.ndarray:
    v = np.asarray(vectors, dtype=float)
    return v / np.linalg.norm(v, axis=1, keepdims=True)


# ---------- borderline LLM check ----------

class SameEvent(BaseModel):
    same_event: bool
    reason: str


def llm_same_event(a: dict, b: dict, usage: llm.Usage) -> "SameEvent | None":
    """Ask the cheap model whether two articles report the same event.
    Returns the verdict with its reason, or None if there was no valid answer."""
    return llm.call_json(
        "cluster_check",
        {"outlet_a": a["outlet"], "title_a": a["title"], "abstract_a": a.get("abstract") or "",
         "outlet_b": b["outlet"], "title_b": b["title"], "abstract_b": b.get("abstract") or ""},
        SameEvent, config.MODEL_CHEAP, usage)


def as_verdict(answer) -> "SameEvent | None":
    if answer is None or isinstance(answer, SameEvent):
        return answer
    return SameEvent(same_event=bool(answer), reason="")


# ---------- grouping ----------

class UnionFind:
    def __init__(self, n: int):
        self.parent = list(range(n))

    def find(self, i: int) -> int:
        while self.parent[i] != i:
            self.parent[i] = self.parent[self.parent[i]]
            i = self.parent[i]
        return i

    def union(self, i: int, j: int) -> None:
        self.parent[self.find(i)] = self.find(j)


def centroid(vectors: np.ndarray) -> np.ndarray:
    c = vectors.mean(axis=0)
    return c / np.linalg.norm(c)


def guard_chaining(members: list[int], emb: np.ndarray, low: float) -> tuple[list[int], list[dict]]:
    """Split off members until every pair in the group has similarity >= low.
    Returns (kept members, splits). Each split is {index, against, similarity}: the article
    taken out, the member it matched least, and that similarity. Each split-off article
    becomes its own story."""
    kept, splits = list(members), []
    while len(kept) > 2 and (emb[kept] @ emb[kept].T).min() < low:
        out = kept.pop(int(np.argmin(emb[kept] @ centroid(emb[kept]))))
        sims_to_rest = emb[kept] @ emb[out]
        worst = int(np.argmin(sims_to_rest))
        splits.append({"index": out, "against": kept[worst], "similarity": float(sims_to_rest[worst])})
    return kept, splits


@dataclass
class ClusterResult:
    groups: list[list[int]]                             # article indexes per story
    stats: dict
    verdicts: list[dict] = field(default_factory=list)  # every LLM check: a, b, similarity, same_event, reason
    splits: list[dict] = field(default_factory=list)    # every guard split: article, against, similarity


def group(articles: list[dict], emb: np.ndarray, *, low: float = config.CLUSTER_LOW,
          high: float = config.CLUSTER_HIGH, llm_check: bool = False,
          check_pair: PairCheck = llm_same_event, max_llm_calls: int = config.CLUSTER_MAX_LLM_CALLS,
          usage: llm.Usage | None = None) -> ClusterResult:
    """Group article indexes into stories, given normalized embeddings. No database access."""
    usage = usage if usage is not None else llm.Usage()
    n = len(articles)
    sims = emb @ emb.T
    high_pairs, borderline = [], []
    for i in range(n):
        for j in range(i + 1, n):
            if sims[i, j] >= high:
                high_pairs.append((i, j))
            elif sims[i, j] >= low:
                borderline.append((i, j))
    stats = {"articles": n, "pairs_high": len(high_pairs), "pairs_borderline": len(borderline),
             "pairs_low": n * (n - 1) // 2 - len(high_pairs) - len(borderline),
             "llm_calls": 0, "llm_merges": 0, "llm_failures": 0, "llm_cap_hit": False,
             "split_by_guard": 0}

    uf = UnionFind(n)
    verdicts: list[dict] = []
    for i, j in high_pairs:
        uf.union(i, j)

    if llm_check:
        # Most similar borderline pairs first, so the call cap drops the least likely ones.
        for i, j in sorted(borderline, key=lambda p: -sims[p]):
            if uf.find(i) == uf.find(j):
                continue  # already in the same story; no need to ask
            if stats["llm_calls"] >= max_llm_calls:
                stats["llm_cap_hit"] = True
                log.warning("LLM call cap (%d) reached; remaining borderline pairs not merged",
                            max_llm_calls)
                break
            stats["llm_calls"] += 1
            verdict = as_verdict(check_pair(articles[i], articles[j], usage))
            verdicts.append({"a": articles[i]["id"], "b": articles[j]["id"],
                             "similarity": round(float(sims[i, j]), 4),
                             "same_event": None if verdict is None else verdict.same_event,
                             "reason": None if verdict is None else verdict.reason})
            if verdict is None:
                stats["llm_failures"] += 1   # no answer -> don't merge
            elif verdict.same_event:
                stats["llm_merges"] += 1
                uf.union(i, j)

    roots: dict[int, list[int]] = {}
    for i in range(n):
        roots.setdefault(uf.find(i), []).append(i)
    groups, splits = [], []
    for members in roots.values():
        kept, s = guard_chaining(members, emb, low)
        groups.append(kept)
        groups += [[x["index"]] for x in s]
        splits += [{"article": articles[x["index"]]["id"], "against": articles[x["against"]]["id"],
                    "similarity": round(x["similarity"], 4)} for x in s]
    stats["split_by_guard"] = len(splits)
    return ClusterResult(groups, stats, verdicts, splits)


def cluster_articles(articles: list[dict], embedder: Embedder | None = None, **kw):
    """Embed and group a list of articles ({id, outlet, title, abstract, ...}). No database
    access: the evaluation calls this on frozen data. Returns (ClusterResult, embeddings)."""
    if articles:
        emb = normalize((embedder or minilm_embedder)([article_text(a) for a in articles]))
    else:
        emb = np.zeros((0, 1))
    return group(articles, emb, **kw), emb


# ---------- building and saving stories ----------

def build_stories(articles: list[dict], emb: np.ndarray, groups: list[list[int]], run_id: str,
                  ratings: dict[str, str]) -> tuple[list[dict], list[dict]]:
    """Story rows and story_articles rows. Biggest stories first (ids are just for reference)."""
    created_at = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    stories, links = [], []
    groups = sorted(groups, key=lambda g: (-len(g), min(articles[i]["published_at"] for i in g)))
    for n, members in enumerate(groups, start=1):
        story_id = f"{run_id}-{n:04d}"
        sims = emb[members] @ centroid(emb[members])
        rep = articles[members[int(np.argmax(sims))]]
        outlets = {articles[i]["outlet"] for i in members}
        per_side = {b: 0 for b in BUCKETS}
        for outlet in outlets:
            if outlet in ratings:
                per_side[ratings[outlet]] += 1
            else:
                log.warning("outlet %r has no rating in outlet_ratings.csv", outlet)
        times = [articles[i]["published_at"] for i in members]
        stories.append({
            "id": story_id, "run_id": run_id, "created_at": created_at,
            "headline": rep["title"], "rep_article_id": rep["id"],
            "first_published": min(times), "last_published": max(times),
            "n_articles": len(members), "n_outlets": len(outlets),
            "n_left": per_side["left"], "n_center": per_side["center"], "n_right": per_side["right"]})
        links += [{"story_id": story_id, "article_id": articles[i]["id"],
                   "similarity_to_centroid": round(float(s), 4)} for i, s in zip(members, sims)]
    return stories, links


def run(*, now: datetime | None = None, db_path=None, embedder: Embedder | None = None,
        llm_check: bool = config.CLUSTER_LLM_CHECK, check_pair: PairCheck = llm_same_event,
        max_llm_calls: int = config.CLUSTER_MAX_LLM_CALLS, usage: llm.Usage | None = None,
        run_id: str | None = None, as_of: bool = False) -> dict:
    """Cluster the last 48 hours of articles and save them as this run's stories. Returns stats.
    as_of=True rebuilds a past run: only articles already fetched at `now` are used."""
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).replace(microsecond=0)
    run_id = run_id or now.strftime("%Y%m%dT%H%M%SZ")
    db.init_db(db_path)
    articles = db.window_articles(now, db_path, fetched_by=now.isoformat() if as_of else None)
    result, emb = cluster_articles(articles, embedder, llm_check=llm_check, check_pair=check_pair,
                                   max_llm_calls=max_llm_calls, usage=usage)
    stats = result.stats
    stories, links = build_stories(articles, emb, result.groups, run_id, load_ratings())
    db.save_stories(run_id, stories, links, db_path)
    db.save_cluster_log(run_id, result.verdicts, result.splits, db_path)
    for s in result.splits:
        log.info("guard split %s off (similarity %.3f to %s, below CLUSTER_LOW)",
                 s["article"], s["similarity"], s["against"])

    stats["stories"] = len(stories)
    stats["single_article_stories"] = sum(s["n_articles"] == 1 for s in stories)
    stats["multi_outlet_stories"] = sum(s["n_outlets"] > 1 for s in stories)
    stats["all_three_sides"] = sum(min(s["n_left"], s["n_center"], s["n_right"]) > 0 for s in stories)
    log.info("cluster: %s", stats)
    return stats


def summary(stats: dict) -> str:
    return (f"cluster: {stats['articles']} articles in window; pairs high/borderline/low = "
            f"{stats['pairs_high']}/{stats['pairs_borderline']}/{stats['pairs_low']}; "
            f"LLM calls {stats['llm_calls']} (merged {stats['llm_merges']}, failed "
            f"{stats['llm_failures']}{', CAP HIT' if stats['llm_cap_hit'] else ''}); "
            f"split by chaining guard {stats['split_by_guard']}; "
            f"{stats['stories']} stories ({stats['single_article_stories']} single-article), "
            f"{stats['multi_outlet_stories']} multi-outlet, {stats['all_three_sides']} with all three sides")


def add_llm_check_flag(parser: argparse.ArgumentParser, default: bool = config.CLUSTER_LLM_CHECK) -> None:
    """--llm-check / --no-llm-check. pipeline.run turns it on by default; elsewhere it is off."""
    parser.add_argument("--llm-check", action=argparse.BooleanOptionalAction, default=default,
                        help=f"ask the cheap LLM about borderline pairs (costs money; default {'on' if default else 'off'})")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    add_llm_check_flag(parser)
    parser.add_argument("--as-of", metavar="UTC_TIME",
                        help="rebuild a past run (e.g. 2026-12-01T00:57:59Z): cluster the 48 hours "
                             "before that time, using only articles fetched by then")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpx2").setLevel(logging.WARNING)
    usage = llm.Usage()
    now = datetime.fromisoformat(args.as_of.replace("Z", "+00:00")) if args.as_of else datetime.now(timezone.utc)
    run_id = now.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    stats = run(now=now, llm_check=args.llm_check, usage=usage, run_id=run_id, as_of=bool(args.as_of))
    usage.save(run_id)
    print(summary(stats))
    print(usage.summary())


if __name__ == "__main__":
    main()
