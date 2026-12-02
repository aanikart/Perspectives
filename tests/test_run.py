"""pipeline.run: ingest reporting (a source with 0 new articles always says why), LLM check default,
and keeping every clustering run's stories (for past briefings). No network."""
from collections import Counter
from datetime import date, timezone

import pytest

from pipeline import config, db, run
from pipeline.ingest import Article


def art(n: int, outlet="The Guardian", url=None) -> Article:
    url = url or f"https://example.com/{n}"
    return Article(id=url, source="guardian", outlet=outlet, url=url, title=f"News {n}", abstract="",
                   published_at="2026-12-02T12:00:00+00:00")


@pytest.fixture
def tmp_db(tmp_path, monkeypatch):
    path = tmp_path / "t.db"
    monkeypatch.setattr(config, "DB_PATH", path)
    db.init_db(path)
    return path


def test_llm_check_on_by_default_in_run():
    assert run.build_parser().parse_args([]).llm_check is True
    assert run.build_parser().parse_args(["--no-llm-check"]).llm_check is False


def test_new_articles_are_saved_with_no_reason(tmp_db):
    stats = run.ingest_one(lambda: [art(1), art(2)], Counter())
    assert stats["saved"] == 2
    assert run.ingest_report({"guardian": stats})[0] == "guardian: 2 new articles"


def test_zero_because_already_stored(tmp_db):
    db.save_articles([art(1), art(2)], tmp_db)
    stats = run.ingest_one(lambda: [art(1), art(2)], Counter())
    assert run.ingest_report({"guardian": stats})[0] == "guardian: 0 new articles (fetched 2: 2 already stored)"


def test_zero_because_commerce_and_stored(tmp_db):
    db.save_articles([art(1)], tmp_db)
    promo = art(2, url="https://www.theguardian.com/thefilter/2026/dec/02/best-deals")
    stats = run.ingest_one(lambda: [art(1), promo], Counter())
    assert run.why_zero(stats) == "fetched 2: 1 commerce posts dropped, 1 already stored"


def test_zero_because_fetch_failed(tmp_db):
    def boom():
        raise RuntimeError("guardian API returned HTTP 403")
    stats = run.ingest_one(boom, Counter())
    assert run.ingest_report({"guardian": stats})[0] == \
        "guardian: 0 new articles (fetch failed: guardian API returned HTTP 403)"


def test_zero_because_source_empty(tmp_db):
    assert run.why_zero(run.ingest_one(lambda: [], Counter())) == "the source returned no articles"


def test_failing_rss_feed_reports_its_error(tmp_db, monkeypatch):
    monkeypatch.setattr(run, "SOURCES", {})
    monkeypatch.setattr(run.rss, "fetch_each", lambda: iter([("Fox News", [], "feed returned HTTP 500"),
                                                             ("Vox", [art(7, "Vox")], None)]))
    lines = run.ingest_report(run.ingest_all())
    assert lines == ["rss/Fox News: 0 new articles (fetch failed: feed returned HTTP 500)",
                     "rss/Vox: 1 new articles", "total: 1 new articles"]


def story(run_id: str, n: int, article_id: str) -> tuple[dict, dict]:
    sid = f"{run_id}-{n:04d}"
    return ({"id": sid, "run_id": run_id, "created_at": "x", "headline": "h", "rep_article_id": article_id,
             "first_published": "x", "last_published": "x", "n_articles": 1, "n_outlets": 1,
             "n_left": 1, "n_center": 0, "n_right": 0},
            {"story_id": sid, "article_id": article_id, "similarity_to_centroid": 1.0})


def test_runs_are_kept_and_latest_is_used(tmp_db):
    db.save_articles([art(1), art(2)], tmp_db)
    nov30, dec2 = "20261130T200000Z", "20261202T180000Z"
    s, link = story(nov30, 1, "https://example.com/1")
    db.save_stories(nov30, [s], [link], tmp_db)
    s, link = story(dec2, 1, "https://example.com/2")
    db.save_stories(dec2, [s], [link], tmp_db)
    db.save_stories(dec2, [s], [link], tmp_db)   # re-saving a run replaces it, no duplicates
    assert db.run_ids(tmp_db) == [nov30, dec2]
    assert list(db.story_members(tmp_db)) == [f"{dec2}-0001"]
    assert list(db.story_members(tmp_db, nov30)) == [f"{nov30}-0001"]
    assert db.latest_run_id(db_path=tmp_db) == dec2
    assert db.latest_run_id(date(2026, 11, 30), tmp_db, tz=timezone.utc) == nov30
    assert db.latest_run_id(date(2026, 12, 1), tmp_db, tz=timezone.utc) is None
