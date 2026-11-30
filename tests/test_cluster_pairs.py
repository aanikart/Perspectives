from tests.evals.make_cluster_pairs import keywords, make_pairs


def articles():
    outlets = ["Vox", "BBC News", "Fox News", "The Hill", "NBC News"]
    arts = []
    for i in range(60):
        title = f"Story number {i} about topic{i % 7} and region{i % 5}"
        arts.append({"id": f"a{i}", "outlet": outlets[i % 5], "title": title})
    return arts


def test_counts_and_constraints():
    pairs = make_pairs(articles(), n_pairs=30, n_likely=10)
    assert len(pairs) == 30
    assert all(a["outlet"] != b["outlet"] for a, b in pairs)
    keys = {tuple(sorted((a["id"], b["id"]))) for a, b in pairs}
    assert len(keys) == 30  # no pair twice


def test_likely_group_uses_each_article_once():
    arts = articles()
    pairs = make_pairs(arts, n_pairs=30, n_likely=10)
    likely = [(a, b) for a, b in pairs if len(keywords(a["title"]) & keywords(b["title"])) >= 2]
    assert len(likely) >= 10
    # The 10 chosen likely pairs never reuse an article; random pairs may overlap by chance,
    # so check the sampler directly with only likely pairs requested.
    only_likely = make_pairs(arts, n_pairs=10, n_likely=10)
    ids = [x["id"] for pair in only_likely for x in pair]
    assert len(ids) == len(set(ids))


def test_reproducible():
    assert make_pairs(articles(), 30, 10) == make_pairs(articles(), 30, 10)


def test_keywords_drop_stopwords():
    assert keywords("Trump says the Senate will vote on it") == {"trump", "senate", "vote"}
