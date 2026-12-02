"""Stage 3: perspective framing, in two lengths.

    python -m pipeline.tag                    # frame the stories already in the database
    python -m pipeline.tag --recheck --dry-run  # list stored valid framings that fail today's rules
    python -m pipeline.tag --recheck          # ... and regenerate exactly those

For every story covered by at least 2 sides (left / center / right, from data/outlet_ratings.csv),
the model describes each side's coverage twice:
- short (prompts/framing_short.md): EXACTLY one sentence; the prompt asks for about 25 words,
  the code rejects more than 35 (citations not counted).
- full (prompts/framing.md): 1-2 sentences, with more detail.
Both describe that side alone: the model sees only that side's articles, may cite only them,
and makes only positive claims about what the coverage emphasizes. No "doesn't mention",
"leaves out" or "unlike other outlets": absence claims can't be verified from our data, and
readers compare the three columns themselves. Single-side stories are skipped.

Every framing goes through the same policy as summaries (pipeline/checks.py): citation check,
banned-phrase check (no meta-talk like "excerpt" or "this group"), absence/comparison-phrase
check, length limits, then the independent judge (pipeline/judge.py). On failure: ONE
regeneration with feedback, then stored with valid = 0 (flagged, never shown).

The model is not told which side (left/center/right) it is describing: it is asked to name the
outlets, so it describes the text in front of it, not what it expects from a label.

Framings are keyed by a stable story key (hash of the sorted member article ids), because story
ids change on every clustering run. A (side, length) that already has a valid framing for the
same key is skipped, so re-runs cost nothing. Flagged ones are tried again on the next run.

--recheck: rows written under older rules are not grandfathered. Every stored VALID framing is
run again through the CURRENT deterministic checks (pipeline/checks.py: citations, banned
phrases, absence phrases, length limits; no LLM). Only the ones that no longer pass are
regenerated (same write -> check -> judge -> regenerate-once path; row and judgments replaced).
Nothing else is written in this mode: no new or flagged framings, so the cost is exactly the
stale rows.
"""
import argparse
import hashlib
import json
import logging
from datetime import datetime, timezone

from pydantic import BaseModel, Field

from pipeline import checks, config, db, judge, llm
from pipeline.ratings import BUCKETS, load_ratings

log = logging.getLogger("pipeline.tag")
PROMPTS = {"short": "framing_short", "full": "framing"}


class Framing(BaseModel):
    framing: str = Field(min_length=1)


def story_key(article_ids) -> str:
    """Stable id for a story: same member articles -> same key, whatever the clustering run."""
    return hashlib.sha1("\n".join(sorted(article_ids)).encode("utf-8")).hexdigest()[:16]


def split_by_side(articles: list[dict], ratings: dict[str, str]) -> dict[str, list[dict]]:
    """{side: articles} for the sides that covered the story (outlets without a rating are left out)."""
    sides: dict[str, list[dict]] = {}
    for a in sorted(articles, key=lambda a: a["id"]):
        side = ratings.get(a["outlet"])
        if side is None:
            log.warning("outlet %r has no rating; not used for framing", a["outlet"])
        else:
            sides.setdefault(side, []).append(a)
    return {s: sides[s] for s in BUCKETS if s in sides}


def truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[:limit].rsplit(" ", 1)[0] + " ..."


def format_article(a: dict, with_body: bool) -> str:
    lines = [f"[{a['id']}] {a['outlet']}: {a['title']}"]
    if a.get("abstract"):
        lines.append(a["abstract"])
    if with_body and a.get("body"):
        lines.append(f"Article text (first part): {truncate(a['body'], config.FRAMING_BODY_CHARS)}")
    return "\n".join(lines)


def prompt_variables(side: str, by_side: dict[str, list[dict]]) -> dict:
    """Only this side's articles (with Guardian text if any), for both lengths: no other
    coverage to compare with. Lean labels are never included (see docstring)."""
    return {"side_articles": "\n\n".join(format_article(a, True) for a in by_side[side])}


def framing_task(side: str, by_side: dict[str, list[dict]], length: str) -> checks.Task:
    """Both lengths: every sentence cites only this side's ids, no absence/comparison phrases.
    Short: exactly one sentence, word cap. Full: 1-2 sentences."""
    own = {a["id"]: a for a in by_side[side]}
    if length == "short":
        rules = checks.Rules(allowed_ids=set(own), required_ids=set(own), positive_only=True,
                             min_sentences=config.SHORT_FRAMING_SENTENCES,
                             max_sentences=config.SHORT_FRAMING_SENTENCES,
                             max_words=config.SHORT_FRAMING_MAX_WORDS)
    else:
        rules = checks.Rules(allowed_ids=set(own), required_ids=set(own), positive_only=True,
                             max_sentences=config.FRAMING_MAX_SENTENCES)
    return checks.Task(prompt=PROMPTS[length], schema=Framing, text_field="framing",
                       variables=prompt_variables(side, by_side), rules=rules,
                       sources=own, judge_step=f"judge:framing_{length}",
                       max_tokens=config.FRAMING_MAX_TOKENS, effort=config.FRAMING_EFFORT)


