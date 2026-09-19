"""Interpretation agent (SPEC 8.6, tier 2): one notice in, a card out (or a card plus review rows).
It calls llm-x, so the demo never runs it; the demo's cards were prepared the same way (SPEC 6.5).

    python -m app.interpret <notice_key> [--force]
"""
import asyncio
import io
import json
import re
import sys
import zipfile
from datetime import date, timedelta
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlparse
from xml.etree import ElementTree

import httpx
from pypdf import PdfReader

from app import db, judge, llm
from app.main import CATEGORIES

BUDGET = 8  # LLM calls per notice, broken JSON included
# ponytail: sources are cut to fit the gateway's 32k input (6k chars each, 18k in all);
# a long attachment's tail is never seen. Summarize per source first if that loses conditions.
SOURCE_CHARS, ALL_SOURCE_CHARS = 6000, 18000
REASONS = ("못 찾음", "열람 불가", "판독 저신뢰")
LANG_TESTS = ("TOEIC", "TOEFL iBT", "IELTS", "TOEIC Speaking", "OPIc")
FLAGS = ("교내장학 수혜", "교외장학 수혜", "국가근로 참여", "교환학생 파견 경험", "현장실습 참여 경험", "징계 이력",
         "편입생", "외국인 유학생", "다자녀 가구", "국가보훈 대상", "장애 학생", "다문화·한부모 가정", "지역 연고(<지역명>)")
# ponytail: made-up preparation days until the team's table arrives (SPEC 14 #4). First keyword in the
# task title wins, else 1 day; applying or submitting is due on the deadline itself (SPEC 6.5 #5).
PREP_DAYS = {"추천서": 7, "포트폴리오": 5, "공증": 5, "번역": 5, "자기소개서": 3, "계획서": 3,
             "증명서": 2, "확인서": 2, "작성": 1, "발급": 1, "준비": 1, "제출": 0, "신청": 0, "접수": 0, "지원": 0}


def is_int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def is_num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def strings(v) -> bool:
    return isinstance(v, list) and bool(v) and all(isinstance(x, str) and x for x in v)


# SPEC 6.2 table: type -> (params keys, value check).
PARAMS = {
    "semesters": ({"min"}, lambda p: is_int(p["min"])),
    "grade": ({"min", "max"}, lambda p: is_int(p["min"]) and is_int(p["max"])),
    "status": ({"allowed"}, lambda p: strings(p["allowed"]) and set(p["allowed"]) <= {"재학", "휴학", "졸업예정"}),
    "gpa": ({"min", "scope"}, lambda p: is_num(p["min"]) and p["scope"] in ("cumulative", "last")),
    "credits": ({"min", "scope"}, lambda p: is_int(p["min"]) and p["scope"] in ("last", "total")),
    "lang": ({"any_of"}, lambda p: isinstance(p["any_of"], dict) and bool(p["any_of"]) and all(
        k in LANG_TESTS and (v in judge.OPIC if k == "OPIc" else is_num(v)) for k, v in p["any_of"].items())),
    "topik": ({"min"}, lambda p: is_int(p["min"])),
    "major": ({"majors"}, lambda p: strings(p["majors"])),
    "income": ({"max"}, lambda p: is_int(p["max"])),
    "admission_year": ({"min", "max"}, lambda p: all(v is None or is_int(v) for v in (p["min"], p["max"]))
                       and (p["min"], p["max"]) != (None, None)),
    "history": ({"flag", "must"}, lambda p: isinstance(p["flag"], str) and bool(p["flag"])
                and isinstance(p["must"], bool)),
    "none": (set(), lambda p: True),
    "unresolved": ({"reason"}, lambda p: p["reason"] in REASONS),
}


def dept_names() -> list[str]:
    """The majors the screen offers (DEPTS in static/index.html). A major condition may only use these,
    or no student's major could ever match it."""
    # ponytail: parses the screen's JS array to keep one list; move DEPTS to a JSON file both read
    # if the array's format changes.
    html = (Path(__file__).resolve().parent.parent / "static" / "index.html").read_text(encoding="utf-8")
    block = html[html.index("const DEPTS = ["):html.index("const DEPT_NAMES")]
    return [d for inner in re.findall(r"\[\s*'[^']+',\s*\[([^\]]*)\]\s*\]", block) for d in re.findall(r"'([^']+)'", inner)]


