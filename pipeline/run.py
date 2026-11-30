"""Run the pipeline once: `python -m pipeline.run`. (Currently: ingest stage only.)"""
import logging

from pipeline import config, db
from pipeline.ingest import guardian, nyt, rss
from pipeline.ingest.util import cap_per_outlet

SOURCES = {"nyt": nyt.fetch, "guardian": guardian.fetch}


def ingest_all() -> dict[str, int]:
    """Fetch each source and save it. One failing source is logged and doesn't stop the others.
    Every outlet is capped at its newest config.MAX_PER_OUTLET articles per run."""
    counts = {}
    for name, fetch in SOURCES.items():
        try:
            counts[name] = db.save_articles(cap_per_outlet(fetch(), config.MAX_PER_OUTLET))
        except Exception as exc:
            logging.error("ingest %s failed: %s", name, exc)
            counts[name] = 0
    # RSS: one entry per outlet. rss.fetch_each already logs and skips a failing feed.
    for outlet, articles in rss.fetch_each():
        counts[f"rss/{outlet}"] = db.save_articles(cap_per_outlet(articles, config.MAX_PER_OUTLET))
    return counts


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # its request log would print the api-key
    db.init_db()
    counts = ingest_all()
    for name, n in counts.items():
        print(f"{name}: {n} new articles")
    print(f"total: {sum(counts.values())} new articles")


if __name__ == "__main__":
    main()
