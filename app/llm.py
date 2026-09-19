"""llm-x gateway client (SPEC 8.4). Tier 1 calls it only from the chat tab."""
import json
import os
import time

import httpx
from dotenv import load_dotenv

load_dotenv()


def parse(lines) -> dict:
    """Fold the gateway's SSE lines into {text, input_tokens, output_tokens, tps}.

    Raises RuntimeError on an error event, on input >= max_input (the gateway
    truncates past it without saying so), on a line it cannot read, or when
    [DONE] never comes (a cut stream).
    """
    out = {"text": "", "input_tokens": 0, "output_tokens": 0, "tps": None}
    for line in lines:
        if not line.startswith("data:"):
            continue  # blank separators between events
        data = line[5:].strip()
        if data == "[DONE]":
            return out
        try:
            ev = json.loads(data)
            if ev.get("type") == "error":
                raise RuntimeError(f"llm-x error event: {data}")
            if ev.get("type") == "token":
                out["text"] += ev["text"]
            elif ev.get("event") == "tokens_input":
                out["input_tokens"] = ev["input"]
                if ev["input"] >= ev["max_input"]:
                    raise RuntimeError(f"llm-x input {ev['input']} reached max_input {ev['max_input']}")
            elif ev.get("event") == "tokens_output":
                out["output_tokens"] = ev["output"]
                out["tps"] = ev.get("tps")
        except (ValueError, KeyError, TypeError, AttributeError) as e:
            raise RuntimeError(f"unreadable llm-x line: {line!r}") from e
    raise RuntimeError("llm-x stream ended without [DONE]")


async def chat(messages: list[dict]) -> dict:
    """One gateway call, always streamed: Cloudflare cuts non-streaming calls at ~100 s.

    Returns {text, input_tokens, output_tokens, tps, seconds}. Raises RuntimeError
    (no key, error event, max_input) or httpx.HTTPError. Cancelling closes the connection.
    """
    base, key = os.environ.get("LLM_BASE_URL"), os.environ.get("LLM_API_KEY")
    if not base or not key:  # checked per call, so the server starts without a key
        raise RuntimeError("LLM_BASE_URL and LLM_API_KEY must be set")
    body = {
        "messages": messages,
        "stream": True,
        "web_search": False,
        "thinking_enabled": os.environ.get("LLM_THINKING") == "1",
    }
    start = time.monotonic()
    async with httpx.AsyncClient(timeout=60) as client:
        async with client.stream("POST", base.rstrip("/") + "/chat", json=body,
                                 headers={"Authorization": f"Bearer {key}"}) as r:
            r.raise_for_status()
            # ponytail: parses after the stream ends, so a max_input overflow fails only after
            # generation; parse line by line if that wait matters.
            out = parse([line async for line in r.aiter_lines()])
    return {**out, "seconds": round(time.monotonic() - start, 2)}
