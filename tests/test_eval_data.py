"""The frozen clustering eval set must be complete and match what the labeler saw."""
from tests.evals.data import load_cluster_articles, load_cluster_pairs


def test_every_pair_id_is_in_frozen_articles():
    articles = load_cluster_articles()
    pairs = load_cluster_pairs()
    refs = [p[f"id_{s}"] for p in pairs for s in "ab"]
    assert len(refs) == 200
    assert [i for i in refs if i not in articles] == []


def test_frozen_headlines_match_labeled_csv():
    articles = load_cluster_articles()
    for p in load_cluster_pairs():
        for s in "ab":
            a = articles[p[f"id_{s}"]]
            assert a["headline"] == p[f"headline_{s}"]
            assert a["outlet"] == p[f"outlet_{s}"]


def test_frozen_articles_have_required_fields():
    for a in load_cluster_articles().values():
        assert set(a) == {"id", "outlet", "headline", "abstract", "published_at"}
        assert a["id"] and a["outlet"] and a["headline"] and a["published_at"]


def test_labels_are_yes_or_no():
    assert {p["same_event"] for p in load_cluster_pairs()} <= {"yes", "no"}
