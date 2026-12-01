"""Synthesis (stage 4a) tests: short + full summaries and the topic label. Writer and judge are
fake clients: no network, no key. Reuses the made-up stories of the framing tests."""
import json
import random
import re
import sqlite3

import pytest

from pipeline import config, db, llm, synthesize, tag
from tests.fakes import FakeClient, judge_with, no_calls
from tests.helpers import load_fixture
from tests.test_tag import save_stories

FIX = load_fixture("framing_stories.json")
RATINGS = FIX["ratings"]
STORY = FIX["stories"]["run1-0001"]          # left + center + right
KEY = tag.story_key(a["id"] for a in STORY)

GOOD = ("A federal judge paused the planned execution [guardian:aaa1]. "
        "The delay lasts six months [rss:ccc1]. "
        "The administration filed an appeal [rss:rrr1].")
GOOD_SHORT = "A federal judge paused the planned execution for six months [guardian:aaa1][rss:ccc1]."
UNCITED = ("A federal judge paused the planned execution. "
           "The delay lasts six months [rss:ccc1].")


def is_short(prompt):
    return "SHORT" in prompt


def writer(full=(GOOD,), short=(GOOD_SHORT,), topic="Crime & Justice"):
    """Writer that answers the n-th full (or short) request with full[n] (or short[n]); last repeats."""
    seen = {"short": 0, "full": 0}

    def answer(prompt, n):
        length = "short" if is_short(prompt) else "full"
        texts = short if length == "short" else full
        text = texts[min(seen[length], len(texts) - 1)]
        seen[length] += 1
        if text is None:
            return "not json"
        out = {"summary": text}
        if length == "short":
            out["topic"] = topic
        return json.dumps(out)
    return FakeClient(answer)


@pytest.fixture
def db_path(tmp_path):
    path = tmp_path / "t.db"
    db.init_db(path)
    save_stories(path, FIX["stories"])
    return path


def run(path, client, judge_client=None, usage=None):
    return synthesize.run(db_path=path, usage=usage or llm.Usage(), client=client,
                          judge_client=judge_client or judge_with("supported"), ratings=RATINGS)


def rows(path, table):
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in conn.execute(f"SELECT * FROM {table}")]
    finally:
        conn.close()


def summaries(path):
    return {r["length"]: r for r in rows(path, "summaries")}


# ---------- which stories ----------

def test_single_side_stories_are_skipped(db_path):
    w, j = writer(), judge_with("supported")
    stats = run(db_path, w, j)
    # story 1 has three sides; story 2 is center only; story 3 has one rated side + one unrated
    assert stats["stories"] == 3 and stats["single_side_skipped"] == 2 and stats["multi_side"] == 1
    assert len(w.requests) == 2 and len(j.requests) == 2       # one short + one full, both judged
    assert {(r["story_key"], r["length"]) for r in rows(db_path, "summaries")} == {(KEY, "short"), (KEY, "full")}


def test_single_side_only_db_makes_no_call(tmp_path):
    path = tmp_path / "t.db"
    db.init_db(path)
    save_stories(path, {"s": FIX["stories"]["run1-0002"]})
    stats = run(path, FakeClient(no_calls), FakeClient(no_calls))
    assert stats["single_side_skipped"] == 1 and stats["short"]["items"] == stats["full"]["items"] == 0
    assert rows(path, "summaries") == [] and rows(path, "story_topics") == []


# ---------- pass first try ----------

