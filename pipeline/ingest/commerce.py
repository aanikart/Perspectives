"""Drop shopping, deals, promo-code and sponsored posts at ingest. They are not news.

Three checks, strongest first. Each returns a short reason, which run.py logs per outlet.
1. URL path: the outlet's own commerce section, e.g. nypost.com/shopping/,
   theguardian.com/thefilter/, foxnews.com/outkick-betting/ (sportsbook promo codes).
2. Feed categories that name commerce, e.g. "Shopping", "Deals", "Sponsored".
3. Headline phrases that only appear in ads, e.g. "promo code", "40% off".

We deliberately do NOT drop on words like "deals", "shopping", "Black Friday" or "Cyber Monday"
alone: real news uses them ("Black Friday sales up despite affordability concerns",
"Saudi Arabia announces $136 billion in mining deals").
"""
import re
from urllib.parse import urlparse

# Path segments that mark an outlet's commerce/affiliate section.
COMMERCE_PATHS = {
    "deals", "shopping", "commerce", "filter", "thefilter", "thefilter-us",
    "outkick-betting", "sponsored", "sponsor-content", "partner-content", "coupons",
    "promo-codes", "wirecutter",
}

# Category words. Matched against whole words of each tag ("fox-news/shopping" -> "shopping").
# Fox's "outkick/betting" tag is NOT here: Fox puts it on ordinary sports news too.
COMMERCE_CATEGORIES = {
    "shopping", "deals", "commerce", "sponsored", "affiliate", "coupons", "promo",
    "promotions", "partner content", "paid content",
}

HEADLINE_PATTERNS = [
    r"\b(promo|bonus|coupon|discount) codes?\b",
    r"\bsponsored\b",
    r"\b\d{1,3}% off\b",
    r"\$\d[\d,]*\+? off\b",
]
_HEADLINE = re.compile("|".join(HEADLINE_PATTERNS), re.IGNORECASE)


def commerce_reason(article) -> str | None:
    """Return why this article is commerce content, or None if it looks like news."""
    segments = {s.lower() for s in urlparse(article.url).path.split("/") if s}
    hit = segments & COMMERCE_PATHS
    if hit:
        return f"url section /{sorted(hit)[0]}/"
    for cat in getattr(article, "categories", []) or []:
        words = set(re.split(r"[/\-_|:,]+", cat.lower().strip()))
        if cat.lower().strip() in COMMERCE_CATEGORIES or words & COMMERCE_CATEGORIES:
            return f"category '{cat}'"
    m = _HEADLINE.search(article.title)
    if m:
        return f"headline '{m.group(0)}'"
    return None


def drop_commerce(articles: list) -> tuple[list, list[tuple]]:
    """Split articles into (kept, dropped). dropped is a list of (article, reason)."""
    kept, dropped = [], []
    for a in articles:
        reason = commerce_reason(a)
        if reason:
            dropped.append((a, reason))
        else:
            kept.append(a)
    return kept, dropped
