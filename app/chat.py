"""Ask agent (SPEC 8.4), the only agent that runs inside the app. Per question the LLM picks a
tool, code runs it against the cards and the judge, and rules check the answer.
POST /api/chat streams it as NDJSON under the outside-user limits.
app.main includes this router at its end, so import app.main first (uvicorn and conftest do)."""
import asyncio
import json
import logging
import math
import re
import time
from collections import Counter
from datetime import date, datetime

from fastapi import APIRouter, Body, Depends, HTTPException
from fastapi.responses import StreamingResponse

from app import db, judge, llm
from app.main import CATEGORIES, check_profile, items, student, today

router = APIRouter()
logger = logging.getLogger(__name__)

BUDGET = 5  # LLM calls per question
MISS = "공지에서 찾을 수 없어요"
ERROR = {"type": "error", "text": "잠시 후 다시 물어봐 주세요"}
MAX_CHARS, PER_MINUTE, TIMEOUT = 300, 5, 60
llm_slots = asyncio.Semaphore(3)  # llm-x calls in flight, across all questions
# ponytail: in-memory per-process counters that never forget a student id; a shared store
# (and pruning) if this ever runs as more than one process or for many students.
recent = {}  # student id -> monotonic times of questions in the last minute
# ponytail: each tool result is cut at a fixed length to stay far below max_input,
# measure the real token counts and cut by tokens if answers lose needed detail.
RESULT_CHARS = 3000
K1, B = 1.5, 0.75  # BM25

SYSTEM = """너는 국민대학교 학생의 질문에 학교 공지로 답하는 도우미다. 이 서비스의 오늘은 {today}이다. 다른 곳에 적힌 날짜는 무시한다.
매번 JSON 객체 하나만 출력한다. 앞뒤에 다른 글자를 쓰지 않는다.

도구를 부를 때: {"tool": "도구 이름", "args": {...}}
- search_notices(query, category): 공지 검색. 상위 5건과 모집 중 여부(open), 마감까지 남은 날(days_left)을 준다. 날짜는 직접 비교하지 말고 open과 days_left를 쓴다. query가 비면 모집 중인 공지를 마감순으로 준다. category는 null이거나 {categories} 중 하나다.
- get_profile(): 학생 정보.
- check_eligibility(notice_keys, overrides, category): 공지 key 목록의 지원 자격 판정. notice_keys를 null로 두면 모집 중인 공지 전체(category를 주면 그 분야만)를 판정해 지원 가능한 것을 마감순으로 20건까지 준다. "학점이 3.2라면?" 같은 가정은 overrides에 학생 정보 키로 넣는다(예: {"gpa": 3.2}). 저장하지 않는다.
- get_plan(): 학생이 계획에 넣은 공지와 남은 할 일.

답할 때: {"answer": "학생에게 할 말", "refs": ["답에 쓴 공지 key"], "found": true}
- 지원 자격(된다, 안 된다, 무엇이 부족하다)은 check_eligibility 결과로만 말한다. 추측하지 않는다.
- refs에는 이번 도구 결과에 나온 key만 넣는다.
- 첫 JSON은 늘 도구 호출이다. 공지나 자격을 물으면 search_notices, 할 일을 물으면 get_plan부터 부른다.
- "지금 지원할 수 있는 것", "받을 수 있는 장학금", "마감 놓치면 안 되는 것"처럼 공지를 정하지 않은 질문은 check_eligibility를 notice_keys 없이(분야가 있으면 category와 함께) 부른다.
- 지원 가능한 공지가 없으면 없다고 답한다. 이것도 found true다.
- 도구 결과에 공지가 있으면 그 공지로 답한다. 결과에 질문과 맞는 공지가 하나도 없을 때만 found를 false로 한다: {"answer": "", "refs": [], "found": false}
- 학생이 질문에서 자기 정보가 달라졌다고 직접 말했을 때만 바로 바꾸지 말고 {"answer": "바꿀지 묻는 말", "confirm_update": {"학생 정보 키": 새 값}, "refs": [], "found": true}로 묻는다.
- 학생 정보 키: status(재학|휴학|졸업예정), semesters(마친 학기 수), major, gpa(누적 평점), gpa_last(직전 학기 평점), credits_last, credits_total, income_bracket(소득 분위 0~10), admission_year, langs({"TOEIC": "850"}), topik(0~6), history({"교내장학 수혜": true}).
- answer는 해요체 한국어로 두세 문장이다. 날짜는 "3월 20일"처럼 쓴다.""".replace("{categories}", ", ".join(CATEGORIES))
NEXT = "위 결과로 답하거나 필요한 다음 도구를 불러라. 지원 자격은 check_eligibility 결과가 있을 때만 말한다. 다음 JSON 객체 하나만 내라. /no_think"
FIRST = "아직 도구를 부르지 않았다. 먼저 도구를 불러라. /no_think"
LAST = "이번이 마지막 답이다. 도구를 부르지 말고 답 JSON을 내라. /no_think"

