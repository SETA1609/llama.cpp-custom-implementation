import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fake_llama import FakeLlama  # noqa: E402


@pytest.fixture
def fake():
    with FakeLlama() as f:
        yield f
