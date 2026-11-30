import json
from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"


def load_fixture(name: str) -> dict:
    path = FIXTURES / name
    if not path.exists():
        pytest.skip(f"fixture {name} missing; run `python -m scripts.save_fixtures` with API keys in .env")
    return json.loads(path.read_text(encoding="utf-8"))


def load_fixture_text(name: str) -> str:
    """Raw text fixture (e.g. an RSS feed under tests/fixtures/rss/)."""
    path = FIXTURES / name
    if not path.exists():
        pytest.skip(f"fixture {name} missing; run `python -m scripts.save_fixtures`")
    return path.read_text(encoding="utf-8")
