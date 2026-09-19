"""FastAPI app: the student screen and the /api routes (SPEC 7, 8.2)."""
import json
import os
import secrets
from datetime import datetime
from pathlib import Path

from fastapi import Body, Depends, FastAPI, Header, HTTPException
from fastapi.responses import FileResponse, Response

from app import db, judge

STATIC = Path(__file__).resolve().parent.parent / "static"

app = FastAPI()

CATEGORIES = ("장학", "인턴·현장실습", "국제교류", "교내활동", "학사·전공",
              "한국어·문화", "창업", "공모전·경진대회", "자격증·어학")  # SPEC 6.3
# Number keys and their allowed ends (SPEC 7). Each takes a number, a range {"min", "max"}, or null.
NUMBERS = {"semesters": (0, 8), "grad_year": (2026, 2029), "gpa": (0, 4.5), "topik": (0, 6),
           "gpa_last": (0, 4.5), "credits_last": (0, 30), "credits_total": (0, 250),
           "income_bracket": (0, 10), "admission_year": (2000, 2026)}
REALS = {"gpa", "gpa_last"}  # every other number key takes integers only (range ends too)
NO_RANGE = {"semesters", "topik"}
SCORES = {"TOEIC": (10, 990), "TOEFL iBT": (0, 120), "TOEIC Speaking": (0, 200), "IELTS": (0, 9)}
CHOICES = {"status": ("재학", "휴학", "졸업예정"), "grad_term": ("2월", "8월")}
PROFILE_KEYS = {*NUMBERS, *CHOICES, "major", "langs", "interests", "history"}  # SPEC 6.4

# SPEC 7 "목록에 보이는 카드", in list order: revealed NEW first, then deadline, then key.
VISIBLE = """
SELECT c.* FROM card c JOIN notice n ON n.key = c.notice_key
WHERE c.check_ok = 1 AND c.hidden = 0 AND c.linked_to IS NULL
  AND c.apply_end >= ? AND (c.apply_start IS NULL OR c.apply_start <= ?)
  AND n.posted_date <= ? AND (c.demo_new = 0 OR ? = 1)
ORDER BY c.demo_new DESC, c.apply_end, c.notice_key
"""


def today() -> str:
    return os.environ.get("DEMO_TODAY") or "2026-03-16"


def get_conn():
    conn = db.connect()
    try:
        yield conn
    finally:
        conn.close()


def student(x_student_id: str | None = Header(None), conn=Depends(get_conn)):
    """The caller's student row. 401 when X-Student-Id is missing or unknown."""
    row = conn.execute("SELECT * FROM student WHERE id = ?", (x_student_id or "",)).fetchone()
    if row is None:
        raise HTTPException(401, "unknown student")
    return row


def number_ok(v, lo, hi, integer: bool) -> bool:
    """lo <= v <= hi for a JSON number. NaN, infinities and huge ints fail the comparison itself."""
    if isinstance(v, bool) or not isinstance(v, int if integer else (int, float)):
        return False
    return lo <= v <= hi


def score_ok(test, score) -> bool:
    if not isinstance(score, str):
        return False
    if test == "OPIc":
        return score in judge.OPIC
    if test not in SCORES:
        return False
    try:
        v = float(score)
    except ValueError:  # "" included
        return False
    lo, hi = SCORES[test]
    return lo <= v <= hi  # also rejects "nan" and "inf"


def check_profile(p: dict) -> None:
    """Raise ValueError when a whole profile breaks the SPEC 7 student-info rules."""
    if extra := set(p) - PROFILE_KEYS:
        raise ValueError(f"unknown keys: {sorted(extra)}")
    for k, (lo, hi) in NUMBERS.items():
        v = p.get(k)
        if v is None:
            continue
        integer = k not in REALS
        if isinstance(v, dict) and k not in NO_RANGE:
            ends = [x for x in (v.get("min"), v.get("max")) if x is not None]
            ok = set(v) == {"min", "max"} and all(number_ok(x, lo, hi, integer) for x in ends) \
                and ends == sorted(ends)
        else:
            ok = number_ok(v, lo, hi, integer)
        if not ok:
            raise ValueError(f"invalid {k}")
    for k, allowed in CHOICES.items():
        if k in p and p[k] not in allowed:
            raise ValueError(f"invalid {k}")
    if "major" in p and not (isinstance(p["major"], str) and 1 <= len(p["major"]) <= 50):
        raise ValueError("invalid major")
    if "interests" in p and not (isinstance(p["interests"], list) and all(x in CATEGORIES for x in p["interests"])):
        raise ValueError("invalid interests")
    langs = p.get("langs", {})
    if not (isinstance(langs, dict) and all(score_ok(t, s) for t, s in langs.items())):
        raise ValueError("invalid langs")
    history = p.get("history", {})
    if not (isinstance(history, dict) and len(history) <= 100
            and all(len(f) <= 50 and (v is None or isinstance(v, bool)) for f, v in history.items())):
        raise ValueError("invalid history")


def visible(conn, s) -> list:
    """Card rows visible to student row s, in list order."""
    t = today()
    return conn.execute(VISIBLE, (t, t, t, s["revealed_new"])).fetchall()


