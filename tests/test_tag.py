"""Framing (stage 3) tests with a fake LLM client: no network, no API key."""
import json
import re
import sqlite3
from types import SimpleNamespace

import pytest

from pipeline import config, db, llm, tag
from pipeline.ingest import Article
from tests.helpers import load_fixture

FIX = load_fixture("framing_stories.json")
RATINGS = FIX["ratings"]
LONG_BODY_PAD = "word " * 1000   # makes the made-up body longer than FRAMING_BODY_CHARS


def reply(text):
    return SimpleNamespace(content=[SimpleNamespace(type="text", text=text)], stop_reason="end_turn",
                           usage=SimpleNamespace(input_tokens=1000, output_tokens=50))


def own_ids(prompt):
    """Ids listed under THIS GROUP in a framing prompt."""
    section = prompt.split("THIS GROUP's articles:")[1].split("Other outlets' coverage")[0]
    return re.findall(r"^\[([^\]]+)\]", section, flags=re.M)


def good_answer(prompt):
    return json.dumps({"framing": f"This coverage leads with the ruling [{own_ids(prompt)[0]}]."})


class FakeClient:
    """Answers each request with `answer(prompt, n)` (n = 0-based call number); records prompts."""

    def __init__(self, answer=lambda prompt, n: good_answer(prompt)):
        self.answer, self.requests = answer, []
        self.messages = self

    def create(self, **kwargs):
        self.requests.append(kwargs)
        out = self.answer(kwargs["messages"][0]["content"], len(self.requests) - 1)
        return out if isinstance(out, Exception) else reply(out)

    @property
    def prompts(self):
        return [r["messages"][0]["content"] for r in self.requests]


def no_calls(prompt, n):
    raise AssertionError("LLM must not be called")


def save_stories(path, stories: dict, run_id="run1"):
    """Store articles and a stories table like a clustering run would (ids renamed per run_id)."""
    arts = [a for members in stories.values() for a in members]
    db.save_articles([Article(source="test", published_at="2026-11-30T12:00:00+00:00", section=None,
                              **{**a, "body": a["body"] % LONG_BODY_PAD if a["body"] else None})
                      for a in arts], path)
    rows, links = [], []
    for n, (sid, members) in enumerate(stories.items(), 1):
        story_id = f"{run_id}-{n:04d}"
        rows.append({"id": story_id, "run_id": run_id, "created_at": "x", "headline": members[0]["title"],
                     "rep_article_id": members[0]["id"], "first_published": "x", "last_published": "x",
                     "n_articles": len(members), "n_outlets": 0, "n_left": 0, "n_center": 0, "n_right": 0})
        links += [{"story_id": story_id, "article_id": a["id"], "similarity_to_centroid": 1.0} for a in members]
    db.replace_stories(rows, links, path)


@pytest.fixture
def db_path(tmp_path):
    path = tmp_path / "t.db"
    db.init_db(path)
    save_stories(path, FIX["stories"])
    return path


def framings(path):
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    return {(r["story_id"], r["side"]): dict(r) for r in conn.execute("SELECT * FROM framings")}


def run(path, client, usage=None):
    return tag.run(db_path=path, usage=usage or llm.Usage(), client=client, ratings=RATINGS)


# ---------- stable key ----------

def test_story_key_is_order_independent_and_membership_sensitive():
    k = tag.story_key(["rss:b", "rss:a"])
    assert k == tag.story_key(["rss:a", "rss:b"]) and len(k) == 16
    assert k != tag.story_key(["rss:a", "rss:b", "rss:c"])
    assert k != tag.story_key(["rss:a"])


# ---------- which stories / sides ----------

def test_split_by_side_leaves_out_unrated_outlets():
    by_side = tag.split_by_side(FIX["stories"]["run1-0003"], RATINGS)
    assert list(by_side) == ["left"]


def test_only_multi_side_stories_are_framed(db_path):
    client = FakeClient()
    stats = run(db_path, client)
    # story 1 has left/center/right; story 2 is center only; story 3 has one rated side only
    assert stats["stories"] == 3 and stats["single_side_skipped"] == 2 and stats["multi_side"] == 1
    assert stats["sides_framed"] == 3 and stats["first_try"] == 3
    assert len(client.requests) == 3
    assert set(framings(db_path)) == {("run1-0001", s) for s in ("left", "center", "right")}


def test_single_side_story_makes_no_call(tmp_path):
    path = tmp_path / "t.db"
    db.init_db(path)
    save_stories(path, {"s": FIX["stories"]["run1-0002"]})
    stats = run(path, FakeClient(no_calls))
    assert stats["single_side_skipped"] == 1 and stats["sides_framed"] == 0
    assert framings(path) == {}


# ---------- prompt contents and request ----------

