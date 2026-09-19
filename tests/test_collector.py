"""Collector and notice linking (SPEC 8.7). Fixed HTML strings and fake LLM replies; no network."""
import asyncio
import json
import re

import pytest

from app import collector, db, interpret, llm

LIST = "https://www.kookmin.ac.kr/user/kmuNews/notice/7/index.do"

TABLE = """<table><tbody>
<tr><td>공지</td><td class="subject"><a href="/user/kmuNews/notice/7/11792/view.do"><span class="new">N</span>
  2026학년도 국가우수장학금 선발 안내</a></td><td>학생지원팀</td><td>2026.04.30</td><td>41585</td></tr>
<tr><td>2</td><td class="subject"><a href="11790/view.do?page=1">교외장학금 추천 안내</a>
  <a href="/files/a.pdf">첨부</a></td><td>2026-04-28</td></tr>
<tr><td>3</td><td><a href="/user/kmuNews/notice/8/11111/view.do">다른 게시판</a></td><td>2026.04.27</td></tr>
<tr><td>4</td><td><a href="/user/kmuNews/notice/7/11700/view.do">날짜 없는 글</a></td></tr>
</tbody></table>
<a href="/user/kmuNews/notice/7/11792/view.do">2026학년도 국가우수장학금 선발 안내 (모바일)</a>"""

CARDS = """<ul class="board">
<li><a href="./11801/view.do"><strong>교내 근로장학생 모집</strong><span class="date">2026.03.02.</span></a></li>
<li><a href="./11802/view.do"><strong>행사 안내</strong><span>2026.02.30</span></a></li>
</ul>"""


def test_parse_list_table_rows():
    rows = collector.parse_list(TABLE, LIST, "7")
    assert [(r["id"], r["title"], r["posted_date"]) for r in rows] == [
        ("11792", "2026학년도 국가우수장학금 선발 안내 (모바일)", "2026-04-30"),  # longest text over both links
        ("11790", "교외장학금 추천 안내", "2026-04-28"),
        ("11700", "날짜 없는 글", None)]  # other boards' links are not rows
    assert rows[1]["url"] == "https://www.kookmin.ac.kr/user/kmuNews/notice/7/11790/view.do?page=1"


def test_parse_list_date_inside_the_link():
    rows = collector.parse_list(CARDS, LIST, "7")
    assert [(r["id"], r["title"], r["posted_date"]) for r in rows] == [
        ("11801", "교내 근로장학생 모집", "2026-03-02"), ("11802", "행사 안내", None)]  # Feb 30 is no date


@pytest.mark.parametrize("text, iso", [("2026.04.30", "2026-04-30"), (" 2026-4-3 ", "2026-04-03"),
                                       ("2026/04/30.", "2026-04-30"), ("등록일 2026.04.30", None),
                                       ("2026.13.01", None), ("11790", None)])
def test_as_date(text, iso):
    assert collector.as_date(text) == iso


DETAIL = """<html><body><div class="header">메뉴 <a href="/x.pdf">메뉴얼.pdf</a></div>
<div class="board_view"><div class="view_cont"><p>1. 지원 자격: 재학생</p><div>2. 선발 인원: <b>10명</b></div>
<script>var a = 1;</script><br>문의: 학생지원팀</div>
<div class="view_cont">두 번째 틀</div>
<ul class="file"><li><a href="/common/download.do?id=3">신청서.hwp</a></li><li><a href="https://wfile.kookmin.ac.kr/f.pdf">
  안내문.PDF </a></li><li><a href="/list.do">목록</a></li></ul></div></body></html>"""


def test_parse_detail():
    page = collector.parse_detail(DETAIL, "https://www.kookmin.ac.kr/user/kmuNews/notice/7/11792/view.do")
    assert page["body_text"] == "1. 지원 자격: 재학생\n2. 선발 인원: 10명\n문의: 학생지원팀"  # first view_cont only
    assert page["attachments"] == [
        {"name": "메뉴얼.pdf", "url": "https://www.kookmin.ac.kr/x.pdf"},
        {"name": "신청서.hwp", "url": "https://www.kookmin.ac.kr/common/download.do?id=3"},
        {"name": "안내문.PDF", "url": "https://wfile.kookmin.ac.kr/f.pdf"}]


def test_changes_by_key_and_body_hash():
    found = [{"key": "a:1", "body_hash": "x"}, {"key": "a:2", "body_hash": "y2"}, {"key": "a:3", "body_hash": "z"}]
    assert collector.changes(found, {"a:2": "y", "a:3": "z"}) == {"new": ["a:1"], "changed": ["a:2"]}


