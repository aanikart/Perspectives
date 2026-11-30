from collections import Counter

from pipeline import ratings
from pipeline.ingest import guardian, nyt, rss

SCALE = {"Left": "left", "Lean Left": "left", "Center": "center",
         "Lean Right": "right", "Right": "right"}


def test_csv_columns_and_values():
    rows = ratings.load_rows()
    assert list(rows[0].keys()) == ["outlet", "allsides_rating", "bucket", "source",
                                    "checked_on", "verified"]
    for r in rows:
        assert r["allsides_rating"] in SCALE
        assert r["bucket"] == SCALE[r["allsides_rating"]]  # 5-point scale collapsed to 3
        assert r["source"].startswith("https://www.allsides.com/")
        assert r["verified"] in ("yes", "no")


def test_every_feed_outlet_has_a_rating():
    rated = ratings.load_ratings()
    missing = [f["outlet"] for f in rss.load_feeds() if f["outlet"] not in rated]
    assert missing == []


def test_buckets_are_balanced():
    rated = ratings.load_ratings()
    assert set(rated.values()) <= set(ratings.BUCKETS)
    counts = Counter(rated.values())
    print(f"bucket counts: {dict(counts)}")
    # Every side gets the same number of outlets (5/5/5), so no side starts with an advantage.
    assert counts["left"] == counts["center"] == counts["right"], f"unequal outlets: {dict(counts)}"


def test_api_outlet_names_match_parsers():
    rated = ratings.load_ratings()
    nyt_raw = {"results": [{"title": "T", "url": "https://www.nytimes.com/a.html",
                            "published_date": "2026-11-29T10:00:00-05:00"}]}
    guardian_raw = {"response": {"results": [{"webUrl": "https://www.theguardian.com/a",
                                              "webTitle": "T",
                                              "webPublicationDate": "2026-11-29T10:00:00Z"}]}}
    assert nyt.parse(nyt_raw)[0].outlet in rated
    assert guardian.parse(guardian_raw)[0].outlet in rated
