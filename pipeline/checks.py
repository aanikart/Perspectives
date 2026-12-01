"""One policy for every AI text the reader sees (summaries and framings, short and full).

    write -> deterministic checks -> independent judge -> (fail? regenerate ONCE with feedback)
          -> still failing? store flagged (valid = 0, never shown)

Deterministic checks (no LLM, unit-tested):
1. citations (pipeline/citations.py): every sentence cites only allowed ids (and, for framings,
   at least one of that side's ids); sentence count limit;
2. banned phrases (config.BANNED_PHRASES): no meta-talk about our data ("excerpt", "summary",
   "headline", "this group", ...), case-insensitive whole-word match;
3. framings only: no absence/comparison claims (config.ABSENCE_PHRASES: "doesn't mention",
   "leaves out", "unlike", "instead", ...), same matching; they can't be verified from our data;
4. word limit for short versions, counted without the [article_id] citations.
Then pipeline/judge.py checks every sentence against the articles it cites. A judge with no
valid answer counts as "not judged", never as passed.
"""
import logging
import re
from dataclasses import dataclass, field

from pydantic import BaseModel

from pipeline import config, judge, llm
from pipeline.citations import CITATION, check_citations, split_sentences

log = logging.getLogger("pipeline.checks")


# ---------- deterministic checks ----------

def _phrase_pattern(phrase: str) -> re.Pattern:
    words = r"\s+".join(re.escape(w) for w in phrase.split())
    return re.compile(rf"(?<!\w){words}(?!\w)", re.IGNORECASE)


BANNED_PATTERNS = [(p, _phrase_pattern(p)) for p in config.BANNED_PHRASES]
ABSENCE_PATTERNS = [(p, _phrase_pattern(p)) for p in config.ABSENCE_PHRASES]


def without_citations(text: str) -> str:
    return " ".join(CITATION.sub(" ", text or "").split())


def _found(text: str, patterns) -> list[str]:
    plain = without_citations(text).replace("\u2019", "'")   # curly apostrophe counts as '
    return [phrase for phrase, pattern in patterns if pattern.search(plain)]


def banned_phrases(text: str) -> list[str]:
    """The banned phrases found in `text` (citations are ignored), in config order."""
    return _found(text, BANNED_PATTERNS)


def absence_phrases(text: str) -> list[str]:
    """The absence/comparison phrases found in `text` (citations ignored), in config order."""
    return _found(text, ABSENCE_PATTERNS)


def word_count(text: str) -> int:
    """Words a reader sees: citations don't count, nor does punctuation left on its own."""
    return sum(1 for token in without_citations(text).split() if re.search(r"\w", token))


@dataclass
class Rules:
    """What a text must satisfy before it goes to the judge."""
    allowed_ids: set
    required_ids: set | None = None      # every sentence must cite one of these (framings)
    max_sentences: int | None = None
    min_sentences: int = 1
    max_words: int | None = None
    positive_only: bool = False          # framings: no absence/comparison claims


def check_text(text: str, rules: Rules) -> list[dict]:
    """All deterministic problems as {sentence, reason}; empty list = passed."""
    problems = list(check_citations(text, rules.allowed_ids, rules.required_ids,
                                    rules.max_sentences).problems)
    n = len(split_sentences(text or ""))
    if 0 < n < rules.min_sentences:
        problems.append({"sentence": "", "reason": f"{n} sentence(s), at least {rules.min_sentences} required"})
    if rules.max_words is not None and word_count(text) > rules.max_words:
        problems.append({"sentence": "", "reason": f"{word_count(text)} words, at most "
                                                   f"{rules.max_words} allowed (citations not counted)"})
    for phrase in banned_phrases(text):
        problems.append({"sentence": "", "reason": f'uses the banned word/phrase "{phrase}": describe '
                                                   "what the outlets report, not our data or the text you were given"})
    if rules.positive_only:
        for phrase in absence_phrases(text):
            problems.append({"sentence": "", "reason": f'uses "{phrase}", an absence or comparison claim: '
                                                       "say only what these outlets' coverage emphasizes or "
                                                       "reports, never what it leaves out or how it differs "
                                                       "from other coverage"})
    return problems


def judge_problems(verdict: judge.JudgeResult | None) -> list[dict]:
    if verdict is None:
        return [{"sentence": "", "reason": "the faithfulness check could not be completed"}]
    if verdict.passed:
        return []
    out = [{"sentence": c.sentence, "reason": f"judged {c.verdict}: {c.reason}"}
           for c in verdict.claims if c.verdict != "supported"]
    return out or [{"sentence": "", "reason": "no claims to judge"}]


def feedback_for(text: str, problems: list[dict]) -> str:
    lines = ["\nYour previous answer did not pass the checks:", f"  {text}", "Problems:"]
    lines += [f"- {p['reason']}" + (f"\n  Sentence: \"{p['sentence']}\"" if p["sentence"] else "")
              for p in problems]
    lines.append("Write a new answer that follows every rule. Drop or reword any sentence the "
                 "cited articles do not clearly state.\n")
    return "\n".join(lines)


# ---------- the loop ----------

