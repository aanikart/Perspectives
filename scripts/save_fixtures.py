"""Fetch real responses and save them to tests/fixtures/.

Usage: python -m scripts.save_fixtures   (NYT/Guardian need NYT_API_KEY and GUARDIAN_API_KEY in .env)
Any copy of an API key inside the response is replaced with "REDACTED" before saving.
All fixtures are trimmed to 5 items. NYT/Guardian fixtures keep only the fields our parsers
read (no Guardian bodyText); RSS fixtures are stripped of full-text <content> elements.
We don't redistribute publisher text beyond what the tests need.
"""
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from pipeline import config  # noqa: E402
from pipeline.ingest import guardian, nyt, rss  # noqa: E402

FIXTURES = ROOT / "tests" / "fixtures"
RSS_FIXTURES = {  # fixture file -> (outlet, url), one per bucket
    "vox.xml": ("Vox", "https://www.vox.com/rss/index.xml"),                       # left (Atom)
    "bbc.xml": ("BBC News", "https://feeds.bbci.co.uk/news/rss.xml"),              # center
    "foxnews.xml": ("Fox News", "https://moxie.foxnews.com/google-publisher/latest.xml"),  # right
}
MAX_ITEMS = 5

# Only the fields our parsers read. No full article text (Guardian bodyText) is ever saved.
NYT_FIELDS = ("section", "title", "abstract", "url", "published_date")
GUARDIAN_FIELDS = ("webUrl", "webTitle", "webPublicationDate", "sectionName")
GUARDIAN_SUBFIELDS = ("headline", "trailText")


def trim_nyt(raw: dict, max_items: int = MAX_ITEMS) -> dict:
    results = [{k: r[k] for k in NYT_FIELDS if k in r} for r in raw.get("results", [])]
    return {"status": raw.get("status"), "results": results[:max_items]}


def trim_guardian(raw: dict, max_items: int = MAX_ITEMS) -> dict:
    results = []
    for r in raw.get("response", {}).get("results", [])[:max_items]:
        item = {k: r[k] for k in GUARDIAN_FIELDS if k in r}
        item["fields"] = {k: v for k, v in (r.get("fields") or {}).items() if k in GUARDIAN_SUBFIELDS}
        results.append(item)
    return {"response": {"status": raw.get("response", {}).get("status"), "results": results}}


def save(name: str, raw: dict, key: str) -> None:
    raw = trim_nyt(raw) if name.startswith("nyt") else trim_guardian(raw)
    text = json.dumps(raw, indent=2, ensure_ascii=False)
    if key:
        text = text.replace(key, "REDACTED")
    (FIXTURES / name).write_text(text, encoding="utf-8")
    print(f"saved tests/fixtures/{name}")


def trim_feed(xml: str, max_items: int = MAX_ITEMS) -> str:
    """Keep the first `max_items` <item>/<entry> elements and drop full-text content."""
    for tag in ("item", "entry"):
        items = list(re.finditer(rf"<{tag}[\s>].*?</{tag}>", xml, re.DOTALL))
        if len(items) > max_items:
            xml = xml[:items[max_items].start()] + xml[items[-1].end():]
    xml = re.sub(r"<content:encoded>.*?</content:encoded>", "", xml, flags=re.DOTALL)
    xml = re.sub(r"<content(\s[^>]*)?>.*?</content>", "", xml, flags=re.DOTALL)  # Atom
    return xml


def save_rss() -> None:
    (FIXTURES / "rss").mkdir(parents=True, exist_ok=True)
    for name, (outlet, url) in RSS_FIXTURES.items():
        try:
            xml = rss.fetch_raw(url).decode("utf-8")
            (FIXTURES / "rss" / name).write_text(trim_feed(xml), encoding="utf-8")
            print(f"saved tests/fixtures/rss/{name} ({outlet})")
        except Exception as exc:
            print(f"failed rss/{name}: {type(exc).__name__}")


def main() -> None:
    FIXTURES.mkdir(parents=True, exist_ok=True)
    jobs = [
        ("nyt_topstories.json", config.NYT_API_KEY, nyt.fetch_raw),
        ("guardian_search.json", config.GUARDIAN_API_KEY, guardian.fetch_raw),
    ]
    for name, key, fetch_raw in jobs:
        if not key:
            print(f"skipping {name}: API key missing in .env")
            continue
        try:
            save(name, fetch_raw(), key)
        except Exception as exc:
            print(f"failed {name}: {type(exc).__name__}")
    save_rss()


if __name__ == "__main__":
    main()
