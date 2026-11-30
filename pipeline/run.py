"""Run the pipeline once: `python -m pipeline.run`. (Currently: ingest stage only.)"""
import logging
from collections import Counter

from pipeline import config, db
from pipeline.ingest import guardian, nyt, rss
from pipeline.ingest.commerce import drop_commerce
from pipeline.ingest.util import cap_per_window

log = logging.getLogger("pipeline.run")
SOURCES = {"nyt": nyt.fetch, "guardian": guardian.fetch}


def clean(articles, dropped_per_outlet: Counter):
    """Drop commerce posts first (so they don't use up cap slots), then skip articles already
    stored, then cap each outlet at MAX_PER_OUTLET per 48-hour window, counting stored ones."""
    kept, dropped = drop_commerce(articles)
    for a, reason in dropped:
        log.info("commerce filter dropped %s: %s (%s)", a.outlet, a.title[:80], reason)
        dropped_per_outlet[a.outlet] += 1
    stored_times, new = {}, []
    for outlet in {a.outlet for a in kept}:
        urls, stored_times[outlet] = db.stored_urls_and_times(outlet)
        new += [a for a in kept if a.outlet == outlet and a.url not in urls]
    return cap_per_window(new, stored_times, config.MAX_PER_OUTLET, config.FEED_WINDOW_HOURS)


def ingest_all(dropped_per_outlet: Counter | None = None) -> dict[str, int]:
    """Fetch each source and save it. One failing source is logged and doesn't stop the others.
    Commerce posts are dropped, then each outlet is capped per 48-hour window (see clean)."""
    dropped_per_outlet = dropped_per_outlet if dropped_per_outlet is not None else Counter()
    counts = {}
    for name, fetch in SOURCES.items():
        try:
            counts[name] = db.save_articles(clean(fetch(), dropped_per_outlet))
        except Exception as exc:
            logging.error("ingest %s failed: %s", name, exc)
            counts[name] = 0
    # RSS: one entry per outlet. rss.fetch_each already logs and skips a failing feed.
    for outlet, articles in rss.fetch_each():
        counts[f"rss/{outlet}"] = db.save_articles(clean(articles, dropped_per_outlet))
    return counts


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # its request log would print the api-key
    db.init_db()
    dropped = Counter()
    counts = ingest_all(dropped)
    for name, n in counts.items():
        print(f"{name}: {n} new articles")
    print(f"total: {sum(counts.values())} new articles")
    print("commerce filter dropped:", ", ".join(f"{o} {n}" for o, n in dropped.most_common()) or "none")


if __name__ == "__main__":
    main()
