"""Outlet lean ratings from data/outlet_ratings.csv (hand-made from AllSides).

AllSides uses a 5-point scale (Left, Lean Left, Center, Lean Right, Right); we collapse it
into 3 buckets (left, center, right) in the CSV's `bucket` column.
"""
import csv
from pathlib import Path

from pipeline import config

RATINGS_PATH = config.ROOT / "data" / "outlet_ratings.csv"
BUCKETS = ("left", "center", "right")


def load_rows(path: Path | str = RATINGS_PATH) -> list[dict]:
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def load_ratings(path: Path | str = RATINGS_PATH) -> dict[str, str]:
    """Return {outlet name: bucket}, e.g. {"Fox News": "right"}."""
    return {row["outlet"]: row["bucket"] for row in load_rows(path)}
