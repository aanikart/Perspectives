"""Stage 2: group articles about the same event into stories.

    python -m pipeline.cluster [--llm-check]

How it works:
1. Take the articles published in the last FEED_WINDOW_HOURS (48) hours.
2. Embed "title. abstract" with all-MiniLM-L6-v2 (runs locally). Vectors are normalized, so
   cosine similarity is a dot product.
3. Put every pair of articles in a band:
     similarity >= HIGH        -> same story
     LOW <= similarity < HIGH  -> borderline
     similarity < LOW          -> different stories
4. Borderline pairs are merged only if the LLM check is on AND the LLM says "same event".
   With the check off (the default), they are not merged: two separate stories are better
   than one story that mixes two events and mislabels who covered what.
5. Stories = connected groups of merged pairs (union-find).
6. Chaining guard: A~B and B~C could pull A and C into one story even when A and C are
   unrelated. So every pair inside a story must be at least related (similarity >= LOW).
   While a pair isn't, the article least similar to the story's centroid is split off into
   its own story.
7. Save `stories` and `story_articles`, plus how many outlets per side covered each story.
   Outlet lean is only counted for display; it is never used to group or drop articles.

Articles from the same outlet may be grouped (e.g. a live blog and a report on the same event).
"""
import argparse
import logging
from datetime import datetime, timedelta, timezone
from typing import Callable

import numpy as np
from pydantic import BaseModel

from pipeline import config, db, llm
from pipeline.ratings import BUCKETS, load_ratings

log = logging.getLogger("pipeline.cluster")

Embedder = Callable[[list[str]], np.ndarray]   # texts -> one vector per text
PairCheck = Callable[[dict, dict, llm.Usage], "bool | None"]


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


def llm_same_event(a: dict, b: dict, usage: llm.Usage) -> bool | None:
    """Ask the cheap model whether two articles report the same event. None = no valid answer."""
    answer = llm.call_json(
        "cluster_check",
        {"outlet_a": a["outlet"], "title_a": a["title"], "abstract_a": a.get("abstract") or "",
         "outlet_b": b["outlet"], "title_b": b["title"], "abstract_b": b.get("abstract") or ""},
        SameEvent, config.MODEL_CHEAP, usage)
    return None if answer is None else answer.same_event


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


def guard_chaining(members: list[int], emb: np.ndarray, low: float) -> tuple[list[int], list[int]]:
    """Split off members until every pair in the group has similarity >= low.
    Returns (kept members, split-off members). Each split-off member becomes its own story."""
    kept, split = list(members), []
    while len(kept) > 2 and (emb[kept] @ emb[kept].T).min() < low:
        sims = emb[kept] @ centroid(emb[kept])
        split.append(kept.pop(int(np.argmin(sims))))
    return kept, split


def group(articles: list[dict], emb: np.ndarray, *, low: float = config.CLUSTER_LOW,
          high: float = config.CLUSTER_HIGH, llm_check: bool = False,
          check_pair: PairCheck = llm_same_event, max_llm_calls: int = config.CLUSTER_MAX_LLM_CALLS,
          usage: llm.Usage | None = None) -> tuple[list[list[int]], dict]:
    """Group article indexes into stories. Returns (list of groups, stats)."""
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
            verdict = check_pair(articles[i], articles[j], usage)
            if verdict is None:
                stats["llm_failures"] += 1   # no answer -> don't merge
            elif verdict:
                stats["llm_merges"] += 1
                uf.union(i, j)

    components: dict[int, list[int]] = {}
    for i in range(n):
        components.setdefault(uf.find(i), []).append(i)
    groups = []
    for members in components.values():
        kept, split = guard_chaining(members, emb, low)
        stats["split_by_guard"] += len(split)
        groups.append(kept)
        groups += [[s] for s in split]
    return groups, stats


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
        run_id: str | None = None) -> dict:
    """Cluster the last 48 hours of articles and replace the stories tables. Returns stats."""
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).replace(microsecond=0)
    run_id = run_id or now.strftime("%Y%m%dT%H%M%SZ")
    since = (now - timedelta(hours=config.FEED_WINDOW_HOURS)).isoformat()
    db.init_db(db_path)
    articles = db.articles_published_between(since, now.isoformat(), db_path)
    if articles:
        emb = normalize((embedder or minilm_embedder)([article_text(a) for a in articles]))
    else:
        emb = np.zeros((0, 1))
    groups, stats = group(articles, emb, llm_check=llm_check, check_pair=check_pair,
                          max_llm_calls=max_llm_calls, usage=usage)
    stories, links = build_stories(articles, emb, groups, run_id, load_ratings())
    db.replace_stories(stories, links, db_path)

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


def add_llm_check_flag(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--llm-check", action="store_true", default=config.CLUSTER_LLM_CHECK,
                        help="ask the LLM about borderline pairs (costs money; off by default)")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    add_llm_check_flag(parser)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpx2").setLevel(logging.WARNING)
    usage = llm.Usage()
    now = datetime.now(timezone.utc)
    run_id = now.strftime("%Y%m%dT%H%M%SZ")
    stats = run(now=now, llm_check=args.llm_check, usage=usage, run_id=run_id)
    usage.save(run_id)
    print(summary(stats))
    print(usage.summary())


if __name__ == "__main__":
    main()
