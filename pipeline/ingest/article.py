"""The one shape every ingest module returns."""
import hashlib
from dataclasses import dataclass, field
from typing import Optional


@dataclass
class Article:
    id: str                      # stable id: "<source>:<hash of url>"
    source: str                  # which API/feed we got it from, e.g. "nyt", "guardian"
    outlet: str                  # publisher name shown to readers, e.g. "The New York Times"
    url: str                     # link to the original article (always shown)
    title: str
    abstract: str                # headline-level summary from the source
    published_at: str            # ISO 8601, UTC
    section: Optional[str] = None
    body: Optional[str] = None   # only when the source officially provides full text
    # Feed categories/tags, used only to filter commerce content at ingest (not stored).
    categories: list[str] = field(default_factory=list)


def make_id(source: str, url: str) -> str:
    """Stable id from source + url, so re-ingesting the same article gives the same id."""
    return f"{source}:{hashlib.sha1(url.encode('utf-8')).hexdigest()[:16]}"
