"""Left/center/right share of stored articles over the feed window: `python -m pipeline.balance`.

The app shows stories from the last FEED_WINDOW_HOURS (48) hours, so balance is measured over
that same window of publish time, not the whole database.
"""
from datetime import datetime, timedelta, timezone

from pipeline import config, db
from pipeline.ratings import BUCKETS, load_ratings


def balance(now: datetime | None = None, hours: int = config.FEED_WINDOW_HOURS,
            db_path=None) -> dict[str, int]:
    """Count articles per bucket published in (now - hours, now]."""
    # Stored times are UTC ISO strings without microseconds; match that so string order = time order.
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).replace(microsecond=0)
    since = (now - timedelta(hours=hours)).isoformat()
    ratings = load_ratings()
    counts = {b: 0 for b in BUCKETS}
    conn = db.connect(db_path)
    try:
        rows = conn.execute(
            "SELECT outlet, COUNT(*) AS n FROM articles "
            "WHERE published_at > ? AND published_at <= ? GROUP BY outlet",
            (since, now.isoformat())).fetchall()
    finally:
        conn.close()
    for r in rows:
        counts[ratings[r["outlet"]]] += r["n"]
    return counts


def main() -> None:
    counts = balance()
    total = sum(counts.values())
    print(f"last {config.FEED_WINDOW_HOURS} hours: {total} articles")
    for b, n in counts.items():
        print(f"  {b:6} {n:4}  ({100 * n / total:.0f}%)" if total else f"  {b:6} 0")


if __name__ == "__main__":
    main()
