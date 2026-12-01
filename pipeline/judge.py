"""Stage 4b: independent faithfulness judge for AI summaries.

    result = judge_summary(summary_text, articles, usage, client=None)

The judge knows nothing about how a summary was written. It gets only the summary text and the
articles (id -> {outlet, title, abstract, body}). It splits the summary into sentences
(pipeline/citations.py) and treats every sentence as one claim:

1. No citation, or only ids that are not in `articles` -> "not_supported", without an LLM call.
2. Every other claim is checked by the LLM against ONLY the articles it cites (headline +
   abstract + body cut to config.JUDGE_BODY_CHARS): supported / partially_supported /
   not_supported, plus a one-sentence reason.
3. If a claim cites some unknown ids next to valid ones, it is judged on the valid ones, but a
   "supported" verdict is lowered to "partially_supported": a wrong citation is itself a defect.

score = supported / all claims (partial does NOT count). passed = score >= JUDGE_PASS_MIN_SCORE
(1.0: every claim must be supported).

One LLM call per summary, not one per claim. A summary has a handful of sentences that mostly
cite the same few articles, so per-claim calls would send the same source text N times (about N
times the input cost) for no extra information. Independence between claims is kept by the
prompt (each claim lists its own cited ids and must be judged only against them) and by the code
(the answer must contain exactly one verdict per claim number, or the whole judgment is None).

Returns None if the LLM gives no valid answer, so the caller can treat it as "not judged"
(never as passed).
"""
import json
import logging
from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, Field

from pipeline import config, db, llm
from pipeline.citations import CITATION, cited_ids, split_sentences

log = logging.getLogger("pipeline.judge")
PROMPT = "judge"
Verdict = Literal["supported", "partially_supported", "not_supported"]


# ---------- what the LLM must return ----------

class ClaimVerdict(BaseModel):
    index: int                      # 1-based claim number from the prompt
    verdict: Verdict
    reason: str = Field(min_length=1)


class JudgeAnswer(BaseModel):
    claims: list[ClaimVerdict]


# ---------- what judge_summary returns ----------

class Claim(BaseModel):
    sentence: str                   # the summary sentence, citations included
    cited_ids: list[str]            # as written in the sentence (may include unknown ids)
    verdict: Verdict
    reason: str


class JudgeResult(BaseModel):
    claims: list[Claim]
    n_claims: int
    n_supported: int
    score: float                    # n_supported / n_claims (0.0 if there are no claims)
    passed: bool                    # score >= config.JUDGE_PASS_MIN_SCORE (and n_claims > 0)


# ---------- helpers ----------

def truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[:limit].rsplit(" ", 1)[0] + " ..."


def format_article(article_id: str, a: dict) -> str:
    lines = [f"[{article_id}] {a.get('outlet', '')}: {a.get('title', '')}"]
    if a.get("abstract"):
        lines.append(a["abstract"])
    if a.get("body"):
        lines.append(f"Article text (first part): {truncate(a['body'], config.JUDGE_BODY_CHARS)}")
    return "\n".join(lines)


def claim_text(sentence: str) -> str:
    """The sentence without its [id] citations (they are listed separately in the prompt)."""
    return " ".join(CITATION.sub("", sentence).split())


def unique(ids: list[str]) -> list[str]:
    return list(dict.fromkeys(ids))


def make_result(claims: list[Claim]) -> JudgeResult:
    n = len(claims)
    n_supported = sum(c.verdict == "supported" for c in claims)
    score = n_supported / n if n else 0.0
    return JudgeResult(claims=claims, n_claims=n, n_supported=n_supported, score=score,
                       passed=n > 0 and score >= config.JUDGE_PASS_MIN_SCORE)


# ---------- the judge ----------

def judge_summary(summary_text: str, articles: dict[str, dict], usage: llm.Usage,
                  client=None) -> JudgeResult | None:
    sentences = split_sentences(summary_text or "")
    claims: list[Claim | None] = []
    to_check: list[tuple[int, list[str]]] = []   # (position in claims, valid cited ids)

    for i, s in enumerate(sentences):
        ids = unique(cited_ids(s))
        valid = [x for x in ids if x in articles]
        if not ids:
            claims.append(Claim(sentence=s, cited_ids=[], verdict="not_supported",
                                reason="No citation (checked automatically, no LLM call)."))
        elif not valid:
            claims.append(Claim(sentence=s, cited_ids=ids, verdict="not_supported",
                                reason="Cites only unknown article id(s): " + ", ".join(ids)
                                       + " (checked automatically, no LLM call)."))
        else:
            claims.append(None)
            to_check.append((i, valid))

    if to_check:
        cited = unique([x for _, valid in to_check for x in valid])
        numbered = "\n\n".join(
            f"Claim {n}: {claim_text(sentences[i])}\nCites: " + ", ".join(f"[{x}]" for x in valid)
            for n, (i, valid) in enumerate(to_check, 1))
        variables = {"articles": "\n\n".join(format_article(x, articles[x]) for x in cited),
                     "claims": numbered}
        answer = llm.call_json(PROMPT, variables, JudgeAnswer, config.MODEL_MAIN, usage,
                               client=client, max_tokens=config.JUDGE_MAX_TOKENS,
                               effort=config.JUDGE_EFFORT)
        if answer is None:
            return None
        by_index = {v.index: v for v in answer.claims}
        if sorted(by_index) != list(range(1, len(to_check) + 1)) or len(answer.claims) != len(to_check):
            log.error("judge: expected verdicts for claims 1..%d, got %s; not judged",
                      len(to_check), sorted(v.index for v in answer.claims))
            return None
        for n, (i, valid) in enumerate(to_check, 1):
            v = by_index[n]
            ids = unique(cited_ids(sentences[i]))
            verdict, reason = v.verdict, v.reason
            unknown = [x for x in ids if x not in articles]
            if unknown:
                reason += " Also cites unknown id(s): " + ", ".join(unknown) + "."
                if verdict == "supported":
                    verdict = "partially_supported"
            claims[i] = Claim(sentence=sentences[i], cited_ids=ids, verdict=verdict, reason=reason)

    return make_result(claims)


def save(result: JudgeResult, story_key: str, attempt: int, db_path=None, *,
         kind: str = "summary", side: str | None = None, length: str = "full") -> None:
    """Store every claim's verdict and reason (table `judgments`), for transparency.
    kind/side/length say which text was judged (a summary or one side's framing, short or full)."""
    now = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    db.save_judgments([{"story_key": story_key, "kind": kind, "side": side, "length": length,
                        "attempt": attempt, "claim_index": n,
                        "sentence": c.sentence, "cited_ids": json.dumps(c.cited_ids),
                        "verdict": c.verdict, "reason": c.reason, "model": config.MODEL_MAIN,
                        "created_at": now}
                       for n, c in enumerate(result.claims, 1)], db_path)
