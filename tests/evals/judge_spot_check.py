"""Export random judged claims as a template for the human spot-checks of the faithfulness judge.

    python -m tests.evals.judge_spot_check            # 20 claims -> tests/evals/spot_checks.md
    python -m tests.evals.judge_spot_check --n 20 --seed 1

Reads the `judgments` table (written by pipeline/judge.py) and the cited articles. For each
sampled claim it shows the sentence, the cited source text (exactly what the judge saw: headline,
abstract, body cut to JUDGE_BODY_CHARS), the judge's verdict and reason, and a blank
"Human verdict" line to fill in by hand. Afterwards, count how often human and judge agree.

Refuses to overwrite a spot_checks.md in which any human verdict is already filled in.
"""
import argparse
import json
import random
from pathlib import Path

from pipeline import config, db
from pipeline.judge import format_article

OUT = Path(__file__).parent / "spot_checks.md"
BLANK = "**Human verdict:** ____"


def sample_claims(judgments: list[dict], n: int, seed: int) -> list[dict]:
    """n random claims, latest attempt per story only (the summary that is actually kept)."""
    latest: dict[str, int] = {}
    for j in judgments:
        latest[j["story_key"]] = max(latest.get(j["story_key"], 0), j["attempt"])
    pool = [j for j in judgments if j["attempt"] == latest[j["story_key"]]]
    return random.Random(seed).sample(pool, min(n, len(pool)))


def render(claims: list[dict], articles: dict[str, dict], seed: int) -> str:
    out = ["# Faithfulness judge: human spot-checks", "",
           f"{len(claims)} random judged claims (seed {seed}), from `python -m tests.evals.judge_spot_check`.",
           "For each claim, read ONLY the cited source text and write your own verdict",
           "(supported / partially_supported / not_supported) before looking at the judge's.",
           "Partially supported does not count as supported.", ""]
    for n, c in enumerate(claims, 1):
        ids = json.loads(c["cited_ids"])
        out += [f"## {n}. story `{c['story_key']}`, attempt {c['attempt']}, claim {c['claim_index']}", "",
                f"**Claim:** {c['sentence']}", "", "**Cited source text:**", ""]
        for i in ids:
            text = format_article(i, articles[i]) if i in articles else f"[{i}] (not found)"
            out += ["> " + line for line in text.splitlines()] + [""]
        out += [f"**Judge verdict:** {c['verdict']} ({c['reason']})", "", BLANK, ""]
    return "\n".join(out)


def export(n: int = 20, seed: int = 0, db_path=None, out: Path = OUT) -> int:
    if out.exists() and any(line.startswith("**Human verdict:**") and line.strip() != BLANK
                            for line in out.read_text(encoding="utf-8").splitlines()):
        raise SystemExit(f"{out} already has human verdicts; not overwriting")
    claims = sample_claims(db.all_judgments(db_path), n, seed)
    ids = {i for c in claims for i in json.loads(c["cited_ids"])}
    out.write_text(render(claims, db.articles_by_id(ids, db_path), seed), encoding="utf-8")
    return len(claims)


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--n", type=int, default=20)
    p.add_argument("--seed", type=int, default=0)
    args = p.parse_args()
    print(f"wrote {export(args.n, args.seed)} claims to {OUT} (db: {config.DB_PATH})")


if __name__ == "__main__":
    main()