def test_prompt_contents(db_path):
    client = FakeClient()
    run(db_path, client)
    left = next(p for p in client.prompts if own_ids(p) == ["guardian:aaa1"])
    right = next(p for p in client.prompts if own_ids(p) == ["rss:rrr1", "rss:rrr2"])
    # own side gets the (truncated) body; other sides get headline + abstract only
    assert "BODYSTART" in left and "BODYEND" not in left
    assert "BODYSTART" not in right
    assert "[guardian:aaa1] Left Daily: Judge pauses execution" in right   # contrast, with id
    # the model is not told which lean it is describing
    for p in client.prompts:
        assert not re.search(r"\b(left-leaning|right-leaning|conservative|liberal|center)\b", p, re.I)
        assert "{side_articles}" not in p and "{feedback}" not in p
        assert '{"framing":' in p
    req = client.requests[0]
    assert req["model"] == config.MODEL_MAIN
    assert req["output_config"] == {"effort": config.FRAMING_EFFORT}
    assert req["max_tokens"] == config.FRAMING_MAX_TOKENS


def test_stored_row(db_path):
    run(db_path, FakeClient())
    row = framings(db_path)[("run1-0001", "right")]
    assert row["valid"] == 1 and row["attempts"] == 1 and row["problems"] is None
    assert json.loads(row["article_ids"]) == ["rss:rrr1", "rss:rrr2"]
    assert row["text"] == "This coverage leads with the ruling [rss:rrr1]."
    assert row["story_key"] == tag.story_key(a["id"] for a in FIX["stories"]["run1-0001"])


def test_contrast_citation_of_other_side_is_allowed(db_path):
    def answer(prompt, n):
        return json.dumps({"framing": f"It leads with the ruling, while others stress the appeal "
                                      f"[{own_ids(prompt)[0]}][rss:rrr1]."})
    stats = run(db_path, FakeClient(answer))
    assert stats["first_try"] == 3 and stats["flagged"] == 0


# ---------- cache ----------

def test_rerun_is_cached_and_costs_nothing(db_path):
    run(db_path, FakeClient())
    usage = llm.Usage()
    stats = run(db_path, FakeClient(no_calls), usage)
    assert stats["sides_cached"] == 3 and stats["sides_framed"] == 0
    assert usage.counts == {}


def test_new_clustering_run_keeps_framing_and_updates_story_id(db_path):
    run(db_path, FakeClient())
    save_stories(db_path, FIX["stories"], run_id="run2")   # same members, new story ids
    stats = run(db_path, FakeClient(no_calls))
    assert stats["sides_cached"] == 3
    assert set(framings(db_path)) == {("run2-0001", s) for s in ("left", "center", "right")}


def test_changed_membership_is_reframed(db_path):
    run(db_path, FakeClient())
    stories = {"s": FIX["stories"]["run1-0001"][:3]}   # one right article dropped -> new key
    save_stories(db_path, stories, run_id="run2")
    client = FakeClient()
    assert run(db_path, client)["sides_framed"] == 3 and len(client.requests) == 3


# ---------- regenerate, then flag ----------

def test_invalid_then_valid_after_regeneration(db_path):
    def answer(prompt, n):
        if "did not pass the citation check" in prompt:
            return good_answer(prompt)
        return json.dumps({"framing": "This coverage leads with the ruling."})   # no citation
    client = FakeClient(answer)
    stats = run(db_path, client)
    assert stats["after_regeneration"] == 3 and stats["first_try"] == 0 and stats["flagged"] == 0
    assert len(client.requests) == 6
    retry = client.prompts[1]
    assert "no citation" in retry and "This coverage leads with the ruling." in retry
    assert all(r["valid"] == 1 and r["attempts"] == 2 for r in framings(db_path).values())


def test_invalid_twice_is_stored_flagged_and_retried_next_run(db_path):
    bad = json.dumps({"framing": "It leads with the ruling [rss:not-in-story]."})
    client = FakeClient(lambda prompt, n: bad)
    stats = run(db_path, client)
    assert stats["flagged"] == 3 and stats["first_try"] == stats["after_regeneration"] == 0
    assert len(client.requests) == 6   # one regeneration each, no more
    row = framings(db_path)[("run1-0001", "left")]
    assert row["valid"] == 0 and row["attempts"] == 2
    assert "unknown id(s): rss:not-in-story" in row["problems"]
    # flagged framings are not a valid cache hit: the next run tries again
    client2 = FakeClient()
    assert run(db_path, client2)["first_try"] == 3 and len(client2.requests) == 3
    assert all(r["valid"] == 1 for r in framings(db_path).values())


def test_too_many_sentences_is_flagged(db_path):
    def answer(prompt, n):
        i = own_ids(prompt)[0]
        return json.dumps({"framing": f"One [{i}]. Two [{i}]. Three [{i}]."})
    assert run(db_path, FakeClient(answer))["flagged"] == 3


def test_no_answer_stores_nothing(db_path):
    client = FakeClient(lambda prompt, n: "not json at all")
    stats = run(db_path, client)
    assert stats["no_answer"] == 3 and stats["sides_framed"] == 0
    assert len(client.requests) == 6   # call_json's own JSON retry, no regeneration on top
    assert framings(db_path) == {}
