"""Fetch one real response from each API and save it to tests/fixtures/.

Usage: python -m scripts.save_fixtures   (needs NYT_API_KEY and GUARDIAN_API_KEY in .env)
Any copy of an API key inside the response is replaced with "REDACTED" before saving.
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from pipeline import config  # noqa: E402
from pipeline.ingest import guardian, nyt  # noqa: E402

FIXTURES = ROOT / "tests" / "fixtures"


def save(name: str, raw: dict, key: str) -> None:
    text = json.dumps(raw, indent=2, ensure_ascii=False)
    if key:
        text = text.replace(key, "REDACTED")
    (FIXTURES / name).write_text(text, encoding="utf-8")
    print(f"saved tests/fixtures/{name}")


def main() -> None:
    FIXTURES.mkdir(parents=True, exist_ok=True)
    jobs = [
        ("nyt_topstories.json", config.NYT_API_KEY, nyt.fetch_raw),
        ("guardian_search.json", config.GUARDIAN_API_KEY, guardian.fetch_raw),
    ]
    for name, key, fetch_raw in jobs:
        if not key:
            print(f"skipping {name}: API key missing in .env")
            continue
        try:
            save(name, fetch_raw(), key)
        except Exception as exc:
            print(f"failed {name}: {type(exc).__name__}")


if __name__ == "__main__":
    main()
