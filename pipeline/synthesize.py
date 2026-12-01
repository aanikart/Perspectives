"""Stage 4a: neutral "what happened" summary per story, checked by the independent judge.

    python -m pipeline.synthesize   # summarize the stories already in the database (no ingest/cluster)

For every story covered by at least 2 sides (same rule as framing), the model writes 3-5 neutral
sentences from ALL of the story's articles, each sentence citing [article_id] (prompts/synthesize.md).
Articles are put in the prompt in the order they are given (so order neutrality can be tested by
shuffling them); lean labels are never shown to the model.

Each summary must pass two checks:
1. pipeline/citations.py: every sentence cites only this story's ids, at most 5 sentences;
2. pipeline/judge.py: a SEPARATE call (own prompt, sees only the summary and the cited
   articles) must find every claim "supported". A judge with no valid answer (None) is "not
   judged", which never counts as passed.
If either fails, the summary is regenerated ONCE, with the failing sentences and reasons fed back.
If it fails again it is stored with valid = 0 (flagged, never shown). One regeneration bounds cost.

Summaries are keyed by the stable story key (pipeline.tag.story_key). A story that already has a
valid summary is skipped; flagged ones are tried again on the next run. Every attempt's
per-claim verdicts are saved with judge.save (table `judgments`).
"""
import argparse
import json
import logging
from datetime import datetime, timezone

from pydantic import BaseModel, Field

from pipeline import config, db, judge, llm
from pipeline.citations import check_citations
from pipeline.ratings import load_ratings
from pipeline.tag import split_by_side, story_key, truncate

log = logging.getLogger("pipeline.synthesize")
PROMPT = "synthesize"
VERDICTS = ("supported", "partially_supported", "not_supported")


class Summary(BaseModel):
    summary: str = Field(min_length=1)


def format_article(a: dict) -> str:
    lines = [f"[{a['id']}] {a['outlet']}: {a['title']}"]
    if a.get("abstract"):
        lines.append(a["abstract"])
    if a.get("body"):
        lines.append(f"Article text (first part): {truncate(a['body'], config.SYNTH_BODY_CHARS)}")
    return "\n".join(lines)


def prompt_variables(articles: list[dict], feedback: str = "") -> dict:
    """Articles in the order given (no sorting here, on purpose: see module docstring)."""
    return {"articles": "\n\n".join(format_article(a) for a in articles), "feedback": feedback}


def failures(check, verdict: judge.JudgeResult | None) -> list[dict]:
    """Why an attempt failed, as {sentence, reason} (empty list = passed both checks)."""
    out = list(check.problems)
    if verdict is None:
        out.append({"sentence": "", "reason": "the faithfulness check could not be completed"})
    elif not verdict.passed:
        out += [{"sentence": c.sentence, "reason": f"judged {c.verdict}: {c.reason}"}
                for c in verdict.claims if c.verdict != "supported"]
        if not verdict.claims:
            out.append({"sentence": "", "reason": "no claims to judge"})
    return out


def feedback_for(text: str, problems: list[dict]) -> str:
    lines = ["\nYour previous summary did not pass the checks:", f"  {text}", "Problems:"]
    lines += [f"- {p['reason']}" + (f"\n  Sentence: \"{p['sentence']}\"" if p["sentence"] else "")
              for p in problems]
    lines.append("Write a new summary that follows every rule. Drop or reword any sentence the "
                 "cited articles do not clearly state.\n")
    return "\n".join(lines)


def summarize_story(articles: list[dict], usage: llm.Usage, client=None, judge_client=None) -> dict:
    """Write, check and judge one story's summary; regenerate once on failure.
    Returns {text, valid, attempts, verdict, problems, judged}: text is None if the model never
    answered; judged is the list of (attempt, JudgeResult | None) for every attempt made."""
    judge_client = judge_client if judge_client is not None else client
    ids = {a["id"] for a in articles}
    by_id = {a["id"]: a for a in articles}
    feedback = ""
    last = {"text": None, "valid": 0, "attempts": 0, "verdict": None, "problems": [], "judged": []}
    judged = []
    for attempt in (1, 2):
        answer = llm.call_json(PROMPT, prompt_variables(articles, feedback), Summary,
                               config.MODEL_MAIN, usage, client=client,
                               max_tokens=config.SYNTH_MAX_TOKENS, effort=config.SYNTH_EFFORT)
        if answer is None:   # API error or invalid JSON twice: keep the previous attempt, if any
            return {**last, "judged": judged}
        text = answer.summary.strip()
        check = check_citations(text, ids, max_sentences=config.SYNTH_MAX_SENTENCES)
        verdict = judge.judge_summary(text, by_id, usage, client=judge_client)
        judged.append((attempt, verdict))
        problems = failures(check, verdict)
        last = {"text": text, "valid": int(not problems), "attempts": attempt, "verdict": verdict,
                "problems": problems, "judged": judged}
        if not problems:
            return last
        log.warning("summary failed on attempt %d: %s", attempt, problems)
        feedback = feedback_for(text, problems)
    return last


