"""Ask agent and /api/chat (SPEC 8.4, 10.1 C1-C9). The LLM is a fake that returns set replies in order."""
import asyncio
import json
import sqlite3
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from app import chat, db, llm
from app.main import app

PROFILE = {"status": "재학", "semesters": 5, "major": "경영학부", "gpa": 3.52, "interests": ["장학"],
           "langs": {"TOEIC": "850"}, "history": {"외국인 유학생": False}}
GPA3 = {"id": "c1", "type": "gpa", "label": "평균 학점", "need": "3.0 이상",
        "params": {"min": 3.0, "scope": "cumulative"}, "source_id": 1, "quote": "3.0 이상"}


def add_card(conn, key, title, raw="", apply_end="2026-03-20", conds=(), posted="2026-03-02", **cols):
    conn.execute("INSERT INTO notice VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                 (key, "hq", "hq", f"https://x/{key}", title, posted, None, raw, "[]", "h", "2026-09-16"))
    row = {"notice_key": key, "title": title, "sub": "부제", "dept": "국제교류팀", "category": "국제교류",
           "apply_end": apply_end, "conditions": json.dumps(list(conds), ensure_ascii=False),
           "fields": json.dumps([["제출 서류", "신청서"]], ensure_ascii=False), "check_ok": 1,
           "interpreted_by": "claude-prep"} | cols
    conn.execute(f"INSERT INTO card ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", list(row.values()))
    conn.execute("INSERT INTO raw_source (notice_key, ord, kind, label, url, text) VALUES (?, 1, 'body', '본문', ?, ?)",
                 (key, f"https://x/{key}", raw))
    conn.commit()


@pytest.fixture
def conn(tmp_path, monkeypatch):
    path = str(tmp_path / "chat.db")
    monkeypatch.setenv("DB_PATH", path)
    monkeypatch.setenv("DEMO_TODAY", "2026-03-16")
    db.init(path)
    c = db.connect(path)
    add_card(c, "hq:1", "교환학생 프로그램", "해외 대학 파견", conds=[GPA3])
    add_card(c, "hq:2", "성적 장학금", "등록금 감면", apply_end="2026-03-16", category="장학")
    add_card(c, "hq:3", "지난 교환학생 모집", "마감된 공지", apply_end="2026-03-15")
    add_card(c, "hq:4", "봄 캠프", "곧 시작", apply_start="2026-03-17", apply_end="2026-03-30")
    add_card(c, "hq:5", "글로벌 버디", "교환학생과 함께하는 활동", apply_end="2026-03-18")
    add_card(c, "hq:6", "점검 전 교환학생", "미점검", check_ok=None)
    # Out of the tools' scope too, though open and matching "교환학생" (see OUT_OF_SCOPE).
    add_card(c, "hq:7", "숨긴 교환학생", hidden=1)
    add_card(c, "hq:8", "연결된 교환학생", linked_to="hq:1")
    add_card(c, "hq:9", "내일 올라올 교환학생", posted="2026-03-17")
    add_card(c, "hq:10", "새 교환학생 모집", apply_end="2026-03-25", demo_new=1)  # until revealed
    c.execute("INSERT INTO student (id, profile, created_at) VALUES ('s1', ?, '2026-03-16')",
              (json.dumps(PROFILE, ensure_ascii=False),))
    c.commit()
    yield c
    c.close()


def student(conn):
    return conn.execute("SELECT * FROM student WHERE id = 's1'").fetchone()


def fake_llm(monkeypatch, replies):
    """llm.chat returns replies in order (dicts become JSON). Returns the messages of each call."""
    calls = []

    async def fake(messages):
        calls.append(messages)
        r = replies.pop(0)
        return {"text": r if isinstance(r, str) else json.dumps(r, ensure_ascii=False)}

    monkeypatch.setattr(llm, "chat", fake)
    return calls


async def collect(conn, question):
    return [e async for e in chat.run(conn, student(conn), question)]


def run(conn, monkeypatch, replies, question="교환학생 공지 있어?"):
    """Run one question against replies. Returns (events, messages per call)."""
    calls = fake_llm(monkeypatch, replies)
    return asyncio.run(collect(conn, question)), calls


def tool(name, **args):
    return {"tool": name, "args": args}


def said(text="있어요.", refs=(), **extra):
    return {"answer": text, "refs": list(refs), "found": True, **extra}


def misses(conn):
    return [tuple(r) for r in conn.execute("SELECT student_id, question FROM chat_miss")]


def test_c1_empty_search_gives_open_cards_by_deadline(conn):
    hits, detail, keys = chat.search_notices(conn, student(conn), {"query": ""})
    assert keys == ["hq:2", "hq:5", "hq:1"]  # deadline today included; closed, not started, unchecked left out
    assert all(h["open"] for h in hits) and detail == "카드 3건"


def test_c1_empty_search_caps_at_five_and_counts_a_start_of_today(conn):
    add_card(conn, "hq:11", "오늘 시작", apply_start="2026-03-16", apply_end="2026-03-17")
    for i, end in enumerate(["2026-03-21", "2026-03-22", "2026-03-23"]):
        add_card(conn, f"hq:2{i}", f"추가 {i}", apply_end=end)
    assert chat.search_notices(conn, student(conn), {"query": ""})[2] == ["hq:2", "hq:11", "hq:5", "hq:1", "hq:20"]


OUT_OF_SCOPE = ["hq:7", "hq:8", "hq:9", "hq:10"]  # hidden, linked, posted tomorrow, unrevealed demo_new


def test_every_tool_sees_only_the_scope(conn):
    for k in ["hq:1"] + OUT_OF_SCOPE:
        conn.execute("INSERT INTO plan VALUES ('s1', ?, '2026-03-16')", (k,))
        conn.execute("INSERT INTO task_template (notice_key, ord, title, due) VALUES (?, 1, '신청서', '2026-03-18')",
                     (k,))
    conn.commit()
    s = student(conn)
    seen = set(chat.search_notices(conn, s, {"query": "교환학생"})[2] + chat.search_notices(conn, s, {"query": ""})[2]
               + chat.check_eligibility(conn, s, {})[2])
    assert seen and not seen & set(OUT_OF_SCOPE)
    with pytest.raises(ValueError):
        chat.check_eligibility(conn, s, {"notice_keys": OUT_OF_SCOPE})
    assert chat.get_plan(conn, s, {})[1:] == ("계획 1개 · 남은 할 일 1개", ["hq:1"])

    conn.execute("UPDATE student SET revealed_new = 1")
    conn.commit()
    s = student(conn)
    assert "hq:10" in chat.search_notices(conn, s, {"query": "교환학생"})[2]
    assert "hq:10" in chat.check_eligibility(conn, s, {})[2]
    assert chat.check_eligibility(conn, s, {"notice_keys": ["hq:10"]})[1] == "지원 가능"
    assert chat.get_plan(conn, s, {})[1:] == ("계획 2개 · 남은 할 일 2개", ["hq:1", "hq:10"])


@pytest.mark.parametrize("keys", [[], [f"hq:{i}" for i in range(11)], ["zz:1", "zz:2"], [1]])
def test_check_eligibility_rejects_bad_keys(conn, keys):  # 0, 11, all unknown, not strings
    with pytest.raises(ValueError):
        chat.check_eligibility(conn, student(conn), {"notice_keys": keys})


def test_check_eligibility_details_and_not_found(conn):
    result, detail, keys = chat.check_eligibility(conn, student(conn), {"notice_keys": ["hq:1", "zz:1", "hq:7"]})
    assert result["not_found"] == ["zz:1", "hq:7"] and keys == ["hq:1"] and detail == "지원 가능"
    _, detail, _ = chat.check_eligibility(conn, student(conn), {"notice_keys": ["hq:1", "hq:2", "hq:5"],
                                                                 "overrides": {"gpa": 2.8}})
    assert detail == "3건 중 2건 지원 가능"


def test_search_weights_title_and_keeps_closed_cards_marked(conn):
    hits, _, keys = chat.search_notices(conn, student(conn), {"query": "교환학생", "category": "없는 분야"})
    assert set(keys[:2]) == {"hq:1", "hq:3"} and "hq:5" in keys and "hq:6" not in keys
    assert {h["key"]: h["open"] for h in hits}["hq:3"] is False
    assert chat.search_notices(conn, student(conn), {"query": "교환학생", "category": "장학"})[2] == []


@pytest.mark.parametrize("overrides", [{"gpa": 9}, {"semesters": 4.5}, {"nickname": "x"}])
def test_c2_bad_overrides_go_back_to_the_model(conn, monkeypatch, overrides):
    events, calls = run(conn, monkeypatch, [tool("check_eligibility", notice_keys=["hq:1"], overrides=overrides),
                                            said()])
    assert [e["type"] for e in events] == ["answer"]  # no step
    assert "오류" in calls[1][2]["content"]


def test_what_if_judges_without_saving(conn, monkeypatch):
    events, _ = run(conn, monkeypatch, [tool("check_eligibility", notice_keys=["hq:1"], overrides={"gpa": 2.8}),
                                        said("안 돼요.", ["hq:1"])])
    step = events[0]
    assert step == {"type": "step", "title": "조건 대조", "tool": "check_eligibility",
                    "arg": 'notice_keys=["hq:1"], overrides={"gpa": 2.8}', "detail": "학점 0.20 부족",
                    "ms": step["ms"]}
    assert json.loads(student(conn)["profile"]) == PROFILE
    assert events[1]["refs"][0]["eligible"] is True  # refs are judged on the saved profile


def test_c3_refs_keep_only_listed_keys_from_tool_results(conn, monkeypatch):
    events, _ = run(conn, monkeypatch, [tool("search_notices", query="교환학생"),
                                        said(refs=["hq:1", "hq:3", "hq:2", "hq:1"])])
    step, ans = events
    assert (step["title"], step["arg"], step["detail"]) == ("공지 검색", 'query="교환학생"', "카드 3건")
    assert [r["key"] for r in ans["refs"]] == ["hq:1"]  # hq:3 closed, hq:2 not in the results
    assert ans["refs"][0]["rows"][0]["chip"] == "학점 3.0 이상"  # list item shape
    assert ans["src"] == "국제교류팀 공지 · 3월 2일"


def test_src_is_the_search_for_two_refs(conn, monkeypatch):
    events, _ = run(conn, monkeypatch, [tool("search_notices", query=""), said(refs=["hq:1", "hq:2"])])
    assert [r["key"] for r in events[-1]["refs"]] == ["hq:1", "hq:2"] and events[-1]["src"] == "공지 통합 검색"


def test_step_fields(conn, monkeypatch):
    conn.execute("UPDATE student SET profile = ?", (json.dumps(PROFILE | {"gpa": 3.5}, ensure_ascii=False),))
    conn.execute("INSERT INTO plan VALUES ('s1', 'hq:1', '2026-03-16')")
    conn.executemany("INSERT INTO task_template (id, notice_key, ord, title, due) VALUES (?, 'hq:1', ?, ?, '2026-03-18')",
                     [(1, 1, "성적증명서"), (2, 2, "신청서")])
    conn.execute("INSERT INTO task_done VALUES ('s1', 1)")
    conn.commit()
    replies = [tool("search_notices", query="교환학생", category=None), tool("get_profile"), tool("get_plan"), said()]

    async def slow(messages):
        await asyncio.sleep(0.05)
        return {"text": json.dumps(replies.pop(0), ensure_ascii=False)}
    monkeypatch.setattr(llm, "chat", slow)
    search, profile, plan, _ = asyncio.run(collect(conn, "내 계획 알려줘"))
    assert search["arg"] == 'query="교환학생"' and profile["arg"] == ""  # null arguments are dropped
    assert all(e["ms"] >= 30 for e in (search, profile, plan))  # from the LLM call to the tool's end
    assert profile["detail"] == "5학기 이수 · 평균 3.50"
    assert (plan["title"], plan["detail"]) == ("내 계획 불러오기", "계획 1개 · 남은 할 일 1개")


def test_c4_repeated_call_is_not_run_but_counts(conn, monkeypatch):
    events, calls = run(conn, monkeypatch, [tool("search_notices", query="교환학생"),
                                            tool("search_notices", query="교환학생", category=None),
                                            said()])
    assert [e["type"] for e in events] == ["step", "answer"] and len(calls) == 3
    assert "이미 결과가 있다" in calls[2][2]["content"]
    keys = chat.search_notices(conn, student(conn), {"query": "교환학생"})[2]
    assert f"방금 검색한 key({', '.join(keys)})로 check_eligibility" in calls[2][2]["content"]


def test_c5_last_call_says_so_and_budget_ends_in_a_miss(conn, monkeypatch):
    events, calls = run(conn, monkeypatch, [tool("search_notices", query="a"), tool("search_notices", query="b"),
                                            tool("get_profile"), tool("get_plan"), tool("search_notices", query="c")])
    assert len(calls) == 5 and [e["type"] for e in events] == ["step"] * 4 + ["answer"]
    last = calls[4][2]["content"]
    assert "이번이 마지막 답이다" in last and "도구를 부르지 말" in last  # SPEC 8.4 wording
    assert "이번이 마지막 답" not in calls[3][2]["content"]
    assert events[2]["detail"] == "5학기 이수 · 평균 3.52" and events[3]["detail"] == "계획 0개 · 남은 할 일 0개"
    assert events[-1] == {"type": "answer", "text": "공지에서 찾을 수 없어요", "refs": [], "src": "공지 통합 검색",
                          "confirm_update": None}
    assert misses(conn) == [("s1", "교환학생 공지 있어?")]


@pytest.mark.parametrize("bad", [{"tool": ["search_notices"], "args": {}}, {"tool": "find_everything", "args": {}},
                                 {"tool": "search_notices", "args": "교환학생"}])
def test_c6_bad_tool_goes_back_to_the_model(conn, monkeypatch, bad):
    events, calls = run(conn, monkeypatch, [bad, said()])
    assert [e["type"] for e in events] == ["answer"] and events[0]["text"] == "있어요."
    assert "오류" in calls[1][2]["content"]


def test_broken_json_is_retried_once(conn, monkeypatch):
    fenced = '잠깐만요.\n```json\n{"tool": "get_profile", "args": {}}\n```'
    events, calls = run(conn, monkeypatch, [fenced, "JSON이 아니에요", said()])
    assert [e["type"] for e in events] == ["step", "answer"] and len(calls) == 3
    assert "JSON 객체가 아니었다" in calls[2][2]["content"]


def test_a_good_output_resets_the_broken_count(conn, monkeypatch):
    events, calls = run(conn, monkeypatch, ["깨짐", tool("get_profile"), "또 깨짐", said()])
    assert [e["type"] for e in events] == ["step", "answer"] and events[-1]["text"] == "있어요." and len(calls) == 4


def test_broken_outputs_count_toward_the_budget(conn, monkeypatch):
    events, calls = run(conn, monkeypatch, [tool("search_notices", query="a"), "깨짐", tool("search_notices", query="b"),
                                            "깨짐", tool("get_profile"), said()])
    assert len(calls) == 5 and events[-1]["text"] == chat.MISS


@pytest.mark.parametrize("first", ["{broken", '{"x": 1}'])
def test_two_broken_in_a_row_is_a_miss(conn, monkeypatch, first):
    events, calls = run(conn, monkeypatch, [first, "no json", said()])
    assert len(calls) == 2 and events[0]["text"] == chat.MISS and len(misses(conn)) == 1


NOT_FOUND = {"answer": "", "refs": [], "found": False}


def test_found_false_is_a_miss(conn, monkeypatch):
    events, _ = run(conn, monkeypatch, [tool("get_profile"), NOT_FOUND], "학식 메뉴 뭐야?")
    assert events[-1]["text"] == chat.MISS and misses(conn) == [("s1", "학식 메뉴 뭐야?")]


def test_found_false_goes_back_before_tools_and_once_with_notices(conn, monkeypatch):
    # The real model gave up before any tool call, and while its search results held notices.
    events, calls = run(conn, monkeypatch, [NOT_FOUND, tool("search_notices", query="교환학생"), NOT_FOUND, NOT_FOUND])
    assert [e["type"] for e in events] == ["step", "answer"] and events[-1]["text"] == chat.MISS
    assert chat.FIRST in calls[1][2]["content"] and "결과에 공지" in calls[3][2]["content"]
    assert len(calls) == 4 and len(misses(conn)) == 1


def test_eligibility_without_keys_gives_eligible_open_cards(conn):
    result, detail, keys = chat.check_eligibility(conn, student(conn), {"notice_keys": None})
    assert keys == ["hq:2", "hq:5", "hq:1"] and detail == "3건 중 3건 지원 가능"  # open cards, by deadline
    _, detail, keys = chat.check_eligibility(conn, student(conn), {"notice_keys": None, "overrides": {"gpa": 2.8}})
    assert keys == ["hq:2", "hq:5"] and detail == "3건 중 2건 지원 가능"  # hq:1 needs 3.0
    assert chat.check_eligibility(conn, student(conn), {"category": "장학"})[2] == ["hq:2"]
    none = chat.check_eligibility(conn, student(conn), {"notice_keys": None, "category": "창업"})
    assert none[0] == {"summary": "모집 중인 공지 0건 중 0건에 지금 지원할 수 있다", "checked": 0, "eligible": 0, "results": []}


def test_confirm_update_passes_through_unsaved(conn, monkeypatch):
    events, _ = run(conn, monkeypatch, [said("학점을 3.8로 바꿀까요?", confirm_update={"gpa": 3.8})], "학점 3.8 됐어")
    assert events[0]["confirm_update"] == {"gpa": 3.8} and events[0]["src"] == "공지 통합 검색"
    assert json.loads(student(conn)["profile"]) == PROFILE and misses(conn) == []


def test_messages_keep_the_question_alone_in_user(conn, monkeypatch):
    _, calls = run(conn, monkeypatch, [tool("search_notices", query="교환학생"), said()])
    assert [m["role"] for m in calls[0]] == ["system", "user", "system"]
    assert calls[0][1]["content"] == "교환학생 공지 있어?"
    assert calls[1][:2] == calls[0][:2]  # results never go into the first system message
    assert '"key": "hq:1"' in calls[1][2]["content"] and chat.NEXT in calls[1][2]["content"]


# --- T14: POST /api/chat and the outside-user limits (SPEC 8.4, 10.1 C7-C9) ---

H = {"X-Student-Id": "s1"}


@pytest.fixture
def client(conn, monkeypatch):
    monkeypatch.setattr(chat, "recent", {})
    return TestClient(app)


def post(client, message="교환학생 공지 있어?"):
    r = client.post("/api/chat", json={"message": message}, headers=H)
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/x-ndjson")
    return [json.loads(line) for line in r.text.splitlines()]


def test_chat_streams_steps_then_the_answer(client, monkeypatch):
    fake_llm(monkeypatch, [tool("search_notices", query="교환학생"), said(refs=["hq:1"])])
    step, ans = post(client)
    assert step["type"] == "step" and step["detail"] == "카드 3건"
    assert ans["type"] == "answer" and ans["refs"][0]["key"] == "hq:1" and "rows" in ans["refs"][0]


@pytest.mark.parametrize("body, status", [({"message": "가" * 301}, 422), ({"message": " \n "}, 422),
                                          ({"message": 3}, 422), ({}, 422), ({"message": "가" * 300}, 200)])
def test_message_is_a_string_of_1_to_300_characters(client, monkeypatch, body, status):
    fake_llm(monkeypatch, [said()])
    assert client.post("/api/chat", json=body, headers=H).status_code == status


def test_chat_needs_a_student(client):
    assert client.post("/api/chat", json={"message": "안녕"}).status_code == 401


def test_no_llm_key_is_one_error_event(client):  # conftest empties the key
    assert post(client) == [{"type": "error", "text": "잠시 후 다시 물어봐 주세요"}]


def test_db_failure_is_one_error_event(client, monkeypatch):
    def unavailable():
        raise sqlite3.OperationalError("unable to open database file")
    monkeypatch.setattr(chat, "db", SimpleNamespace(connect=unavailable))  # the stream's own connection only
    assert post(client) == [chat.ERROR]


@pytest.mark.parametrize("line", ["data: {not json", 'data: {"event": "tokens_input", "max_input": 32768}'])
def test_c7_unreadable_gateway_line_is_one_error_event(client, monkeypatch, line):
    real = httpx.AsyncClient
    transport = httpx.MockTransport(lambda request: httpx.Response(200, text=f"{line}\n\ndata: [DONE]\n\n"))
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(transport=transport, **kw))
    monkeypatch.setenv("LLM_BASE_URL", "https://llmx.test")
    monkeypatch.setenv("LLM_API_KEY", "k")
    assert post(client) == [chat.ERROR]


