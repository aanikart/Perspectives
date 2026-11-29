from datetime import datetime

import pytest

from pipeline.ingest import Article, nyt
from tests.helpers import load_fixture


@pytest.fixture
def articles():
    return nyt.parse(load_fixture("nyt_topstories.json"))


def test_parse_returns_articles(articles):
    assert articles
    assert all(isinstance(a, Article) for a in articles)


def test_required_fields(articles):
    for a in articles:
        assert a.url.startswith("http")
        assert a.title and a.outlet == "The New York Times" and a.source == "nyt"


def test_published_at_is_utc_datetime(articles):
    for a in articles:
        assert datetime.fromisoformat(a.published_at).utcoffset().total_seconds() == 0


def test_no_body_for_nyt(articles):
    assert all(a.body is None for a in articles)


def test_ids_are_stable(articles):
    again = nyt.parse(load_fixture("nyt_topstories.json"))
    assert [a.id for a in articles] == [a.id for a in again]


def test_skips_malformed_entries():
    raw = {"results": [
        {"title": "No url", "url": "", "published_date": "2026-11-29T10:00:00-05:00"},
        {"title": "", "url": "https://www.nytimes.com/x.html", "published_date": "2026-11-29T10:00:00-05:00"},
        {"title": "Bad date", "url": "https://www.nytimes.com/y.html", "published_date": "not a date"},
        {"title": "Good", "url": "https://www.nytimes.com/z.html", "abstract": "A.",
         "section": "us", "published_date": "2026-11-29T10:00:00-05:00"},
    ]}
    result = nyt.parse(raw)
    assert [a.title for a in result] == ["Good"]
    assert result[0].published_at == "2026-11-29T15:00:00+00:00"


def test_empty_response():
    assert nyt.parse({}) == []
