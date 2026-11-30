"""Small helpers shared by ingest modules."""
import html
import re
from datetime import datetime, timedelta, timezone

_TAG = re.compile(r"<[^>]+>")


def strip_html(text: str | None) -> str:
    """Remove HTML tags and unescape entities (e.g. Guardian trailText)."""
    if not text:
        return ""
    return " ".join(html.unescape(_TAG.sub(" ", text)).split())


def _window_full(t: datetime, times: list[datetime], limit: int, window: timedelta) -> bool:
    """Would adding an article at time t put more than `limit` articles in some window?

    The busiest window containing t starts at t - window, at t, or at one of the other
    articles' times in between, so checking those starts is enough.
    """
    starts = [t - window, t] + [x for x in times if t - window <= x <= t]
    for s in starts:
        n = 1 + sum(1 for x in times if s <= x <= s + window)  # 1 = the new article
        if n > limit:
            return True
    return False


def cap_per_window(articles: list, stored_times: dict[str, list[datetime]],
                   limit: int, hours: int) -> list:
    """Keep at most `limit` articles per outlet in ANY `hours`-long window of publish time,
    counting articles already stored (stored_times: outlet -> their published_at times).

    Feeds differ a lot in length (some send 100 items, others 10), and outlets that publish
    often would slowly take over the database across runs. The app shows the last 48 hours,
    so we cap each outlet per 48-hour window. Newest articles get the slots first.
    """
    window = timedelta(hours=hours)
    taken = {o: list(ts) for o, ts in stored_times.items()}
    kept = []
    for a in sorted(articles, key=lambda a: a.published_at, reverse=True):
        t = datetime.fromisoformat(a.published_at)
        times = taken.setdefault(a.outlet, [])
        if not _window_full(t, times, limit, window):
            kept.append(a)
            times.append(t)
    return kept


def to_utc_iso(value: str) -> str:
    """Parse an ISO 8601 timestamp (with offset or 'Z') and return it in UTC."""
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat()