@pytest.mark.parametrize("error", [RuntimeError("error event"), httpx.ConnectError("down"), ZeroDivisionError()])
def test_any_failure_is_one_error_event(client, monkeypatch, error):
    async def broken(messages):
        raise error
    monkeypatch.setattr(llm, "chat", broken)
    assert post(client) == [chat.ERROR]


def test_timeout_keeps_the_steps_sent_then_errors(client, monkeypatch):
    monkeypatch.setattr(chat, "TIMEOUT", 0.2)
    n = []

    async def slow_second(messages):
        n.append(1)
        if len(n) == 2:
            await asyncio.sleep(5)
        return {"text": json.dumps(tool("get_profile"))}
    monkeypatch.setattr(llm, "chat", slow_second)
    events = post(client)
    assert [e["type"] for e in events] == ["step", "error"] and events[1] == chat.ERROR


def test_c8_at_most_three_llm_calls_at_once(conn, monkeypatch):
    load = {"now": 0, "max": 0}

    async def slow(messages):
        load["now"] += 1
        load["max"] = max(load["max"], load["now"])
        await asyncio.sleep(0.05)
        load["now"] -= 1
        return {"text": json.dumps(said())}
    monkeypatch.setattr(llm, "chat", slow)

    assert chat.llm_slots._value == 3  # the production limit; a fresh one below binds to this loop

    async def four():
        monkeypatch.setattr(chat, "llm_slots", asyncio.Semaphore(3))
        return await asyncio.gather(*(collect(conn, f"질문 {i}") for i in range(4)))
    results = asyncio.run(four())
    assert load["max"] == 3
    assert [r[-1]["text"] for r in results] == ["있어요."] * 4  # the fourth waited, then answered


def test_c9_sixth_question_in_a_minute_waits_for_the_window(client, monkeypatch):
    calls = fake_llm(monkeypatch, [said() for _ in range(6)])
    for _ in range(5):
        assert post(client)[-1]["type"] == "answer"
    assert post(client) == [chat.ERROR] and len(calls) == 5  # no LLM call
    chat.recent["s1"] = [t - 59 for t in chat.recent["s1"]]  # 59 s later: still inside the window
    assert post(client) == [chat.ERROR] and len(calls) == 5
    assert len(chat.recent["s1"]) == 5  # the two refused questions were not counted
    chat.recent["s1"] = [t - 2 for t in chat.recent["s1"]]  # 61 s later
    assert post(client)[-1]["type"] == "answer" and len(calls) == 6