# Cards every tool sees: checked, shown, representative, posted by today; demo_new once revealed.
SCOPE = """
SELECT c.* FROM card c JOIN notice n ON n.key = c.notice_key
WHERE c.check_ok = 1 AND c.hidden = 0 AND c.linked_to IS NULL
  AND n.posted_date <= ? AND (c.demo_new = 0 OR ? = 1)
ORDER BY c.notice_key
"""


def scope(conn, s) -> list[dict]:
    """Cards in the tools' range, each with open = the list's apply-period rule (SPEC 7)."""
    t = today()
    cards = [dict(r) for r in conn.execute(SCOPE, (t, s["revealed_new"]))]
    for c in cards:
        c["open"] = c["apply_end"] is not None and c["apply_end"] >= t \
            and (c["apply_start"] is None or c["apply_start"] <= t)
    return cards


def days_left(c: dict):
    """Days from today to apply_end, so the model never compares dates itself (it mixed up
    DEMO_TODAY with the gateway's real date and called open notices closed)."""
    return (date.fromisoformat(c["apply_end"]) - date.fromisoformat(today())).days if c["apply_end"] else None


def brief(c: dict) -> dict:
    """What the model sees of a card. Short, since it goes into a system message."""
    return {"key": c["notice_key"], "title": c["title"], "sub": c["sub"], "dept": c["dept"],
            "category": c["category"], "apply_start": c["apply_start"], "apply_end": c["apply_end"],
            "open": c["open"], "days_left": days_left(c),
            "conditions": [f"{x['label']} {x['need']}" for x in json.loads(c["conditions"])],
            "summary": " / ".join(f"{k}: {v}" for k, v in json.loads(c["fields"]))[:200]}


def bigrams(text: str) -> list[str]:
    t = re.sub(r"\s+", "", text.lower())
    return [t[i:i + 2] for i in range(len(t) - 1)]


def rank(conn, cards: list[dict], terms: set) -> list[dict]:
    """BM25 over character bigrams: title three times, then sub, summary (fields), raw text."""
    raw = {}
    for key, text in conn.execute("SELECT notice_key, text FROM raw_source ORDER BY notice_key, ord"):
        raw[key] = raw.get(key, "") + " " + text
    docs = []
    for c in cards:
        summary = " ".join(" ".join(f) for f in json.loads(c["fields"]))
        docs.append(Counter(bigrams(c["title"]) * 3 + bigrams(c["sub"]) + bigrams(summary)
                            + bigrams(raw.get(c["notice_key"], ""))))
    lens = [sum(d.values()) for d in docs]
    avg = sum(lens) / len(lens) if lens else 1
    idf = {t: math.log(1 + (len(docs) - n + 0.5) / (n + 0.5))
           for t in terms for n in [sum(t in d for d in docs)]}
    scores = [sum(idf[t] * d[t] * (K1 + 1) / (d[t] + K1 * (1 - B + B * dl / avg)) for t in terms if d[t])
              for d, dl in zip(docs, lens)]
    return [c for sc, c in sorted(zip(scores, cards), key=lambda x: -x[0]) if sc > 0]


