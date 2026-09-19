"""Interpretation agent (SPEC 8.6). Pure checks first (quote rule, attachment formats), then the loop
with a fake LLM and a fake download. No network."""
import asyncio
import io
import json
import zipfile
from types import SimpleNamespace

import pytest

from app import db, interpret, llm

BODY = "지원 자격: 본교 학부 재학생\n선발 기준: 전체 평점평균 3.0/4.5 이상인 자"
SOURCES = [{"text": BODY}]
DEPTS = ["소프트웨어학부", "경영학부"]


def cond(type_="gpa", params=None, quote="전체 평점평균 3.0/4.5 이상인 자", source=1, **kw):
    return {"type": type_, "label": "평균 학점", "need": "3.0 이상", "source": source, "quote": quote,
            "params": {"min": 3.0, "scope": "cumulative"} if params is None else params} | kw


@pytest.mark.parametrize("c, ok", [
    (cond(), True),
    (cond(quote="전체 평점평균  3.0/4.5 이상인 자"), False),       # a spacing difference is not verbatim
    (cond(quote="평점 3.0 이상"), False),                         # paraphrase
    (cond(quote=""), False),
    (cond(source=2), False),                                      # no such source
    (cond(source="1"), False),
    (cond(params={"min": 3.0}), False),                           # params keys off the 6.2 table
    (cond(params={"min": "3.0", "scope": "cumulative"}), False),
    (cond("semesters", {"min": True}), False),                    # bool is not an int
    (cond("age", {"min": 20}), False),
    (cond("major", {"majors": ["SW 관련 학과"]}), False),          # not in the screen's DEPTS
    (cond("major", {"majors": ["소프트웨어학부"]}), True),
    (cond("status", {"allowed": ["재학"]}, "본교 학부 재학생"), True),
    (cond("lang", {"any_of": {"OPIc": "IM2", "TOEIC": 800}}), True),
    (cond("lang", {"any_of": {"OPIc": "IM4"}}), False),
    (cond("none", {}, "본교 학부 재학생"), True),
    (cond("unresolved", {"reason": "열람 불가"}, "", None), True),  # no quote needed
    (cond("unresolved", {"reason": "모름"}, "", None), False),
    (cond(label=" "), False),
])
def test_quote_rule_and_6_2_table(c, ok):
    assert (interpret.check_condition(c, SOURCES, DEPTS) is None) is ok


def docx(*paragraphs):
    xml = '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>' + "".join(
        f"<w:p><w:r><w:t>{p}</w:t></w:r></w:p>" for p in paragraphs) + "</w:body></w:document>"
    return zipped({"[Content_Types].xml": "<Types/>", "word/document.xml": xml})


def hwpx(sections):
    ns = 'xmlns:hp="http://www.hancom.co.kr/hwpml/2011/paragraph"'
    return zipped({"mimetype": "application/hwp+zip"} | {
        f"Contents/section{i}.xml": f"<hs:sec xmlns:hs='x' {ns}><hp:p><hp:run><hp:t>{t}</hp:t></hp:run></hp:p></hs:sec>"
        for i, t in sections.items()})


def zipped(files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, text in files.items():
            z.writestr(name, text)
    return buf.getvalue()


def tiny_pdf(text):
    stream = f"BT /F1 12 Tf 10 50 Td ({text}) Tj ET".encode()
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 100] /Contents 4 0 R"
            b" /Resources << /Font << /F1 5 0 R >> >> >>",
            b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out, offsets = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + o + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1) + b"".join(b"%010d 00000 n \n" % o for o in offsets)
    return out + b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)


HWP5 = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 64  # OLE compound file: HWP 5 is not read (SPEC 8.6)


@pytest.mark.parametrize("data, kind", [
    (tiny_pdf("x"), "pdf"), (docx("가"), "docx"), (hwpx({0: "가"}), "hwpx"), (HWP5, None),
    (b"\x89PNG\r\n\x1a\n", None), (zipped({"a.txt": "x"}), None), (b"PK\x03\x04 broken", None), (b"", None),
])
def test_attachment_kind_by_content(data, kind):
    assert interpret.attachment_kind(data) == kind


def test_attachment_text():
    assert interpret.to_text(tiny_pdf("GPA 3.0 or higher")) == "GPA 3.0 or higher"
    assert interpret.to_text(docx("지원 자격", "재학생")) == "지원 자격\n재학생"
    assert interpret.to_text(hwpx({10: "셋", 2: "둘", 0: "하나"})) == "하나\n둘\n셋"  # section order, not name order
    assert interpret.to_text(HWP5) is None and interpret.to_text(docx()) is None  # empty text is unreadable too


