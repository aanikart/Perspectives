"""Small helpers shared by ingest modules."""
import html
import re
from datetime import datetime, timezone

_TAG = re.compile(r"<[^>]+>")


def strip_html(text: str | None) -> str:
    """Remove HTML tags and unescape entities (e.g. Guardian trailText)."""
    if not text:
        return ""
    return " ".join(html.unescape(_TAG.sub(" ", text)).split())


def cap_per_outlet(articles: list, limit: int) -> list:
    """Keep only the newest `limit` articles from each outlet.

    Feeds differ a lot in length (Axios sends 100 items, Vox 10). Without a cap, a few long
    feeds would dominate what we store, and the feed's left/center/right balance would reflect
    feed length, not the news. published_at is UTC ISO, so string order equals time order.
    """
    by_outlet: dict[str, list] = {}
    for a in articles:
        by_outlet.setdefault(a.outlet, []).append(a)
    kept = []
    for items in by_outlet.values():
        kept += sorted(items, key=lambda a: a.published_at, reverse=True)[:limit]
    return kept


def to_utc_iso(value: str) -> str:
    """Parse an ISO 8601 timestamp (with offset or 'Z') and return it in UTC."""
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat()