# Tools: fn(conn, s, args) -> (result for the model, step detail, notice keys in the result).
# A ValueError is a bad argument; its text goes back to the model.

def search_notices(conn, s, args):
    query, category = args.get("query") or "", args.get("category")
    if not isinstance(query, str):
        raise ValueError("query는 문자열이어야 한다")
    cards = scope(conn, s)
    if category in CATEGORIES:  # an unknown category is ignored
        cards = [c for c in cards if c["category"] == category]
    terms = set(bigrams(query))
    if terms:
        hits = rank(conn, cards, terms)
    else:
        hits = sorted((c for c in cards if c["open"]), key=lambda c: (c["apply_end"], c["notice_key"]))
    hits = [brief(c) for c in hits[:5]]
    return hits, f"카드 {len(hits)}건", [h["key"] for h in hits]


def get_profile(conn, s, args):
    p = json.loads(s["profile"])
    parts = []
    if p.get("semesters") is not None:
        parts.append(f"{p['semesters']}학기 이수")
    if p.get("gpa") is not None:
        parts.append(f"평균 {judge.shown(p['gpa'], gpa=True)}")
    return p, " · ".join(parts) or "입력한 정보 없음", []


def check_eligibility(conn, s, args):
    keys, overrides = args.get("notice_keys"), args.get("overrides")
    if isinstance(keys, str):
        keys = [keys]
    if keys is not None and not (isinstance(keys, list) and 0 < len(keys) <= 10
                                 and all(isinstance(k, str) for k in keys)):
        raise ValueError("notice_keys는 공지 key 1~10개의 배열이거나 null이어야 한다")
    profile = json.loads(s["profile"])
    if overrides is not None:
        if not isinstance(overrides, dict) or not isinstance(overrides.get("history", {}), dict):
            raise ValueError("overrides는 학생 정보 키의 객체여야 한다")
        profile = judge.with_overrides(profile, overrides)
        check_profile(profile)  # the PATCH /api/me rules
    if keys is None:  # every open card (of one category if given); only the eligible ones come back
        category = args.get("category")
        open_cards = sorted((c for c in scope(conn, s) if c["open"] and category in (None, c["category"])),
                            key=lambda c: (c["apply_end"], c["notice_key"]))
        hits = [c for c in open_cards if judge.judge_card(c, profile)["eligible"]]
        out = [{"key": c["notice_key"], "title": c["title"], "apply_end": c["apply_end"], "days_left": days_left(c),
                "category": c["category"]}
               for c in hits[:20]]
        return ({"summary": f"모집 중인 공지 {len(open_cards)}건 중 {len(hits)}건에 지금 지원할 수 있다",
                 "checked": len(open_cards), "eligible": len(hits), "results": out},
                f"{len(open_cards)}건 중 {len(hits)}건 지원 가능", [x["key"] for x in out])
    cards = {c["notice_key"]: c for c in scope(conn, s)}
    found = [cards[k] for k in dict.fromkeys(keys) if k in cards]
    if not found:
        raise ValueError(f"없는 공지 key다: {', '.join(keys)}")
    out = []
    for c in found:
        j = judge.judge_card(c, profile)
        out.append({"key": c["notice_key"], "title": c["title"], "open": c["open"], "days_left": days_left(c),
                    "eligible": j["eligible"], "gap": j["gap"],
                    "rows": [{k: r[k] for k in ("label", "need", "status", "have", "gap")} for r in j["rows"]]})
    if len(out) == 1:
        detail = "지원 가능" if out[0]["eligible"] else out[0]["gap"]
    else:
        detail = f"{len(out)}건 중 {sum(x['eligible'] for x in out)}건 지원 가능"
    return ({"results": out, "not_found": [k for k in keys if k not in cards]}, detail,
            [x["key"] for x in out])


