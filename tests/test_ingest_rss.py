from datetime import datetime

import pytest

from pipeline.ingest import Article, rss
from tests.helpers import load_fixture_text

# One saved feed per bucket (trimmed to 5 items): left (Atom), center, right.
FIXTURE_FEEDS = [("rss/vox.xml", "Vox"), ("rss/bbc.xml", "BBC News"),
                 ("rss/foxnews.xml", "Fox News")]


@pytest.fixture(params=FIXTURE_FEEDS, ids=[o for _, o in FIXTURE_FEEDS])
def parsed(request):
    name, outlet = request.param
    return outlet, rss.parse(load_fixture_text(name), outlet)


def test_parse_returns_articles(parsed):
    _, articles = parsed
    assert articles
    assert all(isinstance(a, Article) for a in articles)


def test_required_fields(parsed):
    outlet, articles = parsed
    for a in articles:
        assert a.url.startswith("http")
        assert a.title and a.outlet == outlet and a.source == "rss"
        assert a.id == rss.make_id("rss", a.url)


def test_published_at_is_utc_datetime(parsed):
    _, articles = parsed
    for a in articles:
        assert datetime.fromisoformat(a.published_at).utcoffset().total_seconds() == 0


def test_fixture_bodies_none_and_abstracts_clean(parsed):
    _, articles = parsed
    for a in articles:
        assert a.body is None
        assert "<" not in a.abstract and ">" not in a.abstract
        assert len(a.abstract) <= rss.MAX_ABSTRACT + 1


FULL_TEXT_FEED = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/">
<channel><title>Test</title>
  <item>
    <title>Has full text</title>
    <link>https://example.com/full</link>
    <pubDate>Sun, 29 Nov 2026 10:00:00 -0500</pubDate>
    <description><![CDATA[<p><b>Short</b> teaser &amp; more</p>]]></description>
    <content:encoded><![CDATA[<p>THE ENTIRE ARTICLE BODY SHOULD NEVER BE STORED.</p>]]></content:encoded>
  </item>
  <item>
    <title>No link</title>
    <pubDate>Sun, 29 Nov 2026 10:00:00 GMT</pubDate>
  </item>
  <item>
    <title>No date</title>
    <link>https://example.com/nodate</link>
  </item>
  <item>
    <link>https://example.com/notitle</link>
    <pubDate>Sun, 29 Nov 2026 10:00:00 GMT</pubDate>
  </item>
</channel></rss>"""


def test_body_is_none_even_with_content_encoded():
    [a] = rss.parse(FULL_TEXT_FEED, "Example")
    assert a.body is None
    assert "ENTIRE ARTICLE BODY" not in a.abstract


def test_html_stripped_and_date_converted_to_utc():
    [a] = rss.parse(FULL_TEXT_FEED, "Example")
    assert a.abstract == "Short teaser & more"
    assert a.published_at == "2026-11-29T15:00:00+00:00"


def test_skips_entries_missing_link_title_or_date():
    assert [a.title for a in rss.parse(FULL_TEXT_FEED, "Example")] == ["Has full text"]


def test_long_summary_truncated():
    feed = FULL_TEXT_FEED.replace("Short</b> teaser &amp; more", "word " * 300 + "</b>")
    [a] = rss.parse(feed, "Example")
    assert len(a.abstract) <= rss.MAX_ABSTRACT + 1 and a.abstract.endswith("…")


def test_empty_or_garbage_feed():
    assert rss.parse("", "Example") == []
    assert rss.parse("not xml at all", "Example") == []


def test_feeds_yaml_loads():
    feeds = rss.load_feeds()
    assert feeds
    for f in feeds:
        assert f["outlet"] and f["url"].startswith("https://")
        assert isinstance(f["enabled"], bool)
    outlets = [f["outlet"] for f in feeds]
    assert len(outlets) == len(set(outlets))


def test_one_failing_feed_does_not_stop_others(monkeypatch):
    def fake_fetch_raw(url):
        if "bad" in url:
            raise RuntimeError("feed returned HTTP 500")
        return FULL_TEXT_FEED.encode("utf-8")

    monkeypatch.setattr(rss, "fetch_raw", fake_fetch_raw)
    feeds = [{"outlet": "Bad", "url": "https://bad.example/feed", "enabled": True},
             {"outlet": "Off", "url": "https://off.example/feed", "enabled": False},
             {"outlet": "Good", "url": "https://good.example/feed", "enabled": True}]
    result = {outlet: (articles, error) for outlet, articles, error in rss.fetch_each(feeds)}
    assert result["Bad"] == ([], "feed returned HTTP 500")
    assert result["Good"][1] is None
    result = {outlet: articles for outlet, (articles, _) in result.items()}
    assert "Off" not in result
    assert [a.outlet for a in result["Good"]] == ["Good"]