def visible_card(conn, s, key: str):
    """One visible card row, or 404 (SPEC 7: cards outside the list)."""
    card = next((c for c in visible(conn, s) if c["notice_key"] == key), None)
    if card is None:
        raise HTTPException(404, "not in the list")
    return card


def plan_keys(conn, s) -> set:
    return {r[0] for r in conn.execute("SELECT notice_key FROM plan WHERE student_id = ?", (s["id"],))}


def items(conn, s) -> list[dict]:
    """Every card visible to student row s, as SPEC 7 list items in list order."""
    profile = json.loads(s["profile"])
    planned = plan_keys(conn, s)
    return [{"key": c["notice_key"], "title": c["title"], "sub": c["sub"], "dept": c["dept"],
             "category": c["category"], "apply_start": c["apply_start"], "apply_end": c["apply_end"],
             "is_new": bool(c["demo_new"]), "planned": c["notice_key"] in planned,
             **judge.judge_card(c, profile)}
            for c in visible(conn, s)]


def detail(conn, s, item: dict, alt=None) -> dict:
    """A list item plus the SPEC 7 detail fields. Only GET /api/notices/{key} passes alt."""
    card = conn.execute("SELECT c.fields, n.url, n.posted_date FROM card c JOIN notice n ON n.key = c.notice_key"
                        " WHERE c.notice_key = ?", (item["key"],)).fetchone()
    tasks = conn.execute("SELECT t.id, t.title, t.due, d.task_id IS NOT NULL AS done FROM task_template t"
                         " LEFT JOIN task_done d ON d.task_id = t.id AND d.student_id = ?"
                         " WHERE t.notice_key = ? ORDER BY t.ord, t.id", (s["id"], item["key"]))
    return {**item, "url": card["url"], "posted_date": card["posted_date"], "fields": json.loads(card["fields"]),
            "tasks": [dict(t) | {"done": bool(t["done"])} for t in tasks], "alt": alt}


def me(conn, s) -> dict:
    return {"profile": json.loads(s["profile"]), "eligible_count": sum(i["eligible"] for i in items(conn, s))}


def save_profile(conn, s, profile: dict) -> dict:
    try:
        check_profile(profile)
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    text = json.dumps(profile, ensure_ascii=False)
    with conn:
        conn.execute("UPDATE student SET profile = ? WHERE id = ?", (text, s["id"]))
    return me(conn, dict(s, profile=text))


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/api/config")
def config(conn=Depends(get_conn)):
    sources = conn.execute("SELECT count(DISTINCT source_id) FROM notice").fetchone()[0]
    row = conn.execute("SELECT value FROM meta WHERE key = 'suggested_questions'").fetchone()
    return {"today": today(), "sources": sources,
            "suggested_questions": json.loads(row["value"]) if row else []}


@app.post("/api/students")
def create_student(conn=Depends(get_conn)):
    sid = secrets.token_urlsafe(16)
    with conn:
        conn.execute("INSERT INTO student (id, created_at) VALUES (?, ?)",
                     (sid, datetime.now().isoformat(timespec="seconds")))
    return {"id": sid}


@app.get("/api/me")
def get_me(s=Depends(student), conn=Depends(get_conn)):
    return me(conn, s)


@app.put("/api/me")
def put_me(profile: dict = Body(...), s=Depends(student), conn=Depends(get_conn)):
    return save_profile(conn, s, profile)


@app.patch("/api/me")
def patch_me(body: dict = Body(...), s=Depends(student), conn=Depends(get_conn)):
    """Replace the given keys; history merges flag by flag, langs is replaced whole."""
    profile = json.loads(s["profile"])
    if isinstance(body.get("history"), dict) and isinstance(profile.get("history"), dict):
        body["history"] = profile["history"] | body["history"]
    return save_profile(conn, s, profile | body)


@app.get("/api/notices")
def notices(s=Depends(student), conn=Depends(get_conn)):
    return {"items": items(conn, s)}


@app.get("/api/notices/{key}")
def notice(key: str, s=Depends(student), conn=Depends(get_conn)):
    listed = items(conn, s)
    item = next((i for i in listed if i["key"] == key), None)
    if item is None:
        raise HTTPException(404, "not in the list")
    alt = None
    if any(r["status"] == "fail" for r in item["rows"]):  # SPEC 8.2
        ok = [i for i in listed if i["eligible"] and i["key"] != key]
        same = [i for i in ok if i["category"] == item["category"]]
        free = [i for i in ok if all(r["type"] == "none" for r in i["rows"])]
        alt = min(same or free, key=lambda i: (i["apply_end"], i["key"]), default=None)
    return detail(conn, s, item, alt)