def test_sites_json():
    sites = collector.SITES
    assert len(sites) == 30 and len({s["source_id"] for s in sites}) == 30
    assert all(set(s) == {"source_id", "name", "engine", "list_url"} for s in sites)
    a = [s for s in sites if s["engine"] == "A"]
    assert sorted(collector.board(s) for s in a) == sorted(["4", "5", "6", "7", "8", "9", "10", "11"])
    assert all(re.match(r"https://[\w.-]+\.kookmin\.ac\.kr/", s["list_url"]) for s in sites)


# --- linking ---

@pytest.mark.parametrize("a, b", [("2026학년도 1학기 국가근로", "2026-1학기 국가근로"),
                                  ("[모집] 교환학생 (연장)", "교환학생"), ("<공지> 【필독】 OKFriends", "okfriends")])
def test_normalize_makes_these_equal(a, b):
    assert collector.normalize(a) == collector.normalize(b)


def note(key, title, posted="2026-03-02"):
    return {"key": key, "title": title, "posted_date": posted}


def test_candidates_rule():
    me = note("n:0", "2026학년도 1학기 국가근로장학생 모집")
    others = [note("n:1", "2026-1학기 국가근로장학생 모집"),                     # equal once normalized
              note("n:2", "2026학년도 1학기 국가근로장학생 추가 모집"),           # Jaccard >= 0.6
              note("n:3", "2026학년도 1학기 국가근로장학생 모집", "2026-04-02"),  # 31 days apart
              note("n:4", "2026학년도 1학기 국가근로장학생 모집", "2026-01-31"),  # 30 days: still in
              note("n:5", "교환학생 파견 모집")]                                  # not alike
    assert collector.candidates(me, others) == ["n:1", "n:4", "n:2"]
    assert 0.6 <= collector.similarity(me["title"], others[1]["title"]) < 1
    assert len(collector.candidates(me, [note(f"m:{i}", me["title"]) for i in range(7)])) == 5


def card(key, hidden=0, check_ok=1, conds=1, body_len=100, linked_to=None):
    return {"key": key, "hidden": hidden, "check_ok": check_ok, "conditions": json.dumps([{}] * conds),
            "body_len": body_len, "linked_to": linked_to}


def test_representative_order():
    assert collector.representative([card("a", hidden=1, conds=5), card("b")]) == "b"            # shown first
    assert collector.representative([card("a", check_ok=None, conds=5), card("b")]) == "b"       # checked next
    assert collector.representative([card("a", conds=1), card("b", conds=2)]) == "b"             # more conditions
    assert collector.representative([card("a", body_len=10), card("b", body_len=20)]) == "b"     # longer body
    assert collector.representative([card("b"), card("a")]) == "a"                                # then key


@pytest.fixture
def conn(tmp_path):
    path = str(tmp_path / "collector.db")
    db.init(path)
    c = db.connect(path)
    yield c
    c.close()


