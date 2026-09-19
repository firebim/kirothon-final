"""Operator screen (SPEC 8.5, tier 2): fix the review queue by hand, then re-judge every student
who has entered information. All of /admin sits behind HTTP Basic with ADMIN_PASSWORD.
app.main includes this router at its end, so import app.main first (uvicorn and conftest do)."""
import json
import math
import os
import re
import secrets
from datetime import date

from fastapi import APIRouter, Body, Depends, HTTPException
from fastapi.responses import FileResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials

from app import judge
from app.main import SCORES, STATIC, get_conn


def admin_only(creds: HTTPBasicCredentials = Depends(HTTPBasic())):
    """Any user name; the password must be ADMIN_PASSWORD. Empty ADMIN_PASSWORD lets nobody in."""
    password = os.environ.get("ADMIN_PASSWORD") or ""
    if not password or not secrets.compare_digest(creds.password.encode(), password.encode()):
        raise HTTPException(401, "wrong password", headers={"WWW-Authenticate": "Basic"})


router = APIRouter(prefix="/admin", dependencies=[Depends(admin_only)])


def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def names(v):
    return isinstance(v, list) and v and all(isinstance(x, str) and x for x in v)


LANG_TESTS = {*SCORES, "OPIc"}
# SPEC 6.2 table: type -> (params keys, value check). unresolved is what a fix replaces, not a fix.
PARAMS = {
    "semesters": ({"min"}, lambda p: is_int(p["min"])),
    "grade": ({"min", "max"}, lambda p: is_int(p["min"]) and is_int(p["max"])),
    "status": ({"allowed"}, lambda p: names(p["allowed"])),
    "gpa": ({"min", "scope"}, lambda p: is_num(p["min"]) and p["scope"] in ("cumulative", "last")),
    "credits": ({"min", "scope"}, lambda p: is_int(p["min"]) and p["scope"] in ("last", "total")),
    "lang": ({"any_of"}, lambda p: isinstance(p["any_of"], dict) and p["any_of"] and all(
        k in LANG_TESTS and (v in judge.OPIC if k == "OPIc" else is_num(v)) for k, v in p["any_of"].items())),
    "topik": ({"min"}, lambda p: is_int(p["min"])),
    "major": ({"majors"}, lambda p: names(p["majors"])),
    "income": ({"max"}, lambda p: is_int(p["max"])),
    "admission_year": ({"min", "max"}, lambda p: all(v is None or is_int(v) for v in p.values())
                       and any(v is not None for v in p.values())),
    "history": ({"flag", "must"}, lambda p: isinstance(p["flag"], str) and p["flag"]
                and isinstance(p["must"], bool)),
    "none": (set(), lambda p: True),
}
CONDITION_KEYS = {"id", "type", "label", "need", "params", "source_id", "quote"}


def check_condition(conn, key: str, c, cid: str) -> dict:
    """A fixed condition must keep SPEC 6.2: params per the table, quote verbatim in one raw_source
    row of this notice. It takes the id of the condition it replaces. 422 otherwise."""
    if not isinstance(c, dict) or set(c) - CONDITION_KEYS:
        raise HTTPException(422, "condition keys are type, label, need, params, source_id, quote")
    spec, p = PARAMS.get(c.get("type")), c.get("params")
    if not spec or not isinstance(p, dict) or set(p) != spec[0] or not spec[1](p):
        raise HTTPException(422, "type and params must match SPEC 6.2")
    if not all(isinstance(c.get(k), str) and c[k].strip() for k in ("label", "need", "quote")):
        raise HTTPException(422, "label, need and quote are required")
    src = is_int(c.get("source_id")) and conn.execute(
        "SELECT text FROM raw_source WHERE id = ? AND notice_key = ?", (c["source_id"], key)).fetchone()
    if not src or c["quote"] not in src["text"]:
        raise HTTPException(422, "quote must appear verbatim in one raw source of this notice")
    return {"id": cid, "type": c["type"], "label": c["label"], "need": c["need"], "params": p,
            "source_id": c["source_id"], "quote": c["quote"]}


