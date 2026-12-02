"""Run the pipeline once:
`python -m pipeline.run [--no-llm-check] [--skip-ingest] [--skip-framing] [--skip-synthesis]`.
(Currently: ingest -> cluster -> framing -> synthesis + judge.) To run one stage alone on the
stored stories: `python -m pipeline.tag` or `python -m pipeline.synthesize`."""
import argparse
import logging
from collections import Counter
from datetime import datetime, timezone

from pipeline import checks, cluster, config, db, llm, rank, synthesize, tag
from pipeline.ingest import guardian, nyt, rss
from pipeline.ingest.commerce import drop_commerce
from pipeline.ratings import load_ratings

log = logging.getLogger("pipeline.run")
SOURCES = {"nyt": nyt.fetch, "guardian": guardian.fetch}


def clean(articles, stats: Counter, dropped_per_outlet: Counter):
    """Drop commerce posts, then articles already stored. Counts go into `stats`
    ("commerce", "already_stored") so a source that saves nothing can say why.
    The per-outlet cap is applied later, when clustering picks the 48-hour window."""
    kept, dropped = drop_commerce(articles)
    for a, reason in dropped:
        log.info("commerce filter dropped %s: %s (%s)", a.outlet, a.title[:80], reason)
        dropped_per_outlet[a.outlet] += 1
    stats["commerce"] += len(dropped)
    new = []
    for outlet in {a.outlet for a in kept}:
        urls, _ = db.stored_urls_and_times(outlet)
        new += [a for a in kept if a.outlet == outlet and a.url not in urls]
    stats["already_stored"] += len(kept) - len(new)
    return new


def ingest_one(fetch, dropped_per_outlet: Counter) -> Counter:
    """Fetch, clean and save one source. Returns its counts: fetched, commerce, already_stored,
    saved, and "error" (the message) if the fetch failed. A failure doesn't stop the run."""
    stats = Counter()
    try:
        articles = fetch()
    except Exception as exc:
        logging.error("ingest failed: %s", exc)
        stats["error"] = str(exc)
        return stats
    stats["fetched"] = len(articles)
    stats["saved"] = db.save_articles(clean(articles, stats, dropped_per_outlet))
    return stats


def ingest_all(dropped_per_outlet: Counter | None = None) -> dict[str, Counter]:
    """Fetch each source (APIs, then one entry per RSS outlet) and save it. {name: counts}."""
    dropped_per_outlet = dropped_per_outlet if dropped_per_outlet is not None else Counter()
    results = {name: ingest_one(fetch, dropped_per_outlet) for name, fetch in SOURCES.items()}
    for outlet, articles, error in rss.fetch_each():   # rss.fetch_each logs a failing feed
        if error:
            results[f"rss/{outlet}"] = Counter(error=error)
        else:
            results[f"rss/{outlet}"] = ingest_one(lambda a=articles: a, dropped_per_outlet)
    return results


def why_zero(stats: Counter) -> str:
    """Plain-language reason a source saved no new articles."""
    if stats["error"]:
        return f"fetch failed: {stats['error']}"
    if not stats["fetched"]:
        return "the source returned no articles"
    parts = [f"{stats['already_stored']} already stored"]
    if stats["commerce"]:
        parts.insert(0, f"{stats['commerce']} commerce posts dropped")
    rest = stats["fetched"] - stats["commerce"] - stats["already_stored"]
    if rest > 0:
        parts.append(f"{rest} duplicates within the feed")
    return f"fetched {stats['fetched']}: " + ", ".join(parts)


def ingest_report(results: dict[str, Counter]) -> list[str]:
    """One line per source; a source with 0 new articles always says why."""
    lines = []
    for name, stats in results.items():
        n = stats["saved"]
        lines.append(f"{name}: {n} new articles" + ("" if n else f" ({why_zero(stats)})"))
    lines.append(f"total: {sum(s['saved'] for s in results.values())} new articles")
    return lines


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run the pipeline once.")
    cluster.add_llm_check_flag(parser, default=True)   # borderline pairs: ask Haiku
    parser.add_argument("--skip-ingest", action="store_true", help="cluster the stored articles only")
    parser.add_argument("--skip-framing", action="store_true", help="don't run framing")
    parser.add_argument("--skip-synthesis", action="store_true",
                        help="don't run synthesis + judge (stage 4)")
    parser.add_argument("--top", type=int, default=config.BRIEFING_STORIES,
                        help="write AI texts only for the N multi-side stories the page ranks highest "
                             f"(default {config.BRIEFING_STORIES}; 0 = all)")
    parser.add_argument("--budget", type=float, default=config.RUN_BUDGET_USD,
                        help=f"stop making AI texts before the run's estimated cost passes this many "
                             f"USD (default {config.RUN_BUDGET_USD})")
    return parser


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # its request log would print the api-key
    logging.getLogger("httpx2").setLevel(logging.WARNING)  # transport used by the anthropic SDK
    db.init_db()
    if not args.skip_ingest:
        dropped = Counter()
        print("\n".join(ingest_report(ingest_all(dropped))))
        print("commerce filter dropped:", ", ".join(f"{o} {n}" for o, n in dropped.most_common()) or "none")

    # Stage 2: cluster the last 48 hours into stories. LLM borderline check on unless --no-llm-check.
    usage = llm.Usage()
    now = datetime.now(timezone.utc)
    run_id = now.strftime("%Y%m%dT%H%M%SZ")
    stats = cluster.run(now=now, llm_check=args.llm_check, usage=usage, run_id=run_id)
    print(cluster.summary(stats))

    # Only the stories the page will show get AI texts (same ranking as the page: pipeline/rank.py).
    top = None
    if args.top:
        top = rank.top_multi_side(db.story_members(run_id=run_id), load_ratings(), args.top)
        print(f"writing AI texts for the top {len(top)} multi-side stories; budget ${args.budget:.2f}")

    # Stage 3: framing per side for multi-side stories (cached by stable story key).
    budget_stop = False
    if not args.skip_framing:
        stats = tag.run(usage=usage, story_ids=top, budget=args.budget)
        print(tag.summary(stats))
        budget_stop |= stats["budget_stop"]

    # Stage 4: neutral summary + independent judge for multi-side stories (cached by story key).
    if not args.skip_synthesis:
        stats = synthesize.run(usage=usage, story_ids=top, budget=args.budget)
        print(synthesize.summary(stats))
        budget_stop |= stats["budget_stop"]
    if budget_stop:
        print(f"BUDGET STOP: some texts were not made, to stay under ${args.budget:.2f}. "
              "Re-run to finish them (finished texts are cached).")
    usage.save(run_id)
    print(usage.summary())
    if usage.counts:
        print(checks.usage_by_step(usage))


if __name__ == "__main__":
    main()
