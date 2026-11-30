"""Export article pairs for hand-labeling: `python -m tests.evals.make_cluster_pairs`.

Writes tests/evals/cluster_pairs.csv with a blank `same_event` column for a human to fill in
(yes/no). The labeled file is the ground truth for the clustering eval (precision/recall).

How pairs are picked (both groups: different outlets only, no pair appears twice):
- ~1/3 "likely matches": headlines that share at least 2 content words (stopwords removed),
  so the set contains enough true matches to measure recall. Most-overlapping pairs first,
  and each article appears in at most one likely pair.
- ~2/3 random pairs, which are mostly non-matches, as in a real day's news.
The rows are shuffled so the labeler can't tell which group a pair came from.
A fixed seed makes the export reproducible from the same database.
"""
import csv
import random
import re
import sqlite3
from itertools import combinations
from pathlib import Path

from pipeline import config

N_PAIRS = 100
N_LIKELY = N_PAIRS // 3
MIN_SHARED = 2
SEED = 42
OUT = Path(__file__).parent / "cluster_pairs.csv"
COLUMNS = ["id_a", "outlet_a", "headline_a", "id_b", "outlet_b", "headline_b", "same_event"]

STOPWORDS = set("""
a an and are as at be been but by for from has have he her his how in into is it its new news
of on or over says say said she than that the their they this to up was we were what when who
why will with after about more not you your our us live latest just could would can may out
""".split())


def keywords(headline: str) -> set[str]:
    words = re.findall(r"[a-z][a-z'-]+", headline.lower())
    return {w.strip("'-") for w in words if len(w) > 2 and w not in STOPWORDS}


def load_articles(db_path=None) -> list[dict]:
    conn = sqlite3.connect(db_path or config.DB_PATH)
    conn.row_factory = sqlite3.Row
    rows = conn.execute("SELECT id, outlet, title FROM articles ORDER BY id").fetchall()
    return [dict(r) for r in rows]


def make_pairs(articles: list[dict], n_pairs: int = N_PAIRS, n_likely: int = N_LIKELY,
               seed: int = SEED) -> list[tuple[dict, dict]]:
    rng = random.Random(seed)
    kw = {a["id"]: keywords(a["title"]) for a in articles}
    key = lambda a, b: tuple(sorted((a["id"], b["id"])))

    # 1. Likely matches: most shared keywords first; ties broken randomly (but reproducibly).
    scored = []
    for a, b in combinations(articles, 2):
        if a["outlet"] == b["outlet"]:
            continue
        shared = len(kw[a["id"]] & kw[b["id"]])
        if shared >= MIN_SHARED:
            scored.append((shared, rng.random(), a, b))
    scored.sort(key=lambda s: (-s[0], s[1]))
    # Each article is used in at most one likely pair, so one busy topic (e.g. a pile of
    # Cyber Monday deal posts) can't fill the whole group.
    likely, seen, used = [], set(), set()
    for _, _, a, b in scored:
        if len(likely) == n_likely:
            break
        if a["id"] in used or b["id"] in used:
            continue
        likely.append((a, b))
        seen.add(key(a, b))
        used |= {a["id"], b["id"]}

    # 2. Random pairs from different outlets, skipping any pair already chosen.
    random_pairs = []
    while len(likely) + len(random_pairs) < n_pairs:
        a, b = rng.sample(articles, 2)
        if a["outlet"] == b["outlet"] or key(a, b) in seen:
            continue
        random_pairs.append((a, b))
        seen.add(key(a, b))

    pairs = likely + random_pairs
    rng.shuffle(pairs)
    return pairs


def has_labels(path: Path) -> bool:
    if not path.exists():
        return False
    with open(path, encoding="utf-8-sig", newline="") as f:
        return any((r.get("same_event") or "").strip() for r in csv.DictReader(f))


def write_csv(pairs, path: Path = OUT) -> None:
    if has_labels(path):  # never overwrite hand labels
        raise SystemExit(f"{path} already has labels; move it aside to export new pairs")
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(COLUMNS)
        for a, b in pairs:
            w.writerow([a["id"], a["outlet"], a["title"], b["id"], b["outlet"], b["title"], ""])


def main() -> None:
    articles = load_articles()
    pairs = make_pairs(articles)
    write_csv(pairs)
    print(f"wrote {len(pairs)} pairs from {len(articles)} articles to {OUT}")


if __name__ == "__main__":
    main()
