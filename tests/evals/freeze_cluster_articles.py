"""Freeze the articles behind the labeled pairs: `python -m tests.evals.freeze_cluster_articles`.

Writes tests/evals/cluster_articles.json with every article referenced in cluster_pairs.csv
(id, outlet, headline, abstract, published_at). The clustering eval reads ONLY this file and
cluster_pairs.csv (via tests/evals/data.py), never data/perspectives.db: the live database
changes on every ingest and by filters, and the labels must always match the exact text the
labeler saw. Refuses to overwrite an existing frozen file.
"""
import json
import sqlite3
import sys

from pipeline import config
from tests.evals.data import ARTICLES_PATH, load_cluster_pairs


def main() -> None:
    if ARTICLES_PATH.exists():
        sys.exit(f"{ARTICLES_PATH} already exists; the eval set is frozen")
    pairs = load_cluster_pairs()
    ids = list(dict.fromkeys(i for p in pairs for i in (p["id_a"], p["id_b"])))
    conn = sqlite3.connect(config.DB_PATH)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        f"SELECT id, outlet, title, abstract, published_at FROM articles "
        f"WHERE id IN ({','.join('?' * len(ids))})", ids).fetchall()
    by_id = {r["id"]: r for r in rows}
    missing = [i for i in ids if i not in by_id]
    if missing:
        sys.exit(f"{len(missing)} referenced ids not in the database: {missing}")
    articles = [{"id": i, "outlet": by_id[i]["outlet"], "headline": by_id[i]["title"],
                 "abstract": by_id[i]["abstract"], "published_at": by_id[i]["published_at"]}
                for i in sorted(ids)]
    ARTICLES_PATH.write_text(json.dumps(articles, indent=2, ensure_ascii=False) + "\n",
                             encoding="utf-8")
    refs = 2 * len(pairs)
    print(f"froze {len(articles)} articles ({refs} id references, all found) to {ARTICLES_PATH}")


if __name__ == "__main__":
    main()
