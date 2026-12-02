"""Framing (stage 3) tests with fake LLM clients (writer and judge): no network, no API key."""
import json
import re
import sqlite3

import pytest

from pipeline import config, db, llm, tag
from pipeline.ingest import Article
from tests.fakes import FakeClient, judge_with, no_calls
from tests.helpers import load_fixture

FIX = load_fixture("framing_stories.json")
RATINGS = FIX["ratings"]
LONG_BODY_PAD = "word " * 1000   # makes the made-up body longer than FRAMING_BODY_CHARS
STORY = FIX["stories"]["run1-0001"]
KEY = tag.story_key(a["id"] for a in STORY)
SIDES = ("left", "center", "right")


def is_short(prompt):
    return "EXACTLY ONE sentence" in prompt


def own_ids(prompt):
    """Ids of the outlets being described in a framing prompt (short or full)."""
    section = prompt.split("The outlets' articles:")[1].split("Answer with JSON")[0]
    return re.findall(r"^\[([^\]]+)\]", section, flags=re.M)


def good_answer(prompt):
    return json.dumps({"framing": f"Outlet coverage leads with the ruling [{own_ids(prompt)[0]}]."})


def writer(answer=lambda prompt, n: good_answer(prompt)):
    return FakeClient(answer)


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
    db.save_stories(run_id, rows, links, path)


@pytest.fixture
def db_path(tmp_path):
    path = tmp_path / "t.db"
    db.init_db(path)
    save_stories(path, FIX["stories"])
    return path


def framings(path):
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    return {(r["story_id"], r["side"], r["length"]): dict(r) for r in conn.execute("SELECT * FROM framings")}


def judgments(path):
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    return [dict(r) for r in conn.execute("SELECT * FROM judgments")]


def run(path, client, judge_client=None, usage=None):
    return tag.run(db_path=path, usage=usage or llm.Usage(), client=client,
                   judge_client=judge_client or judge_with("supported"), ratings=RATINGS)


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


def test_only_multi_side_stories_are_framed_in_both_lengths(db_path):
    w, j = writer(), judge_with("supported")
    usage = llm.Usage()
    stats = run(db_path, w, j, usage)
    # story 1 has left/center/right; story 2 is center only; story 3 has one rated side only
    assert stats["stories"] == 3 and stats["single_side_skipped"] == 2 and stats["multi_side"] == 1
    for length in ("short", "full"):
        assert stats[length]["items"] == 3 and stats[length]["first_try"] == 3
    assert len(w.requests) == 6 and len(j.requests) == 6       # every framing is judged
    assert set(framings(db_path)) == {("run1-0001", s, l) for s in SIDES for l in ("short", "full")}
    # writer and judge cost are booked per kind
    assert {step for step, _ in usage.counts} == {"framing", "framing_short",
                                                  "judge:framing_short", "judge:framing_full"}


def test_single_side_story_makes_no_call(tmp_path):
    path = tmp_path / "t.db"
    db.init_db(path)
    save_stories(path, {"s": FIX["stories"]["run1-0002"]})
    stats = run(path, FakeClient(no_calls), FakeClient(no_calls))
    assert stats["single_side_skipped"] == 1 and stats["short"]["items"] == stats["full"]["items"] == 0
    assert framings(path) == {}


# ---------- prompt contents and request ----------

def test_prompt_contents(db_path):
    w = writer()
    run(db_path, w)
    shorts = [p for p in w.prompts if is_short(p)]
    fulls = [p for p in w.prompts if not is_short(p)]
    assert len(shorts) == len(fulls) == 3
    left_full = next(p for p in fulls if own_ids(p) == ["guardian:aaa1"])
    right_full = next(p for p in fulls if own_ids(p) == ["rss:rrr1", "rss:rrr2"])
    # own side gets the (truncated) body; other sides get headline + abstract only
    assert "BODYSTART" in left_full and "BODYEND" not in left_full
    assert "BODYSTART" not in right_full
    # both lengths show ONLY that side's articles: nothing to compare with
    for p in (right_full, next(p for p in shorts if own_ids(p) == ["rss:rrr1", "rss:rrr2"])):
        assert "guardian:aaa1" not in p and "rss:ccc1" not in p
        assert "Other outlets' coverage" not in p
    for p in w.prompts:
        ids = re.findall(r"^\[([^\]]+)\]", p, flags=re.M)
        assert ids == own_ids(p)                     # no other side's article anywhere
        assert "positive claims" in p and "doesn't mention" in p   # the rule is stated
        # the model is not told which lean it is describing
        assert not re.search(r"\b(left-leaning|right-leaning|conservative|liberal|center)\b", p, re.I)
        assert "{side_articles}" not in p and "{feedback}" not in p and "{other_articles}" not in p
        assert '{"framing":' in p
    req = w.requests[0]
    assert req["model"] == config.MODEL_MAIN
    assert req["output_config"] == {"effort": config.FRAMING_EFFORT}
    assert req["max_tokens"] == config.FRAMING_MAX_TOKENS


