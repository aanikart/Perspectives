"""Stage 4a: neutral "what happened" per story, short and full, checked by the independent judge.

    python -m pipeline.synthesize   # summarize the stories already in the database (no ingest/cluster)

For every story covered by at least 2 sides (same rule as framing), the model writes two
versions from ALL of the story's articles, each sentence citing [article_id]:
- short (prompts/synthesize_short.md): at most 2 sentences and 40 words. The same call also
  picks ONE topic label from config.TOPICS (stored in story_topics; a label, not a claim, so
  it is not cited or judged).
- full (prompts/synthesize.md): 3-5 sentences.
Articles are put in the prompt in the order they are given (so order neutrality can be tested by
shuffling them); lean labels are never shown to the model.

Every version goes through pipeline/checks.py: citation check, banned-phrase check, length
limits, then a SEPARATE judge call (pipeline/judge.py) that must find every claim "supported".
On failure: ONE regeneration with the failing sentences and reasons fed back, then stored with
valid = 0 (flagged, never shown).

Summaries are keyed by (stable story key, length). A version that is already valid is skipped;
flagged ones are tried again on the next run. Every attempt's per-claim verdicts are saved with
judge.save (table `judgments`, kind = 'summary').
"""
import argparse
import json
import logging
from datetime import datetime, timezone

from pydantic import BaseModel, Field, field_validator

from pipeline import checks, config, db, judge, llm
from pipeline.ratings import load_ratings
from pipeline.tag import split_by_side, story_key, truncate

log = logging.getLogger("pipeline.synthesize")
PROMPTS = {"short": "synthesize_short", "full": "synthesize"}


class Summary(BaseModel):
    summary: str = Field(min_length=1)


class ShortSummary(Summary):
    topic: str

    @field_validator("topic")
    @classmethod
    def topic_in_list(cls, v: str) -> str:
        if v not in config.TOPICS:   # invalid -> call_json treats the answer as invalid JSON
            raise ValueError(f"topic must be one of {config.TOPICS}")
        return v


def format_article(a: dict) -> str:
    lines = [f"[{a['id']}] {a['outlet']}: {a['title']}"]
    if a.get("abstract"):
        lines.append(a["abstract"])
    if a.get("body"):
        lines.append(f"Article text (first part): {truncate(a['body'], config.SYNTH_BODY_CHARS)}")
    return "\n".join(lines)


def prompt_variables(articles: list[dict], length: str = "full") -> dict:
    """Articles in the order given (no sorting here, on purpose: see module docstring)."""
    variables = {"articles": "\n\n".join(format_article(a) for a in articles)}
    if length == "short":
        variables["topics"] = "\n".join(f"- {t}" for t in config.TOPICS)
    return variables


def summary_task(articles: list[dict], length: str) -> checks.Task:
    ids = {a["id"] for a in articles}
    if length == "short":
        rules = checks.Rules(allowed_ids=ids, max_sentences=config.SHORT_SUMMARY_MAX_SENTENCES,
                             max_words=config.SHORT_SUMMARY_MAX_WORDS)
    else:
        rules = checks.Rules(allowed_ids=ids, max_sentences=config.SYNTH_MAX_SENTENCES)
    return checks.Task(prompt=PROMPTS[length], schema=ShortSummary if length == "short" else Summary,
                       text_field="summary", variables=prompt_variables(articles, length),
                       rules=rules, sources={a["id"]: a for a in articles},
                       judge_step=f"judge:summary_{length}",
                       max_tokens=config.SYNTH_MAX_TOKENS, effort=config.SYNTH_EFFORT)


def summarize_story(articles: list[dict], usage: llm.Usage, client=None, judge_client=None,
                    length: str = "full") -> checks.Result:
    """Write, check and judge one version of a story's summary; regenerate once on failure."""
    return checks.write_checked(summary_task(articles, length), usage, client, judge_client)


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def run(*, db_path=None, usage: llm.Usage | None = None, client=None, judge_client=None,
        ratings: dict[str, str] | None = None, story_ids: list[str] | None = None,
        budget: float | None = None) -> dict:
    """Summarize every multi-side story, short and full. Returns stats per length.
    story_ids: only these stories. budget: stop making new summaries once the run's estimated
    cost would pass it (stats["budget_stop"])."""
    usage = usage if usage is not None else llm.Usage()
    ratings = ratings if ratings is not None else load_ratings()
    db.init_db(db_path)
    stats = {"stories": 0, "single_side_skipped": 0, "multi_side": 0, "topics": {},
             "short": checks.new_stats(), "full": checks.new_stats(), "budget_stop": False}
    for story_id, articles in db.story_members(db_path).items():
        if story_ids is not None and story_id not in story_ids:
            continue
        stats["stories"] += 1
        if len(split_by_side(articles, ratings)) < 2:
            stats["single_side_skipped"] += 1
            continue
        stats["multi_side"] += 1
        key = story_key(a["id"] for a in articles)
        for length in config.LENGTHS:
            cached = db.get_summary(key, length, db_path)
            if cached and cached["valid"]:
                stats[length]["cached"] += 1
                if cached["story_id"] != story_id:
                    db.set_summary_story_id(key, length, story_id, db_path)
                    db.set_topic_story_id(key, story_id, db_path)
                continue
            if usage.over_budget(budget):
                stats["budget_stop"] = True
                continue
            db.delete_judgments(key, "summary", None, length, db_path)   # redo from scratch
            result = summarize_story(articles, usage, client, judge_client, length)
            for attempt, verdict in result.judged:
                if verdict is not None:
                    judge.save(verdict, key, attempt, db_path, kind="summary", length=length)
            checks.record(stats[length], result)
            if result.text is None:   # nothing stored; tried again next run
                log.error("synthesis: no answer for story %s (%s)", story_id, length)
                continue
            if length == "short":     # the label from the stored attempt
                db.save_topic(key, story_id, result.answer.topic, db_path)
            v = result.verdict
            db.save_summary({
                "story_key": key, "length": length, "story_id": story_id,
                "article_ids": json.dumps([a["id"] for a in articles]),
                "text": result.text, "valid": result.valid, "attempts": result.attempts,
                "judge_score": v.score if v else None, "n_claims": v.n_claims if v else None,
                "n_supported": v.n_supported if v else None,
                "problems": json.dumps(result.problems) if result.problems else None,
                "model": config.MODEL_MAIN, "created_at": now_iso()}, db_path)
        topic = db.get_topic(key, db_path)
        if topic:
            stats["topics"][topic["topic"]] = stats["topics"].get(topic["topic"], 0) + 1
    log.info("synthesize: %s", stats)
    return stats


def summary(stats: dict) -> str:
    topics = ", ".join(f"{t} {n}" for t, n in sorted(stats["topics"].items())) or "none"
    return "\n".join(
        [f"synthesis: {stats['stories']} stories, {stats['single_side_skipped']} single-side "
         f"skipped, {stats['multi_side']} multi-side"]
        + checks.stats_lines("short summary", stats["short"])
        + checks.stats_lines("full summary", stats["full"])
        + [f"  topics: {topics}"])


def main(argv: list[str] | None = None) -> None:
    argparse.ArgumentParser(description=__doc__.splitlines()[0]).parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpx2").setLevel(logging.WARNING)
    usage = llm.Usage()
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    stats = run(usage=usage)
    usage.save(run_id)
    print(summary(stats))
    print(usage.summary())
    if usage.counts:
        print(checks.usage_by_step(usage))


if __name__ == "__main__":
    main()
