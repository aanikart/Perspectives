"""Guardian Open Platform content search. Full text is allowed (non-commercial use)."""
import logging

import httpx

from pipeline import config
from pipeline.ingest.article import Article, make_id
from pipeline.ingest.util import strip_html, to_utc_iso

log = logging.getLogger(__name__)

URL = "https://content.guardianapis.com/search"
SOURCE = "guardian"
OUTLET = "The Guardian"


def fetch_raw(page_size: int = 50, api_key: str | None = None) -> dict:
    key = api_key or config.GUARDIAN_API_KEY
    if not key:
        raise RuntimeError("GUARDIAN_API_KEY is not set")
    params = {
        "api-key": key,
        "show-fields": "trailText,bodyText,headline",
        "order-by": "newest",
        "page-size": page_size,
    }
    resp = httpx.get(URL, params=params, timeout=config.HTTP_TIMEOUT)
    if resp.status_code != 200:
        # Don't re-raise httpx's error: its message contains the URL, which holds the api-key.
        raise RuntimeError(f"{SOURCE} API returned HTTP {resp.status_code}")
    data = resp.json()
    status = data.get("response", {}).get("status")
    if status != "ok":
        raise RuntimeError(f"{SOURCE} API status {status!r}: {data.get('response', {}).get('message', '')}")
    return data


def parse(raw: dict) -> list[Article]:
    articles = []
    for item in raw.get("response", {}).get("results", []):
        fields = item.get("fields") or {}
        url = (item.get("webUrl") or "").strip()
        title = (fields.get("headline") or item.get("webTitle") or "").strip()
        if not url or not title:
            continue
        try:
            published = to_utc_iso(item["webPublicationDate"])
        except (KeyError, ValueError, TypeError):
            log.warning("Guardian: skipping %s, bad webPublicationDate", url)
            continue
        articles.append(Article(
            id=make_id(SOURCE, url),
            source=SOURCE,
            outlet=OUTLET,
            url=url,
            title=title,
            abstract=strip_html(fields.get("trailText")),
            published_at=published,
            section=item.get("sectionName") or None,
            body=(fields.get("bodyText") or "").strip() or None,
        ))
    return articles


def fetch() -> list[Article]:
    return parse(fetch_raw())
