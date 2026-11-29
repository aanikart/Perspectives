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


def to_utc_iso(value: str) -> str:
    """Parse an ISO 8601 timestamp (with offset or 'Z') and return it in UTC."""
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat()