def test_pass_first_try_both_lengths(db_path):
    usage = llm.Usage()
    stats = run(db_path, writer(), judge_with("supported"), usage)
    assert stats["full"]["first_try"] == 1 and stats["short"]["first_try"] == 1
    assert stats["full"]["claims_final"] == {"supported": 3, "partially_supported": 0, "not_supported": 0}
    assert stats["short"]["claims_final"]["supported"] == 1
    s = summaries(db_path)
    assert s["full"]["text"] == GOOD and s["short"]["text"] == GOOD_SHORT
    for row in s.values():
        assert row["valid"] == 1 and row["attempts"] == 1 and row["judge_score"] == 1.0
        assert row["story_id"] == "run1-0001" and row["problems"] is None
        assert row["model"] == config.MODEL_MAIN
        assert json.loads(row["article_ids"]) == [a["id"] for a in STORY]
    js = rows(db_path, "judgments")
    assert {(r["kind"], r["side"], r["length"]) for r in js} == {("summary", None, "short"),
                                                                 ("summary", None, "full")}
    assert {step for step, _ in usage.counts} == {"synthesize", "synthesize_short",
                                                  "judge:summary_short", "judge:summary_full"}


def test_prompt_contents_and_request(db_path):
    w = writer()
    run(db_path, w)
    short = next(p for p in w.prompts if is_short(p))
    full = next(p for p in w.prompts if not is_short(p))
    for p in (short, full):
        for a in STORY:
            assert f"[{a['id']}] {a['outlet']}: {a['title']}" in p
        assert "BODYSTART" in p and "BODYEND" not in p     # Guardian body, truncated
        assert "{articles}" not in p and "{feedback}" not in p and '{"summary":' in p
        assert "did not pass" not in p
        assert not re.search(r"\b(left-leaning|right-leaning|conservative|liberal)\b", p, re.I)
    # the short prompt lists every allowed topic and asks for one
    assert "{topics}" not in short and '"topic":' in short
    assert all(f"- {t}" in short for t in config.TOPICS)
    assert '"topic"' not in full
    req = w.requests[0]
    assert req["model"] == config.MODEL_MAIN
    assert req["output_config"] == {"effort": config.SYNTH_EFFORT}
    assert req["max_tokens"] == config.SYNTH_MAX_TOKENS


def test_articles_keep_the_given_order():
    """The prompt lists articles exactly in the order passed (needed for the order-neutrality eval)."""
    shuffled = STORY[:]
    random.Random(1).shuffle(shuffled)
    for length in ("short", "full"):
        text = synthesize.prompt_variables(shuffled, length)["articles"]
        positions = [text.index(f"[{a['id']}]") for a in shuffled]
        assert positions == sorted(positions)


# ---------- topic ----------

def test_topic_is_stored_and_in_allowed_list(db_path):
    stats = run(db_path, writer(topic="World"))
    [row] = rows(db_path, "story_topics")
    assert row == {"story_key": KEY, "story_id": "run1-0001", "topic": "World"}
    assert row["topic"] in config.TOPICS and stats["topics"] == {"World": 1}


def test_topic_outside_list_is_invalid_answer():
    assert synthesize.ShortSummary.model_validate({"summary": "x", "topic": "Science & Health"})
    with pytest.raises(ValueError):
        synthesize.ShortSummary.model_validate({"summary": "x", "topic": "Weather"})


def test_bad_topic_means_no_short_summary_and_no_topic(db_path):
    stats = run(db_path, writer(topic="Gossip"))
    assert stats["short"]["no_answer"] == 1 and stats["full"]["first_try"] == 1
    assert set(summaries(db_path)) == {"full"} and rows(db_path, "story_topics") == []


def test_topic_is_not_judged(db_path):
    j = judge_with("supported")
    run(db_path, writer(topic="Crime & Justice"), j)
    assert all("Crime & Justice" not in p for p in j.prompts)


# ---------- short limits ----------

def test_short_too_many_sentences_regenerates(db_path):
    three = "One thing [rss:ccc1]. Two things [rss:ccc1]. Three things [rss:rrr1]."
    w = writer(short=(three, GOOD_SHORT))
    stats = run(db_path, w)
    assert stats["short"]["after_regeneration"] == 1
    retry = [p for p in w.prompts if is_short(p)][1]
    assert "3 sentences, at most 2 allowed" in retry


