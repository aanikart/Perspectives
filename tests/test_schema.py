"""Data contract for the layered briefing (schema v2) and the v1 -> v2 migration."""
import sqlite3

import pytest

from pipeline import db, judge, llm
from tests.fakes import judge_with
from tests.test_judge import ARTICLES, SUMMARY


def pk(path, table):
    conn = sqlite3.connect(path)
    cols = conn.execute(f"PRAGMA table_info({table})").fetchall()
    conn.close()
    return [c[1] for c in sorted((c for c in cols if c[5]), key=lambda c: c[5])]


def cols(path, table):
    conn = sqlite3.connect(path)
    out = {c[1] for c in conn.execute(f"PRAGMA table_info({table})")}
    conn.close()
    return out


JUDGED = {"text", "valid", "attempts", "judge_score", "n_claims", "n_supported", "problems",
          "model", "created_at", "story_id"}


def test_contract_tables(tmp_path):
    path = tmp_path / "t.db"
    db.init_db(path)
    assert pk(path, "summaries") == ["story_key", "length"]
    assert JUDGED <= cols(path, "summaries")
    assert pk(path, "framings") == ["story_key", "side", "length"]
    assert JUDGED | {"article_ids"} <= cols(path, "framings")
    assert pk(path, "story_topics") == ["story_key"]
    assert cols(path, "story_topics") == {"story_key", "story_id", "topic"}
    assert pk(path, "judgments") == ["story_key", "kind", "side", "length", "attempt", "claim_index"]
    conn = sqlite3.connect(path)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION == 2
    conn.close()


def test_judge_save_defaults_and_framing_kind(tmp_path):
    path = tmp_path / "t.db"
    db.init_db(path)
    r = judge.judge_summary(SUMMARY, ARTICLES, llm.Usage(), client=judge_with("supported"))
    judge.save(r, "k", attempt=1, db_path=path)                       # old call: full summary
    judge.save(r, "k", attempt=1, db_path=path)                       # replaced, not duplicated
    judge.save(r, "k", 1, path, kind="framing", side="left", length="short")
    judge.save(r, "k", 1, path, kind="framing", side="left", length="short")
    conn = sqlite3.connect(path)
    got = conn.execute("SELECT kind, side, length, COUNT(*) FROM judgments "
                       "GROUP BY kind, side, length ORDER BY kind").fetchall()
    conn.close()
    assert got == [("framing", "left", "short", 3), ("summary", None, "full", 3)]


V1 = """
CREATE TABLE articles (id TEXT PRIMARY KEY, source TEXT NOT NULL, outlet TEXT NOT NULL,
    url TEXT NOT NULL UNIQUE, title TEXT NOT NULL, abstract TEXT, body TEXT,
    published_at TEXT NOT NULL, section TEXT, fetched_at TEXT NOT NULL);
CREATE TABLE framings (story_key TEXT NOT NULL, side TEXT NOT NULL, story_id TEXT NOT NULL,
    article_ids TEXT NOT NULL, text TEXT NOT NULL, valid INTEGER NOT NULL, attempts INTEGER NOT NULL,
    problems TEXT, model TEXT NOT NULL, created_at TEXT NOT NULL, PRIMARY KEY (story_key, side));
CREATE TABLE summaries (story_key TEXT PRIMARY KEY, story_id TEXT NOT NULL, article_ids TEXT NOT NULL,
    text TEXT NOT NULL, valid INTEGER NOT NULL, attempts INTEGER NOT NULL, judge_score REAL,
    n_claims INTEGER, n_supported INTEGER, problems TEXT, model TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE judgments (story_key TEXT NOT NULL, attempt INTEGER NOT NULL, claim_index INTEGER NOT NULL,
    sentence TEXT NOT NULL, cited_ids TEXT NOT NULL, verdict TEXT NOT NULL, reason TEXT NOT NULL,
    model TEXT NOT NULL, created_at TEXT NOT NULL, PRIMARY KEY (story_key, attempt, claim_index));
INSERT INTO articles VALUES ('a1', 's', 'o', 'https://x/1', 't', NULL, NULL, '2026', NULL, '2026');
INSERT INTO summaries VALUES ('k', 's1', '[]', 'old text [a1].', 1, 1, 1.0, 1, 1, NULL, 'm', 'x');
"""


def test_old_v1_database_is_refused_then_migrated(tmp_path):
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.executescript(V1)
    conn.close()
    with pytest.raises(db.SchemaError, match="migrate-v2"):
        db.init_db(path)                  # never silently mixes v1 rows with v2 ones
    db.migrate_v2(path)
    db.init_db(path)                      # now fine
    conn = sqlite3.connect(path)
    assert conn.execute("SELECT COUNT(*) FROM articles").fetchone()[0] == 1   # untouched
    assert conn.execute("SELECT COUNT(*) FROM summaries").fetchone()[0] == 0  # regenerated later
    conn.close()
    assert pk(path, "summaries") == ["story_key", "length"]
