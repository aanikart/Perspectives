"""NYT Top Stories API. We store headline, abstract, url, date and section only (no body)."""
import logging

import httpx

from pipeline import config
from pipeline.ingest.article import Article, make_id
from pipeline.ingest.util import to_utc_iso

log = logging.getLogger(__name__)

URL = "https://api.nytimes.com/svc/topstories/v2/{section}.json"
SOURCE = "nyt"
OUTLET = "The New York Times"


def fetch_raw(section: str = "home", api_key: str | None = None) -> dict:
    key = api_key or config.NYT_API_KEY
    if not key:
        raise RuntimeError("NYT_API_KEY is not set")
    resp = httpx.get(URL.format(section=section), params={"api-key": key},
                     timeout=config.HTTP_TIMEOUT)
    if resp.status_code != 200:
        # Don't re-raise httpx's error: its message contains the URL, which holds the api-key.
        raise RuntimeError(f"{SOURCE} API returned HTTP {resp.status_code}")
    return resp.json()


def parse(raw: dict) -> list[Article]:
    articles = []
    for item in raw.get("results", []):
        url = (item.get("url") or "").strip()
        title = (item.get("title") or "").strip()
        if not url or not title:
            continue  # skip malformed entries (e.g. promos with no link)
        try:
            published = to_utc_iso(item["published_date"])
        except (KeyError, ValueError, TypeError):
            log.warning("NYT: skipping %s, bad published_date", url)
            continue
        articles.append(Article(
            id=make_id(SOURCE, url),
            source=SOURCE,
            outlet=OUTLET,
            url=url,
            title=title,
            abstract=(item.get("abstract") or "").strip(),
            published_at=published,
            section=item.get("section") or None,
            body=None,  # NYT terms: headline + abstract only
        ))
    return articles


def fetch() -> list[Article]:
    return parse(fetch_raw())
