"""Faithfulness judge (stage 4b) tests with a fake LLM client and made-up articles: no network."""
import json
import re
import sqlite3
from types import SimpleNamespace

import pytest

from pipeline import config, db, judge, llm
from pipeline.ingest import Article
from tests.evals import judge_spot_check

ARTICLES = {
    "rss:aaa111": {"outlet": "Outlet A", "title": "City council approves new bike lanes",
                   "abstract": "The council voted 7-2 on Tuesday to add bike lanes on Main Street.",
                   "body": None},
    "guardian:bbb222": {"outlet": "Outlet B", "title": "Bike lanes coming to Main Street",
                        "abstract": "Construction will start in March, officials said.",
                        "body": "The plan costs $4 million. " + "filler " * 2000},
    "nyt:ccc333": {"outlet": "Outlet C", "title": "Shop owners worry about parking",
                   "abstract": "Some Main Street shop owners say the lanes will remove parking.",
                   "body": None},
}

SUMMARY = ("The city council voted 7-2 to add bike lanes on Main Street [rss:aaa111]. "
           "Construction starts in March [guardian:bbb222]. "
           "Some shop owners say the lanes will remove parking [nyt:ccc333].")


def reply(text):
    return SimpleNamespace(content=[SimpleNamespace(type="text", text=text)], stop_reason="end_turn",
                           usage=SimpleNamespace(input_tokens=1000, output_tokens=100))


class FakeClient:
    """Answers with `answer(prompt, n)`; records the prompts it was sent."""

    def __init__(self, answer):
        self.answer, self.requests = answer, []
        self.messages = self

    def create(self, **kwargs):
        self.requests.append(kwargs)
        return reply(self.answer(kwargs["messages"][0]["content"], len(self.requests) - 1))

    @property
    def prompts(self):
        return [r["messages"][0]["content"] for r in self.requests]


def n_claims_in(prompt):
    return len(re.findall(r"^Claim \d+:", prompt, flags=re.M))


def verdicts(*vs):
    """An answer function that returns the given verdicts for claims 1..n."""
    return lambda prompt, n: json.dumps({"claims": [
        {"index": i, "verdict": v, "reason": f"reason {i}"} for i, v in enumerate(vs, 1)]})


def all_supported(prompt, n):
    return verdicts(*["supported"] * n_claims_in(prompt))(prompt, n)


def no_calls(prompt, n):
    raise AssertionError("LLM must not be called")


def run(text, client, articles=ARTICLES):
    return judge.judge_summary(text, articles, llm.Usage(), client=client)


# ---------- verdicts and score ----------

def test_all_supported_passes():
    client = FakeClient(all_supported)
    r = run(SUMMARY, client)
    assert len(client.requests) == 1                      # one call per summary
    assert r.n_claims == 3 and r.n_supported == 3 and r.score == 1.0 and r.passed
    assert [c.cited_ids for c in r.claims] == [["rss:aaa111"], ["guardian:bbb222"], ["nyt:ccc333"]]
    assert r.claims[0].sentence.endswith("[rss:aaa111].")


def test_one_unsupported_fails():
    r = run(SUMMARY, FakeClient(verdicts("supported", "not_supported", "supported")))
    assert r.n_supported == 2 and r.score == pytest.approx(2 / 3) and not r.passed
    assert r.claims[1].verdict == "not_supported" and r.claims[1].reason == "reason 2"


def test_partial_does_not_count_as_supported():
    r = run(SUMMARY, FakeClient(verdicts("supported", "partially_supported", "partially_supported")))
    assert r.n_supported == 1 and r.score == pytest.approx(1 / 3) and not r.passed


def test_pass_rule_comes_from_config(monkeypatch):
    monkeypatch.setattr(config, "JUDGE_PASS_MIN_SCORE", 0.5)
    r = run(SUMMARY, FakeClient(verdicts("supported", "supported", "not_supported")))
    assert r.passed


def test_empty_summary_does_not_pass_and_makes_no_call():
    r = run("", FakeClient(no_calls))
    assert r.n_claims == 0 and r.score == 0.0 and not r.passed


# ---------- automatic verdicts without an LLM call ----------

def test_uncited_sentence_auto_fails_without_llm_call():
    r = run("The council voted on Tuesday.", FakeClient(no_calls))
    assert r.n_claims == 1 and r.claims[0].verdict == "not_supported" and not r.passed
    assert "No citation" in r.claims[0].reason and r.claims[0].cited_ids == []


def test_uncited_sentence_is_not_sent_to_the_judge():
    text = SUMMARY + " Critics call the plan a disaster."
    client = FakeClient(all_supported)
    r = run(text, client)
    assert n_claims_in(client.prompts[0]) == 3 and "disaster" not in client.prompts[0]
    assert r.n_claims == 4 and r.n_supported == 3 and r.claims[3].verdict == "not_supported"


