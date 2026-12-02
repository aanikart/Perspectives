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


def newest_per_outlet(articles: list[dict], limit: int) -> list[dict]:
    """Keep the `limit` newest articles per outlet (ties broken by id), in the input order.

    Feeds differ a lot in length (some send 100 items, others 10), so without a cap the outlets
    with long feeds would supply most of the stories. Clustering applies this to the last 48 hours,
    so each outlet contributes at most `limit` articles to a briefing, and always its newest ones.
    (It used to be applied at ingest, counting stored articles; a burst of 25 stored articles then
    blocked every new article from that outlet for 48 hours. See docs/design_decisions.md.)
    """
    ranked = sorted(articles, key=lambda a: (a["published_at"], a["id"]), reverse=True)
    taken: dict[str, int] = {}
    keep = set()
    for a in ranked:
        if taken.get(a["outlet"], 0) < limit:
            taken[a["outlet"]] = taken.get(a["outlet"], 0) + 1
            keep.add(a["id"])
    return [a for a in articles if a["id"] in keep]


def to_utc_iso(value: str) -> str:
    """Parse an ISO 8601 timestamp (with offset or 'Z') and return it in UTC."""
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat()
