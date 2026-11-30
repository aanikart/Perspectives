"""SQLite storage for articles (stdlib sqlite3)."""
import sqlite3
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

from pipeline import config
from pipeline.ingest.article import Article

SCHEMA = """
CREATE TABLE IF NOT EXISTS articles (
    id           TEXT PRIMARY KEY,
    source       TEXT NOT NULL,
    outlet       TEXT NOT NULL,
    url          TEXT NOT NULL UNIQUE,
    title        TEXT NOT NULL,
    abstract     TEXT,
    body         TEXT,            -- only for sources that officially allow full text
    published_at TEXT NOT NULL,   -- ISO 8601 UTC
    section      TEXT,
    fetched_at   TEXT NOT NULL    -- ISO 8601 UTC
);
"""


def connect(db_path: Path | str | None = None) -> sqlite3.Connection:
    path = Path(db_path or config.DB_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    return conn


def stored_urls_and_times(outlet: str, db_path: Path | str | None = None):
    """(set of stored urls, list of stored published_at datetimes) for one outlet."""
    conn = connect(db_path)
    try:
        rows = conn.execute("SELECT url, published_at FROM articles WHERE outlet = ?",
                            (outlet,)).fetchall()
    finally:
        conn.close()
    return {r["url"] for r in rows}, [datetime.fromisoformat(r["published_at"]) for r in rows]


def init_db(db_path: Path | str | None = None) -> None:
    with connect(db_path) as conn:
        conn.executescript(SCHEMA)


def save_articles(articles: list[Article], db_path: Path | str | None = None) -> int:
    """Insert articles, ignoring ones whose url (or id) is already stored. Returns # new rows."""
    fetched_at = datetime.now(timezone.utc).isoformat()
    sql = """INSERT OR IGNORE INTO articles
             (id, source, outlet, url, title, abstract, body, published_at, section, fetched_at)
             VALUES (:id, :source, :outlet, :url, :title, :abstract, :body,
                     :published_at, :section, :fetched_at)"""
    conn = connect(db_path)
    try:
        before = conn.total_changes
        with conn:
            conn.executemany(sql, [{**asdict(a), "fetched_at": fetched_at} for a in articles])
        return conn.total_changes - before
    finally:
        conn.close()
