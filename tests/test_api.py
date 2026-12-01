"""Reader app tests: FastAPI TestClient against a temporary DB built from fixture data (no network).
Stories reuse the made-up articles of the framing tests (tests/fixtures/framing_stories.json)."""
import json
import re

import pytest
from fastapi.testclient import TestClient
from markupsafe import escape

import api.main as main
from pipeline import config, db
from pipeline.ingest.article import Article
from pipeline.tag import story_key
from tests.helpers import load_fixture

FIX = load_fixture("framing_stories.json")
RATINGS = FIX["ratings"]
MULTI = FIX["stories"]["run1-0001"]        # left + center + right
ONE_SIDE = FIX["stories"]["run1-0002"]     # center only
KEY_MULTI = story_key(a["id"] for a in MULTI)
KEY_ONE = story_key(a["id"] for a in ONE_SIDE)

SUMMARY = ("A federal judge paused the planned execution. [guardian:aaa1][rss:ccc1] "
           "The administration filed an appeal. [rss:rrr1, rss:rrr2]")
LEFT_FRAMING = "Left coverage stresses the judge's reasoning. [guardian:aaa1]"
FLAGGED_RIGHT = "FLAGGED right framing text. [rss:rrr1]"


def build_db(path, stories: dict[str, list[dict]]):
    """Articles, a stories table and links, like a clustering run would store them."""
    db.init_db(path)
    arts = [a for members in stories.values() for a in members]
    db.save_articles([Article(source="test", published_at=a.get("published_at", "2026-11-30T12:00:00+00:00"),
                              section=None, id=a["id"], outlet=a["outlet"], url=a["url"],
                              title=a["title"], abstract=a.get("abstract"), body=a.get("body"))
                      for a in arts], path)
    rows, links = [], []
    for sid, members in stories.items():
        rows.append({"id": sid, "run_id": "run1", "created_at": "x", "headline": members[0]["title"],
                     "rep_article_id": members[0]["id"], "first_published": "x", "last_published": "x",
                     "n_articles": len(members), "n_outlets": 0, "n_left": 0, "n_center": 0, "n_right": 0})
        links += [{"story_id": sid, "article_id": a["id"], "similarity_to_centroid": 1.0} for a in members]
    db.replace_stories(rows, links, path)


def add_summary(path, key, text, valid=1):
    db.save_summary({"story_key": key, "story_id": "x", "article_ids": "[]", "text": text, "valid": valid,
                     "attempts": 1, "judge_score": 1.0, "n_claims": 2, "n_supported": 2, "problems": None,
                     "model": "test", "created_at": "x"}, path)


def add_framing(path, key, side, text, valid=1):
    db.save_framing({"story_key": key, "side": side, "story_id": "x", "article_ids": "[]", "text": text,
                     "valid": valid, "attempts": 1, "problems": None, "model": "test", "created_at": "x"}, path)


@pytest.fixture
def client(tmp_path, monkeypatch):
    path = tmp_path / "app.db"
    monkeypatch.setattr(config, "DB_PATH", path)
    monkeypatch.setattr(main, "load_ratings", lambda: RATINGS)
    return path, TestClient(main.app)


def test_valid_multi_side_story_is_shown_with_linked_citations(client):
    path, c = client
    build_db(path, {"s1": MULTI})
    add_summary(path, KEY_MULTI, SUMMARY)
    add_framing(path, KEY_MULTI, "left", LEFT_FRAMING)
    add_framing(path, KEY_MULTI, "right", FLAGGED_RIGHT, valid=0)
    html = c.get("/").text

    assert "A federal judge paused the planned execution." in html
    # every citation is a numbered link to that article's original URL; no raw ids anywhere
    urls = {a["id"]: a["url"] for a in MULTI}
    cites = re.findall(r'<a class="cite" href="([^"]+)" target="_blank" rel="noopener"[^>]*>\[(\d+)\]</a>', html)
    assert {u for u, _ in cites} == set(urls.values())
    for aid in urls:
        assert f"[{aid}" not in html
    # each original is listed and linked
    for a in MULTI:
        assert f'href="{a["url"]}" target="_blank" rel="noopener">{escape(a["title"])}</a>' in html
    # all three sides shown; the flagged right framing is hidden, not the side
    assert str(escape("Left coverage stresses the judge's reasoning.")) in html
    assert "FLAGGED" not in html
    assert "No framing available." in html          # right (flagged) and center (missing)
    assert "What's your take?" in html


def test_citation_numbers_match_originals_list():
    numbers = {"a": 1, "b": 2}
    parts = main.split_citations("One. [a] Two. [a, b][zzz]", numbers)
    assert [p.get("cite") for p in parts if "cite" in p] == [1, 1, 2]   # unknown id dropped
    assert all("zzz" not in p.get("text", "") for p in parts)


def test_flagged_summary_hides_story(client):
    path, c = client
    build_db(path, {"s1": MULTI})
    add_summary(path, KEY_MULTI, "FLAGGED summary. [guardian:aaa1]", valid=0)
    html = c.get("/").text
    assert "FLAGGED" not in html
    assert 'class="story"' not in html
    assert c.get("/api/briefing").json()["stories"] == []


def test_single_side_story_excluded_even_with_valid_summary(client):
    path, c = client
    build_db(path, {"s1": MULTI, "s2": ONE_SIDE})
    add_summary(path, KEY_MULTI, SUMMARY)
    add_summary(path, KEY_ONE, "ONE SIDE summary. [rss:ccc2]")
    data = c.get("/api/briefing").json()
    assert [s["key"] for s in data["stories"]] == [KEY_MULTI]
    assert "ONE SIDE" not in c.get("/").text


def test_caught_up_message_always_present(client):
    path, c = client
    build_db(path, {})
    r = c.get("/")
    assert r.status_code == 200
    assert "You're caught up." in r.text   # exact text


def make_story(n, n_outlets, published):
    """A left+right story with n_outlets distinct outlets (made-up ids/urls)."""
    outlets = ["Left Daily", "Right Post", "Middle Times", "Right Wire"][:n_outlets]
    return [{"id": f"rss:s{n}o{i}", "outlet": o, "url": f"https://example.com/{n}/{i}",
             "title": f"Story {n} from {o}", "published_at": published} for i, o in enumerate(outlets)]


def test_at_most_ten_cards_ranked_by_outlets_then_recency(client):
    path, c = client
    stories = {f"s{n}": make_story(n, 2 + n % 3, f"2026-11-30T{n:02d}:00:00+00:00") for n in range(12)}
    build_db(path, stories)
    for members in stories.values():
        add_summary(path, story_key(a["id"] for a in members), f"Summary. [{members[0]['id']}]")
    data = c.get("/api/briefing").json()["stories"]
    assert len(data) == 10
    assert c.get("/").text.count('class="story"') == 10
    ranks = [(s["n_outlets"], s["last_published"]) for s in data]
    assert ranks == sorted(ranks, reverse=True)
    assert data[0]["n_outlets"] == 4 and data[0]["last_published"].startswith("2026-11-30T11")


def test_json_has_no_article_bodies(client):
    path, c = client
    build_db(path, {"s1": MULTI})
    add_summary(path, KEY_MULTI, SUMMARY)
    text = json.dumps(c.get("/api/briefing").json())
    for a in MULTI:
        if a.get("body"):
            assert a["body"][:40] not in text
    assert '"body"' not in text and '"abstract"' not in text