def frame_side(side: str, by_side: dict[str, list[dict]], length: str, usage: llm.Usage,
               client=None, judge_client=None) -> checks.Result:
    """Write, check and judge one side's framing; regenerate once on failure."""
    return checks.write_checked(framing_task(side, by_side, length), usage, client, judge_client)


def stale_problems(cached: dict | None, side: str, by_side: dict[str, list[dict]],
                   length: str) -> list[dict]:
    """Problems a stored VALID framing has under today's deterministic rules ([] = still fine).
    Flagged or missing rows are not "stale": they are handled by a normal run."""
    if not cached or not cached["valid"]:
        return []
    return checks.check_text(cached["text"], framing_task(side, by_side, length).rules)


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def run(*, db_path=None, usage: llm.Usage | None = None, client=None, judge_client=None,
        ratings: dict[str, str] | None = None, recheck: bool = False,
        dry_run: bool = False, story_ids: list[str] | None = None, budget: float | None = None) -> dict:
    """Frame every side of every multi-side story, short and full. Returns stats per length.
    story_ids: only these stories (pipeline.run passes the ones the page will show).
    budget: stop making new framings once the run's estimated cost would pass it (stats["budget_stop"]).
    recheck=True: regenerate ONLY stored valid framings that fail today's deterministic checks
    (stats["stale"] lists them); dry_run=True with it: list them, write nothing."""
    usage = usage if usage is not None else llm.Usage()
    ratings = ratings if ratings is not None else load_ratings()
    db.init_db(db_path)
    stats = {"stories": 0, "single_side_skipped": 0, "multi_side": 0,
             "short": checks.new_stats(), "full": checks.new_stats(),
             "recheck": recheck, "stale": [], "budget_stop": False}
    for story_id, articles in db.story_members(db_path).items():
        if story_ids is not None and story_id not in story_ids:
            continue
        stats["stories"] += 1
        by_side = split_by_side(articles, ratings)
        if len(by_side) < 2:
            stats["single_side_skipped"] += 1
            continue
        stats["multi_side"] += 1
        key = story_key(a["id"] for a in articles)
        for side in by_side:
            for length in config.LENGTHS:
                cached = db.get_framing(key, side, length, db_path)
                if recheck:
                    problems = stale_problems(cached, side, by_side, length)
                    if not problems:     # still passes, or flagged/missing: not this mode's job
                        stats[length]["cached"] += 1
                        continue
                    stats["stale"].append({"story_key": key, "side": side, "length": length,
                                           "reasons": [p["reason"] for p in problems]})
                    if dry_run:
                        continue
                elif cached and cached["valid"]:
                    stats[length]["cached"] += 1
                    if cached["story_id"] != story_id:
                        db.set_framing_story_id(key, side, length, story_id, db_path)
                    continue
                if usage.over_budget(budget):
                    stats["budget_stop"] = True
                    continue
                result = frame_side(side, by_side, length, usage, client, judge_client)
                checks.record(stats[length], result)
                if result.text is None:   # API error / no valid JSON: old row (if any) and its
                    log.error("framing: no answer for story %s side %s (%s)",   # judgments stay
                              story_id, side, length)
                    continue
                # The new row replaces the old one, so its judgments replace the old ones too:
                # never a mix of attempts from different runs.
                db.delete_judgments(key, "framing", side, length, db_path)
                for attempt, verdict in result.judged:
                    if verdict is not None:
                        judge.save(verdict, key, attempt, db_path,
                                   kind="framing", side=side, length=length)
                v = result.verdict
                db.save_framing({
                    "story_key": key, "side": side, "length": length, "story_id": story_id,
                    "article_ids": json.dumps([a["id"] for a in by_side[side]]),
                    "text": result.text, "valid": result.valid, "attempts": result.attempts,
                    "judge_score": v.score if v else None, "n_claims": v.n_claims if v else None,
                    "n_supported": v.n_supported if v else None,
                    "problems": json.dumps(result.problems) if result.problems else None,
                    "model": config.MODEL_MAIN, "created_at": now_iso()}, db_path)
    log.info("tag: %s", stats)
    return stats


def summary(stats: dict) -> str:
    stale = []
    if stats.get("recheck"):
        stale = [f"recheck: {len(stats['stale'])} stored valid framing(s) fail the current checks"]
        stale += [f"  {s['story_key']} {s['side']} {s['length']}: " + "; ".join(s["reasons"])
                  for s in stats["stale"]]
    return "\n".join(stale +
        [f"framing: {stats['stories']} stories, {stats['single_side_skipped']} single-side skipped, "
         f"{stats['multi_side']} multi-side"]
        + checks.stats_lines("short framing", stats["short"])
        + checks.stats_lines("full framing", stats["full"]))


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--recheck", action="store_true",
                        help="regenerate only stored valid framings that fail the current checks")
    parser.add_argument("--dry-run", action="store_true",
                        help="with --recheck: list the stale framings, call no model, write nothing")
    args = parser.parse_args(argv)
    if args.dry_run and not args.recheck:
        parser.error("--dry-run only works with --recheck")
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpx2").setLevel(logging.WARNING)
    usage = llm.Usage()
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    stats = run(usage=usage, recheck=args.recheck, dry_run=args.dry_run)
    usage.save(run_id)
    print(summary(stats))
    print(usage.summary())
    if usage.counts:
        print(checks.usage_by_step(usage))


if __name__ == "__main__":
    main()