def check_condition(c, sources: list[dict], depts) -> str | None:
    """Why condition c breaks the quote rule or the SPEC 6.2 table (sent back to the model), or None.
    c["source"] is a 1-based index into sources; the quote must be in that source's text letter for letter."""
    if not isinstance(c, dict) or c.get("type") not in PARAMS:
        return f"type은 {', '.join(PARAMS)} 중 하나다"
    keys, ok = PARAMS[c["type"]]
    p = c.get("params")
    if not isinstance(p, dict) or set(p) != keys or not ok(p):
        return f"{c['type']}의 params가 6.2 표와 다르다"
    if not all(isinstance(c.get(k), str) and c[k].strip() for k in ("label", "need")):
        return "label과 need가 비었다"
    if c["type"] == "major" and (bad := [m for m in p["majors"] if m not in depts]):
        return f"학과 목록에 없는 이름이다: {', '.join(bad)}"
    if c["type"] == "unresolved":
        return None  # no quote to check
    src, quote = c.get("source"), c.get("quote")
    if not (is_int(src) and 1 <= src <= len(sources)):
        return "source가 읽은 원문 번호가 아니다"
    if not (isinstance(quote, str) and quote.strip()):
        return "quote가 비었다"
    if quote not in sources[src - 1]["text"]:
        return f"quote가 원문 [{src}]에 글자 그대로 없다"
    return None