def empty_counts() -> dict:
    return {v: 0 for v in VERDICTS}


def run(*, db_path=None, usage: llm.Usage | None = None, client=None, judge_client=None,
        ratings: dict[str, str] | None = None) -> dict:
    """Summarize every multi-side story in the current `stories` table. Returns stats."""
    usage = usage if usage is not None else llm.Usage()
    ratings = ratings if ratings is not None else load_ratings()
    db.init_db(db_path)
    stats = {"stories": 0, "single_side_skipped": 0, "multi_side": 0, "cached": 0, "summarized": 0,
             "first_try": 0, "after_regeneration": 0, "flagged": 0, "no_answer": 0,
             "not_judged": 0,                    # attempts where the judge returned None
             "claims_final": empty_counts(),     # verdicts of the stored attempt per story
             "claims_all": empty_counts()}       # verdicts of every attempt
    for story_id, articles in db.story_members(db_path).items():
        stats["stories"] += 1
        if len(split_by_side(articles, ratings)) < 2:
            stats["single_side_skipped"] += 1
            continue
        stats["multi_side"] += 1
        key = story_key(a["id"] for a in articles)
        cached = db.get_summary(key, db_path)
        if cached and cached["valid"]:
            stats["cached"] += 1
            if cached["story_id"] != story_id:
                db.set_summary_story_id(key, story_id, db_path)
            continue

        db.delete_judgments(key, db_path)   # a flagged story is redone from scratch
        result = summarize_story(articles, usage, client, judge_client)
        for attempt, verdict in result["judged"]:
            if verdict is None:
                stats["not_judged"] += 1
                continue
            judge.save(verdict, key, attempt, db_path)
            for c in verdict.claims:
                stats["claims_all"][c.verdict] += 1
        if result["text"] is None:
            stats["no_answer"] += 1   # nothing stored; tried again next run
            log.error("synthesis: no answer for story %s", story_id)
            continue
        stats["summarized"] += 1
        verdict = result["verdict"]
        if verdict is not None:
            for c in verdict.claims:
                stats["claims_final"][c.verdict] += 1
        if not result["valid"]:
            stats["flagged"] += 1
        elif result["attempts"] == 1:
            stats["first_try"] += 1
        else:
            stats["after_regeneration"] += 1
        db.save_summary({
            "story_key": key, "story_id": story_id,
            "article_ids": json.dumps([a["id"] for a in articles]),
            "text": result["text"], "valid": result["valid"], "attempts": result["attempts"],
            "judge_score": verdict.score if verdict else None,
            "n_claims": verdict.n_claims if verdict else None,
            "n_supported": verdict.n_supported if verdict else None,
            "problems": json.dumps(result["problems"]) if result["problems"] else None,
            "model": config.MODEL_MAIN,
            "created_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat()}, db_path)
    log.info("synthesize: %s", stats)
    return stats


def claims_line(label: str, counts: dict) -> str:
    total = sum(counts.values())
    pct = f"{100 * counts['supported'] / total:.1f}%" if total else "n/a"
    return (f"  claims ({label}): {total} total, {counts['supported']} supported, "
            f"{counts['partially_supported']} partially supported, "
            f"{counts['not_supported']} not supported; {pct} supported")


def summary(stats: dict) -> str:
    return "\n".join([
        f"synthesis: {stats['stories']} stories, {stats['single_side_skipped']} single-side skipped, "
        f"{stats['multi_side']} multi-side; {stats['summarized']} summarized "
        f"({stats['first_try']} valid first try, {stats['after_regeneration']} valid after "
        f"regeneration, {stats['flagged']} flagged), {stats['cached']} cached, "
        f"{stats['no_answer']} with no answer, {stats['not_judged']} attempts not judged",
        claims_line("final stored attempt per story", stats["claims_final"]),
        claims_line("all attempts", stats["claims_all"])])


def usage_by_step(usage: llm.Usage) -> str:
    return "\n".join(
        f"  {step} ({model}): {c['calls']} calls, {c['input_tokens']} input + {c['output_tokens']} "
        f"output tokens, est. ${usage.cost(model, c['input_tokens'], c['output_tokens']):.4f}"
        for (step, model), c in usage.counts.items())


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
        print(usage_by_step(usage))


if __name__ == "__main__":
    main()
