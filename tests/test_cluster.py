"""Clustering tests. No model download, no API: a fake embedder returns each fixture article's
hand-set vector, and the LLM check is a plain function we pass in."""
import sqlite3
from datetime import datetime

import numpy as np
import pytest

from pipeline import cluster, db, llm
from pipeline.ingest import Article
from tests.helpers import load_fixture

FIX = load_fixture("cluster_articles_fixture.json")
NOW = datetime.fromisoformat(FIX["now"])
VECTORS = {cluster.article_text(a): a["vector"] for a in FIX["articles"]}


def fake_embedder(texts):
    return np.array([VECTORS[t] for t in texts])


def no_llm(a, b, usage):
    raise AssertionError("LLM must not be called")


@pytest.fixture
def db_path(tmp_path):
    path = tmp_path / "test.db"
    db.init_db(path)
    db.save_articles([Article(source="test", **{k: v for k, v in a.items() if k != "vector"})
                      for a in FIX["articles"]], path)
    return path


def run(db_path, **kw):
    kw.setdefault("check_pair", no_llm)
    return cluster.run(now=NOW, db_path=db_path, embedder=fake_embedder, run_id="test", **kw)


def stories_by_article(db_path):
    """{article_id: frozenset of article ids in its story}."""
    conn = sqlite3.connect(db_path)
    rows = conn.execute("SELECT story_id, article_id FROM story_articles").fetchall()
    groups = {}
    for sid, aid in rows:
        groups.setdefault(sid, set()).add(aid)
    return {aid: frozenset(groups[sid]) for sid, aid in rows}


def test_window_excludes_old_articles(db_path):
    stats = run(db_path)
    assert stats["articles"] == 11
    assert "rail-nypost-old" not in stories_by_article(db_path)


def test_high_pairs_merge_and_low_pairs_dont(db_path):
    run(db_path)
    s = stories_by_article(db_path)
    assert s["rail-nbc"] == {"rail-nbc", "rail-bbc", "rail-fox"}
    assert s["fire-guardian"] == {"fire-guardian", "fire-wtimes"}
    assert s["bread-vox"] == {"bread-vox"}


def test_borderline_not_merged_when_flag_off(db_path):
    stats = run(db_path)  # no_llm raises if called
    assert stats["pairs_borderline"] == 1 and stats["llm_calls"] == 0
    s = stories_by_article(db_path)
    assert s["rates-fed"] == {"rates-fed"} and s["rates-ecb"] == {"rates-ecb"}


@pytest.mark.parametrize("verdict, merged", [(True, True), (False, False), (None, False)])
def test_borderline_follows_llm_verdict(db_path, verdict, merged):
    asked = []

    def check(a, b, usage):
        asked.append({a["id"], b["id"]})
        return verdict

    stats = run(db_path, llm_check=True, check_pair=check)
    assert asked == [{"rates-fed", "rates-ecb"}]
    assert (stories_by_article(db_path)["rates-fed"] == {"rates-fed", "rates-ecb"}) == merged
    assert stats["llm_failures"] == (1 if verdict is None else 0)


def test_chaining_guard_splits_unrelated_ends(db_path):
    stats = run(db_path)
    s = stories_by_article(db_path)
    # wsj~nn and nn~csm are 0.8, but wsj vs csm is only 0.28 -> not one story.
    assert s["chain-wsj"] != s["chain-csm"]
    assert stats["split_by_guard"] == 1
    assert s["chain-nn"] == {"chain-nn", "chain-csm"} and s["chain-wsj"] == {"chain-wsj"}


def test_guard_keeps_tight_group():
    emb = cluster.normalize([[1, 0.1, 0], [1, 0, 0.1], [1, 0.1, 0.1]])
    assert cluster.guard_chaining([0, 1, 2], emb, 0.5) == ([0, 1, 2], [])


def test_guard_split_records_the_failing_pair():
    # A~B 0.98, B~C 0.6-ish, A vs C low: C is split off, and the split names A (its worst match).
    emb = cluster.normalize([[1, 0, 0], [0.9, 0.44, 0], [0.2, 0.98, 0]])
    kept, splits = cluster.guard_chaining([0, 1, 2], emb, 0.5)
    assert sorted(kept) == [0, 1]
    assert [(s["index"], s["against"]) for s in splits] == [(2, 0)]
    assert splits[0]["similarity"] < 0.5


def test_guard_never_leaves_a_pair_below_low():
    rng = np.random.default_rng(0)
    emb = cluster.normalize(rng.normal(size=(12, 5)) + np.array([3, 0, 0, 0, 0]))
    kept, _ = cluster.guard_chaining(list(range(12)), emb, 0.8)
    if len(kept) > 2:
        assert (emb[kept] @ emb[kept].T).min() >= 0.8


def test_cluster_articles_needs_no_database():
    arts = [dict(a) for a in FIX["articles"]
            if a["id"].startswith(("rail-", "bread-")) and a["id"] != "rail-nypost-old"]
    result, emb = cluster.cluster_articles(arts, fake_embedder)
    names = sorted(sorted(arts[i]["id"] for i in g) for g in result.groups)
    assert ["rail-bbc", "rail-fox", "rail-nbc"] in names and ["bread-vox"] in names
    assert emb.shape[0] == len(arts)


