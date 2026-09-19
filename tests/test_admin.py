"""SPEC 8.5 operator screen: HTTP Basic on all of /admin, fixing a review, re-judging students."""
import json

import pytest
from fastapi.testclient import TestClient

from app import db
from app.main import app

PW = ("ops", "s3cret")
TEXT = "지원 자격: 전체 평점평균 3.0/4.5 이상인 자. 제출 서류: 신청서"
QUOTE = "전체 평점평균 3.0/4.5 이상인 자"


def unresolved(cid):
    return {"id": cid, "type": "unresolved", "label": "지원 자격", "need": "확인 중",
            "params": {"reason": "못 찾음"}, "source_id": None, "quote": ""}


def gpa_fix(source_id, quote=QUOTE, **over):
    return {"type": "gpa", "label": "평균 학점", "need": "3.0 이상",
            "params": {"min": 3.0, "scope": "cumulative"}, "source_id": source_id, "quote": quote} | over


@pytest.fixture
def conn(tmp_path, monkeypatch):
    path = str(tmp_path / "admin.db")
    monkeypatch.setenv("DB_PATH", path)
    monkeypatch.setenv("DEMO_TODAY", "2026-03-16")
    monkeypatch.setenv("ADMIN_PASSWORD", PW[1])
    db.init(path)
    c = db.connect(path)
    yield c
    c.close()


