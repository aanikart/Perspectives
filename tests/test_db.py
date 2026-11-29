import sqlite3

from pipeline import db
from pipeline.ingest import Article, make_id


def _article(url: str, body=None) -> Article:
    return Article(id=make_id("nyt", url), source="nyt", outlet="The New York Times", url=url,
                   title="T", abstract="A", published_at="2026-11-29T15:00:00+00:00",
                   section="us", body=body)


def test_save_is_idempotent(tmp_path):
    path = tmp_path / "test.db"
    db.init_db(path)
    batch = [_article("https://x.com/1"), _article("https://x.com/2")]
    assert db.save_articles(batch, path) == 2
    assert db.save_articles(batch, path) == 0
    assert db.save_articles(batch + [_article("https://x.com/3")], path) == 1


def test_duplicate_url_with_different_id_is_ignored(tmp_path):
    path = tmp_path / "test.db"
    db.init_db(path)
    a = _article("https://x.com/1")
    b = Article(**{**a.__dict__, "id": "other:123"})
    assert db.save_articles([a, b], path) == 1


def test_stored_row_has_fetched_at(tmp_path):
    path = tmp_path / "test.db"
    db.init_db(path)
    db.save_articles([_article("https://x.com/1")], path)
    row = sqlite3.connect(path).execute("SELECT body, fetched_at FROM articles").fetchone()
    assert row[0] is None and row[1]