def test_guard_splits_recorded_with_article_ids(db_path):
    run(db_path)
    conn = sqlite3.connect(db_path)
    rows = conn.execute("SELECT article_id, against_article_id, similarity FROM cluster_splits").fetchall()
    assert len(rows) == 1
    art, against, sim = rows[0]
    assert {art, against} == {"chain-wsj", "chain-csm"} and sim < 0.5


def test_llm_verdicts_and_splits_saved_with_reasons(db_path):
    def check(a, b, usage):
        return cluster.SameEvent(same_event=True, reason="Both report the same rate decision.")

    run(db_path, llm_check=True, check_pair=check)
    conn = sqlite3.connect(db_path)
    rows = conn.execute("SELECT article_a, article_b, same_event, reason, similarity FROM cluster_checks").fetchall()
    assert len(rows) == 1
    a, b, same, reason, sim = rows[0]
    assert {a, b} == {"rates-fed", "rates-ecb"} and same == 1
    assert reason == "Both report the same rate decision." and 0.5 <= sim < 0.7
    assert conn.execute("SELECT COUNT(*) FROM cluster_splits").fetchone()[0] == 1  # the chain


def test_llm_no_answer_saved_as_null(db_path):
    run(db_path, llm_check=True, check_pair=lambda a, b, u: None)
    conn = sqlite3.connect(db_path)
    assert conn.execute("SELECT same_event, reason FROM cluster_checks").fetchall() == [(None, None)]


def test_stories_saved_with_counts(db_path):
    stats = run(db_path)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    rows = {r["rep_article_id"]: dict(r) for r in conn.execute("SELECT * FROM stories")}
    # 11 articles -> rail(3), fire(2), chain(2) + wsj, fed, ecb, bread singles = 7 stories
    assert stats["stories"] == len(rows) == 7
    assert stats["single_article_stories"] == 4
    assert stats["multi_outlet_stories"] == 3 and stats["all_three_sides"] == 1
    rail = next(r for r in rows.values() if r["rep_article_id"].startswith("rail-"))
    assert rail["headline"] in {a["title"] for a in FIX["articles"] if a["id"].startswith("rail-")}
    assert (rail["n_outlets"], rail["n_left"], rail["n_center"], rail["n_right"]) == (3, 1, 1, 1)
    assert rail["first_published"] == "2026-11-30T09:00:00+00:00"
    assert rail["last_published"] == "2026-11-30T11:00:00+00:00"
    fire = next(r for r in rows.values() if r["rep_article_id"].startswith("fire-"))
    assert (fire["n_left"], fire["n_center"], fire["n_right"]) == (1, 0, 1)
    sims = conn.execute("SELECT similarity_to_centroid FROM story_articles").fetchall()
    assert len(sims) == 11 and all(0 < s[0] <= 1.0001 for s in sims)


def test_rerun_does_not_duplicate(db_path):
    run(db_path)
    run(db_path)
    conn = sqlite3.connect(db_path)
    assert conn.execute("SELECT COUNT(*) FROM stories").fetchone()[0] == 7
    assert conn.execute("SELECT COUNT(*) FROM story_articles").fetchone()[0] == 11


def test_llm_call_cap_respected():
    # Three articles, every pair borderline (cosine 0.6).
    k = (1 / 0.6 - 1) ** 0.5
    emb = cluster.normalize([[1, k, 0, 0], [1, 0, k, 0], [1, 0, 0, k]])
    arts = [{"id": str(i), "outlet": "X", "title": "t", "published_at": "x"} for i in range(3)]
    calls = []
    result = cluster.group(arts, emb, llm_check=True, max_llm_calls=2,
                           check_pair=lambda a, b, u: calls.append(1) or False)
    assert len(calls) == 2 and result.stats["llm_cap_hit"]
    assert sorted(map(len, result.groups)) == [1, 1, 1]


def test_llm_same_event_uses_cluster_check_prompt(monkeypatch):
    seen = {}

    def fake_call_json(prompt_name, variables, schema, model, usage):
        seen.update(prompt=prompt_name, vars=variables, model=model)
        return schema(same_event=True, reason="Same vote.")

    monkeypatch.setattr(cluster.llm, "call_json", fake_call_json)
    a, b = FIX["articles"][0], FIX["articles"][1]
    verdict = cluster.llm_same_event(a, b, llm.Usage())
    assert verdict.same_event is True and verdict.reason == "Same vote."
    assert seen["prompt"] == "cluster_check" and seen["model"] == "claude-haiku-5-5"
    assert seen["vars"]["title_a"] == a["title"] and seen["vars"]["outlet_b"] == b["outlet"]


def test_empty_window(tmp_path):
    stats = cluster.run(now=NOW, db_path=tmp_path / "empty.db", embedder=fake_embedder, run_id="t")
    assert stats["articles"] == 0 and stats["stories"] == 0