@dataclass
class Task:
    """One text to write: which prompt, what JSON field holds the text, and its rules."""
    prompt: str                      # prompts/<prompt>.md
    schema: type[BaseModel]
    text_field: str                  # e.g. "summary" or "framing"
    variables: dict                  # prompt variables except {feedback}
    rules: Rules
    sources: dict                    # id -> article: what the judge may read
    judge_step: str                  # usage label for this task's judge calls
    max_tokens: int = 4096
    effort: str = "medium"


@dataclass
class Result:
    text: str | None = None          # None = the model never gave a usable answer
    valid: int = 0
    attempts: int = 0
    verdict: judge.JudgeResult | None = None    # judge result of the stored attempt
    problems: list = field(default_factory=list)
    answer: BaseModel | None = None             # parsed answer of the stored attempt (e.g. topic)
    judged: list = field(default_factory=list)  # (attempt, JudgeResult | None) for every attempt


def judge_with_label(text: str, sources: dict, usage: llm.Usage, step: str, client) -> judge.JudgeResult | None:
    """Run the judge, booking its tokens under `step` (e.g. "judge:framing_short") so the cost
    of judging each kind of text is visible separately."""
    own = llm.Usage()
    verdict = judge.judge_summary(text, sources, own, client=client)
    for (_, model), c in own.counts.items():
        total = usage.counts.setdefault((step, model), {"calls": 0, "input_tokens": 0, "output_tokens": 0})
        for k in total:
            total[k] += c[k]
    return verdict


def write_checked(task: Task, usage: llm.Usage, client=None, judge_client=None) -> Result:
    """Write, check and judge one text; regenerate once on any failure, then give up (flagged)."""
    judge_client = judge_client if judge_client is not None else client
    feedback, last = "", Result()
    for attempt in (1, 2):
        answer = llm.call_json(task.prompt, {**task.variables, "feedback": feedback}, task.schema,
                               config.MODEL_MAIN, usage, client=client,
                               max_tokens=task.max_tokens, effort=task.effort)
        if answer is None:   # API error or invalid JSON twice: keep the previous attempt, if any
            return last
        text = getattr(answer, task.text_field).strip()
        problems = check_text(text, task.rules)
        verdict = judge_with_label(text, task.sources, usage, task.judge_step, judge_client)
        problems += judge_problems(verdict)
        last = Result(text=text, valid=int(not problems), attempts=attempt, verdict=verdict,
                      problems=problems, answer=answer, judged=last.judged + [(attempt, verdict)])
        if not problems:
            return last
        log.warning("%s failed on attempt %d: %s", task.prompt, attempt, problems)
        feedback = feedback_for(text, problems)
    return last


# ---------- stats (same numbers for every kind of text) ----------

VERDICTS = ("supported", "partially_supported", "not_supported")


def new_stats() -> dict:
    return {"items": 0, "cached": 0, "first_try": 0, "after_regeneration": 0, "flagged": 0,
            "no_answer": 0, "not_judged": 0,            # not_judged = attempts the judge returned None
            "claims_final": {v: 0 for v in VERDICTS},   # verdicts of the stored attempt
            "claims_all": {v: 0 for v in VERDICTS}}     # verdicts of every attempt


def record(stats: dict, result: Result) -> None:
    """Count one freshly written item (not a cache hit)."""
    for _, verdict in result.judged:
        if verdict is None:
            stats["not_judged"] += 1
        else:
            for c in verdict.claims:
                stats["claims_all"][c.verdict] += 1
    if result.text is None:
        stats["no_answer"] += 1
        return
    stats["items"] += 1
    if result.verdict is not None:
        for c in result.verdict.claims:
            stats["claims_final"][c.verdict] += 1
    if not result.valid:
        stats["flagged"] += 1
    elif result.attempts == 1:
        stats["first_try"] += 1
    else:
        stats["after_regeneration"] += 1


def claims_line(label: str, counts: dict) -> str:
    total = sum(counts.values())
    pct = f"{100 * counts['supported'] / total:.1f}%" if total else "n/a"
    return (f"    claims ({label}): {total} total, {counts['supported']} supported, "
            f"{counts['partially_supported']} partially supported, "
            f"{counts['not_supported']} not supported; {pct} supported")


def stats_lines(label: str, stats: dict) -> list[str]:
    return [f"  {label}: {stats['items']} written ({stats['first_try']} valid first try, "
            f"{stats['after_regeneration']} valid after regeneration, {stats['flagged']} flagged), "
            f"{stats['cached']} cached, {stats['no_answer']} with no answer, "
            f"{stats['not_judged']} attempts not judged",
            claims_line("final stored attempts", stats["claims_final"]),
            claims_line("all attempts", stats["claims_all"])]


def usage_by_step(usage: llm.Usage) -> str:
    return "\n".join(
        f"  {step} ({model}): {c['calls']} calls, {c['input_tokens']} input + {c['output_tokens']} "
        f"output tokens, est. ${usage.cost(model, c['input_tokens'], c['output_tokens']):.4f}"
        for (step, model), c in sorted(usage.counts.items()))