def iso(v) -> bool:
    if not (isinstance(v, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", v)):
        return False
    try:
        date.fromisoformat(v)
    except ValueError:
        return False
    return True


def check_card(card: dict, sources: list[dict], depts) -> tuple[dict, list[str]]:
    """The model's card with bad values taken out, and why each was taken out.
    Taken-out conditions stay in "dropped" so they are never silently lost (SPEC 8.6 종료)."""
    why = []
    out = {"category": card.get("category"), "sub": card.get("sub") if isinstance(card.get("sub"), str) else "",
           "apply_start": card.get("apply_start"), "apply_end": card.get("apply_end"),
           "conditions": [], "dropped": [], "fields": [], "tasks": []}
    if out["category"] not in CATEGORIES:
        why.append(f"category는 {', '.join(CATEGORIES)} 중 하나다")
        out["category"] = None
    for k in ("apply_start", "apply_end"):
        if out[k] is not None and not iso(out[k]):
            why.append(f"{k}는 YYYY-MM-DD이거나 null이다")
            out[k] = None
    if out["apply_start"] and out["apply_end"] and out["apply_start"] > out["apply_end"]:
        why.append("apply_start가 apply_end보다 늦다")
        out["apply_start"] = None
    conds = card.get("conditions") if isinstance(card.get("conditions"), list) else []
    for i, c in enumerate(conds, 1):
        reason = check_condition(c, sources, depts)
        if reason:
            why.append(f"조건 {i}: {reason}")
            out["dropped"].append((c, reason))
        else:
            out["conditions"].append(c)
    fields = card.get("fields") if isinstance(card.get("fields"), list) else []
    out["fields"] = [list(f) for f in fields if isinstance(f, list) and len(f) == 2 and all(isinstance(x, str) for x in f)]
    tasks = card.get("tasks") if isinstance(card.get("tasks"), list) else []
    out["tasks"] = [t if isinstance(t, str) else t.get("title") for t in tasks
                    if isinstance(t, str) or (isinstance(t, dict) and isinstance(t.get("title"), str))]
    return out, why


def settle(card: dict, sources: list[dict], unreadable: list[str]) -> tuple[list[dict], list[tuple]]:
    """Final conditions (source still a 1-based index or None) and (condition id, reason, note) reviews.
    Low-confidence readings, dropped conditions, unreadable files, and no condition at all become
    `unresolved` conditions with a review each (SPEC 8.6 종료)."""
    conds, reviews = [], []

    def unresolved(label, need, reason, note, source=None, quote=""):
        conds.append({"type": "unresolved", "label": label, "need": need, "params": {"reason": reason},
                      "source": source, "quote": quote})
        reviews.append((len(conds), reason, note))

    for c in card["conditions"]:
        if c["type"] == "unresolved":
            unresolved(c["label"], c["need"], c["params"]["reason"], "")
        elif sources[c["source"] - 1].get("confidence") == "low":
            unresolved(c["label"], c["need"], "판독 저신뢰", sources[c["source"] - 1]["label"], c["source"], c["quote"])
        else:
            conds.append({k: c[k] for k in ("type", "label", "need", "params", "source", "quote")})
    for c, reason in card["dropped"]:
        c = c if isinstance(c, dict) else {}
        label, need = c.get("label"), c.get("need")
        unresolved(label if isinstance(label, str) and label.strip() else "지원 자격",
                   need if isinstance(need, str) and need.strip() else "확인 중", "못 찾음", reason)
    if unreadable:
        unresolved("지원 자격", "확인 중", "열람 불가", ", ".join(unreadable))
    if not conds:
        unresolved("지원 자격", "확인 중", "못 찾음", "조건을 찾지 못했다")
    return [{"id": f"c{i}", **c} for i, c in enumerate(conds, 1)], [(f"c{i}", r, n) for i, r, n in reviews]


def due(apply_end: str, title: str) -> str:
    days = next((d for k, d in PREP_DAYS.items() if k in title), 1)
    return (date.fromisoformat(apply_end) - timedelta(days=days)).isoformat()


# --- reading sources ---

def attachment_kind(data: bytes) -> str | None:
    """pdf, docx, or hwpx by content, not by file name; None for anything else (HWP 5, images, ...)."""
    if data.startswith(b"%PDF"):
        return "pdf"
    if data.startswith(b"PK"):
        try:
            names = zipfile.ZipFile(io.BytesIO(data)).namelist()
        except zipfile.BadZipFile:
            return None
        if "word/document.xml" in names:
            return "docx"
        if any(re.fullmatch(r"Contents/section\d+\.xml", n) for n in names):
            return "hwpx"
    return None


def xml_text(xml: bytes) -> str:
    """Paragraph text of a DOCX or HWPX part: every <t> run, a line break after every <p>."""
    out = []
    for _, el in ElementTree.iterparse(io.BytesIO(xml)):
        tag = el.tag.rsplit("}", 1)[-1]
        if tag == "t":
            out.append("".join(el.itertext()))
        elif tag == "p":
            out.append("\n")
    return re.sub(r"\n{3,}", "\n\n", "".join(out)).strip()


def to_text(data: bytes) -> str | None:
    """Attachment text (SPEC 8.6 read_attachment), None when the format is not read or holds no text."""
    kind = attachment_kind(data)
    try:
        if kind == "pdf":
            text = "\n".join(page.extract_text() or "" for page in PdfReader(io.BytesIO(data)).pages)
        elif kind:
            z = zipfile.ZipFile(io.BytesIO(data))
            parts = ["word/document.xml"] if kind == "docx" else sorted(
                (n for n in z.namelist() if re.fullmatch(r"Contents/section\d+\.xml", n)),
                key=lambda n: int(re.search(r"\d+", n).group()))
            text = "\n".join(xml_text(z.read(n)) for n in parts)
        else:
            return None
    except Exception:  # a broken or encrypted file is unreadable, not a crash
        return None
    return text.strip() or None


class PageText(HTMLParser):
    """Visible text of an HTML page (script and style left out) and its <title>."""
    BLOCKS = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "table", "section"}

    def __init__(self):
        super().__init__()
        self.parts, self.title, self.skip, self.in_title = [], "", 0, False

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.skip += 1
        elif tag == "title":
            self.in_title = True
        elif tag in self.BLOCKS:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self.skip:
            self.skip -= 1
        elif tag == "title":
            self.in_title = False

    def handle_data(self, data):
        if self.in_title:
            self.title += data
        elif not self.skip:
            self.parts.append(data)

    def text(self) -> str:
        return "\n".join(line.strip() for line in "".join(self.parts).splitlines() if line.strip())


def link_ok(url) -> bool:
    """follow_link opens only http(s) pages on kookmin.ac.kr or its subdomains."""
    if not isinstance(url, str):
        return False
    u = urlparse(url)
    host = u.hostname or ""
    return u.scheme in ("http", "https") and (host == "kookmin.ac.kr" or host.endswith(".kookmin.ac.kr"))


def fetch(url: str) -> httpx.Response:
    # ponytail: blocking download inside the async loop; fine for a CLI run, use httpx.AsyncClient
    # if the collector ever interprets notices concurrently.
    r = httpx.get(url, timeout=30, follow_redirects=True)
    r.raise_for_status()
    return r


# --- the loop ---

SYSTEM = """너는 국민대학교 공지 하나를 학생용 카드로 옮기는 해석기다. 매번 JSON 객체 하나만 출력한다.

기회성 공지(장학, 인턴, 교류, 활동, 공모전 등 학생이 신청하는 것)가 아니면 {"skip": "이유"}만 낸다.

그 밖에는 지금까지 읽은 원문 전부로 카드를 채우고 다음에 읽을 것을 고른다:
{"card": {"category": "장학", "sub": "목록 부제 한 줄", "apply_start": "2026-03-02", "apply_end": "2026-03-20",
          "conditions": [{"type": "gpa", "label": "평균 학점", "need": "3.0 이상", "params": {"min": 3.0, "scope": "cumulative"},
                          "source": 1, "quote": "원문 [1]에 있는 문장 그대로"}],
          "fields": [["제출 서류", "신청서, 성적증명서"], ["선발 인원", "10명"]],
          "tasks": ["성적증명서 발급", "포털에서 신청서 제출"]},
 "next": {"tool": "read_attachment", "arg": "첨부 파일 이름"}}

- category: {categories} 중 하나. 날짜는 YYYY-MM-DD이거나 null(게시일의 연도를 쓴다).
- conditions: 지원 자격만 넣는다. source는 원문 번호, quote는 그 원문에 글자 그대로(띄어쓰기까지) 있는 부분이다. 인용이 원문에 없으면 그 조건은 버려진다.
- next.tool: read_attachment(arg=첨부 이름), read_image(arg=이미지 번호 1부터), follow_link(arg=kookmin.ac.kr 주소), finish.
  본문 → 첨부 → 이미지 → 링크 순서로 읽고, 조건과 신청 기간을 다 찾았으면 finish를 고른다.

조건 type과 params:
- semesters {"min": 4}: 마친 학기 수 이상
- grade {"min": 2, "max": 4}: 학년 범위
- status {"allowed": ["재학"]}: 재학, 휴학, 졸업예정 중에서
- gpa {"min": 3.0, "scope": "cumulative"}: scope는 cumulative(누적) 또는 last(직전 학기)
- credits {"min": 12, "scope": "last"}: scope는 last 또는 total
- lang {"any_of": {"TOEIC": 800, "IELTS": 6.0, "OPIc": "IM2"}}: 시험은 TOEIC, TOEFL iBT, IELTS, TOEIC Speaking, OPIc. 하나라도 기준 이상
- topik {"min": 3}
- major {"majors": ["소프트웨어학부"]}: 학과 이름은 아래 학과 목록에서만 쓴다. "SW 관련 학과"는 목록의 학과 이름들로 바꾼다
- income {"max": 8}: 소득 분위 이하. 0은 기초생활수급자·차상위
- admission_year {"min": 2023, "max": null}
- history {"flag": "교내장학 수혜", "must": false}: 예/아니오 사정. flag는 되도록 {flags} 중에서 쓴다. 외국인 유학생 불가는 {"flag": "외국인 유학생", "must": false}
- none {}: "재학생 누구나"처럼 제한이 없다는 문장이 있을 때만
- unresolved {"reason": "열람 불가"}: 조건이 있는 줄은 알지만 읽을 수 없을 때. quote는 ""

학과 목록: {depts}"""


def prompt(depts) -> str:
    return (SYSTEM.replace("{categories}", ", ".join(CATEGORIES)).replace("{flags}", ", ".join(FLAGS))
            .replace("{depts}", ", ".join(depts)))


def first_object(text: str):
    """The first {...} in the model's text that parses as a JSON object, or None."""
    dec = json.JSONDecoder()
    for m in re.finditer(r"\{", text):
        try:
            obj, _ = dec.raw_decode(text, m.start())
        except ValueError:
            continue
        if isinstance(obj, dict):
            return obj
    return None


def state(n, sources, attachments, images, card, why, notes, call) -> str:
    """The last system message: what is left to read, what was read, the card so far, and what to fix."""
    left = ALL_SOURCE_CHARS
    parts = [f"게시일 {n['posted_date']}. 첨부: {', '.join(attachments) or '없음'}. 이미지 {images}장.", "읽은 원문:"]
    for i, s in enumerate(sources, 1):
        shown = s["text"][:min(SOURCE_CHARS, left)]
        left -= len(shown)
        parts.append(f"[{i}] {s['label']} ({s['kind']})\n{shown}")
    if not sources:
        parts.append("없음")
    if card is not None:
        parts.append("지금 카드: " + json.dumps({k: v for k, v in card.items() if k != "dropped"}, ensure_ascii=False))
    if why:
        parts.append("버린 값과 이유(고쳐서 다시 내라):\n" + "\n".join(why))
    parts += notes
    parts.append("이번이 마지막 호출이다. next는 finish로 하라." if call == BUDGET
                 else f"{call}/{BUDGET}번째 호출이다. 다음 JSON 객체 하나를 내라.")
    return "\n\n".join(parts) + " /no_think"


def read_tool(tool, arg, attachments, images, sources, unreadable, tried):
    """Run one reading tool. Returns the trace result text, or a note for the model when the call is refused."""
    if tool == "read_image" and isinstance(arg, str) and arg.isdigit():
        arg = int(arg)
    if (tool, str(arg)) in tried:
        return None, f"{tool}({arg})는 이미 했다."
    if tool == "read_attachment":
        if arg not in attachments:
            return None, f"없는 첨부다: {arg}"
        tried.add((tool, str(arg)))
        try:
            text = to_text(fetch(attachments[arg]).content)
        except httpx.HTTPError:
            text = None
        if not text:
            unreadable.append(arg)
            return "열람 불가", None
        sources.append({"kind": "attachment", "label": arg, "url": attachments[arg], "text": text})
        return f"텍스트 {len(text)}자", None
    if tool == "read_image":
        tried.add((tool, str(arg)))
        if not (is_int(arg) and 1 <= arg <= len(images)):
            unreadable.append(f"이미지 {arg}")
            return "열람 불가", None
        sources.append(dict(images[arg - 1]))
        return f"판독본 {len(sources[-1]['text'])}자", None
    if tool == "follow_link":
        if not link_ok(arg):
            return None, "follow_link는 kookmin.ac.kr 주소만 연다."
        tried.add((tool, str(arg)))
        try:
            r = fetch(arg)
        except httpx.HTTPError:
            return None, f"링크를 열지 못했다: {arg}"
        if not link_ok(str(r.url)):  # redirected off the allowed domain
            return None, f"링크가 kookmin.ac.kr 밖으로 넘어갔다: {arg}"
        page = PageText()
        page.feed(r.text)
        sources.append({"kind": "link", "label": page.title.strip() or arg, "url": arg, "text": page.text()})
        return f"텍스트 {len(sources[-1]['text'])}자", None
    return None, f"없는 도구다: {tool}. read_attachment, read_image, follow_link, finish 중에서 고른다."


async def interpret(conn, key: str, force: bool = False) -> dict:
    """Interpret one notice and write card, raw_source, task_template, and review in one transaction.
    Returns a summary; {"skipped": reason} writes nothing. Raises ValueError for an unknown key, a
    claude-prep card without force, or a run that never settled a category (nothing is written)."""
    n = conn.execute("SELECT * FROM notice WHERE key = ?", (key,)).fetchone()
    if n is None:
        raise ValueError(f"no notice {key}")
    old = conn.execute("SELECT interpreted_by FROM card WHERE notice_key = ?", (key,)).fetchone()
    if old and old[0] == "claude-prep" and not force:
        raise ValueError(f"{key} has a prepared (claude-prep) card; --force overwrites it")
    depts = dept_names()
    attachments = {a["name"]: a["url"] for a in json.loads(n["attachments"])}
    images = [dict(r) for r in conn.execute("SELECT * FROM raw_source WHERE notice_key = ? AND kind = 'image'"
                                            " ORDER BY ord, id", (key,))]
    sources = [{"kind": "body", "label": "본문", "url": n["url"], "text": n["body_text"]}] if n["body_text"].strip() else []
    trace = [{"tool": "read_body", "arg": "", "result": f"본문 {len(n['body_text'])}자" if sources else "본문 없음"}]
    head = [{"role": "system", "content": prompt(depts)}, {"role": "user", "content": f"공지 {key}: {n['title']}"}]
    card, why, notes, unreadable, tried = None, [], [], [], set()
    for call in range(1, BUDGET + 1):
        out = await llm.chat(head + [{"role": "system", "content": state(
            n, sources, attachments, len(images), card, why, notes, call)}])
        notes = []
        obj = first_object(out["text"])
        if obj is None or not ({"skip", "card", "next"} & obj.keys()):
            notes.append("방금 출력은 형식에 맞는 JSON 객체가 아니었다.")
            continue
        if isinstance(obj.get("skip"), str):
            return {"key": key, "skipped": obj["skip"]}
        if isinstance(obj.get("card"), dict):
            card, why = check_card(obj["card"], sources, depts)
        nxt = obj.get("next") if isinstance(obj.get("next"), dict) else {"tool": "finish"}
        if nxt.get("tool") == "finish":
            if card is not None and not why:
                break
            notes.append("finish를 골랐지만 " + ("카드가 없다." if card is None else "버린 값이 있다. 고친 카드를 내라."))
            continue
        result, note = read_tool(nxt.get("tool"), nxt.get("arg"), attachments, images, sources, unreadable, tried)
        if note:
            notes.append(note)
        else:
            trace.append({"tool": nxt["tool"], "arg": str(nxt.get("arg")), "result": result})
    if card is None or card["category"] is None:
        raise ValueError(f"{key}: no category after {BUDGET} calls; nothing written")
    conds, reviews = settle(card, sources, unreadable)
    trace.append({"tool": "finish", "arg": "", "result": f"조건 {len(conds)}개"})
    save(conn, n, card, conds, reviews, sources, trace)
    return {"key": key, "conditions": len(conds), "reviews": len(reviews), "sources": len(sources)}


def save(conn, n, card, conds, reviews, sources, trace) -> None:
    """One transaction: replace this notice's card, tasks, reviews, and raw sources.
    Prepared image transcripts stay (SPEC 8.6); so do linked_to, hidden, and demo_new."""
    key = n["key"]
    with conn:
        conn.execute("DELETE FROM task_done WHERE task_id IN (SELECT id FROM task_template WHERE notice_key = ?)",
                     (key,))
        for table in ("task_template", "review"):
            conn.execute(f"DELETE FROM {table} WHERE notice_key = ?", (key,))
        conn.execute("DELETE FROM raw_source WHERE notice_key = ? AND kind != 'image'", (key,))
        ids = []
        for i, s in enumerate(sources, 1):
            if s["kind"] == "image":
                ids.append(s["id"])
                continue
            ids.append(conn.execute("INSERT INTO raw_source (notice_key, ord, kind, label, url, text)"
                                    " VALUES (?, ?, ?, ?, ?, ?)",
                                    (key, i, s["kind"], s["label"], s["url"], s["text"])).lastrowid)
        conds = [{k: v for k, v in c.items() if k != "source"} | {"source_id": ids[c["source"] - 1] if c["source"] else None}
                 for c in conds]
        conn.execute(
            "INSERT INTO card (notice_key, title, sub, dept, category, apply_start, apply_end, conditions, fields,"
            " trace, check_ok, interpreted_by) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, 'agent')"
            " ON CONFLICT(notice_key) DO UPDATE SET title = excluded.title, sub = excluded.sub,"
            " dept = excluded.dept, category = excluded.category, apply_start = excluded.apply_start,"
            " apply_end = excluded.apply_end, conditions = excluded.conditions, fields = excluded.fields,"
            " trace = excluded.trace, check_ok = NULL, interpreted_by = 'agent'",
            (key, n["title"], card["sub"], n["department"] or n["source_name"], card["category"],
             card["apply_start"], card["apply_end"], json.dumps(conds, ensure_ascii=False),
             json.dumps(card["fields"], ensure_ascii=False), json.dumps(trace, ensure_ascii=False)))
        if card["apply_end"]:  # no deadline, no tasks (SPEC 6.5 #5)
            conn.executemany("INSERT INTO task_template (notice_key, ord, title, due) VALUES (?, ?, ?, ?)",
                             [(key, i, t, due(card["apply_end"], t)) for i, t in enumerate(card["tasks"], 1)])
        conn.executemany("INSERT INTO review (notice_key, condition_id, reason, note) VALUES (?, ?, ?, ?)",
                         [(key, cid, reason, note) for cid, reason, note in reviews])


def main(argv: list[str]) -> int:
    if not argv or argv[0].startswith("-"):
        print("usage: python -m app.interpret <notice_key> [--force]", file=sys.stderr)
        return 2
    conn = db.connect()
    try:
        print(json.dumps(asyncio.run(interpret(conn, argv[0], "--force" in argv[1:])), ensure_ascii=False))
    except ValueError as e:
        print(e, file=sys.stderr)
        return 1
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
