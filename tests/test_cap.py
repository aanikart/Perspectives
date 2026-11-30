"""Per-outlet cap: at most 25 articles per outlet in ANY 48-hour window, counting stored ones."""
from datetime import datetime, timedelta, timezone

from pipeline import config
from pipeline.ingest import Article
from pipeline.ingest.util import cap_per_window

T0 = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)


def make(outlet: str, hours_ago: float, n: int = 0) -> Article:
    t = (T0 - timedelta(hours=hours_ago)).isoformat()
    url = f"https://example.com/{outlet}/{hours_ago}/{n}"
    return Article(id=url, source="rss", outlet=outlet, url=url, title=url, abstract="",
                   published_at=t)


def cap(articles, stored=None):
    return cap_per_window(articles, stored or {}, config.MAX_PER_OUTLET, config.FEED_WINDOW_HOURS)


def test_settings():
    assert (config.MAX_PER_OUTLET, config.FEED_WINDOW_HOURS) == (25, 48)


def test_one_long_feed_capped_to_newest_25():
    articles = [make("Axios", h) for h in range(30)]  # 30 articles within 30 hours
    kept = cap(articles)
    assert len(kept) == 25
    assert max(T0 - datetime.fromisoformat(a.published_at) for a in kept) == timedelta(hours=24)


def test_stored_articles_count_against_the_cap():
    """The drift fix: 20 already stored in the window leave room for only 5 more."""
    stored = {"New York Post": [T0 - timedelta(hours=h) for h in range(1, 21)]}
    new = [make("New York Post", h + 0.5) for h in range(10)]
    assert len(cap(new, stored)) == 5


def test_full_window_accepts_nothing_new():
    stored = {"Fox News": [T0 - timedelta(hours=h) for h in range(25)]}
    assert cap([make("Fox News", 0.5)], stored) == []


def test_articles_outside_48_hours_dont_count():
    stored = {"Vox": [T0 - timedelta(hours=50 + h) for h in range(25)]}  # all older than 48h
    new = [make("Vox", h) for h in range(10)]
    assert len(cap(new, stored)) == 10


def test_any_window_not_just_the_last_48_hours():
    """The window slides: it doesn't have to end now."""
    stored = {"BBC News": [T0 - timedelta(hours=40 + i * 0.5) for i in range(25)]}  # 40-52h ago
    # An article 20h ago shares a 48h window (52h ago to 4h ago) with all 25 stored ones.
    assert cap([make("BBC News", 20)], stored) == []
    # An article 1h ago: any 48h window containing it starts at most 49h ago, so it holds
    # at most 19 of the stored ones (40-49h ago), leaving room.
    assert len(cap([make("BBC News", 1)], stored)) == 1


def test_cap_is_per_outlet():
    articles = [make("Axios", h * 0.5) for h in range(40)] + [make("Vox", h) for h in range(10)]
    kept = cap(articles)
    assert sum(a.outlet == "Axios" for a in kept) == 25
    assert sum(a.outlet == "Vox" for a in kept) == 10


def test_never_more_than_25_in_any_window():
    """Property check: whatever is stored + kept, no 48h window has more than 25."""
    stored = {"The Hill": [T0 - timedelta(hours=h * 3) for h in range(30)]}  # spread over 90h
    new = [make("The Hill", h * 0.7, n) for n, h in enumerate(range(100))]  # 0-70h ago
    kept = cap(new, stored)
    times = sorted(stored["The Hill"] + [datetime.fromisoformat(a.published_at) for a in kept])
    for s in times:
        assert sum(1 for t in times if s <= t <= s + timedelta(hours=48)) <= 25


def test_empty():
    assert cap([]) == []
