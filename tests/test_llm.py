"""llm-x client (SPEC 8.4, 10.1 C7, L1). No network: parse() gets fake lines, chat() a MockTransport."""
import asyncio
import json
import os

import httpx
import pytest

from app import llm

DONE = "data: [DONE]"


def test_parse_folds_tokens_and_counts():
    lines = [
        'data: {"event": "tokens_input", "input": 3400, "max_input": 32768}',
        "",
        'data: {"type": "token", "text": "{\\"answer\\": "}',
        'data: {"type": "token", "text": "\\"네\\"}"}',
        'data: {"event": "tokens_output", "output": 7, "tps": 41.5}',
        DONE,
        'data: {"type": "token", "text": "after done"}',
    ]
    assert llm.parse(lines) == {"text": '{"answer": "네"}', "input_tokens": 3400,
                                "output_tokens": 7, "tps": 41.5}


def test_parse_tps_missing_is_none():
    assert llm.parse(['data: {"event": "tokens_output", "output": 7}', DONE])["tps"] is None


@pytest.mark.parametrize("line", [
    "data: {not json",                                           # C7
    'data: {"event": "tokens_input", "max_input": 32768}',       # C7: input missing
    'data: {"type": "error"}',
    'data: {"event": "tokens_input", "input": 32768, "max_input": 32768}',  # silent truncation
    'data: {"type": "token"}',
    'data: {"type": "token", "text": 5}',                        # TypeError inside
    "data: [1, 2]",
])
def test_parse_raises(line):
    with pytest.raises(RuntimeError):
        llm.parse(['data: {"type": "token", "text": "a"}', line, DONE])


def test_parse_raises_when_done_never_comes():  # a cut stream is a gateway error, not broken JSON
    with pytest.raises(RuntimeError):
        llm.parse(['data: {"type": "token", "text": "{\\"answer\\": \\"네"}'])


def test_tests_never_see_a_real_key():  # SPEC 10.1 D2
    assert os.environ["LLM_API_KEY"] == "" and os.environ["LLM_BASE_URL"] == ""


def fake_gateway(monkeypatch, seen):
    def handler(request):
        seen.append(request)
        body = "\n\n".join([
            'data: {"event": "tokens_input", "input": 10, "max_input": 32768}',
            'data: {"type": "token", "text": "hi"}',
            'data: {"event": "tokens_output", "output": 1, "tps": 20.0}',
            DONE,
        ])
        return httpx.Response(200, text=body)

    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    monkeypatch.setenv("LLM_BASE_URL", "https://llmx.test/v1/")
    monkeypatch.setenv("LLM_API_KEY", "k123")


@pytest.mark.parametrize("thinking, expected", [("", False), ("0", False), ("1", True)])
def test_chat_request_format(monkeypatch, thinking, expected):  # L1
    seen = []
    fake_gateway(monkeypatch, seen)
    monkeypatch.setenv("LLM_THINKING", thinking)
    messages = [{"role": "system", "content": "지시문"}, {"role": "user", "content": "교환학생 공지 있어?"},
                {"role": "system", "content": "도구 결과"}]  # the agent's three messages, in order

    result = asyncio.run(llm.chat(messages))

    req = seen[0]
    assert req.method == "POST"
    assert str(req.url) == "https://llmx.test/v1/chat"
    assert req.headers["Authorization"] == "Bearer k123"
    assert json.loads(req.content) == {"messages": messages, "stream": True,
                                       "web_search": False, "thinking_enabled": expected}
    assert result["text"] == "hi"
    assert (result["input_tokens"], result["output_tokens"], result["tps"]) == (10, 1, 20.0)
    assert result["seconds"] >= 0


def test_chat_http_error(monkeypatch):
    real = httpx.AsyncClient
    transport = httpx.MockTransport(lambda request: httpx.Response(502))
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(transport=transport, **kw))
    monkeypatch.setenv("LLM_BASE_URL", "https://llmx.test")
    monkeypatch.setenv("LLM_API_KEY", "k123")
    with pytest.raises(httpx.HTTPError):
        asyncio.run(llm.chat([{"role": "user", "content": "q"}]))


@pytest.mark.parametrize("base, key", [("", ""), ("https://llmx.test", ""), ("", "k123")])
def test_chat_without_key_or_url_raises_at_call_time(monkeypatch, base, key):
    # The import above already ran with both cleared by conftest.
    monkeypatch.setenv("LLM_BASE_URL", base)
    monkeypatch.setenv("LLM_API_KEY", key)
    with pytest.raises(RuntimeError):
        asyncio.run(llm.chat([{"role": "user", "content": "q"}]))
