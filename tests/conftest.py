import pytest

import app.main  # noqa: F401  loads .env first (so the fixture below wins) and app.chat after it


@pytest.fixture(autouse=True)
def no_real_llm(monkeypatch):
    """SPEC 10: no test may reach the real llm-x, even with a real key in .env."""
    monkeypatch.setenv("LLM_API_KEY", "")
    monkeypatch.setenv("LLM_BASE_URL", "")
