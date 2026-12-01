"""Synthesis (stage 4a) tests. Both the writer and the judge are fake clients: no network, no key.
Reuses the made-up stories of the framing tests (tests/fixtures/framing_stories.json)."""
import json
import random
import re
import sqlite3
from types import SimpleNamespace

import pytest

from pipeline import config, db, llm, synthesize, tag
from tests.helpers import load_fixture
from tests.test_tag import save_stories

FIX = load_fixture("framing_stories.json")
RATINGS = FIX["ratings"]
STORY = FIX["stories"]["run1-0001"]          # left + center + right
KEY = tag.story_key(a["id"] for a in STORY)

GOOD = ("A federal judge paused the planned execution [guardian:aaa1]. "
        "The delay lasts six months [rss:ccc1]. "
        "The administration filed an appeal [rss:rrr1].")
UNCITED = ("A federal judge paused the planned execution. "
           "The delay lasts six months [rss:ccc1].")


def reply(text):
    return SimpleNamespace(content=[SimpleNamespace(type="text", text=text)], stop_reason="end_turn",
                           usage=SimpleNamespace(input_tokens=1000, output_tokens=100))


class FakeClient:
    """Answers each request with `answer(prompt, n)` (n = 0-based call number); records prompts."""

    def __init__(self, answer):
        self.answer, self.requests = answer, []
        self.messages = self

    def create(self, **kwargs):
        self.requests.append(kwargs)
        return reply(self.answer(kwargs["messages"][0]["content"], len(self.requests) - 1))

    @property
    def prompts(self):
        return [r["messages"][0]["content"] for r in self.requests]


def writer(*texts):
    """Writer that returns texts[n] on call n (the last one repeats)."""
    return FakeClient(lambda prompt, n: json.dumps({"summary": texts[min(n, len(texts) - 1)]}))


def n_claims_in(prompt):
    return len(re.findall(r"^Claim \d+:", prompt, flags=re.M))


def judge_with(*verdict_per_call):
    """Judge that gives every claim verdict_per_call[n] on call n (last repeats). None -> bad JSON."""
    def answer(prompt, n):
        v = verdict_per_call[min(n, len(verdict_per_call) - 1)]
        if v is None:
            return "not json"
        return json.dumps({"claims": [{"index": i, "verdict": v, "reason": f"reason {i}"}
                                      for i in range(1, n_claims_in(prompt) + 1)]})
    return FakeClient(answer)


def no_calls(prompt, n):
    raise AssertionError("LLM must not be called")


@pytest.fixture
def db_path(tmp_path):
    path = tmp_path / "t.db"
    db.init_db(path)
    save_stories(path, FIX["stories"])
    return path


def run(path, client, judge_client, usage=None):
    return synthesize.run(db_path=path, usage=usage or llm.Usage(), client=client,
                          judge_client=judge_client, ratings=RATINGS)


def rows(path, table):
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in conn.execute(f"SELECT * FROM {table}")]
    finally:
        conn.close()


# ---------- which stories ----------

def test_single_side_stories_are_skipped(db_path):
    w, j = writer(GOOD), judge_with("supported")
    stats = run(db_path, w, j)
    # story 1 has three sides; story 2 is center only; story 3 has one rated side + one unrated
    assert stats["stories"] == 3 and stats["single_side_skipped"] == 2 and stats["multi_side"] == 1
    assert len(w.requests) == 1 and len(j.requests) == 1
    assert [r["story_key"] for r in rows(db_path, "summaries")] == [KEY]


def test_single_side_only_db_makes_no_call(tmp_path):
    path = tmp_path / "t.db"
    db.init_db(path)
    save_stories(path, {"s": FIX["stories"]["run1-0002"]})
    stats = run(path, FakeClient(no_calls), FakeClient(no_calls))
    assert stats["single_side_skipped"] == 1 and stats["summarized"] == 0
    assert rows(path, "summaries") == []


# ---------- pass first try ----------

