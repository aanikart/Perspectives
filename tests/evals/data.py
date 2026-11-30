"""The only way evals load the clustering data: frozen files, never the live database."""
import csv
import json
from pathlib import Path

EVALS = Path(__file__).parent
PAIRS_PATH = EVALS / "cluster_pairs.csv"
ARTICLES_PATH = EVALS / "cluster_articles.json"


def load_cluster_pairs() -> list[dict]:
    """Labeled pairs: id_a, outlet_a, headline_a, id_b, outlet_b, headline_b, same_event."""
    with open(PAIRS_PATH, encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def load_cluster_articles() -> dict[str, dict]:
    """Frozen articles by id: {id: {id, outlet, headline, abstract, published_at}}."""
    articles = json.loads(ARTICLES_PATH.read_text(encoding="utf-8"))
    return {a["id"]: a for a in articles}