def test_stored_rows_are_judged(db_path):
    run(db_path, writer())
    row = framings(db_path)[("run1-0001", "right", "short")]
    assert row["valid"] == 1 and row["attempts"] == 1 and row["problems"] is None
    assert row["judge_score"] == 1.0 and row["n_claims"] == 1 and row["n_supported"] == 1
    assert json.loads(row["article_ids"]) == ["rss:rrr1", "rss:rrr2"]
    assert row["text"] == "Outlet coverage leads with the ruling [rss:rrr1]."
    assert row["story_key"] == KEY
    js = judgments(db_path)
    assert {(r["kind"], r["side"], r["length"]) for r in js} == {("framing", s, l) for s in SIDES
                                                                 for l in ("short", "full")}


def test_citing_another_side_is_rejected_in_both_lengths(db_path):
    def answer(prompt, n):
        return json.dumps({"framing": f"It leads with the ruling and the appeal "
                                      f"[{own_ids(prompt)[0]}][rss:ccc1]."})
    stats = run(db_path, writer(answer))
    # citing another side's article is an unknown id -> regenerate -> flagged (same answer);
    # center's "other" id is its own, so only left and right fail
    for length in ("short", "full"):
        assert stats[length]["flagged"] == 2 and stats[length]["first_try"] == 1
        row = framings(db_path)[("run1-0001", "left", length)]
        assert row["valid"] == 0 and "unknown id(s): rss:ccc1" in row["problems"]


def test_judge_sees_only_own_side_for_full_framing(db_path):
    j = judge_with("supported")
    run(db_path, writer(), j)
    right_full = [p for p in j.prompts if "[rss:rrr1]" in p and "Outlet coverage" in p]
    assert right_full and all("guardian:aaa1" not in p and "rss:ccc1" not in p for p in right_full)


# ---------- positive claims only (no absence / comparison) ----------

@pytest.mark.parametrize("phrase", ["doesn't mention", "leaves out", "unlike", "instead"])
def test_absence_claim_is_regenerated_then_passes(db_path, phrase):
    def answer(prompt, n):
        if "did not pass" in prompt:
            return good_answer(prompt)
        return json.dumps({"framing": f"Outlets lead with the ruling, {phrase} the appeal "
                                      f"[{own_ids(prompt)[0]}]."})
    w = writer(answer)
    stats = run(db_path, w)
    assert stats["short"]["after_regeneration"] == 3 and stats["full"]["after_regeneration"] == 3
    retry = next(p for p in w.prompts if "did not pass" in p)
    assert f'uses "{phrase}", an absence or comparison claim' in retry
    assert all(r["valid"] == 1 and "appeal" not in r["text"] for r in framings(db_path).values())


def test_absence_claim_twice_is_flagged_even_if_judge_supports_it(db_path):
    def answer(prompt, n):   # curly apostrophe, as models often write it
        return json.dumps({"framing": f"Outlets lead with the ruling but don\u2019t mention the "
                                      f"appeal [{own_ids(prompt)[0]}]."})
    stats = run(db_path, writer(answer), judge_with("supported"))
    assert stats["short"]["flagged"] == 3 and stats["full"]["flagged"] == 3
    row = framings(db_path)[("run1-0001", "right", "full")]
    assert row["valid"] == 0 and row["judge_score"] == 1.0
    assert any('uses "don\'t mention"' in x["reason"] for x in json.loads(row["problems"]))


# ---------- short limits ----------

def test_short_framing_two_sentences_is_regenerated(db_path):
    def answer(prompt, n):
        i = own_ids(prompt)[0]
        if is_short(prompt) and "did not pass" not in prompt:
            return json.dumps({"framing": f"Outlets lead with the ruling [{i}]. They add more [{i}]."})
        return good_answer(prompt)
    stats = run(db_path, writer(answer))
    assert stats["short"]["after_regeneration"] == 3 and stats["full"]["first_try"] == 3