def test_short_too_long_twice_is_flagged(db_path):
    long = " ".join(["word"] * (config.SHORT_SUMMARY_MAX_WORDS + 1)) + " [rss:ccc1]."
    stats = run(db_path, writer(short=(long,)))
    assert stats["short"]["flagged"] == 1 and stats["full"]["first_try"] == 1
    row = summaries(db_path)["short"]
    assert row["valid"] == 0 and row["attempts"] == 2 and "41 words, at most 40" in row["problems"]


# ---------- banned phrases ----------

def test_banned_phrase_regenerates_then_flags(db_path):
    meta = "The headlines say a federal judge paused the execution [guardian:aaa1]."
    w = writer(full=(meta,), short=(meta,))
    stats = run(db_path, w)
    assert stats["short"]["flagged"] == 1 and stats["full"]["flagged"] == 1
    assert len(w.requests) == 4
    assert 'banned word/phrase "headlines"' in w.prompts[1]
    assert all(r["valid"] == 0 for r in summaries(db_path).values())


def test_banned_phrase_then_clean_passes(db_path):
    meta = "Only short descriptions are available; a judge paused the execution [guardian:aaa1]."
    stats = run(db_path, writer(full=(meta, GOOD), short=(meta, GOOD_SHORT)))
    assert stats["short"]["after_regeneration"] == 1 and stats["full"]["after_regeneration"] == 1
    assert {r["text"] for r in summaries(db_path).values()} == {GOOD, GOOD_SHORT}


# ---------- regenerate once ----------

def test_citation_fail_then_pass_after_regeneration(db_path):
    w = writer(full=(UNCITED, GOOD))
    stats = run(db_path, w)
    assert stats["full"]["after_regeneration"] == 1 and stats["full"]["flagged"] == 0
    retry = [p for p in w.prompts if not is_short(p)][1]
    assert "did not pass the checks" in retry and "no citation" in retry
    assert "A federal judge paused the planned execution." in retry
    row = summaries(db_path)["full"]
    assert row["valid"] == 1 and row["attempts"] == 2 and row["text"] == GOOD
    full_attempts = {r["attempt"] for r in rows(db_path, "judgments") if r["length"] == "full"}
    assert full_attempts == {1, 2}
    assert stats["full"]["claims_all"]["not_supported"] == 1
    assert stats["full"]["claims_final"] == {"supported": 3, "partially_supported": 0, "not_supported": 0}


def test_unknown_id_fails_citation_check(db_path):
    bad = "A federal judge paused the planned execution [rss:not-in-story]."
    w = writer(full=(bad, GOOD))
    stats = run(db_path, w)
    assert stats["full"]["after_regeneration"] == 1
    assert any("unknown id(s): rss:not-in-story" in p for p in w.prompts)


def test_judge_fail_twice_is_flagged(db_path):
    w, j = writer(), judge_with("not_supported")
    stats = run(db_path, w, j)
    assert stats["full"]["flagged"] == 1 and stats["short"]["flagged"] == 1
    assert len(w.requests) == 4 and len(j.requests) == 4   # one regeneration each, no more
    retry = [p for p in w.prompts if not is_short(p)][1]
    assert "judged not_supported: reason 1" in retry and "[guardian:aaa1]" in retry
    row = summaries(db_path)["full"]
    assert row["valid"] == 0 and row["attempts"] == 2
    assert row["judge_score"] == 0.0 and row["n_claims"] == 3 and row["n_supported"] == 0
    assert "judged not_supported" in row["problems"]
    assert stats["full"]["claims_all"]["not_supported"] == 6
    assert stats["full"]["claims_final"]["not_supported"] == 3