@app.get("/api/notices/{key}/raw")
def raw(key: str, s=Depends(student), conn=Depends(get_conn)):
    """Raw sheet (SPEC 7 원문 시트): the sources read at interpretation, with each quote marked."""
    conds = json.loads(visible_card(conn, s, key)["conditions"])
    sections = []
    for r in conn.execute("SELECT * FROM raw_source WHERE notice_key = ? ORDER BY ord, id", (key,)):
        text = r["text"]
        quotes = [c["quote"] for c in conds if c.get("quote") and c.get("source_id") == r["id"]]
        found = sorted({(text.find(q), text.find(q) + len(q)) for q in quotes if q in text})
        sections.append({"kind": r["kind"], "label": r["label"], "url": r["url"], "text": text,
                         "highlights": [list(h) for h in found]})
    return {"path": " → ".join(x["label"] for x in sections), "sections": sections}


@app.post("/api/judge")
def what_if(notice_keys: list[str] = Body(...), overrides: dict = Body({}),
            s=Depends(student), conn=Depends(get_conn)):
    """Judge the given visible cards on the profile with overrides laid over it. Saves nothing."""
    try:
        check_profile(overrides)  # each key, as PATCH does
        profile = judge.with_overrides(json.loads(s["profile"]), overrides)
        check_profile(profile)  # the merged history size
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    cards = {c["notice_key"]: c for c in visible(conn, s)}
    if missing := [k for k in notice_keys if k not in cards]:
        raise HTTPException(404, f"not in the list: {missing}")
    return [judge.judge_card(cards[k], profile) for k in notice_keys]


@app.get("/api/ask")
def ask(field: str | None = None, s=Depends(student), conn=Depends(get_conn)):
    """Ask-back card (SPEC 7 되묻기 카드) or null. 422 when field has no question template."""
    try:
        return judge.ask(visible(conn, s), json.loads(s["profile"]), field)
    except ValueError as e:
        raise HTTPException(422, str(e)) from e


@app.get("/api/plan")
def plan(s=Depends(student), conn=Depends(get_conn)):
    """Planned cards as details (alt null), by deadline (SPEC 7, 10.1 A6)."""
    planned = sorted((i for i in items(conn, s) if i["planned"]), key=lambda i: (i["apply_end"], i["key"]))
    return {"items": [detail(conn, s, i) for i in planned]}


@app.post("/api/plan/{key}")
def plan_add(key: str, s=Depends(student), conn=Depends(get_conn)):
    """409 unless the card is eligible now; "확인 필요" counts as not eligible (SPEC 8.2, 10.1 A5)."""
    if not judge.judge_card(visible_card(conn, s, key), json.loads(s["profile"]))["eligible"]:
        raise HTTPException(409, "not eligible")
    with conn:
        conn.execute("INSERT OR IGNORE INTO plan VALUES (?, ?, ?)",
                     (s["id"], key, datetime.now().isoformat(timespec="seconds")))
    return Response(status_code=204)


@app.delete("/api/plan/{key}")
def plan_remove(key: str, s=Depends(student), conn=Depends(get_conn)):
    with conn:
        conn.execute("DELETE FROM plan WHERE student_id = ? AND notice_key = ?", (s["id"], key))
    return Response(status_code=204)


@app.put("/api/tasks/{task_id}")
def set_task(task_id: int, done: bool = Body(..., embed=True), s=Depends(student), conn=Depends(get_conn)):
    """Tick or untick one task for this student. Home, detail and plan all tick tasks (SPEC 8.3)."""
    if conn.execute("SELECT 1 FROM task_template WHERE id = ?", (task_id,)).fetchone() is None:
        raise HTTPException(404, "unknown task")
    with conn:
        if done:
            conn.execute("INSERT OR IGNORE INTO task_done VALUES (?, ?)", (s["id"], task_id))
        else:
            conn.execute("DELETE FROM task_done WHERE student_id = ? AND task_id = ?", (s["id"], task_id))
    return Response(status_code=204)


@app.get("/api/alerts")
def alerts(s=Depends(student), conn=Depends(get_conn)):
    """SPEC 8.1 알림 over the visible cards, in kind order new, deadline, today."""
    cards = visible(conn, s)
    planned = plan_keys(conn, s)
    tasks = conn.execute("SELECT t.notice_key, t.title, t.due, d.task_id IS NOT NULL AS done FROM task_template t"
                         " LEFT JOIN task_done d ON d.task_id = t.id AND d.student_id = ?"
                         " ORDER BY t.notice_key, t.ord, t.id", (s["id"],)).fetchall()
    return judge.alerts(json.loads(s["profile"]), today(), [c for c in cards if c["demo_new"]],
                        [c for c in cards if c["notice_key"] in planned], tasks)


@app.post("/api/reveal-new")
def reveal_new(s=Depends(student), conn=Depends(get_conn)):
    """Show the demo_new card to this student only. A second call gets no items."""
    with conn:
        changed = conn.execute("UPDATE student SET revealed_new = 1 WHERE id = ? AND revealed_new = 0",
                               (s["id"],)).rowcount
    if not changed:
        return {"items": []}
    return {"items": [i for i in items(conn, dict(s, revealed_new=1)) if i["is_new"]]}


from app import chat  # noqa: E402  app.chat imports this module, so it comes last
app.include_router(chat.router)
from app import admin  # noqa: E402  app.admin imports this module too, so it comes last
app.include_router(admin.router)