def test_short_framing_too_long_is_flagged(db_path):
    long = " ".join(["word"] * (config.SHORT_FRAMING_MAX_WORDS + 5))
    def answer(prompt, n):
        if is_short(prompt):
            return json.dumps({"framing": f"{long} [{own_ids(prompt)[0]}]."})
        return good_answer(prompt)
    stats = run(db_path, writer(answer))
    assert stats["short"]["flagged"] == 3 and stats["full"]["first_try"] == 3
    row = framings(db_path)[("run1-0001", "left", "short")]
    assert row["valid"] == 0 and row["attempts"] == 2 and "words, at most 35" in row["problems"]


def test_short_framing_over_target_but_under_cap_passes(db_path):
    words = " ".join(["word"] * 32)      # over the ~25-word target, under the 35-word cap
    def answer(prompt, n):
        return json.dumps({"framing": f"{words} [{own_ids(prompt)[0]}]."})
    stats = run(db_path, writer(answer))
    assert stats["short"]["first_try"] == 3


# ---------- banned phrases ----------

def test_banned_phrase_regenerates_then_passes(db_path):
    def answer(prompt, n):
        if "did not pass" in prompt:
            return good_answer(prompt)
        return json.dumps({"framing": f"THIS GROUP's headline leads with the ruling [{own_ids(prompt)[0]}]."})
    w = writer(answer)
    stats = run(db_path, w)
    assert stats["short"]["after_regeneration"] == 3 and stats["full"]["after_regeneration"] == 3
    retry = next(p for p in w.prompts if "did not pass" in p)
    assert 'banned word/phrase "headline"' in retry and 'banned word/phrase "this group"' in retry
    assert all(r["valid"] == 1 and r["attempts"] == 2 for r in framings(db_path).values())


def test_banned_phrase_twice_is_flagged_even_if_judge_supports_it(db_path):
    def answer(prompt, n):
        return json.dumps({"framing": f"The excerpt leads with the ruling [{own_ids(prompt)[0]}]."})
    w, j = writer(answer), judge_with("supported")
    stats = run(db_path, w, j)
    assert stats["short"]["flagged"] == 3 and stats["full"]["flagged"] == 3
    assert len(w.requests) == 12                         # one regeneration each, no more
    row = framings(db_path)[("run1-0001", "center", "full")]
    assert row["valid"] == 0 and row["judge_score"] == 1.0
    assert any('"excerpt"' in x["reason"] for x in json.loads(row["problems"]))


# ---------- judge ----------

def test_judge_fail_twice_is_flagged_and_all_attempts_kept(db_path):
    w, j = writer(), judge_with("not_supported")
    stats = run(db_path, w, j)
    assert stats["short"]["flagged"] == 3 and stats["full"]["flagged"] == 3
    assert len(j.requests) == 12
    assert "judged not_supported: reason 1" in next(p for p in w.prompts if "did not pass" in p)
    row = framings(db_path)[("run1-0001", "left", "full")]
    assert row["valid"] == 0 and row["judge_score"] == 0.0 and row["n_supported"] == 0
    assert {r["attempt"] for r in judgments(db_path)} == {1, 2}
    assert stats["short"]["claims_all"]["not_supported"] == 6
    assert stats["short"]["claims_final"]["not_supported"] == 3


def test_judge_none_is_never_passed(db_path):
    stats = run(db_path, writer(), judge_with(None))
    assert stats["short"]["flagged"] == 3 and stats["short"]["not_judged"] == 6
    row = framings(db_path)[("run1-0001", "left", "short")]
    assert row["valid"] == 0 and row["judge_score"] is None
    assert "could not be completed" in row["problems"]


# ---------- cache ----------

def test_rerun_is_cached_and_costs_nothing(db_path):
    run(db_path, writer())
    usage = llm.Usage()
    stats = run(db_path, FakeClient(no_calls), FakeClient(no_calls), usage)
    assert stats["short"]["cached"] == 3 and stats["full"]["cached"] == 3
    assert stats["short"]["items"] == 0 and usage.counts == {}


def test_new_clustering_run_keeps_framing_and_updates_story_id(db_path):
    run(db_path, writer())
    save_stories(db_path, FIX["stories"], run_id="run2")   # same members, new story ids
    stats = run(db_path, FakeClient(no_calls), FakeClient(no_calls))
    assert stats["short"]["cached"] == stats["full"]["cached"] == 3
    assert set(framings(db_path)) == {("run2-0001", s, l) for s in SIDES for l in ("short", "full")}


