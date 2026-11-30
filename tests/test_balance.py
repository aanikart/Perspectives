"""Balance is measured over the last 48 hours of publish time, not the whole database."""
from datetime import datetime, timedelta, timezone

from pipeline import db
from pipeline.balance import balance
from pipeline.ingest import Article

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)


def art(outlet, hours_ago, n):
    url = f"https://example.com/{outlet}/{n}"
    t = (NOW - timedelta(hours=hours_ago)).isoformat()
    return Article(id=url, source="rss", outlet=outlet, url=url, title="t", abstract="",
                   published_at=t)


def test_only_last_48_hours_counted(tmp_path):
    path = tmp_path / "t.db"
    db.init_db(path)
    db.save_articles([
        art("Vox", 1, 1), art("Vox", 47, 2),            # left, inside window
        art("BBC News", 10, 3),                          # center, inside
        art("Fox News", 5, 4),                           # right, inside
        art("Fox News", 49, 5), art("Fox News", 100, 6),  # right, OUTSIDE window
        art("BBC News", -1, 7),                          # center, in the future: not counted
    ], path)
    assert balance(now=NOW, db_path=path) == {"left": 2, "center": 1, "right": 1}


def test_window_is_configurable(tmp_path):
    path = tmp_path / "t.db"
    db.init_db(path)
    db.save_articles([art("Vox", 1, 1), art("Fox News", 30, 2)], path)
    assert balance(now=NOW, hours=24, db_path=path) == {"left": 1, "center": 0, "right": 0}
