"""Per-outlet cap: a briefing uses at most 25 articles per outlet from the last 48 hours, its NEWEST
ones (applied when clustering picks the window, not at ingest)."""
from datetime import datetime, timedelta, timezone

from pipeline import config, db
from pipeline.ingest import Article
from pipeline.ingest.util import newest_per_outlet

T0 = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)


def row(outlet: str, hours_ago: float, n: int = 0) -> dict:
    url = f"https://example.com/{outlet}/{hours_ago}/{n}"
    return {"id": url, "outlet": outlet, "published_at": (T0 - timedelta(hours=hours_ago)).isoformat()}


def article(outlet: str, hours_ago: float, n: int = 0) -> Article:
    r = row(outlet, hours_ago, n)
    return Article(id=r["id"], source="rss", outlet=outlet, url=r["id"], title=r["id"], abstract="",
                   published_at=r["published_at"])


def cap(articles):
    return newest_per_outlet(articles, config.MAX_PER_OUTLET)


def test_settings():
    assert (config.MAX_PER_OUTLET, config.FEED_WINDOW_HOURS) == (25, 48)


def test_one_long_feed_capped_to_newest_25():
    kept = cap([row("Axios", h) for h in range(30)])  # 30 articles within 30 hours
    assert len(kept) == 25
    assert max(T0 - datetime.fromisoformat(a["published_at"]) for a in kept) == timedelta(hours=24)


def test_cap_is_per_outlet_and_keeps_input_order():
    articles = [row("Axios", h * 0.5) for h in range(40)] + [row("Vox", h) for h in range(10)]
    kept = cap(articles)
    assert sum(a["outlet"] == "Axios" for a in kept) == 25
    assert sum(a["outlet"] == "Vox" for a in kept) == 10
    assert kept == [a for a in articles if a in kept]


def test_empty():
    assert cap([]) == []


def save(path, articles, fetched_at=None):
    db.save_articles(articles, path)
    if fetched_at:
        conn = db.connect(path)
        with conn:
            conn.executemany("UPDATE articles SET fetched_at = ? WHERE id = ?",
                             [(fetched_at, a.id) for a in articles])
        conn.close()


def test_burst_of_stored_articles_does_not_block_fresh_ones(tmp_path):
    """Regression (2026-12-02): 25 Guardian articles stored from one evening locked the outlet out
    for 48 hours under the old ingest cap. Now fresh articles are saved and replace the old ones
    in the window, so the briefing gets the outlet's newest 25."""
    path = tmp_path / "t.db"
    db.init_db(path)
    save(path, [article("The Guardian", 40 + i * 0.1, i) for i in range(25)])   # the old burst
    save(path, [article("The Guardian", i * 0.1, i) for i in range(30)])        # today's 30
    window = db.window_articles(T0, path)
    assert len(window) == 25
    assert all(T0 - datetime.fromisoformat(a["published_at"]) < timedelta(hours=3) for a in window)


def test_window_is_48_hours(tmp_path):
    path = tmp_path / "t.db"
    db.init_db(path)
    save(path, [article("Vox", 47), article("Vox", 49)])
    assert [a["published_at"] for a in db.window_articles(T0, path)] == [(T0 - timedelta(hours=47)).isoformat()]


def test_window_as_of_a_past_run_only_uses_articles_fetched_by_then(tmp_path):
    """Rebuilding a past run (`pipeline.cluster --as-of`) must not see articles fetched later."""
    path = tmp_path / "t.db"
    db.init_db(path)
    save(path, [article("Vox", 5)], fetched_at=(T0 - timedelta(hours=1)).isoformat())
    save(path, [article("Vox", 6)], fetched_at=(T0 + timedelta(hours=20)).isoformat())   # fetched later
    assert len(db.window_articles(T0, path)) == 2
    assert len(db.window_articles(T0, path, fetched_by=T0.isoformat())) == 1