def add(conn, key, title, posted="2026-03-02", body="본문", **cols):
    conn.execute("INSERT INTO notice VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                 (key, key.split(":")[0], "x", f"https://x/{key}", title, posted, None, body, "[]", "h", "2026-03-02"))
    row = {"notice_key": key, "title": title, "dept": "팀", "category": "장학", "interpreted_by": "agent",
           "check_ok": 1} | cols
    conn.execute(f"INSERT INTO card ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", list(row.values()))
    conn.commit()


def fake_llm(monkeypatch, reply):
    calls = []

    async def chat(messages):
        calls.append(messages)
        return {"text": reply}
    monkeypatch.setattr(llm, "chat", chat)
    return calls


def linked(conn):
    return dict(conn.execute("SELECT notice_key, linked_to FROM card ORDER BY notice_key").fetchall())


def test_link_rewrites_the_group_to_its_representative(conn, monkeypatch):
    add(conn, "a:1", "2026-1학기 국가근로 모집", body="짧음")
    add(conn, "a:2", "2026학년도 1학기 국가근로 모집 (추가)", linked_to="a:1")
    add(conn, "a:3", "2026학년도 1학기 국가근로 모집 연장", body="훨씬 긴 본문입니다", check_ok=None,
        conditions=json.dumps([{}, {}]))
    add(conn, "b:1", "교환학생 파견")
    calls = fake_llm(monkeypatch, '생각: 같은 프로그램\n{"same": "a:2"}')

    assert asyncio.run(collector.link(conn, "a:3")) == "a:1"  # a:3 is unchecked, so a:1 stays in front
    assert linked(conn) == {"a:1": None, "a:2": "a:1", "a:3": "a:1", "b:1": None}
    assert "a:1" in calls[0][0]["content"] and "b:1" not in calls[0][0]["content"]
    assert calls[0][1]["role"] == "user" and "a:3" in calls[0][1]["content"]


@pytest.mark.parametrize("reply", ['{"same": null}', '{"same": "b:1"}', "{broken", '{"same": ["a:1"]}'])
def test_link_needs_a_candidate_from_the_model(conn, monkeypatch, reply):
    add(conn, "a:1", "국가근로 모집")
    add(conn, "a:3", "국가근로 모집 연장")
    add(conn, "b:1", "교환학생 파견")
    fake_llm(monkeypatch, reply)
    assert asyncio.run(collector.link(conn, "a:3")) is None
    assert set(linked(conn).values()) == {None}


def test_link_without_candidates_asks_nothing(conn, monkeypatch):
    add(conn, "a:1", "국가근로 모집")
    add(conn, "b:1", "교환학생 파견")
    calls = fake_llm(monkeypatch, '{"same": "b:1"}')
    assert asyncio.run(collector.link(conn, "a:1")) is None and calls == []


# --- collect_once and a scheduled round, on fixed pages ---

def site_pages(body="1. 지원 자격: 재학생"):
    return {
        LIST: TABLE,
        "https://www.kookmin.ac.kr/user/kmuNews/notice/7/11792/view.do": f'<div class="view_cont">{body}</div>',
        "https://www.kookmin.ac.kr/user/kmuNews/notice/7/11790/view.do?page=1": '<div class="view_cont">추천</div>',
    }


@pytest.fixture
def web(monkeypatch):
    """Fake pages for one engine A board and one engine C site; records every URL fetched."""
    state = {"pages": site_pages(), "served": []}
    monkeypatch.setattr(collector, "SITES", [
        {"source_id": "hq_cat7", "name": "본부-장학공지", "engine": "A", "list_url": LIST},
        {"source_id": "biz", "name": "경영대학", "engine": "C", "list_url": "https://biz.kookmin.ac.kr/community/notice"}])

    def fetch(url):
        state["served"].append(url)
        return state["pages"][url]  # a KeyError here means a page nobody should fetch
    monkeypatch.setattr(collector, "fetch", fetch)
    return state


def test_collect_once_inserts_new_and_updates_changed(conn, web):
    assert collector.collect_once(conn) == {"new": ["hq_cat7:11792", "hq_cat7:11790"], "changed": []}
    row = dict(conn.execute("SELECT * FROM notice WHERE key = 'hq_cat7:11792'").fetchone())
    assert (row["source_name"], row["posted_date"], row["department"], row["body_text"]) == \
        ("본부-장학공지", "2026-04-30", None, "1. 지원 자격: 재학생")
    assert row["body_hash"] == db.body_hash(row["title"], row["body_text"])
    assert "https://biz.kookmin.ac.kr/community/notice" not in web["served"]  # other engines are skipped

    assert collector.collect_once(conn) == {"new": [], "changed": []}
    web["pages"] = site_pages("1. 지원 자격: 재학생 및 휴학생")
    assert collector.collect_once(conn) == {"new": [], "changed": ["hq_cat7:11792"]}
    assert conn.execute("SELECT body_text FROM notice WHERE key = 'hq_cat7:11792'").fetchone()[0].endswith("휴학생")


def test_a_round_interprets_and_links_new_keys_and_survives_a_failure(conn, web, monkeypatch):
    done = []

    async def fake_interpret(c, key, force=False):
        if key.endswith("11790"):
            raise RuntimeError("llm-x down")
        done.append(key)
        return {"key": key}

    async def fake_link(c, key):
        done.append(f"link {key}")
    monkeypatch.setattr(interpret, "interpret", fake_interpret)
    monkeypatch.setattr(collector, "link", fake_link)
    assert asyncio.run(collector.cycle(conn))["new"] == ["hq_cat7:11792", "hq_cat7:11790"]
    assert done == ["hq_cat7:11792", "link hq_cat7:11792"]
    assert asyncio.run(collector.cycle(conn))["new"] == []  # the failed key is not retried


def test_dry_run_reads_lists_only(conn, web, capsys):
    collector.dry_run()
    assert web["served"] == [LIST]
    assert "hq_cat7:11792\t2026-04-30\t2026학년도 국가우수장학금 선발 안내 (모바일)" in capsys.readouterr().out
    assert conn.execute("SELECT count(*) FROM notice").fetchone()[0] == 0