def add_card(conn, key, conds, apply_end="2026-03-20", hidden=0, text=TEXT, reviews=(("c1", "못 찾음"),)):
    """A card with one body source, its open reviews, and returns the raw_source id."""
    conn.execute("INSERT INTO notice VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                 (key, "hq", "본부", f"https://x/{key}", key, "2026-03-02", None, text, "[]", "h", "2026-09-16"))
    conn.execute("INSERT INTO card (notice_key, title, dept, category, apply_end, conditions, check_ok, hidden,"
                 " interpreted_by) VALUES (?,?,?,?,?,?,1,?,'claude-prep')",
                 (key, f"카드 {key}", "학생지원팀", "장학", apply_end, json.dumps(conds, ensure_ascii=False), hidden))
    sid = conn.execute("INSERT INTO raw_source (notice_key, ord, kind, label, url, text) VALUES (?,1,'body','본문',?,?)",
                       (key, f"https://x/{key}", text)).lastrowid
    for cid, reason in reviews:
        conn.execute("INSERT INTO review (notice_key, condition_id, reason) VALUES (?,?,?)", (key, cid, reason))
    conn.commit()
    return sid


def add_student(conn, sid, profile):
    conn.execute("INSERT INTO student (id, profile, created_at) VALUES (?,?,'2026-03-16')",
                 (sid, json.dumps(profile, ensure_ascii=False)))
    conn.commit()


@pytest.fixture
def client(conn):
    return TestClient(app)


def review_id(conn, key):
    return conn.execute("SELECT id FROM review WHERE notice_key = ? ORDER BY id", (key,)).fetchone()[0]


@pytest.mark.parametrize("method, path", [("GET", "/admin"), ("GET", "/admin/api/reviews"),
                                          ("GET", "/admin/api/notices/hq:1/raw"),
                                          ("PUT", "/admin/api/reviews/1")])
def test_every_admin_path_needs_the_password(conn, client, method, path):
    add_card(conn, "hq:1", [unresolved("c1")])
    assert client.request(method, path, json={}).status_code == 401
    assert client.request(method, path, json={}, auth=("ops", "wrong")).status_code == 401
    assert client.request(method, path, json={}, auth=PW).status_code != 401


def test_empty_password_lets_nobody_in(conn, client, monkeypatch):
    monkeypatch.setenv("ADMIN_PASSWORD", "")
    r = client.get("/admin", auth=("ops", ""))
    assert r.status_code == 401 and r.headers["www-authenticate"] == "Basic"


def test_page_and_queue(conn, client):
    add_card(conn, "hq:1", [unresolved("c1")])
    add_card(conn, "hq:2", [unresolved("c1")], hidden=1, apply_end=None, reviews=(("c1", "열람 불가"),))
    conn.execute("UPDATE review SET resolved = 1 WHERE notice_key = 'hq:1'")
    conn.execute("INSERT INTO review (notice_key, condition_id, reason) VALUES ('hq:1', 'c1', '못 찾음')")
    conn.commit()
    assert "검토 대기열" in client.get("/admin", auth=PW).text
    got = client.get("/admin/api/reviews", auth=PW).json()
    assert [(r["notice_key"], r["reason"]) for r in got] == [("hq:2", "열람 불가"), ("hq:1", "못 찾음")]
    assert got[0] | {"id": 0} == {"id": 0, "notice_key": "hq:2", "condition_id": "c1", "reason": "열람 불가",
                                  "note": "", "resolved": 0, "title": "카드 hq:2", "apply_end": None,
                                  "hidden": True, "conditions": [unresolved("c1")], "url": "https://x/hq:2"}


def test_raw_sheet_for_a_card_off_the_list(conn, client):
    sid = add_card(conn, "hq:1", [], hidden=1, reviews=())
    conn.execute("UPDATE card SET conditions = ? WHERE notice_key = 'hq:1'",
                 (json.dumps([gpa_fix(sid) | {"id": "c1"}], ensure_ascii=False),))
    conn.commit()
    got = client.get("/admin/api/notices/hq:1/raw", auth=PW).json()
    start = TEXT.index(QUOTE)
    assert got == [{"id": sid, "kind": "body", "label": "본문", "url": "https://x/hq:1", "text": TEXT,
                    "highlights": [[start, start + len(QUOTE)]]}]
    assert client.get("/admin/api/notices/hq:9/raw", auth=PW).status_code == 404


def test_fix_rejudges_students_and_the_list_follows(conn, client):
    sid = add_card(conn, "hq:1", [unresolved("c1")])
    add_student(conn, "high", {"gpa": 3.5, "history": {"외국인 유학생": False}})
    add_student(conn, "low", {"gpa": 2.5, "history": {"외국인 유학생": False}})
    add_student(conn, "blank", {})
    before = client.get("/api/notices", headers={"X-Student-Id": "high"}).json()["items"][0]
    assert before["eligible"] is False

    r = client.put(f"/admin/api/reviews/{review_id(conn, 'hq:1')}", json={"condition": gpa_fix(sid)}, auth=PW)
    assert r.status_code == 200
    assert r.json() == {"resolved": True, "rejudged": 2, "newly_eligible": 1}

    card = conn.execute("SELECT conditions FROM card WHERE notice_key = 'hq:1'").fetchone()
    assert json.loads(card[0]) == [gpa_fix(sid) | {"id": "c1"}]
    assert client.get("/admin/api/reviews", auth=PW).json() == []
    high = client.get("/api/notices", headers={"X-Student-Id": "high"}).json()["items"][0]
    low = client.get("/api/notices", headers={"X-Student-Id": "low"}).json()["items"][0]
    assert (high["eligible"], low["eligible"], low["gap"]) == (True, False, "학점 0.50 부족")


def test_card_wide_review_resolves_when_no_unresolved_is_left(conn, client):
    sid = add_card(conn, "hq:1", [unresolved("c1"), unresolved("c2")], reviews=((None, "못 찾음"),))
    rid = review_id(conn, "hq:1")
    first = client.put(f"/admin/api/reviews/{rid}", json={"condition": gpa_fix(sid)}, auth=PW).json()
    assert first["resolved"] is False
    none = {"type": "none", "label": "대상", "need": "재학생 누구나", "params": {}, "source_id": sid,
            "quote": "제출 서류"}
    assert client.put(f"/admin/api/reviews/{rid}", json={"condition": none}, auth=PW).json()["resolved"] is True
    conds = json.loads(conn.execute("SELECT conditions FROM card").fetchone()[0])
    assert [(c["id"], c["type"]) for c in conds] == [("c1", "gpa"), ("c2", "none")]
    assert client.put(f"/admin/api/reviews/{rid}", json={"hidden": True}, auth=PW).status_code == 404


def test_hide_or_deadline_only_keeps_the_review_open(conn, client):
    add_card(conn, "hq:1", [unresolved("c1")])
    add_student(conn, "s", {"gpa": 3.5})
    rid = review_id(conn, "hq:1")
    got = client.put(f"/admin/api/reviews/{rid}", json={"hidden": True, "apply_end": "2026-04-01"}, auth=PW)
    assert got.json() == {"resolved": False, "rejudged": 1, "newly_eligible": 0}
    card = conn.execute("SELECT hidden, apply_end, conditions FROM card").fetchone()
    assert (card["hidden"], card["apply_end"], json.loads(card["conditions"])) == (1, "2026-04-01", [unresolved("c1")])
    assert [r["id"] for r in client.get("/admin/api/reviews", auth=PW).json()] == [rid]
    client.put(f"/admin/api/reviews/{rid}", json={"apply_end": None}, auth=PW)  # no tasks, so null is fine
    assert conn.execute("SELECT apply_end FROM card").fetchone()[0] is None


@pytest.mark.parametrize("body", [
    {"condition": gpa_fix(None)},                                   # no source
    {"condition": gpa_fix("SID", quote="평점평균 3.5 이상")},          # not verbatim
    {"condition": gpa_fix("SID", quote=QUOTE.replace(" ", "  "))},  # whitespace differs
    {"condition": gpa_fix("OTHER")},                                # another notice's source
    {"condition": gpa_fix("SID", params={"min": 3.0})},             # params keys off 6.2
    {"condition": gpa_fix("SID", params={"min": "3.0", "scope": "cumulative"})},
    {"condition": gpa_fix("SID", type="unresolved", params={"reason": "못 찾음"})},
    {"condition": gpa_fix("SID", type="scholarship")},
    {"condition": gpa_fix("SID", label="")},
    {"condition": gpa_fix("SID", extra=1)},
    {"condition": "gpa"},
    {"apply_end": "2026-3-20"},
    {"apply_end": "2026-02-30"},
    {"apply_end": "2026-03-17"},                                    # before the task due 3/18
    {"apply_end": None},                                            # the card has a task
    {"hidden": 1},
    {"title": "새 제목"},
])
def test_bad_fixes_are_422_and_change_nothing(conn, client, body):
    sid = add_card(conn, "hq:1", [unresolved("c1")])
    other = add_card(conn, "hq:2", [], text=TEXT, reviews=())
    conn.execute("INSERT INTO task_template (notice_key, ord, title, due) VALUES ('hq:1', 1, '신청서', '2026-03-18')")
    conn.commit()
    if isinstance(body.get("condition"), dict):
        body = {"condition": body["condition"] | {"source_id": {"SID": sid, "OTHER": other}.get(
            body["condition"]["source_id"], body["condition"]["source_id"])}}
    before = conn.execute("SELECT * FROM card WHERE notice_key = 'hq:1'").fetchone()
    assert client.put(f"/admin/api/reviews/{review_id(conn, 'hq:1')}", json=body, auth=PW).status_code == 422
    assert tuple(conn.execute("SELECT * FROM card WHERE notice_key = 'hq:1'").fetchone()) == tuple(before)


def test_notice_without_saved_text_can_only_be_hidden_or_redated(conn, client):
    sid = add_card(conn, "hq:1", [unresolved("c1")], text="", reviews=(("c1", "열람 불가"),))
    rid = review_id(conn, "hq:1")
    assert client.put(f"/admin/api/reviews/{rid}", json={"condition": gpa_fix(sid)}, auth=PW).status_code == 422
    assert client.put(f"/admin/api/reviews/{rid}", json={"hidden": True}, auth=PW).status_code == 200


def test_unknown_review_is_404(conn, client):
    assert client.put("/admin/api/reviews/99", json={"hidden": True}, auth=PW).status_code == 404
