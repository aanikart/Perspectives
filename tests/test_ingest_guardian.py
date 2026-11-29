from datetime import datetime

import pytest

from pipeline.ingest import Article, guardian
from tests.helpers import load_fixture


@pytest.fixture
def articles():
    return guardian.parse(load_fixture("guardian_search.json"))


def test_parse_returns_articles(articles):
    assert articles
    assert all(isinstance(a, Article) for a in articles)


def test_required_fields(articles):
    for a in articles:
        assert a.url.startswith("http")
        assert a.title and a.outlet == "The Guardian" and a.source == "guardian"


def test_published_at_is_utc_datetime(articles):
    for a in articles:
        assert datetime.fromisoformat(a.published_at).utcoffset().total_seconds() == 0


def test_abstract_has_no_html(articles):
    for a in articles:
        assert "<" not in a.abstract and ">" not in a.abstract


def test_skips_malformed_entries_and_strips_html():
    raw = {"response": {"results": [
        {"webTitle": "No url", "webPublicationDate": "2026-11-29T10:00:00Z"},
        {"webUrl": "https://www.theguardian.com/a", "webPublicationDate": "2026-11-29T10:00:00Z",
         "fields": {}},  # no title anywhere
        {"webUrl": "https://www.theguardian.com/b", "webTitle": "Good",
         "webPublicationDate": "2026-11-29T10:00:00Z", "sectionName": "World news",
         "fields": {"trailText": "<strong>Bold</strong> &amp; plain", "bodyText": "Full text."}},
    ]}}
    result = guardian.parse(raw)
    assert [a.title for a in result] == ["Good"]
    assert result[0].abstract == "Bold & plain"
    assert result[0].body == "Full text."
    assert result[0].published_at == "2026-11-29T10:00:00+00:00"
