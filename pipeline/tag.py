"""Stage 3: perspective framing.

    python -m pipeline.tag          # frame the stories already in the database (no ingest/cluster)

For every story covered by at least 2 sides (left / center / right, from data/outlet_ratings.csv),
ask the model, once per side, for 1-2 sentences on what that side's coverage emphasizes or leaves
out compared with the other outlets. Single-side stories are skipped: there is nothing to compare.

Each answer is checked by pipeline/citations.py:
- every sentence cites at least one of THIS side's articles as [article_id];
- other sides' ids may be cited too, but only to back up a contrast ("unlike X, which reports
  Y [other_id]"), so a claim about other coverage is never uncited;
- no unknown ids; at most 2 sentences.
A failing answer gets ONE regeneration (told what was wrong). If that fails too, it is stored
with valid = 0 (flagged) and never shown.

The model is not told which side (left/center/right) it is describing: it sees "this group" and
"other outlets", so it describes the text in front of it, not what it expects from a label.

Framings are keyed by a stable story key (hash of the sorted member article ids), because story
ids change on every clustering run. A side that already has a valid framing for the same key is
skipped, so re-runs cost nothing. Flagged ones are tried again on the next run.
"""
import argparse
import hashlib
import json
import logging
from datetime import datetime, timezone

from pydantic import BaseModel, Field

from pipeline import config, db, llm
from pipeline.citations import check_citations
from pipeline.ratings import BUCKETS, load_ratings

log = logging.getLogger("pipeline.tag")
PROMPT = "framing"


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


def prompt_variables(side: str, by_side: dict[str, list[dict]], feedback: str = "") -> dict:
    """The side's articles (with Guardian text if any) and the other sides' headline + abstract.
    Lean labels are not included on purpose (see module docstring)."""
    others = [a for s, arts in by_side.items() if s != side for a in arts]
    return {"side_articles": "\n\n".join(format_article(a, True) for a in by_side[side]),
            "other_articles": "\n\n".join(format_article(a, False) for a in sorted(others, key=lambda a: a["id"])),
            "feedback": feedback}


def feedback_for(text: str, problems: list[dict]) -> str:
    lines = ["\nYour previous answer did not pass the citation check:", f"  {text}"]
    lines += [f"- {p['reason']}" + (f": \"{p['sentence']}\"" if p["sentence"] else "") for p in problems]
    lines.append("Write a new answer that follows every rule.\n")
    return "\n".join(lines)


def frame_side(side: str, by_side: dict[str, list[dict]], usage: llm.Usage, client=None) -> dict:
    """Ask for one side's framing; regenerate once if the citation check fails.
    Returns {text, valid, attempts, problems}; text is None if the model never gave an answer."""
    own = {a["id"] for a in by_side[side]}
    allowed = {a["id"] for arts in by_side.values() for a in arts}
    feedback, last = "", {"text": None, "valid": 0, "attempts": 0, "problems": []}
    for attempt in (1, 2):
        answer = llm.call_json(PROMPT, prompt_variables(side, by_side, feedback), Framing,
                               config.MODEL_MAIN, usage, client=client,
                               max_tokens=config.FRAMING_MAX_TOKENS, effort=config.FRAMING_EFFORT)
        if answer is None:   # API error or invalid JSON twice (call_json already retried)
            return last      # attempt 1: text None (nothing stored); attempt 2: keep flagged attempt 1
        text = answer.framing.strip()
        check = check_citations(text, allowed, required_ids=own,
                                max_sentences=config.FRAMING_MAX_SENTENCES)
        last = {"text": text, "valid": int(check.ok), "attempts": attempt, "problems": check.problems}
        if check.ok:
            return last
        log.warning("framing (%s) failed citation check on attempt %d: %s", side, attempt, check.problems)
        feedback = feedback_for(text, check.problems)
    return last


def run(*, db_path=None, usage: llm.Usage | None = None, client=None,
        ratings: dict[str, str] | None = None) -> dict:
    """Frame every multi-side story in the current `stories` table. Returns stats."""
    usage = usage if usage is not None else llm.Usage()
    ratings = ratings if ratings is not None else load_ratings()
    db.init_db(db_path)
    stats = {"stories": 0, "single_side_skipped": 0, "multi_side": 0, "stories_framed": 0,
             "sides_cached": 0, "sides_framed": 0, "first_try": 0, "after_regeneration": 0,
             "flagged": 0, "no_answer": 0}
    for story_id, articles in db.story_members(db_path).items():
        stats["stories"] += 1
        by_side = split_by_side(articles, ratings)
        if len(by_side) < 2:
            stats["single_side_skipped"] += 1
            continue
        stats["multi_side"] += 1
        key = story_key(a["id"] for a in articles)
        framed_any = False
        for side in by_side:
            cached = db.get_framing(key, side, db_path)
            if cached and cached["valid"]:
                stats["sides_cached"] += 1
                if cached["story_id"] != story_id:
                    db.set_framing_story_id(key, side, story_id, db_path)
                continue
            result = frame_side(side, by_side, usage, client)
            if result["text"] is None:
                stats["no_answer"] += 1   # API error / no valid JSON: nothing stored, retried next run
                log.error("framing: no answer for story %s side %s", story_id, side)
                continue
            framed_any = True
            stats["sides_framed"] += 1
            if not result["valid"]:
                stats["flagged"] += 1
            elif result["attempts"] == 1:
                stats["first_try"] += 1
            else:
                stats["after_regeneration"] += 1
            db.save_framing({
                "story_key": key, "side": side, "story_id": story_id,
                "article_ids": json.dumps([a["id"] for a in by_side[side]]),
                "text": result["text"], "valid": result["valid"], "attempts": result["attempts"],
                "problems": json.dumps(result["problems"]) if result["problems"] else None,
                "model": config.MODEL_MAIN,
                "created_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat()}, db_path)
        stats["stories_framed"] += framed_any
    log.info("tag: %s", stats)
    return stats


def summary(stats: dict) -> str:
    return (f"framing: {stats['stories']} stories, {stats['single_side_skipped']} single-side skipped, "
            f"{stats['multi_side']} multi-side; {stats['stories_framed']} stories framed, "
            f"{stats['sides_framed']} sides framed ({stats['first_try']} valid first try, "
            f"{stats['after_regeneration']} valid after regeneration, {stats['flagged']} flagged), "
            f"{stats['sides_cached']} sides cached, {stats['no_answer']} with no answer")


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


if __name__ == "__main__":
    main()
