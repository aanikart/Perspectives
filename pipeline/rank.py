"""Story ranking, shared by the reader app and the pipeline (so the pipeline spends money only on
the stories the page will show). Never uses which side covered a story, only how many:
1. stories covered by all three sides first (the most complete comparison for the reader),
2. then by number of distinct outlets,
3. then by recency (newest article)."""
from pipeline.ratings import BUCKETS


def rank_key(articles: list[dict], ratings: dict[str, str]) -> tuple:
    """Sort key (use reverse=True): (sides covered, distinct outlets, newest published_at)."""
    sides = {ratings.get(a["outlet"]) for a in articles} & set(BUCKETS)
    return (len(sides), len({a["outlet"] for a in articles}), max(a["published_at"] for a in articles))


def top_multi_side(stories: dict[str, list[dict]], ratings: dict[str, str], n: int) -> list[str]:
    """Ids of the n best-ranked stories covered by at least 2 sides."""
    multi = [sid for sid, arts in stories.items()
             if len({ratings.get(a["outlet"]) for a in arts} & set(BUCKETS)) >= 2]
    return sorted(multi, key=lambda sid: rank_key(stories[sid], ratings), reverse=True)[:n]