def check_apply_end(conn, key: str, v) -> None:
    """YYYY-MM-DD or null, never before a task's due (a card without apply_end has no tasks)."""
    if v is not None:
        try:
            ok = isinstance(v, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", v) and date.fromisoformat(v)
        except ValueError:
            ok = False
        if not ok:
            raise HTTPException(422, "apply_end is YYYY-MM-DD or null")
    due = conn.execute("SELECT max(due) FROM task_template WHERE notice_key = ?", (key,)).fetchone()[0]
    if due is not None and (v is None or v < due):
        raise HTTPException(422, f"apply_end cannot be before a task due on {due}")


@router.get("")
def page():
    return FileResponse(STATIC / "admin.html")


@router.get("/api/reviews")
def reviews(conn=Depends(get_conn)):
    """Open reviews by id, each with its card and the notice link."""
    rows = conn.execute(
        "SELECT r.*, c.title, c.apply_end, c.hidden, c.conditions, n.url FROM review r"
        " JOIN card c ON c.notice_key = r.notice_key JOIN notice n ON n.key = r.notice_key"
        " WHERE r.resolved = 0 ORDER BY r.id").fetchall()
    return [dict(r, hidden=bool(r["hidden"]), conditions=json.loads(r["conditions"])) for r in rows]


@router.get("/api/notices/{key}/raw")
def raw(key: str, conn=Depends(get_conn)):
    """Raw sources of any card, listed or not, with each quote marked as in SPEC 7 원문 시트."""
    card = conn.execute("SELECT conditions FROM card WHERE notice_key = ?", (key,)).fetchone()
    if card is None:
        raise HTTPException(404, "no card")
    conds = json.loads(card["conditions"])
    out = []
    for r in conn.execute("SELECT * FROM raw_source WHERE notice_key = ? ORDER BY ord, id", (key,)):
        text = r["text"]
        quotes = [c["quote"] for c in conds if c.get("quote") and c.get("source_id") == r["id"]]
        found = sorted({(text.find(q), text.find(q) + len(q)) for q in quotes if q in text})
        out.append({"id": r["id"], "kind": r["kind"], "label": r["label"], "url": r["url"], "text": text,
                    "highlights": [list(h) for h in found]})
    return out


@router.put("/api/reviews/{review_id}")
def fix(review_id: int, body: dict = Body(...), conn=Depends(get_conn)):
    """Apply a fix; keys left out stay as they are. Returns how many students were re-judged
    against this card and how many of them turned eligible."""
    r = conn.execute("SELECT * FROM review WHERE id = ? AND resolved = 0", (review_id,)).fetchone()
    card = r and conn.execute("SELECT * FROM card WHERE notice_key = ?", (r["notice_key"],)).fetchone()
    if not card:
        raise HTTPException(404, "no open review with a card")
    if set(body) - {"condition", "apply_end", "hidden"}:
        raise HTTPException(422, "body keys are condition, apply_end, hidden")
    key, old = card["notice_key"], json.loads(card["conditions"])
    new, resolved, apply_end, hidden = old, False, card["apply_end"], card["hidden"]
    if "condition" in body:
        # The review covers its own condition, or every unresolved one when it is about the whole card.
        covered = [i for i, c in enumerate(old)
                   if c["type"] == "unresolved" and r["condition_id"] in (None, c["id"])]
        if not covered:
            raise HTTPException(422, "no unresolved condition left for this review")
        i = covered[0]
        new = old[:i] + [check_condition(conn, key, body["condition"], old[i]["id"])] + old[i + 1:]
        resolved = len(covered) == 1
    if "apply_end" in body:
        check_apply_end(conn, key, body["apply_end"])
        apply_end = body["apply_end"]
    if "hidden" in body:
        if not isinstance(body["hidden"], bool):
            raise HTTPException(422, "hidden is true or false")
        hidden = int(body["hidden"])

    # Everyone who entered anything, list visibility (hidden, deadline) aside.
    profiles = [json.loads(p) for (p,) in conn.execute("SELECT profile FROM student WHERE profile != '{}'")]
    newly = sum(not judge.judge_card({"conditions": old}, p)["eligible"]
                and judge.judge_card({"conditions": new}, p)["eligible"] for p in profiles)
    with conn:
        conn.execute("UPDATE card SET conditions = ?, apply_end = ?, hidden = ? WHERE notice_key = ?",
                     (json.dumps(new, ensure_ascii=False), apply_end, hidden, key))
        if resolved:
            conn.execute("UPDATE review SET resolved = 1 WHERE id = ?", (review_id,))
    return {"resolved": resolved, "rejudged": len(profiles), "newly_eligible": newly}