def test_pass_first_try(db_path):
    w, j = writer(GOOD), judge_with("supported")
    usage = llm.Usage()
    stats = run(db_path, w, j, usage)
    assert stats["first_try"] == 1 and stats["flagged"] == 0 and stats["after_regeneration"] == 0
    assert stats["claims_final"] == {"supported": 3, "partially_supported": 0, "not_supported": 0}
    assert stats["claims_all"] == stats["claims_final"]
    [row] = rows(db_path, "summaries")
    assert row["text"] == GOOD and row["valid"] == 1 and row["attempts"] == 1
    assert row["judge_score"] == 1.0 and row["n_claims"] == 3 and row["n_supported"] == 3
    assert row["story_id"] == "run1-0001" and row["problems"] is None
    assert row["model"] == config.MODEL_MAIN
    assert json.loads(row["article_ids"]) == [a["id"] for a in STORY]
    js = rows(db_path, "judgments")
    assert len(js) == 3 and {(r["story_key"], r["attempt"]) for r in js} == {(KEY, 1)}
    # writer and judge are separate steps in the usage log
    assert {step for step, _ in usage.counts} == {"synthesize", "judge"}


def test_prompt_contents_and_request(db_path):
    w = writer(GOOD)
    run(db_path, w, judge_with("supported"))
    p = w.prompts[0]
    for a in STORY:
        assert f"[{a['id']}] {a['outlet']}: {a['title']}" in p
    assert "BODYSTART" in p and "BODYEND" not in p     # Guardian body, truncated
    assert "{articles}" not in p and "{feedback}" not in p and '{"summary":' in p
    assert "did not pass" not in p
    # no lean labels in the prompt
    assert not re.search(r"\b(left-leaning|right-leaning|conservative|liberal)\b", p, re.I)
    req = w.requests[0]
    assert req["model"] == config.MODEL_MAIN
    assert req["output_config"] == {"effort": config.SYNTH_EFFORT}
    assert req["max_tokens"] == config.SYNTH_MAX_TOKENS


def test_articles_keep_the_given_order():
    """The prompt lists articles exactly in the order passed (needed for the order-neutrality eval)."""
    shuffled = STORY[:]
    random.Random(1).shuffle(shuffled)
    text = synthesize.prompt_variables(shuffled)["articles"]
    positions = [text.index(f"[{a['id']}]") for a in shuffled]
    assert positions == sorted(positions)


# ---------- regenerate once ----------

def test_citation_fail_then_pass_after_regeneration(db_path):
    w, j = writer(UNCITED, GOOD), judge_with("supported")
    stats = run(db_path, w, j)
    assert stats["after_regeneration"] == 1 and stats["first_try"] == 0 and stats["flagged"] == 0
    assert len(w.requests) == 2
    retry = w.prompts[1]
    assert "did not pass the checks" in retry and "no citation" in retry
    assert "A federal judge paused the planned execution." in retry
    [row] = rows(db_path, "summaries")
    assert row["valid"] == 1 and row["attempts"] == 2 and row["text"] == GOOD
    # both attempts' verdicts are kept; the uncited sentence was auto-failed by the judge
    attempts = {r["attempt"] for r in rows(db_path, "judgments")}
    assert attempts == {1, 2}
    assert stats["claims_all"]["not_supported"] == 1
    assert stats["claims_final"] == {"supported": 3, "partially_supported": 0, "not_supported": 0}


def test_unknown_id_fails_citation_check(db_path):
    bad = "A federal judge paused the planned execution [rss:not-in-story]."
    w = writer(bad, GOOD)
    stats = run(db_path, w, judge_with("supported"))
    assert stats["after_regeneration"] == 1
    assert "unknown id(s): rss:not-in-story" in w.prompts[1]


def test_judge_fail_twice_is_flagged(db_path):
    w, j = writer(GOOD), judge_with("not_supported")
    stats = run(db_path, w, j)
    assert stats["flagged"] == 1 and stats["first_try"] == stats["after_regeneration"] == 0
    assert len(w.requests) == 2 and len(j.requests) == 2   # one regeneration, no more
    retry = w.prompts[1]
    assert "judged not_supported: reason 1" in retry and "[guardian:aaa1]" in retry
    [row] = rows(db_path, "summaries")
    assert row["valid"] == 0 and row["attempts"] == 2
    assert row["judge_score"] == 0.0 and row["n_claims"] == 3 and row["n_supported"] == 0
    assert "judged not_supported" in row["problems"]
    assert stats["claims_all"]["not_supported"] == 6 and stats["claims_final"]["not_supported"] == 3


