"""Reader app tests: FastAPI TestClient against a temporary v2 DB built from fixture data (no network).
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
# originals are numbered by side, then outlet: 1 Left Daily, 2 Middle Times, 3 Right Post, 4 Right Wire
URL = {a["id"]: a["url"] for a in MULTI}

SHORT_SUMMARY = ("SHORT: A federal judge paused the planned execution. [guardian:aaa1][rss:ccc1] "
                 "The administration filed an appeal. [rss:rrr1, rss:rrr2]")
FULL_SUMMARY = ("FULL: A federal judge paused the execution on Monday. [guardian:aaa1] "
                "The administration appealed within hours. [rss:rrr1][rss:rrr2] [rss:ccc1]")


RUN = "20261130T200000Z"   # run ids are UTC times; Nov 30 in any US time zone


def build_db(path, stories: dict[str, list[dict]], run_id: str = RUN):
    """Articles, a stories table and links, like a clustering run would store them."""
    db.init_db(path)
    arts = [a for members in stories.values() for a in members]
    db.save_articles([Article(source="test", published_at=a.get("published_at", "2026-11-30T12:00:00+00:00"),
                              section=None, id=a["id"], outlet=a["outlet"], url=a["url"],
                              title=a["title"], abstract=a.get("abstract"), body=a.get("body"))
                      for a in arts], path)
    rows, links = [], []
    for sid, members in stories.items():
        rows.append({"id": f"{run_id}-{sid}", "run_id": run_id, "created_at": "x", "headline": members[0]["title"],
                     "rep_article_id": members[0]["id"], "first_published": "x", "last_published": "x",
                     "n_articles": len(members), "n_outlets": 0, "n_left": 0, "n_center": 0, "n_right": 0})
        links += [{"story_id": f"{run_id}-{sid}", "article_id": a["id"], "similarity_to_centroid": 1.0} for a in members]
    db.save_stories(run_id, rows, links, path)


def add_summary(path, key, text, length="short", valid=1):
    db.save_summary({"story_key": key, "length": length, "story_id": "x", "article_ids": "[]", "text": text,
                     "valid": valid, "attempts": 1, "judge_score": 1.0, "n_claims": 2, "n_supported": 2,
                     "problems": None, "model": "test", "created_at": "x"}, path)


def add_framing(path, key, side, text, length="short", valid=1):
    db.save_framing({"story_key": key, "side": side, "length": length, "story_id": "x", "article_ids": "[]",
                     "text": text, "valid": valid, "attempts": 1, "problems": None, "model": "test",
                     "created_at": "x"}, path)


def visible_text(html: str) -> str:
    """Roughly what the reader sees: no <style>/<script>, no tags."""
    html = re.sub(r"<(style|script)\b.*?</\1>", " ", html, flags=re.S)
    return re.sub(r"<[^>]+>", " ", html)


def section(html: str, start: str, end: str) -> str:
    i = html.index(start)
    return html[i:html.index(end, i)]


def layer(html: str, length: str) -> str:
    """All of one layer ('short' or 'full'): each card holds both, and CSS shows one at a time."""
    return "\n".join(re.findall(rf'<div class="v {length}">(.*?)</div>', html, re.S))


@pytest.fixture
def client(tmp_path, monkeypatch):
    path = tmp_path / "app.db"
    monkeypatch.setattr(config, "DB_PATH", path)
    monkeypatch.setattr(main, "load_ratings", lambda: RATINGS)
    return path, TestClient(main.app)


@pytest.fixture
def full_story(client):
    """MULTI with both summaries; left framings valid, center short flagged + full missing,
    right short valid + full flagged."""
    path, c = client
    build_db(path, {"s1": MULTI})
    db.save_topic(KEY_MULTI, "s1", "Crime & Justice", path)
    add_summary(path, KEY_MULTI, SHORT_SUMMARY, "short")
    add_summary(path, KEY_MULTI, FULL_SUMMARY, "full")
    add_framing(path, KEY_MULTI, "left", "LEFT-SHORT stresses the judge. [guardian:aaa1]", "short")
    add_framing(path, KEY_MULTI, "left", "LEFT-FULL stresses the judge's reasoning. [guardian:aaa1]", "full")
    add_framing(path, KEY_MULTI, "center", "FLAGGED center short. [rss:ccc1]", "short", valid=0)
    add_framing(path, KEY_MULTI, "right", "RIGHT-SHORT focuses on the appeal. [rss:rrr1]", "short")
    add_framing(path, KEY_MULTI, "right", "FLAGGED right full. [rss:rrr2]", "full", valid=0)
    return path, c


def test_short_texts_on_card_full_texts_in_expand(full_story):
    _, c = full_story
    html = c.get("/").text
    card, more = layer(html, "short"), layer(html, "full")
    assert "SHORT: A federal judge" in card and "FULL:" not in card
    assert "LEFT-SHORT" in card and "RIGHT-SHORT" in card and "LEFT-FULL" not in card
    assert "FULL: A federal judge" in more and "LEFT-FULL" in more
    assert "SHORT:" not in more and "LEFT-SHORT" not in more
    # one box and one set of three columns per card: "Read more" swaps layers, it adds nothing
    assert html.count('<div class="happened">') == 1 and html.count('<section class="col') == 3
    assert "Read more" in html and "Show less" in html
    assert "FLAGGED" not in html                     # flagged rows are never shown


def test_flagged_or_missing_framing_keeps_the_side_with_its_outlet_links(full_story):
    _, c = full_story
    html = c.get("/").text
    held = str(escape(main.HELD_BACK))
    center = section(html, 'class="col center', "</section>")
    right = section(html, 'class="col right', "</section>")
    # short: center flagged -> held back (muted in the short layer), outlet link still there
    assert held in layer(center, "short") and f'href="{URL["rss:ccc1"]}"' in center
    assert "held-short" in center.split(">")[0]
    # full: right flagged -> held back with both right outlet links; center missing -> not ready
    assert held in layer(right, "full") and "held-full" in right.split(">")[0]
    assert "RIGHT-SHORT" in layer(right, "short")
    assert f'href="{URL["rss:rrr1"]}"' in right and f'href="{URL["rss:rrr2"]}"' in right
    assert str(escape(main.NOT_READY)) in layer(center, "full")
    # every covered side keeps its column
    assert html.count('<section class="col') == 3 and "Not covered" not in html


def test_side_that_did_not_cover_gets_a_muted_note(client):
    path, c = client
    story = make_story(1, 2, "2026-11-30T10:00:00+00:00")        # Left Daily + Right Post only
    build_db(path, {"s1": story})
    add_summary(path, story_key(a["id"] for a in story), f"Something happened. [{story[0]['id']}]")
    html = c.get("/").text
    center = section(html, 'class="col center', "</section>")
    assert "Not covered by center outlets in our sources." in center and "muted" in center
    assert "Not covered by left-leaning" not in html and "Not covered by right-leaning" not in html
    assert main.NOT_COVERED.format("right-leaning") == "Not covered by right-leaning outlets in our sources."


def test_flagged_full_summary_says_held_back(client):
    path, c = client
    build_db(path, {"s1": MULTI})
    add_summary(path, KEY_MULTI, SHORT_SUMMARY, "short")
    add_summary(path, KEY_MULTI, "FLAGGED full. [guardian:aaa1]", "full", valid=0)
    html = c.get("/").text
    assert "FLAGGED" not in html
    assert str(escape(main.FULL_HELD_BACK)) in html


def test_citations_are_superscripts_linking_to_the_right_originals(full_story):
    _, c = full_story
    html = c.get("/").text
    sups = re.findall(r'<sup class="cites">(.*?)</sup>', html)
    links = [re.findall(r'<a href="([^"]+)" target="_blank" rel="noopener"[^>]*>(\d+)</a>', s) for s in sups]
    # the short summary's first sentence cites [guardian:aaa1][rss:ccc1] -> ONE superscript "1, 2"
    assert links[0] == [(URL["guardian:aaa1"], "1"), (URL["rss:ccc1"], "2")]
    assert links[1] == [(URL["rss:rrr1"], "3"), (URL["rss:rrr2"], "4")]
    # the full summary's "[rss:rrr1][rss:rrr2] [rss:ccc1]" also becomes one sorted superscript
    full = layer(html, "full")
    assert re.search(r'<sup class="cites"><a [^>]*>2</a>, <a [^>]*>3</a>, <a [^>]*>4</a></sup>', full)
    # numbers match the originals list
    for a_id, n in (("guardian:aaa1", 1), ("rss:ccc1", 2), ("rss:rrr1", 3), ("rss:rrr2", 4)):
        assert re.search(rf'<span class="num">{n}\.</span>.*?href="{re.escape(URL[a_id])}"', html, re.S)
    # no bracket citations and no raw ids anywhere the reader can see
    text = visible_text(html)
    assert not re.search(r"\[\d", text)
    for aid in URL:
        assert aid not in html


def test_split_citations_merges_adjacent_groups_and_drops_unknown_ids():
    numbers = {"a": 1, "b": 2}
    parts = main.split_citations("One. [b][a] Two. [a, b][zzz] Three [zzz] end.", numbers)
    assert parts == [{"text": "One."}, {"cites": [1, 2]}, {"text": " Two."}, {"cites": [1, 2]},
                     {"text": " Three"}, {"text": " "}, {"text": " end."}]


def test_originals_listed_collapsed_and_linked(full_story):
    _, c = full_story
    html = c.get("/").text
    box = section(html, '<details class="originals-box"', "</details>")
    assert "Read the originals (4)" in box and " open" not in box.split(">")[0]
    for a in MULTI:
        assert f'href="{a["url"]}" target="_blank" rel="noopener">{escape(a["title"])}</a>' in box


def test_card_header_topic_chips_and_take(full_story):
    _, c = full_story
    html = c.get("/").text
    assert '<span class="topic">Crime &amp; Justice</span>' in html
    assert '<span class="count">Story 1 of 1</span>' in html
    assert html.count('class="bar"') == 1          # one page header, not one per card
    assert '<span class="num" aria-hidden="true">01</span>' in html
    # coverage bar: segments sized by outlets per side, with text labels (not color alone)
    cov = section(html, '<div class="coverage">', '<div class="happened">')
    assert "Covered by 4 outlets" in cov
    assert '<span class="seg left" style="flex: 1">' in cov and '<span class="seg right" style="flex: 2">' in cov
    for label in ("1 left", "1 center", "2 right"):
        assert label in visible_text(cov)
    # outlet names as pill chips that still link to the originals
    assert f'<a class="pill" href="{URL["rss:rrr1"]}"' in html
    assert "Briefing" in html and "Perspectives" in html   # fixture run is Nov 30, so not "Today's"
    assert "✓ Fact-checked against sources" in html
    assert "What's your take?" in html and "Write a note" in html and "localStorage" in html


def test_reader_copy_never_mentions_our_inputs(full_story):
    _, c = full_story
    text = visible_text(c.get("/").text).lower()
    for phrase in ("excerpt", "summary", "summaries", "text provided"):
        assert phrase not in text


def test_expand_param_opens_one_card(full_story):
    _, c = full_story
    closed = c.get("/").text
    assert f'<article class="story" id="story-{KEY_MULTI}"' in closed
    assert 'aria-expanded="false"' in closed
    for q in ("first", KEY_MULTI):
        html = c.get(f"/?expand={q}").text
        assert f'<article class="story expanded" id="story-{KEY_MULTI}"' in html
        assert 'aria-expanded="true"' in html
        assert f'<details class="originals-box" id="originals-{KEY_MULTI}" open>' in html


def test_json_exposes_both_lengths_and_topic(full_story):
    _, c = full_story
    s = c.get("/api/briefing").json()["stories"][0]
    assert s["topic"] == "Crime & Justice"
    assert s["summary"]["short"]["status"] == "ok" and s["summary"]["full"]["status"] == "ok"
    sides = {col["side"]: col for col in s["sides"]}
    assert sides["left"]["framing"]["full"]["status"] == "ok"
    assert sides["center"]["framing"]["short"] == {"status": "held_back", "parts": None}
    assert sides["center"]["framing"]["full"] == {"status": "missing", "parts": None}
    assert sides["right"]["framing"]["full"]["status"] == "held_back"
    assert "FLAGGED" not in json.dumps(s)


def test_flagged_or_missing_short_summary_hides_story(client):
    path, c = client
    build_db(path, {"s1": MULTI})
    add_summary(path, KEY_MULTI, "FLAGGED short. [guardian:aaa1]", "short", valid=0)
    add_summary(path, KEY_MULTI, FULL_SUMMARY, "full")      # a valid FULL alone is not enough
    html = c.get("/").text
    assert "FLAGGED" not in html and 'class="story"' not in html
    assert c.get("/api/briefing").json()["stories"] == []


def test_single_side_story_excluded_even_with_valid_summary(client):
    path, c = client
    build_db(path, {"s1": MULTI, "s2": ONE_SIDE})
    add_summary(path, KEY_MULTI, SHORT_SUMMARY)
    add_summary(path, KEY_ONE, "ONE SIDE. [rss:ccc2]")
    data = c.get("/api/briefing").json()
    assert [s["key"] for s in data["stories"]] == [KEY_MULTI]
    assert "ONE SIDE" not in c.get("/").text


def test_caught_up_message_always_present(client):
    path, c = client
    build_db(path, {})
    r = c.get("/")
    assert r.status_code == 200
    assert "You're caught up ✓" in r.text   # exact text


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
        add_summary(path, story_key(a["id"] for a in members), f"Something. [{members[0]['id']}]")
    data = c.get("/api/briefing").json()["stories"]
    assert len(data) == 10
    html = c.get("/").text
    assert html.count('class="story"') == 10 and "Story 10 of 10" in html
    ranks = [(s["n_outlets"], s["last_published"]) for s in data]
    assert ranks == sorted(ranks, reverse=True)
    assert data[0]["n_outlets"] == 4 and data[0]["last_published"].startswith("2026-11-30T11")


def test_json_has_no_article_bodies(full_story):
    _, c = full_story
    text = json.dumps(c.get("/api/briefing").json())
    for a in MULTI:
        if a.get("body"):
            assert a["body"][:40] not in text
    assert '"body"' not in text and '"abstract"' not in text


# "Who reported what" dots: which sides' articles each sentence of "What happened" cites.
DOT = re.compile(r'<span class="dot (left|center|right)" aria-hidden="true"></span>')


def dot_groups(html: str) -> list[list[str]]:
    """The dots of each sentence, in page order (legend dots are not inside a .dots span)."""
    return [DOT.findall(g) for g in re.findall(r'<span class="dots"[^>]*>(.*?)</span></span>', html)]


def test_sentence_citing_left_and_right_shows_exactly_those_dots_in_order(client):
    path, c = client
    build_db(path, {"s1": MULTI})
    # right id written first, plus an unknown id: still one left dot, one right dot, in that order
    add_summary(path, KEY_MULTI, "Both sides reported it. [rss:rrr1][guardian:aaa1, zzz:unknown] "
                                 "Right outlets added more. [rss:rrr1][rss:rrr2]")
    html = c.get("/").text
    box = section(html, '<div class="happened">', "</div>")
    assert dot_groups(box) == [["left", "right"], ["right"]]       # one dot per side, not per article
    # the dots come right after the sentence's superscript
    assert re.search(r'</sup><span class="dots"', box)
    s = c.get("/api/briefing").json()["stories"][0]
    assert [x["sides"] for x in s["summary"]["short"]["sentences"]] == [["left", "right"], ["right"]]


def test_dots_in_short_and_full_with_legend_and_labels(full_story):
    _, c = full_story
    html = c.get("/").text
    box = section(html, '<div class="happened">', '<div class="sides">')
    short = section(box, '<div class="v short">', "</div>")
    full = section(box, '<div class="v full">', "</div>")
    # SHORT: [aaa1][ccc1] -> left, center; [rrr1, rrr2] -> right
    assert dot_groups(short) == [["left", "center"], ["right"]]
    # FULL: [aaa1] -> left; [rrr1][rrr2] [ccc1] -> center, right (always left, center, right order)
    assert dot_groups(full) == [["left"], ["center", "right"]]
    for box in (short, full):
        assert "Fact-checked against sources" in box
    # the dot legend appears once, in the hero strip, in words as well as colors
    assert html.count('<p class="legend">') == 1
    legend = visible_text(section(html, '<p class="legend">', "</p>"))
    assert "which sides' articles it comes from" in legend
    assert "Left" in legend and "Center" in legend and "Right" in legend
    assert 'title="Cited from left-leaning, center outlets"' in short
    assert '<span class="visually-hidden"> (cited from left-leaning, center outlets)</span>' in short
    assert '<span class="visually-hidden"> (cited from right-leaning outlets)</span>' in short


def test_unrated_outlet_contributes_no_dot(client):
    path, c = client
    story = make_story(1, 2, "2026-11-30T10:00:00+00:00") + [
        {"id": "rss:unrated", "outlet": "Unknown Gazette", "url": "https://example.com/u", "title": "U"}]
    build_db(path, {"s1": story})
    add_summary(path, story_key(a["id"] for a in story),
                "Only unrated. [rss:unrated] Left one. [rss:unrated][rss:s1o0]")
    s = c.get("/api/briefing").json()["stories"][0]
    assert [x["sides"] for x in s["summary"]["short"]["sentences"]] == [[], ["left"]]
    box = section(c.get("/").text, '<div class="happened">', "</div>")
    assert dot_groups(box) == [["left"]]


def test_hero_and_end_card_stats_come_from_the_page(full_story):
    _, c = full_story
    html = c.get("/").text
    s = main.page_stats(main.briefing(main.config.DB_PATH))
    # MULTI: 4 articles from 4 outlets, 1 left / 1 center / 2 right
    assert s["n_stories"] == 1 and s["n_articles"] == 4 and s["n_outlets"] == 4
    assert s["by_side"] == {"left": 1, "center": 1, "right": 2} and s["minutes"] >= 1
    hero = section(html, '<section class="hero"', "</section>")
    assert f"1 story · about {s['minutes']} min" in hero
    end = section(html, '<section class="end"', "</section>")
    assert "1 story · 4 outlets · 4 articles" in end
    assert '<span class="seg right" style="flex: 2">' in end
    assert '<div class="progress" aria-hidden="true">' in html


def test_latest_run_by_default_and_past_day_by_date(client):
    """Every run's stories are kept: the page shows the latest run, ?date= shows that day's last run,
    and the header shows the run's own date (so an old briefing never reads as today's)."""
    path, c = client
    build_db(path, {"run1-0001": MULTI})                                 # Nov 30
    build_db(path, {"run2-0002": ONE_SIDE}, run_id="20261202T180000Z")   # Dec 2: one side only
    add_summary(path, KEY_MULTI, SHORT_SUMMARY)
    assert c.get("/api/briefing").json()["stories"] == []                 # latest run (Dec 2)
    past = c.get("/api/briefing?date=2026-11-30").json()
    assert past["date"] == "2026-11-30" and past["run_id"] == RUN
    assert [s["key"] for s in past["stories"]] == [KEY_MULTI]
    html = c.get("/?date=2026-11-30").text
    assert "Monday, November 30, 2026" in html and "Today's briefing" not in html
    assert c.get("/?date=2026-11-29").status_code == 404
    assert c.get("/?date=yesterday").status_code == 400
