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
-- Stage 3: what one side's coverage of a story emphasizes or omits (pipeline/tag.py).
-- Keyed by a STABLE story key (hash of the story's sorted article ids), because story ids
-- change on every clustering run. valid = 0 means it failed the citation check twice: kept
-- for the record, never shown.
CREATE TABLE IF NOT EXISTS framings (
    story_key   TEXT NOT NULL,
    side        TEXT NOT NULL,     -- left / center / right
    story_id    TEXT NOT NULL,     -- story id in the latest clustering run that used this key
    article_ids TEXT NOT NULL,     -- JSON list: this side's articles given to the model
    text        TEXT NOT NULL,     -- 1-2 sentences, each with [article_id] citations
    valid       INTEGER NOT NULL,  -- 1 = passed the citation check, 0 = flagged (hidden)
    attempts    INTEGER NOT NULL,  -- 1 = first try, 2 = after one regeneration
    problems    TEXT,              -- JSON list of citation problems (flagged rows only)
    model       TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    PRIMARY KEY (story_key, side)
);
-- Stage 4: the faithfulness judge's verdict on every claim (sentence) of a summary
-- (pipeline/judge.py), with its reason, so each summary's score can be explained to a reader.
-- attempt: 1 = first summary, 2 = the one regeneration. Re-judging the same attempt replaces it.
CREATE TABLE IF NOT EXISTS judgments (
    story_key   TEXT NOT NULL,     -- stable story key (same as framings)
    attempt     INTEGER NOT NULL,
    claim_index INTEGER NOT NULL,  -- 1-based sentence number in the summary
    sentence    TEXT NOT NULL,     -- the summary sentence, citations included
    cited_ids   TEXT NOT NULL,     -- JSON list of ids the sentence cites
    verdict     TEXT NOT NULL,     -- supported / partially_supported / not_supported
    reason      TEXT NOT NULL,
    model       TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    PRIMARY KEY (story_key, attempt, claim_index)
);
-- Stage 4: one neutral "what happened" summary per multi-side story (pipeline/synthesize.py).
-- Keyed by the stable story key (like framings). valid = 0 means it failed the citation check or
-- the judge (or was not judged) twice: kept for the record, never shown.
CREATE TABLE IF NOT EXISTS summaries (
    story_key   TEXT PRIMARY KEY,
    story_id    TEXT NOT NULL,     -- story id in the latest clustering run that used this key
    article_ids TEXT NOT NULL,     -- JSON list: the articles given to the model, in prompt order
    text        TEXT NOT NULL,     -- 3-5 sentences, each with [article_id] citations
    valid       INTEGER NOT NULL,  -- 1 = passed citation check AND judge, 0 = flagged (hidden)
    attempts    INTEGER NOT NULL,  -- 1 = first try, 2 = after one regeneration
    judge_score REAL,              -- supported claims / all claims; NULL = not judged
    n_claims    INTEGER,
    n_supported INTEGER,
    problems    TEXT,              -- JSON list of why the stored attempt failed (flagged rows only)
    model       TEXT NOT NULL,
    created_at  TEXT NOT NULL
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


def story_members(db_path: Path | str | None = None) -> dict[str, list[dict]]:
    """{story_id: [article dicts with id, outlet, url, title, abstract, body]} for current stories."""
    conn = connect(db_path)
    try:
        rows = conn.execute(
            "SELECT sa.story_id, a.id, a.outlet, a.url, a.title, a.abstract, a.body "
            "FROM story_articles sa JOIN articles a ON a.id = sa.article_id "
            "ORDER BY sa.story_id, a.id").fetchall()
    finally:
        conn.close()
    stories: dict[str, list[dict]] = {}
    for r in rows:
        stories.setdefault(r["story_id"], []).append({k: r[k] for k in r.keys() if k != "story_id"})
    return stories


def get_framing(story_key: str, side: str, db_path: Path | str | None = None) -> dict | None:
    conn = connect(db_path)
    try:
        row = conn.execute("SELECT * FROM framings WHERE story_key = ? AND side = ?",
                           (story_key, side)).fetchone()
    finally:
        conn.close()
    return dict(row) if row else None


def save_framing(row: dict, db_path: Path | str | None = None) -> None:
    """Insert or replace one (story_key, side) framing."""
    conn = connect(db_path)
    try:
        with conn:
            conn.execute(
                """INSERT OR REPLACE INTO framings (story_key, side, story_id, article_ids, text,
                   valid, attempts, problems, model, created_at) VALUES (:story_key, :side,
                   :story_id, :article_ids, :text, :valid, :attempts, :problems, :model, :created_at)""",
                row)
    finally:
        conn.close()


def set_framing_story_id(story_key: str, side: str, story_id: str,
                         db_path: Path | str | None = None) -> None:
    """A cached framing keeps its text; only the (per-run) story id is updated."""
    conn = connect(db_path)
    try:
        with conn:
            conn.execute("UPDATE framings SET story_id = ? WHERE story_key = ? AND side = ?",
                         (story_id, story_key, side))
    finally:
        conn.close()


def save_judgments(rows: list[dict], db_path: Path | str | None = None) -> None:
    """Store per-claim judge verdicts. Re-judging a (story_key, attempt) replaces its old rows."""
    conn = connect(db_path)
    try:
        with conn:
            for key in {(r["story_key"], r["attempt"]) for r in rows}:
                conn.execute("DELETE FROM judgments WHERE story_key = ? AND attempt = ?", key)
            conn.executemany(
                """INSERT INTO judgments (story_key, attempt, claim_index, sentence, cited_ids,
                   verdict, reason, model, created_at) VALUES (:story_key, :attempt, :claim_index,
                   :sentence, :cited_ids, :verdict, :reason, :model, :created_at)""", rows)
    finally:
        conn.close()


def all_judgments(db_path: Path | str | None = None) -> list[dict]:
    conn = connect(db_path)
    try:
        rows = conn.execute("SELECT * FROM judgments ORDER BY story_key, attempt, claim_index").fetchall()
    finally:
        conn.close()
    return [dict(r) for r in rows]


def articles_by_id(ids, db_path: Path | str | None = None) -> dict[str, dict]:
    """{id: {id, outlet, url, title, abstract, body}} for the given article ids."""
    ids = list(ids)
    if not ids:
        return {}
    conn = connect(db_path)
    try:
        rows = conn.execute(
            f"SELECT id, outlet, url, title, abstract, body FROM articles WHERE id IN "
            f"({','.join('?' * len(ids))})", ids).fetchall()
    finally:
        conn.close()
    return {r["id"]: dict(r) for r in rows}


def get_summary(story_key: str, db_path: Path | str | None = None) -> dict | None:
    conn = connect(db_path)
    try:
        row = conn.execute("SELECT * FROM summaries WHERE story_key = ?", (story_key,)).fetchone()
    finally:
        conn.close()
    return dict(row) if row else None


def save_summary(row: dict, db_path: Path | str | None = None) -> None:
    """Insert or replace the summary for one story key."""
    conn = connect(db_path)
    try:
        with conn:
            conn.execute(
                """INSERT OR REPLACE INTO summaries (story_key, story_id, article_ids, text, valid,
                   attempts, judge_score, n_claims, n_supported, problems, model, created_at)
                   VALUES (:story_key, :story_id, :article_ids, :text, :valid, :attempts,
                   :judge_score, :n_claims, :n_supported, :problems, :model, :created_at)""", row)
    finally:
        conn.close()


def set_summary_story_id(story_key: str, story_id: str, db_path: Path | str | None = None) -> None:
    """A cached summary keeps its text; only the (per-run) story id is updated."""
    conn = connect(db_path)
    try:
        with conn:
            conn.execute("UPDATE summaries SET story_id = ? WHERE story_key = ?", (story_id, story_key))
    finally:
        conn.close()


def delete_judgments(story_key: str, db_path: Path | str | None = None) -> None:
    """Drop a story's old verdicts before it is summarized again, so stale attempts don't linger."""
    conn = connect(db_path)
    try:
        with conn:
            conn.execute("DELETE FROM judgments WHERE story_key = ?", (story_key,))
    finally:
        conn.close()
