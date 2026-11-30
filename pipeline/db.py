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

-- Stories for the current 48-hour window; rebuilt on every clustering run.
CREATE TABLE IF NOT EXISTS stories (
    id                TEXT PRIMARY KEY,   -- "<run_id>-<n>"
    run_id            TEXT NOT NULL,
    created_at        TEXT NOT NULL,
    headline          TEXT NOT NULL,      -- title of the article closest to the story's centroid
    rep_article_id    TEXT NOT NULL,
    first_published   TEXT NOT NULL,
    last_published    TEXT NOT NULL,
    n_articles        INTEGER NOT NULL,   -- 1 = single-article story
    n_outlets         INTEGER NOT NULL,
    n_left            INTEGER NOT NULL,   -- distinct outlets per side; shown, never used to group
    n_center          INTEGER NOT NULL,
    n_right           INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS story_articles (
    story_id               TEXT NOT NULL REFERENCES stories(id),
    article_id             TEXT NOT NULL REFERENCES articles(id),
    similarity_to_centroid REAL NOT NULL,
    PRIMARY KEY (story_id, article_id)
);
-- Every borderline "same event?" LLM check, with the model's reason (appended per run).
CREATE TABLE IF NOT EXISTS cluster_checks (
    run_id      TEXT NOT NULL,
    article_a   TEXT NOT NULL,
    article_b   TEXT NOT NULL,
    similarity  REAL NOT NULL,
    same_event  INTEGER,          -- 1 / 0, NULL = no valid answer (not merged)
    reason      TEXT
);
-- Every article the chaining guard took out of a story because some pair scored below CLUSTER_LOW.
CREATE TABLE IF NOT EXISTS cluster_splits (
    run_id             TEXT NOT NULL,
    article_id         TEXT NOT NULL,  -- the article split off into its own story
    against_article_id TEXT NOT NULL,  -- the remaining member it matched least
    similarity         REAL NOT NULL   -- between those two
);
-- Token usage and estimated cost of every LLM step, per run.
CREATE TABLE IF NOT EXISTS llm_usage (
    run_id        TEXT NOT NULL,
    timestamp     TEXT NOT NULL,
    step          TEXT NOT NULL,   -- prompt name, e.g. "cluster_check"
    model         TEXT NOT NULL,
    calls         INTEGER NOT NULL,
    input_tokens  INTEGER NOT NULL,
    output_tokens INTEGER NOT NULL,
    est_cost_usd  REAL NOT NULL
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


def articles_published_between(since: str, until: str, db_path: Path | str | None = None) -> list[dict]:
    """Articles with since < published_at <= until (ISO UTC strings), oldest first."""
    conn = connect(db_path)
    try:
        rows = conn.execute(
            "SELECT id, outlet, url, title, abstract, published_at FROM articles "
            "WHERE published_at > ? AND published_at <= ? ORDER BY published_at, id",
            (since, until)).fetchall()
    finally:
        conn.close()
    return [dict(r) for r in rows]


def replace_stories(stories: list[dict], links: list[dict], db_path: Path | str | None = None) -> None:
    """Replace all stories with this run's (the table holds the current window only).
    Delete + insert in one transaction, so re-running never duplicates."""
    conn = connect(db_path)
    try:
        with conn:
            conn.execute("DELETE FROM story_articles")
            conn.execute("DELETE FROM stories")
            conn.executemany(
                """INSERT INTO stories (id, run_id, created_at, headline, rep_article_id,
                   first_published, last_published, n_articles, n_outlets, n_left, n_center, n_right)
                   VALUES (:id, :run_id, :created_at, :headline, :rep_article_id, :first_published,
                   :last_published, :n_articles, :n_outlets, :n_left, :n_center, :n_right)""",
                stories)
            conn.executemany(
                "INSERT INTO story_articles (story_id, article_id, similarity_to_centroid) "
                "VALUES (:story_id, :article_id, :similarity_to_centroid)", links)
    finally:
        conn.close()


def save_cluster_log(run_id: str, verdicts: list[dict], splits: list[dict],
                     db_path: Path | str | None = None) -> None:
    """Append this run's LLM verdicts (with reasons) and guard splits."""
    conn = connect(db_path)
    try:
        with conn:
            conn.executemany(
                "INSERT INTO cluster_checks (run_id, article_a, article_b, similarity, same_event, reason) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                [(run_id, v["a"], v["b"], v["similarity"],
                  None if v["same_event"] is None else int(v["same_event"]), v["reason"]) for v in verdicts])
            conn.executemany(
                "INSERT INTO cluster_splits (run_id, article_id, against_article_id, similarity) VALUES (?, ?, ?, ?)",
                [(run_id, s["article"], s["against"], s["similarity"]) for s in splits])
    finally:
        conn.close()


def save_llm_usage(rows: list[dict], db_path: Path | str | None = None) -> None:
    """Append one row per (step, model) of a run to llm_usage."""
    conn = connect(db_path)
    try:
        with conn:
            conn.executemany(
                """INSERT INTO llm_usage (run_id, timestamp, step, model, calls, input_tokens,
                   output_tokens, est_cost_usd) VALUES (:run_id, :timestamp, :step, :model, :calls,
                   :input_tokens, :output_tokens, :est_cost_usd)""", rows)
    finally:
        conn.close()
