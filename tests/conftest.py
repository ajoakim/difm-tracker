import json
from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"


def _load(name: str):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


@pytest.fixture(scope="session")
def track_history_payload() -> dict:
    """Verbatim /v1/di/track_history response, trimmed to 10 channels."""
    return _load("track_history.json")


@pytest.fixture(scope="session")
def channels_payload() -> list:
    """Verbatim /v1/di/channels response, trimmed to 12 channels."""
    return _load("channels.json")