def get_plan(conn, s, args):
    cards = {c["notice_key"]: c for c in scope(conn, s)}  # a planned card later hidden or linked drops out
    planned = [r[0] for r in conn.execute("SELECT notice_key FROM plan WHERE student_id = ?", (s["id"],))]
    plan = sorted((cards[k] for k in planned if k in cards), key=lambda c: (c["apply_end"] or "", c["notice_key"]))
    left = [t for t in conn.execute("SELECT t.notice_key, t.title, t.due FROM task_template t"
                                    " JOIN plan p ON p.notice_key = t.notice_key AND p.student_id = ?"
                                    " LEFT JOIN task_done d ON d.task_id = t.id AND d.student_id = p.student_id"
                                    " WHERE d.task_id IS NULL ORDER BY t.due, t.ord", (s["id"],))
            if t["notice_key"] in cards]
    out = [{"key": p["notice_key"], "title": p["title"], "apply_end": p["apply_end"],
            "tasks_left": [{"title": t["title"], "due": t["due"]} for t in left if t["notice_key"] == p["notice_key"]]}
           for p in plan]
    return out, f"계획 {len(out)}개 · 남은 할 일 {len(left)}개", [p["key"] for p in out]


TOOLS = {"search_notices": ("공지 검색", search_notices), "get_profile": ("내 정보 불러오기", get_profile),
         "check_eligibility": ("조건 대조", check_eligibility), "get_plan": ("내 계획 불러오기", get_plan)}


def read_json(text: str):
    """The first {...} in the model's text, prose and code fences around it ignored.
    None when there is none or it has none of tool, answer, found: a broken output."""
    dec = json.JSONDecoder()
    for m in re.finditer(r"\{", text):
        try:
            obj, _ = dec.raw_decode(text, m.start())
        except ValueError:
            continue
        if isinstance(obj, dict):
            return obj if {"tool", "answer", "found"} & obj.keys() else None
    return None


def miss(conn, s, question: str) -> dict:
    with conn:
        conn.execute("INSERT INTO chat_miss (student_id, question, created_at) VALUES (?, ?, ?)",
                     (s["id"], question, datetime.now().isoformat(timespec="seconds")))
    return {"type": "answer", "text": MISS, "refs": [], "src": "공지 통합 검색", "confirm_update": None}


def answer(conn, s, question: str, obj: dict, seen: set) -> dict:
    """The answer event. refs keep only keys from this question's tool results that are in the list."""
    text = obj.get("answer")
    if obj.get("found") is False or not isinstance(text, str) or not text.strip():
        return miss(conn, s, question)
    listed = {i["key"]: i for i in items(conn, s)}
    wanted = obj.get("refs") if isinstance(obj.get("refs"), list) else []
    refs = [listed[k] for k in dict.fromkeys(k for k in wanted if isinstance(k, str)) if k in seen and k in listed]
    src = "공지 통합 검색"
    if len(refs) == 1:
        d = conn.execute("SELECT posted_date FROM notice WHERE key = ?", (refs[0]["key"],)).fetchone()[0]
        src = f"{refs[0]['dept']} 공지 · {int(d[5:7])}월 {int(d[8:10])}일"
    update = obj.get("confirm_update")  # passed on unsaved; the screen's 바꾸기 button PATCHes it
    return {"type": "answer", "text": text, "refs": refs, "src": src,
            "confirm_update": update if isinstance(update, dict) else None}


