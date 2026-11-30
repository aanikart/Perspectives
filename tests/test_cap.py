from pipeline import config
from pipeline.ingest import Article
from pipeline.ingest.util import cap_per_outlet


def make(outlet: str, day: int) -> Article:
    url = f"https://example.com/{outlet}/{day}"
    return Article(id=url, source="rss", outlet=outlet, url=url, title=f"{outlet} {day}",
                   abstract="", published_at=f"2026-11-{day:02d}T12:00:00+00:00",
                   section=None, body=None)


def test_long_feed_is_capped_to_newest():
    articles = [make("Axios", d) for d in range(1, 31)]  # 30 articles, days 1..30
    kept = cap_per_outlet(articles, 25)
    assert len(kept) == 25
    assert min(a.published_at for a in kept).startswith("2026-11-06")  # days 1-5 dropped


def test_cap_is_per_outlet_and_short_feeds_untouched():
    articles = [make("Axios", d) for d in range(1, 31)] + [make("Vox", d) for d in range(1, 11)]
    kept = cap_per_outlet(articles, 25)
    counts = {o: sum(a.outlet == o for a in kept) for o in ("Axios", "Vox")}
    assert counts == {"Axios": 25, "Vox": 10}


def test_long_and_short_feeds_end_up_equal():
    """The point of the cap: two 100-item feeds can't drown out 25-item ones."""
    articles = [make(o, (i % 28) + 1) for o in ("Axios", "The Hill") for i in range(100)]
    articles += [make("Fox News", d) for d in range(1, 26)]
    kept = cap_per_outlet(articles, config.MAX_PER_OUTLET)
    counts = {o: sum(a.outlet == o for a in kept) for o in ("Axios", "The Hill", "Fox News")}
    assert counts == {"Axios": 25, "The Hill": 25, "Fox News": 25}


def test_empty():
    assert cap_per_outlet([], 25) == []