def test_changed_membership_is_reframed(db_path):
    run(db_path, writer())
    save_stories(db_path, {"s": STORY[:3]}, run_id="run2")   # one right article dropped -> new key
    w = writer()
    stats = run(db_path, w)
    assert stats["short"]["items"] == stats["full"]["items"] == 3 and len(w.requests) == 6


def test_flagged_is_retried_next_run_and_stale_judgments_removed(db_path):
    run(db_path, writer(), judge_with("not_supported"))
    stats = run(db_path, writer(), judge_with("supported"))
    assert stats["short"]["first_try"] == 3 and stats["full"]["first_try"] == 3
    assert all(r["valid"] == 1 for r in framings(db_path).values())
    assert {r["attempt"] for r in judgments(db_path)} == {1}       # old attempt 2 rows are gone
    assert all(r["verdict"] == "supported" for r in judgments(db_path))


def test_rerun_replaces_flagged_row_and_its_judgments_only(db_path):
    """Flagged rows are rewritten; their old judgments (both attempts) are replaced, not mixed.
    Valid rows and their judgments are not touched."""
    def first(prompt, n):   # right side's short framing is flagged, everything else passes
        if is_short(prompt) and own_ids(prompt)[0] == "rss:rrr1":
            return json.dumps({"framing": "Outlets lead with the ruling, unlike others [rss:rrr1]."})
        return good_answer(prompt)
    run(db_path, writer(first))
    before = framings(db_path)
    assert before[("run1-0001", "right", "short")]["valid"] == 0
    kept = [r for r in judgments(db_path) if (r["side"], r["length"]) != ("right", "short")]
    w = writer(lambda prompt, n: json.dumps({"framing": "Outlets quote the judge [rss:rrr2]."}))
    stats = run(db_path, w)
    assert len(w.requests) == 1 and stats["short"]["cached"] == 2 and stats["full"]["cached"] == 3
    after = framings(db_path)
    assert after[("run1-0001", "right", "short")]["valid"] == 1
    assert after[("run1-0001", "right", "short")]["text"] == "Outlets quote the judge [rss:rrr2]."
    assert {k: v for k, v in after.items() if k[1:] != ("right", "short")} == \
           {k: v for k, v in before.items() if k[1:] != ("right", "short")}
    new = [r for r in judgments(db_path) if (r["side"], r["length"]) == ("right", "short")]
    assert [(r["attempt"], r["sentence"]) for r in new] == [(1, "Outlets quote the judge [rss:rrr2].")]
    assert [r for r in judgments(db_path) if (r["side"], r["length"]) != ("right", "short")] == kept


def test_no_answer_keeps_old_row_and_its_judgments(db_path):
    run(db_path, writer(), judge_with("not_supported"))
    rows, js = framings(db_path), judgments(db_path)
    stats = run(db_path, writer(lambda prompt, n: "not json"), FakeClient(no_calls))
    assert stats["short"]["no_answer"] == 3
    assert framings(db_path) == rows and judgments(db_path) == js


def test_no_answer_stores_nothing(db_path):
    w = writer(lambda prompt, n: "not json at all")
    stats = run(db_path, w, FakeClient(no_calls))
    assert stats["short"]["no_answer"] == 3 and stats["full"]["no_answer"] == 3
    assert len(w.requests) == 12   # call_json's own JSON retry, no regeneration on top
    assert framings(db_path) == {}


def test_summary_output_has_both_lengths(db_path):
    out = tag.summary(run(db_path, writer()))
    assert "short framing: 3 written (3 valid first try" in out
    assert "full framing: 3 written (3 valid first try" in out


# ---------- --recheck: stored valid rows against today's rules ----------

def store_old_rule_row(path, side, length, text):
    """Make a stored row look like it was written (and passed) under older, looser rules."""
    conn = sqlite3.connect(path)
    with conn:
        conn.execute("UPDATE framings SET text = ?, valid = 1 WHERE side = ? AND length = ?",
                     (text, side, length))
    conn.close()


