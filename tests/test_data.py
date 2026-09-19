"""Checks the prepared kmu.db against SPEC 6 (SPEC 10, test_data.py)."""
import json
import os

import pytest

from app import db

CATEGORIES = {"장학", "인턴·현장실습", "국제교류", "교내활동", "학사·전공", "한국어·문화", "창업",
              "공모전·경진대회", "자격증·어학"}
LANG_TESTS = {"TOEIC", "TOEFL iBT", "IELTS", "TOEIC Speaking", "OPIc"}
OPIC = ["NL", "NM", "NH", "IL", "IM1", "IM2", "IM3", "IH", "AL"]


def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def is_int_or_none(v):
    return v is None or is_int(v)


def lang_ok(any_of):
    return isinstance(any_of, dict) and any_of and all(
        k in LANG_TESTS and (v in OPIC if k == "OPIc" else is_num(v)) for k, v in any_of.items())


# SPEC 6.2 table: type -> (params keys, value check).
PARAMS = {
    "semesters": ({"min"}, lambda p: is_int(p["min"])),
    "grade": ({"min", "max"}, lambda p: is_int(p["min"]) and is_int(p["max"])),
    "status": ({"allowed"}, lambda p: isinstance(p["allowed"], list) and p["allowed"]
               and all(isinstance(s, str) for s in p["allowed"])),
    "gpa": ({"min", "scope"}, lambda p: is_num(p["min"]) and p["scope"] in ("cumulative", "last")),
    "credits": ({"min", "scope"}, lambda p: is_int(p["min"]) and p["scope"] in ("last", "total")),
    "lang": ({"any_of"}, lambda p: lang_ok(p["any_of"])),
    "topik": ({"min"}, lambda p: is_int(p["min"])),
    "major": ({"majors"}, lambda p: isinstance(p["majors"], list) and p["majors"]
              and all(isinstance(s, str) for s in p["majors"])),
    "income": ({"max"}, lambda p: is_int(p["max"])),
    "admission_year": ({"min", "max"}, lambda p: is_int_or_none(p["min"]) and is_int_or_none(p["max"])
                       and (p["min"], p["max"]) != (None, None)),
    "history": ({"flag", "must"}, lambda p: isinstance(p["flag"], str) and p["flag"]
                and isinstance(p["must"], bool)),
    "none": (set(), lambda p: True),
    "unresolved": ({"reason"}, lambda p: isinstance(p["reason"], str) and p["reason"]),
}


@pytest.fixture(scope="module")
def conn():
    path = db.db_path()
    if not os.path.exists(path):
        pytest.skip(f"no DB at {path}")
    c = db.connect(path)
    if not c.execute("SELECT name FROM sqlite_master WHERE name = 'card'").fetchone() \
            or c.execute("SELECT count(*) FROM card").fetchone()[0] == 0:
        c.close()
        pytest.skip("no cards")
    yield c
    c.close()


def cards(conn):
    return [dict(r, conditions=json.loads(r["conditions"])) for r in conn.execute("SELECT * FROM card")]


def test_quotes_are_verbatim_in_same_notice_source(conn):
    bad = []
    for card in cards(conn):
        for c in card["conditions"]:
            if c["type"] == "unresolved" and not c.get("quote"):
                continue
            src = conn.execute("SELECT notice_key, text FROM raw_source WHERE id = ?",
                               (c.get("source_id"),)).fetchone()
            if not src or src["notice_key"] != card["notice_key"] or c["quote"] not in src["text"]:
                bad.append((card["notice_key"], c["id"]))
    assert not bad, f"quotes not found verbatim in their raw_source: {bad}"


def test_types_params_and_categories(conn):
    bad = []
    for card in cards(conn):
        if card["category"] not in CATEGORIES:
            bad.append((card["notice_key"], "category", card["category"]))
        for c in card["conditions"]:
            spec = PARAMS.get(c.get("type"))
            p = c.get("params")
            if not spec or not isinstance(p, dict) or set(p) != spec[0] or not spec[1](p):
                bad.append((card["notice_key"], c.get("id"), c.get("type"), p))
            elif not all(isinstance(c.get(k), str) for k in ("id", "label", "need", "quote")):
                bad.append((card["notice_key"], c.get("id"), "missing text field"))
    assert not bad, f"cards off SPEC 6.2/6.3: {bad}"


def test_unresolved_conditions_have_open_review(conn):
    bad = []
    for card in cards(conn):
        for c in card["conditions"]:
            if c["type"] != "unresolved":
                continue
            hit = conn.execute(
                "SELECT 1 FROM review WHERE notice_key = ? AND resolved = 0 "
                "AND (condition_id = ? OR condition_id IS NULL)", (card["notice_key"], c["id"])).fetchone()
            if not hit:
                bad.append((card["notice_key"], c["id"]))
    assert not bad, f"unresolved conditions without an open review: {bad}"


def test_linked_to_points_at_representative(conn):
    bad = conn.execute(
        "SELECT c.notice_key FROM card c LEFT JOIN card r ON r.notice_key = c.linked_to "
        "WHERE c.linked_to IS NOT NULL AND (r.notice_key IS NULL OR r.linked_to IS NOT NULL)").fetchall()
    assert not [r[0] for r in bad]


def test_task_due_not_after_apply_end(conn):
    bad = conn.execute(
        "SELECT t.id FROM task_template t JOIN card c ON c.notice_key = t.notice_key "
        "WHERE c.apply_end IS NULL OR t.due > c.apply_end").fetchall()
    assert not [r[0] for r in bad]


def test_exactly_one_demo_new(conn):
    assert conn.execute("SELECT count(*) FROM card WHERE demo_new = 1").fetchone()[0] == 1


@pytest.mark.skipif(os.environ.get("KMU_RELEASE") != "1", reason="release check: KMU_RELEASE=1")
def test_release_ready(conn):
    today = os.environ.get("DEMO_TODAY") or "2026-03-16"
    unchecked = conn.execute("SELECT count(*) FROM card WHERE hidden = 0 AND check_ok IS NULL").fetchone()[0]
    assert unchecked == 0, f"{unchecked} cards still need the team check"
    visible = conn.execute(
        "SELECT count(*) FROM card c JOIN notice n ON n.key = c.notice_key "
        "WHERE c.check_ok = 1 AND c.hidden = 0 AND c.linked_to IS NULL AND c.demo_new = 0 "
        "AND c.apply_end >= ? AND (c.apply_start IS NULL OR c.apply_start <= ?) AND n.posted_date <= ?",
        (today, today, today)).fetchone()[0]
    assert visible >= 1
    new = conn.execute("SELECT check_ok, apply_end FROM card WHERE demo_new = 1").fetchone()
    assert new["check_ok"] == 1 and new["apply_end"] >= today
