"""Strict citation checks for AI-written text (framing now, synthesis later).

Rule: every sentence carries at least one citation like [article_id], and every cited id is one
we gave the model. Several ids may be written as [a][b] or [a, b].

Sentence splitting is deliberately simple and explainable:
- A sentence ends at . ! or ? (plus any closing quote/bracket and any citations right after it),
  followed by whitespace or the end of the text.
- A period after a title (Mr., Sen., Dr., ...), an initial (J.), or an acronym (U.S.) is NOT an
  end, unless a citation follows it: citations close sentences in our format, so
  "... imposed by the U.S. [id]" ends there.
- A period closed by ")" (as in "(D-Md.)") is not an end unless a citation follows.
- Decimals (3.5) never split, because a boundary needs whitespace after the period.
Known limit: an UNcited sentence that ends in an abbreviation is joined to the next sentence.
"""
import re
from dataclasses import dataclass, field

ABBREVIATIONS = {"mr.", "mrs.", "ms.", "dr.", "jr.", "sr.", "st.", "rep.", "sen.", "gov.",
                 "gen.", "lt.", "col.", "sgt.", "prof.", "rev.", "vs.", "no.", "etc.", "inc.",
                 "corp.", "co.", "ltd.", "jan.", "feb.", "aug.", "sept.", "oct.", "nov.", "dec."}
ACRONYM = re.compile(r"^(?:[A-Za-z]\.)+$")   # J.  U.S.  U.K.  U.N.  D.C.
CITATION = re.compile(r"\[([^\[\]]+)\]")
# punctuation, closing quotes/brackets, then any citations, then whitespace or end of text
BOUNDARY = re.compile(r"[.!?][\"'”’)]*((?:\s*\[[^\[\]]+\])*)(?=\s|$)")


def split_sentences(text: str) -> list[str]:
    sentences, start = [], 0
    for m in BOUNDARY.finditer(text):
        has_citation = bool(m.group(1).strip())
        # "(D-Md.)": a period closed by ")" ends a parenthetical, not the sentence
        if not has_citation and text[m.start()] == "." and text[m.start() + 1:m.end()].startswith(")"):
            continue
        if not has_citation and text[m.start()] == ".":
            word = text[start:m.start() + 1].split()[-1].lstrip("\"'“‘(")
            if word.lower() in ABBREVIATIONS or ACRONYM.match(word):
                continue
        sentence = text[start:m.end()].strip()
        if sentence:
            sentences.append(sentence)
        start = m.end()
    rest = text[start:].strip()
    if rest:
        sentences.append(rest)
    return sentences


def cited_ids(sentence: str) -> list[str]:
    return [i.strip() for group in CITATION.findall(sentence) for i in group.split(",") if i.strip()]


@dataclass
class CitationCheck:
    sentences: list[str]
    problems: list[dict] = field(default_factory=list)  # {sentence, reason}

    @property
    def ok(self) -> bool:
        return not self.problems


def check_citations(text: str, allowed_ids, required_ids=None,
                    max_sentences: int | None = None) -> CitationCheck:
    """Check every sentence of `text`.
    allowed_ids:  every cited id must be one of these.
    required_ids: if given, every sentence must cite at least one of these (e.g. this side's
                  articles), not only other allowed ids.
    max_sentences: if given, more sentences than this is a problem too."""
    allowed = set(allowed_ids)
    required = set(required_ids) if required_ids is not None else None
    sentences = split_sentences(text or "")
    check = CitationCheck(sentences)
    if not sentences:
        check.problems.append({"sentence": "", "reason": "empty text"})
    if max_sentences is not None and len(sentences) > max_sentences:
        check.problems.append({"sentence": "", "reason":
                               f"{len(sentences)} sentences, at most {max_sentences} allowed"})
    for s in sentences:
        ids = cited_ids(s)
        if not ids:
            check.problems.append({"sentence": s, "reason": "no citation"})
            continue
        unknown = [i for i in ids if i not in allowed]
        if unknown:
            check.problems.append({"sentence": s, "reason": "unknown id(s): " + ", ".join(unknown)})
        elif required is not None and not set(ids) & required:
            check.problems.append({"sentence": s, "reason": "cites none of this side's articles"})
    return check