def test_recheck_regenerates_only_stale_valid_rows(db_path):
    """Valid rows that fail today's checks (absence phrase, another side's citation) are rewritten
    and their judgments replaced; still-passing rows and flagged rows are left alone."""
    def first(prompt, n):   # right short is flagged; everything else passes
        if is_short(prompt) and own_ids(prompt)[0] == "rss:rrr1":
            return json.dumps({"framing": "Outlets lead with the ruling, unlike others [rss:rrr1]."})
        return good_answer(prompt)
    run(db_path, writer(first))
    left_id = own_ids_for(db_path, "left")
    store_old_rule_row(db_path, "left", "full", f"Outlets lead with the ruling and do not mention costs [{left_id}].")
    store_old_rule_row(db_path, "center", "full", "Outlets lead with the ruling [rss:rrr1].")   # other side
    before, js_before = framings(db_path), judgments(db_path)
    w = writer(lambda prompt, n: good_answer(prompt))
    stats = tag.run(db_path=db_path, usage=llm.Usage(), client=w, judge_client=judge_with("supported"),
                    ratings=RATINGS, recheck=True)
    assert {(s["side"], s["length"]) for s in stats["stale"]} == {("left", "full"), ("center", "full")}
    assert len(w.requests) == 2 and stats["full"]["first_try"] == 2 and stats["short"]["items"] == 0
    after = framings(db_path)
    for side in ("left", "center"):
        row = after[("run1-0001", side, "full")]
        assert row["valid"] == 1 and "not mention" not in row["text"] and "rss:rrr1" not in row["text"]
    untouched = lambda rows: {k: v for k, v in rows.items() if k[1:] not in {("left", "full"), ("center", "full")}}
    assert untouched(after) == untouched(before)
    assert after[("run1-0001", "right", "short")]["valid"] == 0          # flagged: not this mode's job
    rewritten = [r for r in judgments(db_path) if r["length"] == "full" and r["side"] in ("left", "center")]
    assert {r["attempt"] for r in rewritten} == {1} and len(rewritten) == 2
    keep = lambda js: [r for r in js if not (r["length"] == "full" and r["side"] in ("left", "center"))]
    assert keep(judgments(db_path)) == keep(js_before)


def own_ids_for(path, side):
    row = next(r for k, r in framings(path).items() if k[1] == side)
    return json.loads(row["article_ids"])[0]


def test_recheck_dry_run_lists_and_writes_nothing(db_path):
    run(db_path, writer())
    store_old_rule_row(db_path, "right", "short", "Outlets lead with the ruling, unlike others [rss:rrr1].")
    rows, js = framings(db_path), judgments(db_path)
    usage = llm.Usage()
    stats = tag.run(db_path=db_path, usage=usage, client=FakeClient(no_calls),
                    judge_client=FakeClient(no_calls), ratings=RATINGS, recheck=True, dry_run=True)
    assert [(s["side"], s["length"]) for s in stats["stale"]] == [("right", "short")]
    assert any('"unlike"' in r for r in stats["stale"][0]["reasons"])
    assert framings(db_path) == rows and judgments(db_path) == js and usage.counts == {}
    assert "recheck: 1 stored valid framing(s) fail the current checks" in tag.summary(stats)


def test_recheck_with_nothing_stale_costs_nothing(db_path):
    run(db_path, writer())
    usage = llm.Usage()
    stats = tag.run(db_path=db_path, usage=usage, client=FakeClient(no_calls),
                    judge_client=FakeClient(no_calls), ratings=RATINGS, recheck=True)
    assert stats["stale"] == [] and usage.counts == {}
    assert stats["short"]["cached"] == stats["full"]["cached"] == 3


def test_normal_run_summary_has_no_recheck_line(db_path):
    assert "recheck" not in tag.summary(run(db_path, writer()))


def test_only_the_given_stories_are_framed(db_path):
    """pipeline.run passes the stories the page will show; others cost nothing."""
    stats = tag.run(db_path=db_path, usage=llm.Usage(), client=FakeClient(no_calls),
                    judge_client=FakeClient(no_calls), ratings=RATINGS, story_ids=[])
    assert stats["stories"] == 0 and framings(db_path) == {}
    stats = tag.run(db_path=db_path, usage=llm.Usage(), client=writer(),
                    judge_client=judge_with("supported"), ratings=RATINGS,
                    story_ids=["run1-0001"])
    assert stats["multi_side"] == 1 and len(framings(db_path)) == 6


def test_budget_stop_makes_no_calls_and_says_so(db_path):
    stats = tag.run(db_path=db_path, usage=llm.Usage(), client=FakeClient(no_calls),
                    judge_client=FakeClient(no_calls), ratings=RATINGS, budget=0.0)
    assert stats["budget_stop"] is True and framings(db_path) == {}


def test_over_budget_counts_a_reserve_for_the_next_text():
    usage = llm.Usage()
    assert not usage.over_budget(None)
    assert not usage.over_budget(config.BUDGET_ITEM_RESERVE_USD + 0.01)
    assert usage.over_budget(config.BUDGET_ITEM_RESERVE_USD - 0.01)
