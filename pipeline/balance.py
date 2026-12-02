"""Left/center/right share of stored articles over the feed window: `python -m pipeline.balance`.

Balance is measured on exactly what clustering uses for a briefing: articles published in the
last FEED_WINDOW_HOURS (48) hours, at most MAX_PER_OUTLET (25) per outlet (`db.window_articles`).
"""
from collections import Counter
from datetime import datetime, timezone

from pipeline import config, db
from pipeline.ratings import BUCKETS, load_ratings


def balance(now: datetime | None = None, hours: int = config.FEED_WINDOW_HOURS,
            db_path=None) -> dict[str, int]:
    """Count articles per bucket in the briefing window ending at `now`."""
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).replace(microsecond=0)
    ratings = load_ratings()
    per_outlet = Counter(a["outlet"] for a in db.window_articles(now, db_path, hours=hours))
    counts = {b: 0 for b in BUCKETS}
    for outlet, n in per_outlet.items():
        counts[ratings[outlet]] += n
    return counts


def main() -> None:
    counts = balance()
    total = sum(counts.values())
    print(f"last {config.FEED_WINDOW_HOURS} hours: {total} articles")
    for b, n in counts.items():
        print(f"  {b:6} {n:4}  ({100 * n / total:.0f}%)" if total else f"  {b:6} 0")


if __name__ == "__main__":
    main()
