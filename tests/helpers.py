import json
from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"


def load_fixture(name: str) -> dict:
    path = FIXTURES / name
    if not path.exists():
        pytest.skip(f"fixture {name} missing; run `python -m scripts.save_fixtures` with API keys in .env")
    return json.loads(path.read_text(encoding="utf-8"))
