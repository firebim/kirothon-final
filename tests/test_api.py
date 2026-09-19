import json

import pytest
from fastapi.testclient import TestClient

from app import db
from app.main import app


@pytest.fixture
def conn(tmp_path, monkeypatch):
    path = str(tmp_path / "api.db")
    monkeypatch.setenv("DB_PATH", path)
    monkeypatch.setenv("DEMO_TODAY", "2026-03-16")
    db.init(path)
    c = db.connect(path)
    yield c
    c.close()


@pytest.fixture
def client(conn):
    return TestClient(app)


def add_notice(conn, key, posted="2026-03-02"):
    source = key.split(":")[0]
    conn.execute("INSERT INTO notice VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                 (key, source, source, f"https://x/{key}", key, posted, None, "", "[]", "h", "2026-09-16"))
    conn.commit()


def test_config(conn, client):
    add_notice(conn, "hq:1")
    add_notice(conn, "hq:2")
    add_notice(conn, "sw:1")
    conn.execute("INSERT INTO meta VALUES ('suggested_questions', ?)", (json.dumps(["장학금 있어?"]),))
    conn.commit()
    assert client.get("/api/config").json() == {
        "today": "2026-03-16", "sources": 2, "suggested_questions": ["장학금 있어?"]}


def test_config_without_questions(client):
    assert client.get("/api/config").json()["suggested_questions"] == []


def test_index_serves_screen(client):
    r = client.get("/")
    assert r.status_code == 200 and "UniQ" in r.text


# --- T06: students, profile, list, detail (SPEC 7, 8.2, 10.1 A1-A4, A9, A11-A13) ---

def cond(type_, params, label="조건", need="기준", cid="c1"):
    return {"id": cid, "type": type_, "label": label, "need": need, "params": params, "source_id": 1, "quote": need}


GPA3 = cond("gpa", {"min": 3.0, "scope": "cumulative"}, "평균 학점", "3.0 이상")
GPA_LAST = cond("gpa", {"min": 3.5, "scope": "last"}, "직전 학기 평점", "3.5 이상")
SW = cond("major", {"majors": ["소프트웨어학부"]}, "전공", "소프트웨어학부")
NONE = cond("none", {}, "지원 자격", "재학생 누구나")
PROFILE = {"status": "재학", "semesters": 5, "major": "경영학부", "gpa": 3.52, "interests": ["장학"],
           "langs": {"TOEIC": "850"}, "history": {"외국인 유학생": False}}


def add_card(conn, key, conds=(), category="장학", apply_end="2026-03-20", posted="2026-03-02", **cols):
    add_notice(conn, key, posted)
    row = {"notice_key": key, "title": f"카드 {key}", "sub": "부제", "dept": "학생지원팀", "category": category,
           "apply_end": apply_end, "conditions": json.dumps(list(conds), ensure_ascii=False),
           "fields": json.dumps([["제출 서류", "신청서"]], ensure_ascii=False), "check_ok": 1,
           "interpreted_by": "claude-prep"} | cols
    conn.execute(f"INSERT INTO card ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", list(row.values()))
    conn.commit()


def new_student(client, profile=PROFILE):
    h = {"X-Student-Id": client.post("/api/students").json()["id"]}
    if profile is not None:
        assert client.put("/api/me", json=profile, headers=h).status_code == 200
    return h


@pytest.fixture
def cards(conn):
    add_card(conn, "a:1", [GPA3], apply_end="2026-03-20")                    # eligible
    add_card(conn, "a:2", [GPA3], apply_end="2026-03-18")                    # eligible, same category
    add_card(conn, "a:3", [SW], apply_end="2026-03-25")                      # fail
    add_card(conn, "a:4", [GPA_LAST], "교내활동", "2026-03-19")               # missing
    add_card(conn, "a:5", [], "교내활동", "2026-03-30", demo_new=1)           # NEW after reveal
    add_card(conn, "a:6", [], "창업", "2026-03-17")                          # no conditions
    add_card(conn, "a:7", [SW], "국제교류", "2026-03-25")                     # fail, no eligible in its category
    add_card(conn, "a:8", [NONE], "학사·전공", "2026-03-28")                  # none only
    add_card(conn, "b:1", [], check_ok=None)
    add_card(conn, "b:2", [], hidden=1)
    add_card(conn, "b:3", [], linked_to="a:1")
    add_card(conn, "b:4", [], apply_end="2026-03-15")
    add_card(conn, "b:5", [], apply_start="2026-03-17")
    add_card(conn, "b:6", [], posted="2026-03-17")
    add_card(conn, "b:7", [], apply_end=None)


def test_flow_create_save_list_detail(conn, client, cards):
    h = new_student(client, None)
    assert client.get("/api/me", headers=h).json() == {"profile": {}, "eligible_count": 2}  # a:6, a:8
    saved = client.put("/api/me", json=PROFILE, headers=h).json()
    assert saved == {"profile": PROFILE, "eligible_count": 4}
    assert client.get("/api/me", headers=h).json() == saved

    listed = client.get("/api/notices", headers=h).json()["items"]
    assert [i["key"] for i in listed] == ["a:6", "a:2", "a:4", "a:1", "a:3", "a:7", "a:8"]
    assert [i["eligible"] for i in listed] == [True, True, False, True, False, False, True]
    assert listed[3] == {
        "key": "a:1", "title": "카드 a:1", "sub": "부제", "dept": "학생지원팀", "category": "장학",
        "apply_start": None, "apply_end": "2026-03-20", "is_new": False, "planned": False, "eligible": True,
        "gap": None,
        "rows": [{"type": "gpa", "label": "평균 학점", "need": "3.0 이상", "status": "pass", "have": "3.52", "gap": "",
                  "chip": "학점 3.0 이상", "tip": "내 평균 학점 3.52", "field": None, "ask": None}]}
    assert listed[2]["gap"] == "직전 학기 평점 정보 필요" and listed[2]["rows"][0]["field"] == "gpa_last"

    d = client.get("/api/notices/a:3", headers=h).json()
    assert d["alt"]["key"] == "a:2"                     # A9: same category, earliest deadline (3/18 over 3/20)
    assert d["alt"]["rows"][0]["status"] == "pass"
    assert {k: d[k] for k in ("url", "posted_date", "fields", "tasks")} == {
        "url": "https://x/a:3", "posted_date": "2026-03-02", "fields": [["제출 서류", "신청서"]], "tasks": []}


def test_visible_cards_boundaries(conn, client):
    # A1: apply_end = today, apply_start = today, posted = today are listed; apply_end = yesterday is not.
    add_card(conn, "c:1", apply_end="2026-03-16")
    add_card(conn, "c:2", apply_start="2026-03-16")
    add_card(conn, "c:3", posted="2026-03-16")
    add_card(conn, "c:4", apply_end="2026-03-15")
    h = new_student(client)
    assert [i["key"] for i in client.get("/api/notices", headers=h).json()["items"]] == ["c:1", "c:2", "c:3"]


def test_hidden_cards_are_not_listed_and_404(conn, client, cards):
    h = new_student(client)
    keys = {i["key"] for i in client.get("/api/notices", headers=h).json()["items"]}
    assert not keys & {"a:5", "b:1", "b:2", "b:3", "b:4", "b:5", "b:6", "b:7"}
    for key in ["b:1", "b:3", "b:7", "a:5", "zz:9"]:
        assert client.get(f"/api/notices/{key}", headers=h).status_code == 404


def test_revealed_new_comes_first(conn, client, cards):
    h = new_student(client)
    conn.execute("UPDATE student SET revealed_new = 1 WHERE id = ?", (h["X-Student-Id"],))
    conn.commit()
    first = client.get("/api/notices", headers=h).json()["items"][0]
    assert (first["key"], first["is_new"]) == ("a:5", True)
    other = new_student(client)
    assert "a:5" not in {i["key"] for i in client.get("/api/notices", headers=other).json()["items"]}


def test_alt(conn, client, cards):
    h = new_student(client)
    # A9: no eligible card in 국제교류 -> the earliest card with no or only `none` conditions (a:6 3/17, a:8 3/28)
    assert client.get("/api/notices/a:7", headers=h).json()["alt"]["key"] == "a:6"
    # A9: an eligible card's detail has no alt; neither does a card without a fail row (a:4 is missing)
    assert client.get("/api/notices/a:1", headers=h).json()["alt"] is None
    assert client.get("/api/notices/a:4", headers=h).json()["alt"] is None


def test_alt_none_when_no_candidate(conn, client):
    add_card(conn, "a:3", [SW])
    add_card(conn, "a:4", [GPA_LAST])
    h = new_student(client)
    assert client.get("/api/notices/a:3", headers=h).json()["alt"] is None


def test_detail_planned_tasks_and_posted_date(conn, client, cards):
    h, other = new_student(client), new_student(client)
    sid = h["X-Student-Id"]
    conn.execute("INSERT INTO task_template VALUES (10, 'a:1', 2, '신청서 제출', '2026-03-20')")
    conn.execute("INSERT INTO task_template VALUES (11, 'a:1', 1, '성적증명서 발급', '2026-03-18')")
    conn.execute("INSERT INTO task_done VALUES (?, 11)", (sid,))
    conn.execute("INSERT INTO plan VALUES (?, 'a:1', '2026-03-16T09:00:00')", (sid,))
    conn.execute("UPDATE notice SET posted_date = '2026-03-05' WHERE key = 'a:1'")
    conn.commit()
    d = client.get("/api/notices/a:1", headers=h).json()
    assert d["planned"] is True
    assert d["posted_date"] == "2026-03-05"            # A13: notice.posted_date, not apply_start
    assert d["tasks"] == [{"id": 11, "title": "성적증명서 발급", "due": "2026-03-18", "done": True},   # ord, not id
                          {"id": 10, "title": "신청서 제출", "due": "2026-03-20", "done": False}]
    o = client.get("/api/notices/a:1", headers=other).json()
    assert o["planned"] is False and [t["done"] for t in o["tasks"]] == [False, False]


@pytest.mark.parametrize("method,path", [
    ("get", "/api/me"), ("put", "/api/me"), ("patch", "/api/me"), ("get", "/api/notices"), ("get", "/api/notices/a:1"),
    ("get", "/api/notices/a:1/raw"), ("post", "/api/judge"), ("get", "/api/ask"),
    ("get", "/api/plan"), ("post", "/api/plan/a:1"), ("delete", "/api/plan/a:1"), ("put", "/api/tasks/1"),
    ("get", "/api/alerts"), ("post", "/api/reveal-new")])
@pytest.mark.parametrize("headers", [{}, {"X-Student-Id": "nobody"}])
def test_unknown_student_401(client, cards, method, path, headers):
    assert client.request(method, path, json={}, headers=headers).status_code == 401


def test_patch_merges_history(client):
    h = new_student(client)
    client.patch("/api/me", json={"history": {"교내장학 수혜": True}}, headers=h)
    r = client.patch("/api/me", json={"history": {"국가근로 참여": False}}, headers=h)
    # A2: both flags stay (and the onboarding flag too)
    assert r.json()["profile"]["history"] == {"외국인 유학생": False, "교내장학 수혜": True, "국가근로 참여": False}
    assert client.patch("/api/me", json={"history:교내장학 수혜": True}, headers=h).status_code == 422


def test_put_replaces_profile(client):
    h = new_student(client, PROFILE | {"gpa_last": {"min": 3.5, "max": 3.79}})
    client.put("/api/me", json=PROFILE, headers=h)
    assert "gpa_last" not in client.get("/api/me", headers=h).json()["profile"]  # A3


def test_patch_replaces_langs(client):
    h = new_student(client, PROFILE | {"langs": {"TOEIC": "850", "IELTS": "7.0"}})
    r = client.patch("/api/me", json={"langs": {"OPIc": "IM2"}}, headers=h)
    assert r.json()["profile"]["langs"] == {"OPIc": "IM2"}  # A12


def test_history_limit_after_merge(client):
    h = new_student(client, {"history": {f"flag{i}": False for i in range(100)}})
    assert client.patch("/api/me", json={"history": {"flag0": True}}, headers=h).status_code == 200
    assert client.patch("/api/me", json={"history": {"flag100": True}}, headers=h).status_code == 422


def test_nan_is_422(client):
    h = new_student(client, None)
    huge = 10 ** 400  # math.isfinite() overflowed on this and gave 500
    for body in ['{"gpa": NaN}', '{"gpa_last": Infinity}', '{"credits_total": Infinity}',  # A4
                 f'{{"gpa": {huge}}}', f'{{"credits_total": {huge}}}']:
        r = client.put("/api/me", content=body, headers=h | {"Content-Type": "application/json"})
        assert r.status_code == 422


@pytest.mark.parametrize("patch", [
    # A11
    {"lang_type": "TOEIC"}, {"lang_score": "850"}, {"langs": {"TOEIC": "999"}}, {"langs": {"TOEIC": ""}}, {"topik": 7},
    # the rest of the SPEC 7 rules
    {"semesters": 9}, {"semesters": 4.5}, {"semesters": "5"}, {"semesters": True}, {"semesters": {"min": 2, "max": 4}},
    {"topik": {"min": 1, "max": 3}}, {"gpa": 4.6}, {"gpa": -0.1}, {"gpa": "3.5"}, {"gpa": True},
    {"gpa_last": {"min": 3.8, "max": 3.5}}, {"gpa_last": {"min": 3.5}}, {"gpa_last": {"min": 3.5, "max": 5.0}},
    {"gpa_last": {"min": 3.5, "max": None, "x": 1}}, {"income_bracket": 11}, {"income_bracket": {"min": 7, "max": 11}},
    {"admission_year": 1999}, {"admission_year": 2027}, {"grad_year": 2030}, {"credits_last": -1},
    {"income_bracket": 5.5}, {"income_bracket": 5.0}, {"admission_year": 2024.5}, {"grad_year": 2027.5},
    {"credits_last": 12.5}, {"credits_total": 130.0}, {"income_bracket": {"min": 5.5, "max": None}},
    {"admission_year": {"min": 2024, "max": 2025.5}}, {"credits_last": 31}, {"credits_total": 251},
    {"status": "재학생"}, {"status": None}, {"grad_term": "3월"}, {"major": ""}, {"major": "가" * 51}, {"major": 3},
    {"interests": ["없는 분야"]}, {"interests": "장학"}, {"langs": {"TOEIC": 850}}, {"langs": {"TOPIK": "4"}},
    {"langs": {"IELTS": "9.5"}}, {"langs": {"TOEFL iBT": "121"}}, {"langs": {"TOEIC Speaking": "201"}},
    {"langs": {"OPIc": "IM4"}}, {"langs": {"TOEIC": "nan"}}, {"langs": ["TOEIC"]}, {"langs": None},
    {"history": {"교내장학 수혜": "yes"}}, {"history": {"교내장학 수혜": 1}}, {"history": {"가" * 51: True}},
    {"history": ["교내장학 수혜"]},
])
def test_invalid_profile_422(client, patch):
    h = new_student(client)
    assert client.put("/api/me", json=PROFILE | patch, headers=h).status_code == 422
    assert client.patch("/api/me", json=patch, headers=h).status_code == 422
    assert client.get("/api/me", headers=h).json()["profile"] == PROFILE  # nothing saved


@pytest.mark.parametrize("patch", [
    {"gpa": None}, {"gpa_last": {"min": 3.8, "max": None}}, {"gpa_last": {"min": None, "max": 3.49}},
    {"income_bracket": {"min": 6, "max": 6}}, {"credits_total": 130}, {"admission_year": 2026}, {"topik": 0},
    {"credits_last": {"min": 12, "max": 14}}, {"credits_last": 30}, {"credits_total": 250}, {"gpa": 4},
    {"semesters": 0}, {"status": "졸업예정", "grad_year": 2027, "grad_term": "2월"},
    {"langs": {"TOEIC": "850", "TOEFL iBT": "85", "IELTS": "6.5", "TOEIC Speaking": "150", "OPIc": "IH"}},
    {"langs": {}}, {"history": {"외국인 유학생": True, "교내장학 수혜": None}},
])
def test_valid_profile_200(client, patch):
    h = new_student(client)
    r = client.put("/api/me", json=PROFILE | patch, headers=h)
    assert r.status_code == 200 and r.json()["profile"] == PROFILE | patch


# --- T07: raw sheet, what-if judge, ask-back (SPEC 7, 8.1, 10.1 A7, A10) ---

GPA_LAST3 = cond("gpa", {"min": 3.0, "scope": "last"}, "직전 학기 평점", "3.0 이상")
SCHOLAR = cond("history", {"flag": "교내장학 수혜", "must": False}, "교내장학 수혜", "수혜하지 않음")


@pytest.fixture
def pending(conn):
    add_card(conn, "k:1", [GPA_LAST], apply_end="2026-03-20")           # gpa_last >= 3.5 missing
    add_card(conn, "k:2", [GPA_LAST3], apply_end="2026-03-21")          # gpa_last >= 3.0 missing
    add_card(conn, "k:3", [SW, GPA_LAST], apply_end="2026-03-22")       # fail + missing
    add_card(conn, "k:4", [GPA_LAST, GPA_LAST3], hidden=1)             # hidden


def gpa_last_statuses(client, h):
    listed = client.get("/api/notices", headers=h).json()["items"]
    return {i["key"]: [r["status"] for r in i["rows"] if r["label"] == "직전 학기 평점"] for i in listed}


def test_ask_answer_decides_unlocked_rows(client, pending):
    h = new_student(client)
    assert client.get("/api/ask", headers=h).json() == {
        "field": "gpa_last", "question": "직전 학기 평점이 어느 구간인가요?", "unlock": 2,  # k:3 has a fail
        "choices": [{"label": "3.5 이상", "value": {"min": 3.5, "max": None}},
                    {"label": "3.0 ~ 3.5", "value": {"min": 3.0, "max": 3.49}},
                    {"label": "3.0 미만", "value": {"min": None, "max": 2.99}}]}
    assert client.patch("/api/me", json={"gpa_last": {"min": 3.0, "max": 3.49}}, headers=h).status_code == 200
    assert gpa_last_statuses(client, h) == {"k:1": ["fail"], "k:2": ["pass"], "k:3": ["fail"]}
    assert client.get("/api/ask", headers=h).json() is None


def test_ask_history_answer(conn, client):
    add_card(conn, "h:1", [SCHOLAR])
    h = new_student(client)
    card = client.get("/api/ask", headers=h).json()
    assert card == {"field": "history:교내장학 수혜", "question": "'교내장학 수혜'에 해당하나요?", "unlock": 1,
                    "choices": [{"label": "예", "value": True}, {"label": "아니오", "value": False}]}
    client.patch("/api/me", json={"history": {"교내장학 수혜": False}}, headers=h)
    item = client.get("/api/notices", headers=h).json()["items"][0]
    assert (item["eligible"], item["rows"][0]["status"]) == (True, "pass")


def test_ask_with_field(client, pending):
    h = new_student(client)
    r = client.get("/api/ask", params={"field": "gpa_last"}, headers=h)
    assert r.json()["unlock"] == 3                             # A10: k:3 counts despite its fail
    for field in ["gpa", "history:외국인 유학생", "없는키", "langs", ""]:
        assert client.get("/api/ask", params={"field": field}, headers=h).status_code == 422  # A10
    assert client.get("/api/ask", params={"field": "credits_last"}, headers=h).json() is None


def test_ask_ignores_hidden_cards(conn, client):
    add_card(conn, "k:4", [GPA_LAST], hidden=1)                  # A7
    h = new_student(client)
    assert client.get("/api/ask", headers=h).json() is None
    assert client.get("/api/ask", params={"field": "gpa_last"}, headers=h).json() is None


def test_raw_sheet(conn, client):
    body, att = "지원 자격: 평점 3.0 이상인 재학생", "신청 대상: 재학생 (재학생만)"
    conds = [cond("gpa", {"min": 3.0, "scope": "cumulative"}, "평균 학점", "3.0 이상", "c1") | {"source_id": 101, "quote": "평점 3.0 이상"},
             cond("status", {"allowed": ["재학"]}, "학적", "재학생", "c2") | {"source_id": 102, "quote": "재학생"},
             cond("unresolved", {"reason": "못 찾음"}, "지원 자격", "확인 중", "c3") | {"source_id": None, "quote": ""}]
    add_card(conn, "r:1", conds)
    conn.executemany("INSERT INTO raw_source VALUES (?, 'r:1', ?, ?, ?, ?, ?, ?)", [
        (102, 2, "attachment", "붙임1.pdf", "https://x/f.pdf", att, None),
        (101, 1, "body", "본문", "https://x/r:1", body, None),
        (103, 3, "image", "이미지 1", "https://x/i.png", "재학생 평점 3.0 이상", "high")])
    conn.commit()
    h = new_student(client)
    assert client.get("/api/notices/r:1/raw", headers=h).json() == {
        "path": "본문 → 붙임1.pdf → 이미지 1",
        "sections": [
            {"kind": "body", "label": "본문", "url": "https://x/r:1", "text": body, "highlights": [[7, 16]]},
            {"kind": "attachment", "label": "붙임1.pdf", "url": "https://x/f.pdf", "text": att, "highlights": [[7, 10]]},
            {"kind": "image", "label": "이미지 1", "url": "https://x/i.png", "text": "재학생 평점 3.0 이상", "highlights": []}]}
    assert body[7:16] == "평점 3.0 이상" and att[7:10] == "재학생"   # [start, end), first occurrence only


def test_raw_sheet_404(conn, client, cards):
    h = new_student(client)
    assert client.get("/api/notices/b:2/raw", headers=h).status_code == 404
    assert client.get("/api/notices/zz:9/raw", headers=h).status_code == 404


def test_judge_what_if_saves_nothing(client, cards):
    h = new_student(client)
    r = client.post("/api/judge", json={"notice_keys": ["a:1", "a:4"], "overrides": {"gpa": 2.8}}, headers=h)
    assert [(j["eligible"], j["gap"]) for j in r.json()] == [(False, "학점 0.20 부족"),
                                                            (False, "직전 학기 평점 정보 필요")]
    assert r.json()[0]["rows"][0]["tip"] == "내 평균 학점 2.80 · 학점 0.20 부족"   # J15
    r = client.post("/api/judge", json={"notice_keys": ["a:4"], "overrides": {"gpa_last": {"min": 3.8, "max": None}}},
                    headers=h)
    [j] = r.json()
    assert (j["eligible"], j["gap"], j["rows"][0]["status"], j["rows"][0]["have"]) == (True, None, "pass", "3.8 이상")
    assert client.post("/api/judge", json={"notice_keys": ["a:1"]}, headers=h).json()[0]["eligible"] is True
    assert client.get("/api/me", headers=h).json()["profile"] == PROFILE    # not saved


@pytest.mark.parametrize("overrides", [{"gpa": 9}, {"semesters": 4.5}, {"lang_type": "TOEIC"}, {"history": ["x"]},
                                       {"history": {f"f{i}": True for i in range(100)}}])
def test_judge_bad_overrides_422(client, cards, overrides):
    h = new_student(client)
    assert client.post("/api/judge", json={"notice_keys": ["a:1"], "overrides": overrides}, headers=h).status_code == 422


def test_judge_unlisted_key_404(client, cards):
    h = new_student(client)
    assert client.post("/api/judge", json={"notice_keys": ["a:1", "b:2"]}, headers=h).status_code == 404


# --- T08: plan, tasks, alerts, reveal-new (SPEC 7, 8.1 알림, 8.2, 10.1 A5, A6, A8, A13) ---

def add_task(conn, tid, key, title, due, ord_=1):
    conn.execute("INSERT INTO task_template VALUES (?, ?, ?, ?, ?)", (tid, key, ord_, title, due))
    conn.commit()


def test_plan_and_tasks_persist(conn, client, cards):
    add_task(conn, 10, "a:1", "성적증명서 발급", "2026-03-18", 1)
    add_task(conn, 11, "a:1", "신청서 제출", "2026-03-20", 2)
    h, other = new_student(client), new_student(client)
    assert client.post("/api/plan/a:1", headers=h).status_code == 204
    assert client.post("/api/plan/a:1", headers=h).status_code == 204          # already in the plan
    assert client.post("/api/plan/a:3", headers=h).status_code == 409          # fail
    assert client.post("/api/plan/a:4", headers=h).status_code == 409          # missing counts as not eligible
    assert client.post("/api/plan/b:2", headers=h).status_code == 404          # hidden
    assert client.put("/api/tasks/10", json={"done": True}, headers=h).status_code == 204
    assert client.put("/api/tasks/999", json={"done": True}, headers=h).status_code == 404
    assert client.put("/api/tasks/10", json={"done": "maybe"}, headers=h).status_code == 422

    # a reload: fresh GETs see the same state
    [d] = client.get("/api/plan", headers=h).json()["items"]
    assert (d["key"], d["planned"], d["alt"]) == ("a:1", True, None)
    assert d["tasks"] == [{"id": 10, "title": "성적증명서 발급", "due": "2026-03-18", "done": True},
                          {"id": 11, "title": "신청서 제출", "due": "2026-03-20", "done": False}]
    assert client.get("/api/notices/a:1", headers=h).json()["planned"] is True

    # the other student is untouched
    assert client.get("/api/plan", headers=other).json() == {"items": []}
    o = client.get("/api/notices/a:1", headers=other).json()
    assert o["planned"] is False and [t["done"] for t in o["tasks"]] == [False, False]

    assert client.put("/api/tasks/10", json={"done": False}, headers=h).status_code == 204
    assert client.delete("/api/plan/a:1", headers=h).status_code == 204
    assert client.delete("/api/plan/a:1", headers=h).status_code == 204        # not in the plan any more
    assert client.get("/api/plan", headers=h).json() == {"items": []}
    assert client.get("/api/notices/a:1", headers=h).json()["tasks"][0]["done"] is False


def test_plan_empty_profile_409(client, cards):
    h = new_student(client, None)
    assert client.post("/api/plan/a:1", headers=h).status_code == 409          # A5
    assert client.post("/api/plan/a:6", headers=h).status_code == 204          # no conditions


def test_plan_by_deadline(client, cards):
    h = new_student(client)
    client.post("/api/reveal-new", headers=h)                   # a:5 (3/30) now leads the list as NEW
    for key in ["a:5", "a:6"]:
        assert client.post(f"/api/plan/{key}", headers=h).status_code == 204
    assert [d["key"] for d in client.get("/api/plan", headers=h).json()["items"]] == ["a:6", "a:5"]  # A6


def test_reveal_new_once_and_only_for_that_student(client, cards):
    h, other = new_student(client), new_student(client)
    [item] = client.post("/api/reveal-new", headers=h).json()["items"]
    assert (item["key"], item["is_new"], item["eligible"]) == ("a:5", True, True)
    assert client.post("/api/reveal-new", headers=h).json() == {"items": []}   # A8
    assert client.get("/api/notices", headers=h).json()["items"][0]["key"] == "a:5"
    assert "a:5" not in {i["key"] for i in client.get("/api/notices", headers=other).json()["items"]}
    assert client.get("/api/alerts", headers=other).json() == []


def test_alerts_all_three_in_order(conn, client, cards):
    add_card(conn, "p:3", apply_end="2026-03-19")                             # today + 3
    add_task(conn, 20, "a:6", "성적증명서 발급", "2026-03-16", 1)               # due today, planned
    add_task(conn, 21, "a:6", "추천서 받기", "2026-03-16", 2)                   # due today but done
    add_task(conn, 22, "a:8", "신청서 제출", "2026-03-16", 1)                   # due today, not planned
    h = new_student(client)
    assert client.get("/api/alerts", headers=h).json() == []
    client.post("/api/reveal-new", headers=h)
    for key in ["p:3", "a:6", "a:1"]:                                          # a:1 ends 3/20: no alert
        assert client.post(f"/api/plan/{key}", headers=h).status_code == 204
    client.put("/api/tasks/21", json={"done": True}, headers=h)
    assert client.get("/api/alerts", headers=h).json() == [                    # A13
        {"kind": "new", "title": "새 기회를 찾았어요", "body": "카드 a:5 · 내 조건으로 지원할 수 있어요",
         "notice_key": "a:5"},
        {"kind": "deadline", "title": "카드 p:3 마감이 3일 남았어요", "body": "", "notice_key": "p:3"},
        {"kind": "today", "title": "오늘 할 일", "body": "성적증명서 발급", "notice_key": "a:6"}]


def test_no_new_alert_when_not_eligible(conn, client):
    add_card(conn, "n:1", [SW], demo_new=1)
    h = new_student(client)
    assert client.post("/api/reveal-new", headers=h).json()["items"][0]["eligible"] is False
    assert client.get("/api/alerts", headers=h).json() == []


# --- Checkpoint 1 test review ---

def test_delete_plan_only_removes_the_callers_row(client, cards):
    h, other = new_student(client), new_student(client)
    for s in (h, other):
        assert client.post("/api/plan/a:1", headers=s).status_code == 204
    assert client.delete("/api/plan/a:1", headers=h).status_code == 204
    assert client.get("/api/plan", headers=h).json() == {"items": []}
    assert [d["key"] for d in client.get("/api/plan", headers=other).json()["items"]] == ["a:1"]


def test_plan_pending_only_card_409(conn, client):
    add_card(conn, "u:1", [cond("unresolved", {"reason": "못 찾음"}, "지원 자격", "확인 중")])
    h = new_student(client)
    assert client.get("/api/notices/u:1", headers=h).json()["rows"][0]["status"] == "pending"
    assert client.post("/api/plan/u:1", headers=h).status_code == 409   # A5, 8.1: pending is not eligible


def test_alt_candidates(conn, client):
    add_card(conn, "x:1", [SW], "국제교류", "2026-03-25")       # fail; no eligible card in 국제교류
    add_card(conn, "x:2", [GPA3], "장학", "2026-03-16")          # eligible but has conditions: not a free card
    add_card(conn, "x:3", [], "창업", "2026-03-19")              # no conditions
    add_card(conn, "x:4", [NONE], "학사·전공", "2026-03-18")     # only `none`: the earliest free card
    add_card(conn, "y:1", [SW], "교내활동", "2026-03-25")        # fail
    add_card(conn, "y:3", [GPA3], "교내활동", "2026-03-20")      # same category, same deadline
    add_card(conn, "y:2", [GPA3], "교내활동", "2026-03-20")
    h = new_student(client)
    assert client.get("/api/notices/x:1", headers=h).json()["alt"]["key"] == "x:4"   # A9
    assert client.get("/api/notices/y:1", headers=h).json()["alt"]["key"] == "y:2"   # 8.2: smaller key on a tie


def test_today_alerts_by_key_then_task_order(conn, client, cards):
    add_task(conn, 30, "a:8", "추천서 받기", "2026-03-16", 1)
    add_task(conn, 31, "a:6", "신청서 제출", "2026-03-16", 2)
    add_task(conn, 32, "a:6", "성적증명서 발급", "2026-03-16", 1)
    h = new_student(client)
    for key in ["a:8", "a:6"]:
        assert client.post(f"/api/plan/{key}", headers=h).status_code == 204
    assert [(a["kind"], a["body"], a["notice_key"]) for a in client.get("/api/alerts", headers=h).json()] == [
        ("today", "성적증명서 발급", "a:6"), ("today", "신청서 제출", "a:6"), ("today", "추천서 받기", "a:8")]