def test_partial_verdict_fails_too(db_path):
    # judge calls in order: short #1, short #2, full #1, full #2
    j = judge_with("partially_supported", "supported", "partially_supported", "supported")
    stats = run(db_path, writer(), j)
    assert stats["short"]["after_regeneration"] == 1 and stats["full"]["after_regeneration"] == 1
    assert stats["full"]["claims_all"] == {"supported": 3, "partially_supported": 3, "not_supported": 0}


def test_flagged_summary_is_retried_next_run_and_stale_judgments_removed(db_path):
    run(db_path, writer(), judge_with("not_supported"))
    stats = run(db_path, writer(), judge_with("supported"))
    assert stats["full"]["first_try"] == 1 and stats["full"]["cached"] == 0
    assert all(r["valid"] == 1 and r["attempts"] == 1 for r in summaries(db_path).values())
    assert {r["attempt"] for r in rows(db_path, "judgments")} == {1}   # old attempt 2 is gone
    assert all(r["verdict"] == "supported" for r in rows(db_path, "judgments"))


# ---------- judge returns None ----------

def test_judge_none_is_never_passed(db_path):
    w, j = writer(), judge_with(None)   # invalid JSON every time -> judge_summary is None
    stats = run(db_path, w, j)
    assert stats["full"]["flagged"] == 1 and stats["full"]["not_judged"] == 2
    assert any("could not be completed" in p for p in w.prompts)
    row = summaries(db_path)["full"]
    assert row["valid"] == 0 and row["judge_score"] is None and row["n_claims"] is None
    assert rows(db_path, "judgments") == []
    assert sum(stats["full"]["claims_all"].values()) == 0


# ---------- no answer ----------

def test_no_answer_stores_nothing(db_path):
    w = FakeClient(lambda prompt, n: "not json")
    stats = run(db_path, w, FakeClient(no_calls))
    assert stats["full"]["no_answer"] == 1 and stats["short"]["no_answer"] == 1
    assert rows(db_path, "summaries") == []


def test_no_answer_on_regeneration_keeps_flagged_first_attempt(db_path):
    stats = run(db_path, writer(full=(UNCITED, None)))
    assert stats["full"]["flagged"] == 1
    row = summaries(db_path)["full"]
    assert row["valid"] == 0 and row["attempts"] == 1 and row["text"] == UNCITED


# ---------- cache ----------

def test_cache_skips_valid_summaries(db_path):
    run(db_path, writer())
    usage = llm.Usage()
    stats = run(db_path, FakeClient(no_calls), FakeClient(no_calls), usage)
    assert stats["full"]["cached"] == 1 and stats["short"]["cached"] == 1 and usage.counts == {}
    assert stats["topics"] == {"Crime & Justice": 1}


def test_new_clustering_run_keeps_summary_and_updates_story_id(db_path):
    run(db_path, writer())
    save_stories(db_path, FIX["stories"], run_id="run2")   # same members, new story ids
    stats = run(db_path, FakeClient(no_calls), FakeClient(no_calls))
    assert stats["full"]["cached"] == 1
    assert {r["story_id"] for r in rows(db_path, "summaries")} == {"run2-0001"}
    assert [r["story_id"] for r in rows(db_path, "story_topics")] == ["run2-0001"]


def test_changed_membership_is_resummarized(db_path):
    run(db_path, writer())
    save_stories(db_path, {"s": STORY[:3]}, run_id="run2")   # one article dropped -> new key
    w = writer()
    stats = run(db_path, w)
    assert stats["full"]["first_try"] == 1 and len(w.requests) == 2
    assert len(rows(db_path, "summaries")) == 4


def test_summary_output_mentions_both_percentages(db_path):
    out = synthesize.summary(run(db_path, writer(full=(UNCITED, GOOD))))
    assert "full summary: 1 written (0 valid first try, 1 valid after regeneration" in out
    assert "final stored attempts): 3 total, 3 supported" in out and "100.0% supported" in out
    assert "all attempts): 5 total, 4 supported" in out and "80.0% supported" in out
    assert "topics: Crime & Justice 1" in out
