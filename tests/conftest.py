import os

import pytest

import app.main  # noqa: F401  loads .env first and app.chat after it

# SPEC 10.1 D2: no test may reach the real llm-x, even with a real key in .env.
os.environ["LLM_API_KEY"] = os.environ["LLM_BASE_URL"] = ""


@pytest.fixture(autouse=True)
def no_real_llm(monkeypatch):
    """Empty again for every test (SPEC 10), whatever an earlier one set."""
    monkeypatch.setenv("LLM_API_KEY", "")
    monkeypatch.setenv("LLM_BASE_URL", "")
