"""SQLite storage: articles, stories, and the AI outputs (framings, summaries, judgments, topics)."""
import sqlite3
from dataclasses import asdict
from datetime import date, datetime, timedelta, timezone, tzinfo
from pathlib import Path

from pipeline import config
from pipeline.ingest.article import Article
from pipeline.ingest.util import newest_per_outlet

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

-- Stories per clustering run (each run covers the 48 hours before it). Every run is kept, so a
-- past day's briefing can still be shown; the pipeline and the app use the latest run by default.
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
CREATE INDEX IF NOT EXISTS stories_by_run ON stories(run_id);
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
-- Stage 3: what one side's coverage of a story emphasizes (pipeline/tag.py), in two lengths:
-- 'short' = exactly one sentence about this side alone; 'full' = 1-2 sentences, may compare.
-- Keyed by a STABLE story key (hash of the story's sorted article ids), because story ids
-- change on every clustering run. valid = 0 means it failed the citation check, the
-- banned-phrase check, a length limit or the judge twice: kept for the record, never shown.
CREATE TABLE IF NOT EXISTS framings (
    story_key   TEXT NOT NULL,
    side        TEXT NOT NULL,     -- left / center / right
    length      TEXT NOT NULL,     -- short / full
    story_id    TEXT NOT NULL,     -- story id in the latest clustering run that used this key
    article_ids TEXT NOT NULL,     -- JSON list: this side's articles given to the model
    text        TEXT NOT NULL,     -- each sentence with [article_id] citations
    valid       INTEGER NOT NULL,  -- 1 = passed every check AND the judge, 0 = flagged (hidden)
    attempts    INTEGER NOT NULL,  -- 1 = first try, 2 = after one regeneration
    judge_score REAL,              -- supported claims / all claims; NULL = not judged
    n_claims    INTEGER,
    n_supported INTEGER,
    problems    TEXT,              -- JSON list of why the stored attempt failed (flagged rows only)
    model       TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    PRIMARY KEY (story_key, side, length)
);
-- Stage 4: the faithfulness judge's verdict on every claim (sentence) of every judged text
-- (summaries AND framings, both lengths; pipeline/judge.py), with its reason.
-- attempt: 1 = first text, 2 = the one regeneration. Re-judging the same attempt replaces it.
-- side is NULL for summaries (SQLite allows NULL here; db.save_judgments deletes before insert).
CREATE TABLE IF NOT EXISTS judgments (
    story_key   TEXT NOT NULL,     -- stable story key (same as framings)
    kind        TEXT NOT NULL,     -- summary / framing
    side        TEXT,              -- left / center / right; NULL for a summary
    length      TEXT NOT NULL,     -- short / full
    attempt     INTEGER NOT NULL,
    claim_index INTEGER NOT NULL,  -- 1-based sentence number in the text
    sentence    TEXT NOT NULL,     -- the sentence, citations included
    cited_ids   TEXT NOT NULL,     -- JSON list of ids the sentence cites
    verdict     TEXT NOT NULL,     -- supported / partially_supported / not_supported
    reason      TEXT NOT NULL,
    model       TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    PRIMARY KEY (story_key, kind, side, length, attempt, claim_index)
);
-- Stage 4: neutral "what happened" per multi-side story (pipeline/synthesize.py), in two
-- lengths: 'short' = at most 2 sentences / 40 words, 'full' = 3-5 sentences.
-- valid = 0 means it failed a check or the judge (or was not judged) twice: never shown.
CREATE TABLE IF NOT EXISTS summaries (
    story_key   TEXT NOT NULL,
    length      TEXT NOT NULL,     -- short / full
    story_id    TEXT NOT NULL,     -- story id in the latest clustering run that used this key
    article_ids TEXT NOT NULL,     -- JSON list: the articles given to the model, in prompt order
    text        TEXT NOT NULL,     -- each sentence with [article_id] citations
    valid       INTEGER NOT NULL,  -- 1 = passed every check AND the judge, 0 = flagged (hidden)
    attempts    INTEGER NOT NULL,  -- 1 = first try, 2 = after one regeneration
    judge_score REAL,              -- supported claims / all claims; NULL = not judged
    n_claims    INTEGER,
    n_supported INTEGER,
    problems    TEXT,              -- JSON list of why the stored attempt failed (flagged rows only)
    model       TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    PRIMARY KEY (story_key, length)
);
-- One topic label per multi-side story (from the short-summary call). A label, not a claim:
-- it is not cited or judged, and it is never used to pick which sides are shown.
CREATE TABLE IF NOT EXISTS story_topics (
    story_key   TEXT PRIMARY KEY,
    story_id    TEXT NOT NULL,
    topic       TEXT NOT NULL      -- one of config.TOPICS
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


# Schema version 2 (layered briefing): summaries/framings have a `length` column (short/full),
# framings are judged, judgments say what they judged (kind/side/length), story_topics exists.
# v1 tables cannot be mixed with v2 rows, so init_db refuses an old database instead of
# silently adding to it. Migrate once (after backing up): `python -m pipeline.db --migrate-v2`.
SCHEMA_VERSION = 2
# Columns that only exist in v2; a table without them is an old (v1) one.
V2_COLUMNS = {"summaries": {"length", "story_key"}, "framings": {"length", "judge_score"},
              "judgments": {"kind", "side", "length"}}
REGENERATED_TABLES = ("summaries", "framings", "judgments", "story_topics")


class SchemaError(RuntimeError):
    pass


def columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}


def init_db(db_path: Path | str | None = None) -> None:
    """Create missing tables; refuse a database whose AI-output tables are still v1."""
    with connect(db_path) as conn:
        conn.executescript(SCHEMA)
        old = [t for t, needed in V2_COLUMNS.items() if not needed <= columns(conn, t)]
        if old:
            raise SchemaError(
                f"{', '.join(old)} use the old (v1) schema. Back up the database, then run "
                "`python -m pipeline.db --migrate-v2` (drops and recreates the AI-output tables "
                "only; articles, stories and llm_usage are kept).")
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")


def migrate_v2(db_path: Path | str | None = None) -> None:
    """Drop and recreate ONLY summaries, framings, judgments (and story_topics). Every AI text
    is regenerated under the v2 rules, so no old row is kept. Articles/stories/llm_usage stay."""
    with connect(db_path) as conn:
        for t in REGENERATED_TABLES:
            conn.execute(f"DROP TABLE IF EXISTS {t}")
    init_db(db_path)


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


def articles_published_between(since: str, until: str, db_path: Path | str | None = None,
                               fetched_by: str | None = None) -> list[dict]:
    """Articles with since < published_at <= until (ISO UTC strings), oldest first.
    fetched_by: only articles already fetched at that time (to rebuild a past run exactly)."""
    sql = ("SELECT id, outlet, url, title, abstract, published_at FROM articles "
           "WHERE published_at > ? AND published_at <= ?")
    params = [since, until]
    if fetched_by:
        sql += " AND fetched_at <= ?"
        params.append(fetched_by)
    conn = connect(db_path)
    try:
        rows = conn.execute(sql + " ORDER BY published_at, id", params).fetchall()
    finally:
        conn.close()
    return [dict(r) for r in rows]


def window_articles(now: datetime, db_path: Path | str | None = None, fetched_by: str | None = None,
                    hours: int = config.FEED_WINDOW_HOURS) -> list[dict]:
    """What a briefing is built from: articles published in the FEED_WINDOW_HOURS before `now`,
    at most MAX_PER_OUTLET per outlet (its newest ones). Used by clustering and the balance report."""
    since = (now - timedelta(hours=hours)).isoformat()
    articles = articles_published_between(since, now.isoformat(), db_path, fetched_by)
    return newest_per_outlet(articles, config.MAX_PER_OUTLET)


def save_stories(run_id: str, stories: list[dict], links: list[dict],
                 db_path: Path | str | None = None) -> None:
    """Save one clustering run's stories. Earlier runs are kept (for past briefings); saving the
    same run_id again replaces that run only. One transaction, so re-running never duplicates."""
    conn = connect(db_path)
    try:
        with conn:
            conn.execute("DELETE FROM story_articles WHERE story_id IN "
                         "(SELECT id FROM stories WHERE run_id = ?)", (run_id,))
            conn.execute("DELETE FROM stories WHERE run_id = ?", (run_id,))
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


def run_ids(db_path: Path | str | None = None) -> list[str]:
    """Clustering run ids that have stories, oldest first ("YYYYMMDDTHHMMSSZ", UTC)."""
    conn = connect(db_path)
    try:
        return [r[0] for r in conn.execute("SELECT DISTINCT run_id FROM stories ORDER BY run_id")]
    finally:
        conn.close()


def run_time(run_id: str) -> datetime:
    """The UTC time a run id stands for."""
    return datetime.strptime(run_id, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)


def latest_run_id(on_date: date | None = None, db_path: Path | str | None = None,
                  tz: tzinfo | None = None) -> str | None:
    """The latest clustering run, or the latest one on `on_date` (in `tz`, default: this
    computer's time zone). None if there is none."""
    runs = run_ids(db_path)
    if on_date is not None:
        runs = [r for r in runs if run_time(r).astimezone(tz).date() == on_date]
    return runs[-1] if runs else None


def story_members(db_path: Path | str | None = None, run_id: str | None = None) -> dict[str, list[dict]]:
    """{story_id: [article dicts with id, outlet, url, title, abstract, body, published_at]} for one run's
    stories (default: the latest run)."""
    run_id = run_id or latest_run_id(db_path=db_path)
    conn = connect(db_path)
    try:
        rows = conn.execute(
            "SELECT sa.story_id, a.id, a.outlet, a.url, a.title, a.abstract, a.body, a.published_at "
            "FROM story_articles sa JOIN articles a ON a.id = sa.article_id "
            "JOIN stories s ON s.id = sa.story_id WHERE s.run_id = ? "
            "ORDER BY sa.story_id, a.id", (run_id,)).fetchall()
    finally:
        conn.close()
    stories: dict[str, list[dict]] = {}
    for r in rows:
        stories.setdefault(r["story_id"], []).append({k: r[k] for k in r.keys() if k != "story_id"})
    return stories


def get_framing(story_key: str, side: str, length: str = "full",
                db_path: Path | str | None = None) -> dict | None:
    conn = connect(db_path)
    try:
        row = conn.execute("SELECT * FROM framings WHERE story_key = ? AND side = ? AND length = ?",
                           (story_key, side, length)).fetchone()
    finally:
        conn.close()
    return dict(row) if row else None


def save_framing(row: dict, db_path: Path | str | None = None) -> None:
    """Insert or replace one (story_key, side, length) framing. length defaults to 'full' and
    the judge columns to NULL (not judged), so older callers keep working."""
    row = {"length": "full", "judge_score": None, "n_claims": None, "n_supported": None, **row}
    conn = connect(db_path)
    try:
        with conn:
            conn.execute(
                """INSERT OR REPLACE INTO framings (story_key, side, length, story_id, article_ids,
                   text, valid, attempts, judge_score, n_claims, n_supported, problems, model,
                   created_at) VALUES (:story_key, :side, :length, :story_id, :article_ids, :text,
                   :valid, :attempts, :judge_score, :n_claims, :n_supported, :problems, :model,
                   :created_at)""", row)
    finally:
        conn.close()


def set_framing_story_id(story_key: str, side: str, length: str, story_id: str,
                         db_path: Path | str | None = None) -> None:
    """A cached framing keeps its text; only the (per-run) story id is updated."""
    conn = connect(db_path)
    try:
        with conn:
            conn.execute("UPDATE framings SET story_id = ? WHERE story_key = ? AND side = ? "
                         "AND length = ?", (story_id, story_key, side, length))
    finally:
        conn.close()


def save_judgments(rows: list[dict], db_path: Path | str | None = None) -> None:
    """Store per-claim judge verdicts. Re-judging the same (story_key, kind, side, length,
    attempt) replaces its old rows. ("side IS ?" so a NULL side matches NULL.)"""
    rows = [{"kind": "summary", "side": None, "length": "full", **r} for r in rows]
    conn = connect(db_path)
    try:
        with conn:
            for key in {(r["story_key"], r["kind"], r["side"], r["length"], r["attempt"]) for r in rows}:
                conn.execute("DELETE FROM judgments WHERE story_key = ? AND kind = ? AND side IS ? "
                             "AND length = ? AND attempt = ?", key)
            conn.executemany(
                """INSERT INTO judgments (story_key, kind, side, length, attempt, claim_index,
                   sentence, cited_ids, verdict, reason, model, created_at) VALUES (:story_key,
                   :kind, :side, :length, :attempt, :claim_index, :sentence, :cited_ids, :verdict,
                   :reason, :model, :created_at)""", rows)
    finally:
        conn.close()


def all_judgments(db_path: Path | str | None = None) -> list[dict]:
    conn = connect(db_path)
    try:
        rows = conn.execute("SELECT * FROM judgments ORDER BY story_key, kind, side, length, "
                            "attempt, claim_index").fetchall()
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


def get_summary(story_key: str, length: str = "full", db_path: Path | str | None = None) -> dict | None:
    conn = connect(db_path)
    try:
        row = conn.execute("SELECT * FROM summaries WHERE story_key = ? AND length = ?",
                           (story_key, length)).fetchone()
    finally:
        conn.close()
    return dict(row) if row else None


def save_summary(row: dict, db_path: Path | str | None = None) -> None:
    """Insert or replace the summary for one (story_key, length); length defaults to 'full'."""
    row = {"length": "full", **row}
    conn = connect(db_path)
    try:
        with conn:
            conn.execute(
                """INSERT OR REPLACE INTO summaries (story_key, length, story_id, article_ids, text,
                   valid, attempts, judge_score, n_claims, n_supported, problems, model, created_at)
                   VALUES (:story_key, :length, :story_id, :article_ids, :text, :valid, :attempts,
                   :judge_score, :n_claims, :n_supported, :problems, :model, :created_at)""", row)
    finally:
        conn.close()


def set_summary_story_id(story_key: str, length: str, story_id: str,
                         db_path: Path | str | None = None) -> None:
    """A cached summary keeps its text; only the (per-run) story id is updated."""
    conn = connect(db_path)
    try:
        with conn:
            conn.execute("UPDATE summaries SET story_id = ? WHERE story_key = ? AND length = ?",
                         (story_id, story_key, length))
    finally:
        conn.close()


def delete_judgments(story_key: str, kind: str = "summary", side: str | None = None,
                     length: str = "full", db_path: Path | str | None = None) -> None:
    """Drop one text's old verdicts before it is written again, so stale attempts don't linger."""
    conn = connect(db_path)
    try:
        with conn:
            conn.execute("DELETE FROM judgments WHERE story_key = ? AND kind = ? AND side IS ? "
                         "AND length = ?", (story_key, kind, side, length))
    finally:
        conn.close()


def save_topic(story_key: str, story_id: str, topic: str, db_path: Path | str | None = None) -> None:
    conn = connect(db_path)
    try:
        with conn:
            conn.execute("INSERT OR REPLACE INTO story_topics (story_key, story_id, topic) "
                         "VALUES (?, ?, ?)", (story_key, story_id, topic))
    finally:
        conn.close()


def get_topic(story_key: str, db_path: Path | str | None = None) -> dict | None:
    conn = connect(db_path)
    try:
        row = conn.execute("SELECT * FROM story_topics WHERE story_key = ?", (story_key,)).fetchone()
    finally:
        conn.close()
    return dict(row) if row else None


def set_topic_story_id(story_key: str, story_id: str, db_path: Path | str | None = None) -> None:
    conn = connect(db_path)
    try:
        with conn:
            conn.execute("UPDATE story_topics SET story_id = ? WHERE story_key = ?", (story_id, story_key))
    finally:
        conn.close()


def main(argv: list[str] | None = None) -> None:
    import argparse
    parser = argparse.ArgumentParser(description="Database schema tools.")
    parser.add_argument("--migrate-v2", action="store_true",
                        help="DROP and recreate summaries, framings, judgments, story_topics "
                             "(back up the database first)")
    args = parser.parse_args(argv)
    if args.migrate_v2:
        migrate_v2()
        print(f"migrated {config.DB_PATH} to schema v{SCHEMA_VERSION}: recreated "
              + ", ".join(REGENERATED_TABLES))
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