@pytest.mark.parametrize("url, ok", [
    ("https://www.kookmin.ac.kr/user/notice/1", True), ("http://cs.kookmin.ac.kr/a", True),
    ("https://kookmin.ac.kr/", True), ("https://kookmin.ac.kr.evil.com/", False),
    ("https://evil.com/?next=www.kookmin.ac.kr", False), ("https://www.kookmin.ac.kr@evil.com/", False),
    ("ftp://www.kookmin.ac.kr/f", False), ("javascript:alert(1)", False), (None, False),
])
def test_link_ok(url, ok):
    assert interpret.link_ok(url) is ok


def test_page_text():
    page = interpret.PageText()
    page.feed("<html><head><title> 장학 안내 </title><style>p{}</style></head>"
              "<body><script>var x = 1;</script><p>지원 자격</p><div>재학생</div></body></html>")
    assert (page.title.strip(), page.text()) == ("장학 안내", "지원 자격\n재학생")


def test_due_dates_and_depts():
    assert interpret.due("2026-03-20", "포털에서 신청서 제출") == "2026-03-20"  # applying: the deadline itself
    assert interpret.due("2026-03-20", "자기소개서 작성") == "2026-03-17"
    assert interpret.due("2026-03-20", "지원서 작성") == "2026-03-19"
    assert interpret.due("2026-03-20", "사진 한 장") == "2026-03-19"  # not in the table: 1 day
    names = interpret.dept_names()
    assert "소프트웨어학부" in names and "KMU International Business School" in names and len(names) > 50


# --- the loop, with a fake LLM and fake downloads ---

@pytest.fixture
def conn(tmp_path):
    path = str(tmp_path / "interpret.db")
    db.init(path)
    c = db.connect(path)
    c.execute("INSERT INTO notice VALUES (?,?,?,?,?,?,?,?,?,?,?)",
              ("hq:1", "hq", "학생지원팀", "https://www.kookmin.ac.kr/n/1", "성적 장학금 안내", "2026-03-02", "학생지원팀",
               BODY, json.dumps([{"name": "안내.docx", "url": "https://wfile.kookmin.ac.kr/1"},
                                 {"name": "신청서.hwp", "url": "https://wfile.kookmin.ac.kr/2"}], ensure_ascii=False),
               "h", "2026-03-02"))
    c.commit()
    yield c
    c.close()


def fake(monkeypatch, replies, files=None):
    calls = []

    async def chat(messages):
        calls.append(messages)
        r = replies.pop(0)
        return {"text": r if isinstance(r, str) else json.dumps(r, ensure_ascii=False)}
    monkeypatch.setattr(llm, "chat", chat)
    monkeypatch.setattr(interpret, "fetch", lambda url: SimpleNamespace(content=(files or {})[url]))
    return calls


def card(conditions, next_tool="finish", arg=None, **kw):
    return {"card": {"category": "장학", "sub": "등록금 일부 감면", "apply_start": "2026-03-09", "apply_end": "2026-03-20",
                     "conditions": conditions, "fields": [["제출 서류", "신청서"]], "tasks": kw.pop("tasks", [])} | kw,
            "next": {"tool": next_tool, "arg": arg}}


def rows(conn, sql, *args):
    return [dict(r) for r in conn.execute(sql, args)]


def test_reads_the_attachment_and_writes_one_card(conn, monkeypatch):
    status = cond("status", {"allowed": ["재학"]}, "본교 학부 재학생", label="학적", need="재학생")
    from_file = cond(quote="직전 학기 평점 3.5 이상", source=2, params={"min": 3.5, "scope": "last"},
                     label="직전 학기 평점", need="3.5 이상")
    calls = fake(monkeypatch, [
        card([status, cond(quote="직전 학기 평점 3.5 이상")], "read_attachment", "안내.docx"),  # 2nd quote not read yet
        card([status, from_file], tasks=["성적증명서 발급", "포털에서 신청"]),
    ], {"https://wfile.kookmin.ac.kr/1": docx("신청 자격", "직전 학기 평점 3.5 이상")})

    summary = asyncio.run(interpret.interpret(conn, "hq:1"))

    assert summary == {"key": "hq:1", "conditions": 2, "reviews": 0, "sources": 2} and len(calls) == 2
    assert "원문 [1]에 글자 그대로 없다" in calls[1][2]["content"]  # the dropped value goes back with its reason
    assert calls[0][1] == {"role": "user", "content": "공지 hq:1: 성적 장학금 안내"}  # long text never in user
    c = rows(conn, "SELECT * FROM card")[0]
    assert (c["interpreted_by"], c["check_ok"], c["category"], c["dept"], c["apply_end"]) == \
        ("agent", None, "장학", "학생지원팀", "2026-03-20")
    raw = {r["id"]: r for r in rows(conn, "SELECT * FROM raw_source ORDER BY ord")}
    assert [(r["kind"], r["label"]) for r in raw.values()] == [("body", "본문"), ("attachment", "안내.docx")]
    conds = json.loads(c["conditions"])
    assert [x["id"] for x in conds] == ["c1", "c2"]
    assert all(x["quote"] in raw[x["source_id"]]["text"] for x in conds)  # the test_data.py quote rule
    assert [(t["title"], t["due"]) for t in rows(conn, "SELECT * FROM task_template ORDER BY ord")] == \
        [("성적증명서 발급", "2026-03-18"), ("포털에서 신청", "2026-03-20")]
    assert [t["tool"] for t in json.loads(c["trace"])] == ["read_body", "read_attachment", "finish"]
    assert rows(conn, "SELECT * FROM review") == []