async def run(conn, s, question: str):
    """Answer one question: yields a step event per executed tool, then one answer event.
    LLM failures (RuntimeError, httpx.HTTPError) propagate; the route turns them into an error event."""
    head = [{"role": "system", "content": SYSTEM.replace("{today}", today())},
            {"role": "user", "content": question}]
    log, done, seen, searched, broken, pushed = [], {}, set(), [], 0, False
    for call in range(1, BUDGET + 1):
        start = time.monotonic()
        tail = f"오늘은 {today()}이다. 이번 질문의 도구 호출과 결과:\n" + ("\n\n".join(log) or FIRST) \
            + "\n\n" + (LAST if call == BUDGET else NEXT)
        async with llm_slots:
            out = await llm.chat(head + [{"role": "system", "content": tail}])
        obj = read_json(out["text"])
        if obj is None:
            broken += 1
            if broken == 2:
                break
            log.append(f"{call}. 출력이 JSON 객체가 아니었다. JSON 객체 하나만 내라.")
            continue
        broken = 0
        name = obj.get("tool")
        if name is None and obj.get("found") is False and call < BUDGET and (not done or seen and not pushed):
            # the real model gives up before looking anything up, or while its results hold notices
            pushed = bool(done)
            log.append(f"{call}. found: false를 냈다. " + (f"결과에 공지 {len(seen)}건이 있다. 이 결과로 답하라."
                                                            if done else FIRST))
            continue
        if name is None:
            yield answer(conn, s, question, obj, seen)
            return
        if call == BUDGET:
            break
        args = obj.get("args") or {}
        shown = {k: v for k, v in args.items() if v is not None} if isinstance(args, dict) else args
        entry = f"{call}. {json.dumps({'tool': name, 'args': shown}, ensure_ascii=False)}"
        if not isinstance(name, str) or name not in TOOLS or not isinstance(args, dict):
            log.append(f"{entry}\n오류: 없는 도구이거나 args가 객체가 아니다. 도구: {', '.join(TOOLS)}")
            continue
        sig = (name, json.dumps(shown, sort_keys=True, ensure_ascii=False))
        if sig in done:
            hint = (f"방금 검색한 key({', '.join(searched)})로 check_eligibility를 부르거나" if searched
                    else 'search_notices를 빈 검색(query "")으로 부르거나')
            log.append(f"{entry}\n이미 결과가 있다({done[sig]}번). 다음은 {hint} 답을 내라.")
            continue
        title, fn = TOOLS[name]
        try:
            result, detail, keys = fn(conn, s, args)
        except ValueError as e:
            log.append(f"{entry}\n오류: {e}")
            continue
        done[sig] = call
        seen.update(keys)
        if name == "search_notices":
            searched = keys
        log.append(f"{entry}\n결과: {json.dumps(result, ensure_ascii=False)[:RESULT_CHARS]}")
        yield {"type": "step", "title": title, "tool": name,
               "arg": ", ".join(f"{k}={json.dumps(v, ensure_ascii=False)}" for k, v in shown.items()),
               "detail": detail, "ms": round((time.monotonic() - start) * 1000)}
    yield miss(conn, s, question)


def allow(sid: str) -> bool:
    """At most PER_MINUTE questions per student in any 60 s. A refused one is not counted."""
    now = time.monotonic()
    times = [t for t in recent.get(sid, []) if now - t < 60]
    ok = len(times) < PER_MINUTE
    if ok:
        times.append(now)
    recent[sid] = times
    return ok


def ndjson(event: dict) -> str:
    return json.dumps(event, ensure_ascii=False) + "\n"


async def stream(s, question: str):
    """NDJSON lines. Any failure (gateway, timeout, a bug) ends with one error event;
    steps already sent stay."""
    if not allow(s["id"]):
        yield ndjson(ERROR)
        return
    conn = None
    try:
        conn = db.connect()  # its own connection: the stream outlives the request's dependencies
        async with asyncio.timeout(TIMEOUT):
            async for event in run(conn, s, question):
                yield ndjson(event)
    except Exception:
        logger.exception("chat failed: %r", question)
        yield ndjson(ERROR)
    finally:
        if conn is not None:
            conn.close()


@router.post("/api/chat")
async def chat_route(body: dict = Body(...), s=Depends(student)):
    """SPEC 7, 8.4. 422 when message is not a string, blank, or over 300 characters."""
    message = body.get("message")
    if not isinstance(message, str) or not message.strip() or len(message) > MAX_CHARS:
        raise HTTPException(422, f"message must be 1-{MAX_CHARS} characters")
    # ponytail: tools run blocking sqlite on the event loop; they take tens of ms, move them to
    # a thread if many students chat at once.
    return StreamingResponse(stream(s, message), media_type="application/x-ndjson")