def test_partial_verdict_fails_too(db_path):
    stats = run(db_path, writer(GOOD), judge_with("partially_supported", "supported"))
    assert stats["after_regeneration"] == 1
    assert stats["claims_all"] == {"supported": 3, "partially_supported": 3, "not_supported": 0}


def test_flagged_summary_is_retried_next_run_and_stale_judgments_removed(db_path):
    run(db_path, writer(GOOD), judge_with("not_supported"))
    stats = run(db_path, writer(GOOD), judge_with("supported"))
    assert stats["first_try"] == 1 and stats["cached"] == 0
    [row] = rows(db_path, "summaries")
    assert row["valid"] == 1 and row["attempts"] == 1
    assert {r["attempt"] for r in rows(db_path, "judgments")} == {1}   # old attempt 2 is gone
    assert all(r["verdict"] == "supported" for r in rows(db_path, "judgments"))


# ---------- judge returns None ----------

def test_judge_none_is_never_passed(db_path):
    w, j = writer(GOOD), judge_with(None)   # invalid JSON every time -> judge_summary is None
    stats = run(db_path, w, j)
    assert stats["flagged"] == 1 and stats["first_try"] == 0 and stats["not_judged"] == 2
    assert len(w.requests) == 2
    assert "could not be completed" in w.prompts[1]
    [row] = rows(db_path, "summaries")
    assert row["valid"] == 0 and row["judge_score"] is None and row["n_claims"] is None
    assert rows(db_path, "judgments") == []
    assert sum(stats["claims_all"].values()) == 0


def test_judge_none_then_pass(db_path):
    # judge call 1: invalid JSON twice (call_json's own retry) -> None; call 3 onward: supported
    j = judge_with(None, None, "supported")
    stats = run(db_path, writer(GOOD), j)
    assert stats["after_regeneration"] == 1 and stats["not_judged"] == 1
    [row] = rows(db_path, "summaries")
    assert row["valid"] == 1 and row["attempts"] == 2 and row["judge_score"] == 1.0


# ---------- no answer ----------

def test_no_answer_stores_nothing(db_path):
    w = FakeClient(lambda prompt, n: "not json")
    stats = run(db_path, w, FakeClient(no_calls))
    assert stats["no_answer"] == 1 and stats["summarized"] == 0
    assert rows(db_path, "summaries") == []


def test_no_answer_on_regeneration_keeps_flagged_first_attempt(db_path):
    w = FakeClient(lambda prompt, n: json.dumps({"summary": UNCITED}) if n == 0 else "not json")
    stats = run(db_path, w, judge_with("supported"))
    assert stats["flagged"] == 1
    [row] = rows(db_path, "summaries")
    assert row["valid"] == 0 and row["attempts"] == 1 and row["text"] == UNCITED


# ---------- cache ----------

def test_cache_skips_valid_summary(db_path):
    run(db_path, writer(GOOD), judge_with("supported"))
    usage = llm.Usage()
    stats = run(db_path, FakeClient(no_calls), FakeClient(no_calls), usage)
    assert stats["cached"] == 1 and stats["summarized"] == 0 and usage.counts == {}


def test_new_clustering_run_keeps_summary_and_updates_story_id(db_path):
    run(db_path, writer(GOOD), judge_with("supported"))
    save_stories(db_path, FIX["stories"], run_id="run2")   # same members, new story ids
    stats = run(db_path, FakeClient(no_calls), FakeClient(no_calls))
    assert stats["cached"] == 1
    assert [r["story_id"] for r in rows(db_path, "summaries")] == ["run2-0001"]


def test_changed_membership_is_resummarized(db_path):
    run(db_path, writer(GOOD), judge_with("supported"))
    save_stories(db_path, {"s": STORY[:3]}, run_id="run2")   # one article dropped -> new key
    w = writer(GOOD)
    stats = run(db_path, w, judge_with("supported"))
    assert stats["first_try"] == 1 and len(w.requests) == 1
    assert len(rows(db_path, "summaries")) == 2


def test_summary_output_mentions_both_percentages(db_path):
    stats = run(db_path, writer(UNCITED, GOOD), judge_with("supported"))
    out = synthesize.summary(stats)
    assert "final stored attempt per story): 3 total, 3 supported" in out and "100.0% supported" in out
    assert "all attempts): 5 total, 4 supported" in out and "80.0% supported" in out