def test_budget_ends_with_unresolved_conditions_and_reviews(conn, monkeypatch):
    bad = cond(quote="평점 3.0 이상")
    calls = fake(monkeypatch, [card([bad], "read_attachment", "신청서.hwp")] + [card([bad])] * 7,
                 {"https://wfile.kookmin.ac.kr/2": HWP5})

    assert asyncio.run(interpret.interpret(conn, "hq:1"))["reviews"] == 2
    assert len(calls) == 8 and "마지막 호출" in calls[7][2]["content"]
    conds = json.loads(rows(conn, "SELECT conditions FROM card")[0]["conditions"])
    assert [(x["type"], x["label"], x["params"]) for x in conds] == [
        ("unresolved", "평균 학점", {"reason": "못 찾음"}),      # never silently dropped
        ("unresolved", "지원 자격", {"reason": "열람 불가"})]
    assert [(r["condition_id"], r["reason"], r["note"]) for r in rows(conn, "SELECT * FROM review ORDER BY id")] == [
        ("c1", "못 찾음", "quote가 원문 [1]에 글자 그대로 없다"), ("c2", "열람 불가", "신청서.hwp")]


def test_no_condition_found_is_unresolved(conn, monkeypatch):
    fake(monkeypatch, ["JSON이 아님", card([])])
    asyncio.run(interpret.interpret(conn, "hq:1"))
    conds = json.loads(rows(conn, "SELECT conditions FROM card")[0]["conditions"])
    assert [(x["type"], x["params"]) for x in conds] == [("unresolved", {"reason": "못 찾음"})]
    assert rows(conn, "SELECT reason FROM review") == [{"reason": "못 찾음"}]


def test_skip_writes_nothing(conn, monkeypatch):
    fake(monkeypatch, [{"skip": "시설 공지"}])
    assert asyncio.run(interpret.interpret(conn, "hq:1")) == {"key": "hq:1", "skipped": "시설 공지"}
    assert rows(conn, "SELECT * FROM card") == rows(conn, "SELECT * FROM raw_source") == []


def test_no_category_writes_nothing(conn, monkeypatch):
    fake(monkeypatch, [card([cond()], category="행사")] * 8)
    with pytest.raises(ValueError):
        asyncio.run(interpret.interpret(conn, "hq:1"))
    assert rows(conn, "SELECT * FROM card") == rows(conn, "SELECT * FROM raw_source") == []


def test_rerun_keeps_prepared_images_and_needs_force_over_claude_prep(conn, monkeypatch):
    conn.execute("INSERT INTO card (notice_key, title, dept, category, apply_end, interpreted_by, linked_to)"
                 " VALUES ('hq:1', '옛 카드', '팀', '장학', '2026-03-20', 'claude-prep', 'hq:0')")
    conn.execute("INSERT INTO raw_source (id, notice_key, ord, kind, label, url, text, confidence) VALUES"
                 " (50, 'hq:1', 2, 'image', '이미지 1', 'https://x/img', '소득 분위 8분위 이하', 'low'),"
                 " (51, 'hq:1', 1, 'body', '본문', 'https://x', '옛 본문', NULL)")
    conn.commit()
    with pytest.raises(ValueError):
        asyncio.run(interpret.interpret(conn, "hq:1"))

    income = cond("income", {"max": 8}, "소득 분위 8분위 이하", 2, label="소득 분위", need="8분위 이하")
    fake(monkeypatch, [card([], "read_image", "1"), card([cond(), income])])
    asyncio.run(interpret.interpret(conn, "hq:1", force=True))

    c = rows(conn, "SELECT * FROM card")[0]
    assert (c["interpreted_by"], c["linked_to"]) == ("agent", "hq:0")  # grouping survives a rerun
    assert [(r["kind"], r["text"]) for r in rows(conn, "SELECT * FROM raw_source ORDER BY kind")] == \
        [("body", BODY), ("image", "소득 분위 8분위 이하")]  # old body replaced, prepared transcript kept
    conds = json.loads(c["conditions"])
    assert conds[1] == {"id": "c2", "type": "unresolved", "label": "소득 분위", "need": "8분위 이하",
                             "params": {"reason": "판독 저신뢰"}, "quote": "소득 분위 8분위 이하", "source_id": 50}
    assert rows(conn, "SELECT condition_id, reason FROM review") == [{"condition_id": "c2", "reason": "판독 저신뢰"}]