def test_cited_id_not_in_articles_auto_fails():
    r = run("The mayor resigned [rss:zzz999].", FakeClient(no_calls))
    assert r.claims[0].verdict == "not_supported" and "rss:zzz999" in r.claims[0].reason
    assert r.claims[0].cited_ids == ["rss:zzz999"]


def test_unknown_id_next_to_valid_one_caps_at_partial():
    client = FakeClient(verdicts("supported"))
    r = run("The council voted 7-2 [rss:aaa111][rss:zzz999].", client)
    assert "[rss:zzz999]" not in client.prompts[0]                  # only known articles shown
    assert r.claims[0].verdict == "partially_supported" and "rss:zzz999" in r.claims[0].reason
    assert not r.passed


# ---------- the prompt: only cited sources, truncated ----------

def test_prompt_has_only_cited_articles_and_truncated_body():
    client = FakeClient(all_supported)
    run("Construction starts in March [guardian:bbb222]. Owners worry [nyt:ccc333, rss:aaa111].",
        client)
    p = client.prompts[0]
    assert "Cites: [guardian:bbb222]" in p and "Cites: [nyt:ccc333], [rss:aaa111]" in p
    assert "$4 million" in p and p.count("filler") < 2000
    body_part = p.split("Article text (first part): ")[1].split("\n")[0]
    assert len(body_part) <= config.JUDGE_BODY_CHARS + 4


def test_uncited_articles_are_not_in_prompt():
    client = FakeClient(all_supported)
    run("Construction starts in March [guardian:bbb222].", client)
    assert "rss:aaa111" not in client.prompts[0] and "nyt:ccc333" not in client.prompts[0]


def test_uses_main_model_and_logs_usage():
    usage, client = llm.Usage(), FakeClient(all_supported)
    judge.judge_summary(SUMMARY, ARTICLES, usage, client=client)
    assert client.requests[0]["model"] == config.MODEL_MAIN
    assert usage.counts[("judge", config.MODEL_MAIN)]["calls"] == 1


# ---------- no valid answer -> None ----------

def test_invalid_json_twice_returns_none():
    client = FakeClient(lambda p, n: "not json")
    assert run(SUMMARY, client) is None and len(client.requests) == 2   # call_json retried once


def test_invalid_then_valid_json_is_used():
    client = FakeClient(lambda p, n: "oops" if n == 0 else all_supported(p, n))
    assert run(SUMMARY, client).passed


def test_bad_verdict_label_returns_none():
    assert run(SUMMARY, FakeClient(verdicts("supported", "true", "supported"))) is None


def test_missing_claim_verdict_returns_none():
    assert run(SUMMARY, FakeClient(verdicts("supported", "supported"))) is None


# ---------- storage and spot-check export ----------

def test_save_and_replace_judgments(tmp_path):
    path = tmp_path / "t.db"
    db.init_db(path)
    r = run(SUMMARY, FakeClient(verdicts("supported", "not_supported", "supported")))
    judge.save(r, "key1", attempt=1, db_path=path)
    judge.save(r, "key1", attempt=1, db_path=path)       # re-judging replaces, no duplicates
    judge.save(r, "key1", attempt=2, db_path=path)
    rows = sqlite3.connect(path).execute(
        "SELECT attempt, claim_index, verdict, cited_ids FROM judgments ORDER BY attempt, claim_index"
    ).fetchall()
    assert len(rows) == 6
    assert rows[1] == (1, 2, "not_supported", '["guardian:bbb222"]')


def test_spot_check_export(tmp_path):
    path = tmp_path / "t.db"
    db.init_db(path)
    db.save_articles([Article(id=i, source="test", outlet=a["outlet"], url=f"https://x/{i}",
                              title=a["title"], abstract=a["abstract"], body=a["body"],
                              published_at="2026-11-30T12:00:00+00:00", section=None)
                      for i, a in ARTICLES.items()], path)
    judge.save(run(SUMMARY, FakeClient(all_supported)), "key1", attempt=1, db_path=path)
    out = tmp_path / "spot_checks.md"
    assert judge_spot_check.export(n=2, seed=0, db_path=path, out=out) == 2
    text = out.read_text()
    assert text.count(judge_spot_check.BLANK) == 2 and "**Judge verdict:** supported" in text
    out.write_text(text.replace(judge_spot_check.BLANK, "**Human verdict:** supported", 1))
    with pytest.raises(SystemExit):                       # never overwrite human labels
        judge_spot_check.export(n=2, seed=0, db_path=path, out=out)
