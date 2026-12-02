"""RSS/Atom feeds listed in data/feeds.yaml.

We store headline, a short summary (max ~500 chars) and the link only. body is ALWAYS None:
many feeds include full article text (content:encoded), and we deliberately ignore it.
"""
import logging
from datetime import datetime, timezone
from pathlib import Path

import feedparser
import httpx
import yaml

from pipeline import config
from pipeline.ingest.article import Article, make_id
from pipeline.ingest.util import strip_html

log = logging.getLogger(__name__)

SOURCE = "rss"
FEEDS_PATH = config.ROOT / "data" / "feeds.yaml"
USER_AGENT = "perspectives-class-project/0.1"
TIMEOUT = 15.0
MAX_ABSTRACT = 500


def load_feeds(path: Path | str = FEEDS_PATH) -> list[dict]:
    """Return every feed in feeds.yaml as {outlet, url, enabled}."""
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    return data.get("feeds", [])


def fetch_raw(url: str) -> bytes:
    resp = httpx.get(url, headers={"User-Agent": USER_AGENT},
                     follow_redirects=True, timeout=TIMEOUT)
    if resp.status_code != 200:
        raise RuntimeError(f"feed returned HTTP {resp.status_code}")
    return resp.content


def truncate(text: str, limit: int = MAX_ABSTRACT) -> str:
    """Cut at a word boundary so the abstract stays a short teaser, never the full article."""
    if len(text) <= limit:
        return text
    return text[:limit].rsplit(" ", 1)[0] + "…"


def _published(entry) -> str | None:
    """feedparser gives published/updated as a UTC time.struct_time (or nothing)."""
    t = entry.get("published_parsed") or entry.get("updated_parsed")
    if not t:
        return None
    return datetime(*t[:6], tzinfo=timezone.utc).isoformat()


def parse(raw: bytes | str, outlet: str) -> list[Article]:
    articles = []
    for entry in feedparser.parse(raw).entries:
        url = (entry.get("link") or "").strip()
        title = strip_html(entry.get("title"))
        published = _published(entry)
        if not url or not title or not published:
            log.warning("RSS %s: skipping entry without link/title/date (%s)", outlet, url or title)
            continue
        articles.append(Article(
            id=make_id(SOURCE, url),
            source=SOURCE,
            outlet=outlet,
            url=url,
            title=title,
            abstract=truncate(strip_html(entry.get("summary"))),
            published_at=published,
            section=None,
            body=None,  # never store full text from feeds, even if content:encoded is present
            categories=[t.get("term", "") for t in entry.get("tags", []) if t.get("term")],
        ))
    return articles


def fetch_each(feeds: list[dict] | None = None):
    """Yield (outlet, articles, error) per enabled feed. A failing feed is logged and yields
    ([], the error message), so the run can say why that outlet got nothing."""
    for feed in feeds if feeds is not None else load_feeds():
        if not feed.get("enabled", True):
            continue
        outlet = feed["outlet"]
        try:
            yield outlet, parse(fetch_raw(feed["url"]), outlet), None
        except Exception as exc:
            log.error("RSS %s failed: %s", outlet, exc)
            yield outlet, [], str(exc)


def fetch() -> list[Article]:
    return [a for _, articles, _ in fetch_each() for a in articles]
