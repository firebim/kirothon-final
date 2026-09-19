"""SPEC 8.1 judgment. Expected values come from SPEC 10.1 (J lines) and 8.1, not from the code."""
import json

import pytest

from app.judge import judge_card, judge_condition

ROW_KEYS = ["type", "label", "need", "status", "have", "gap", "chip", "tip", "field", "ask"]


def cond(type_, params, label="조건", need="기준"):
    return {"id": "c1", "type": type_, "label": label, "need": need, "params": params,
            "source_id": 1, "quote": "q"}


FOREIGN = {"history": {"외국인 유학생": True}, "gpa": 3.9, "gpa_last": None,
           "langs": {"TOEIC": "900"}}
SEM4 = cond("semesters", {"min": 4}, "이수 학기", "4학기 이상")
GPA = cond("gpa", {"min": 3.0, "scope": "cumulative"}, "평균 학점", "3.0 이상")
GPA_LAST = cond("gpa", {"min": 3.5, "scope": "last"}, "직전 학기 평점", "3.5 이상")
LANG = cond("lang", {"any_of": {"TOEIC": 800, "IELTS": 6.0}}, "어학 성적", "TOEIC 800 이상")
TOPIK = cond("topik", {"min": 3}, "한국어능력", "TOPIK 3급 이상")
HIST = cond("history", {"flag": "징계 이력", "must": False}, "징계 이력", "없음")
GRADE = cond("grade", {"min": 2, "max": 4}, "학년", "2~4학년")
STATUS = cond("status", {"allowed": ["재학"]}, "학적", "재학생")
CRED = cond("credits", {"min": 12, "scope": "last"}, "직전 학기 이수 학점", "12학점 이상")
MAJOR = cond("major", {"majors": ["소프트웨어학부"]}, "전공", "소프트웨어학부")
INCOME = cond("income", {"max": 5}, "소득 분위", "5분위 이하")
ADMIT = cond("admission_year", {"min": 2023, "max": None}, "입학 연도", "2023학번 이후")
UNRES = cond("unresolved", {"reason": "못 찾음"}, "지원 자격", "확인 중")

CASES = [
    # SPEC 10.1 J lines
    ("J1", SEM4, {"semesters": 4}, {"status": "pass"}),
    ("J2", GPA, {"gpa": 3.0}, {"status": "pass", "have": "3.00"}),
    ("J3 toeic", cond("lang", {"any_of": {"TOEIC": 800}}), {"langs": {"TOEIC": "800"}},
     {"status": "pass"}),
    ("J3 ielts", cond("lang", {"any_of": {"IELTS": 6.0}}), {"langs": {"IELTS": "6.0"}},
     {"status": "pass"}),
    ("J4", cond("lang", {"any_of": {"OPIc": "IM2"}}), {"langs": {"OPIc": "IH"}},
     {"status": "pass"}),
    ("J5 open", GPA_LAST, {"gpa_last": {"min": 3.8, "max": None}}, {"have": "3.8 이상"}),
    ("J5 mid", GPA_LAST, {"gpa_last": {"min": 3.5, "max": 3.79}}, {"have": "3.5 ~ 3.79"}),
    ("J5 low", GPA_LAST, {"gpa_last": {"min": 2.0, "max": 2.49}}, {"have": "2.0 ~ 2.49"}),
    ("J5 one", GPA_LAST, {"gpa_last": 3.52}, {"have": "3.52"}),
    ("J6", LANG, {"langs": {}},
     {"status": "missing", "have": "", "field": "langs",
      "ask": "TOEIC이나 IELTS 성적 갖고 계신가요?"}),
    ("J12 pass", LANG, {"langs": {"TOEIC": "700", "IELTS": "6.5"}},
     {"status": "pass", "chip": "IELTS 6.0 이상", "have": "IELTS 6.5",
      "tip": "내 어학 성적 IELTS 6.5"}),
    ("J12 fail", LANG, {"langs": {"TOEIC": "700"}},
     {"status": "fail", "gap": "TOEIC 800 필요", "tip": "TOEIC 800 이상 / IELTS 6.0 이상"}),
    ("J12 other test", LANG, {"langs": {"OPIc": "IH"}},
     {"status": "missing", "field": None, "ask": None, "gap": "TOEIC 등 어학 기준 확인 필요",
      "tip": "TOEIC 800 이상 / IELTS 6.0 이상"}),
    ("J13 gpa 3.0", GPA, FOREIGN,
     {"status": "pending", "gap": "유학생 학점 기준은 별도 확인이 필요해요", "field": None,
      "have": ""}),
    ("J13 gpa 2.0", cond("gpa", {"min": 2.0, "scope": "cumulative"}), FOREIGN,
     {"status": "pending", "gap": "유학생 학점 기준은 별도 확인이 필요해요", "field": None,
      "have": ""}),
    ("J13 gpa last", GPA_LAST, FOREIGN, {"status": "missing", "field": "gpa_last"}),
    ("J13 lang", LANG, FOREIGN,
     {"status": "pending", "gap": "유학생 어학 기준은 별도 확인이 필요해요", "field": None,
      "have": ""}),
    ("J14 zero", TOPIK, {"topik": 0}, {"status": "missing", "field": "topik", "have": ""}),
    ("J14 pass", TOPIK, {"topik": 3}, {"status": "pass", "have": "TOPIK 3급"}),
    ("J14 fail", TOPIK, {"topik": 2}, {"status": "fail", "gap": "TOPIK 3급 이상 필요"}),
    ("J15 pass", GPA, {"gpa": 3.52}, {"chip": "학점 3.0 이상", "tip": "내 평균 학점 3.52"}),
    ("J15 fail", GPA, {"gpa": 2.80},
     {"chip": "학점 3.0 이상", "tip": "내 평균 학점 2.80 · 학점 0.20 부족"}),
    ("J15 none", GPA, {"gpa": None},
     {"chip": "학점 3.0 이상", "tip": "입력하지 않음", "gap": "평균 학점 정보 필요",
      "field": "gpa", "ask": "평균 학점을 알려주시면 판단할 수 있어요"}),
    ("J17 fail", HIST, {"history": {"징계 이력": True}},
     {"chip": "징계 이력: 없음", "status": "fail", "gap": "징계 이력: 없음",
      "tip": "징계 이력: 예 · 징계 이력: 없음"}),
    ("J17 missing", HIST, {"history": {}},
     {"chip": "징계 이력: 없음", "status": "missing", "field": "history:징계 이력",
      "ask": "'징계 이력'에 해당하나요?", "gap": "징계 이력 정보 필요", "tip": "입력하지 않음"}),
    ("J17 pass", HIST, {"history": {"징계 이력": False}},
     {"chip": "징계 이력: 없음", "status": "pass", "tip": "징계 이력: 아니오"}),
    ("J18 straddle", GPA_LAST, {"gpa_last": {"min": 3.0, "max": 3.79}},
     {"status": "missing", "field": "gpa_last", "gap": "직전 학기 평점 정보 필요",
      "tip": "직전 학기 평점 정보 필요"}),
    ("J18 below", GPA_LAST, {"gpa_last": {"min": None, "max": 3.49}},
     {"status": "fail", "gap": "3.5 이상 대상"}),

    # the rest of SPEC 6.2 types and 8.1 wording
    ("semesters fail", SEM4, {"semesters": 2},
     {"status": "fail", "have": "2학기", "gap": "이수 학기 2학기 부족",
      "tip": "내 이수 학기 2학기 · 이수 학기 2학기 부족"}),
    ("semesters empty", SEM4, {},
     {"status": "missing", "field": None, "ask": None, "gap": "이수 학기 정보 필요"}),
    ("grade pass", GRADE, {"semesters": 5}, {"status": "pass", "have": "3학년"}),
    ("grade cap 4", GRADE, {"semesters": 8}, {"status": "pass", "have": "4학년"}),
    ("grade fail", GRADE, {"semesters": 1},
     {"status": "fail", "have": "1학년", "gap": "2~4학년 대상"}),
    ("grade empty", GRADE, {}, {"status": "missing", "field": None}),
    ("status pass", STATUS, {"status": "재학"}, {"status": "pass", "have": "재학"}),
    ("status fail", STATUS, {"status": "휴학"}, {"status": "fail", "gap": "재학생 대상"}),
    ("status empty", STATUS, {}, {"status": "missing", "field": None, "tip": "입력하지 않음"}),
    ("credits pass", CRED, {"credits_last": 15}, {"status": "pass", "have": "15학점"}),
    ("credits fail", CRED, {"credits_last": 9}, {"status": "fail", "gap": "12학점 이상 대상"}),
    ("credits last missing", CRED, {},
     {"status": "missing", "field": "credits_last", "ask": "직전 학기에 몇 학점을 이수했나요?"}),
    ("credits total missing", cond("credits", {"min": 60, "scope": "total"}), {},
     {"status": "missing", "field": "credits_total",
      "ask": "지금까지 이수한 학점은 어느 구간인가요?"}),
    ("credits range pass", CRED, {"credits_last": {"min": 12, "max": 14}},
     {"status": "pass", "have": "12 ~ 14학점"}),
    ("credits range straddle", CRED, {"credits_last": {"min": 10, "max": 14}},
     {"status": "missing", "gap": "직전 학기 이수 학점 정보 필요",
      "tip": "직전 학기 이수 학점 정보 필요"}),
    ("major pass", MAJOR, {"major": "소프트웨어학부"}, {"status": "pass", "have": "소프트웨어학부"}),
    ("major fail", MAJOR, {"major": "경영학부"}, {"status": "fail", "gap": "소프트웨어학부 대상"}),
    ("major missing", MAJOR, {},
     {"status": "missing", "field": "major", "ask": "학과 정보를 입력해 주시면 확인할 수 있어요"}),
    ("income pass", INCOME, {"income_bracket": 3}, {"status": "pass", "have": "3분위"}),
    ("income fail", INCOME, {"income_bracket": 7}, {"status": "fail", "gap": "5분위 이하 대상"}),
    ("income missing", INCOME, {"income_bracket": None},
     {"status": "missing", "field": "income_bracket", "ask": "소득 분위가 어느 구간인가요?"}),
    ("income range above", INCOME, {"income_bracket": {"min": 7, "max": None}},
     {"status": "fail", "have": "7분위 이상", "gap": "5분위 이하 대상"}),
    ("income range below", INCOME, {"income_bracket": {"min": None, "max": 5}},
     {"status": "pass", "have": "5분위 이하"}),
    ("income range one", INCOME, {"income_bracket": {"min": 6, "max": 6}},
     {"status": "fail", "have": "6분위"}),
    ("income range straddle", INCOME, {"income_bracket": {"min": 4, "max": 6}},
     {"status": "missing", "field": "income_bracket"}),
    ("admission pass", ADMIT, {"admission_year": 2024}, {"status": "pass", "have": "2024년"}),
    ("admission fail", ADMIT, {"admission_year": 2022}, {"status": "fail"}),
    ("admission missing", ADMIT, {},
     {"status": "missing", "field": "admission_year", "ask": "입학 연도가 언제인가요?"}),
    ("admission range", ADMIT, {"admission_year": {"min": 2024, "max": None}},
     {"status": "pass", "have": "2024년 이상"}),
    ("admission max", cond("admission_year", {"min": None, "max": 2024}),
     {"admission_year": 2025}, {"status": "fail"}),
    ("history foreign missing", cond("history", {"flag": "외국인 유학생", "must": False}), {},
     {"status": "missing", "field": "history:외국인 유학생",
      "ask": "신분 정보를 입력해 주시면 확인할 수 있어요"}),
    ("none", cond("none", {}, "대상", "재학생 누구나"), {},
     {"status": "pass", "have": "", "gap": "", "chip": "재학생 누구나", "tip": "재학생 누구나",
      "field": None, "ask": None}),
    ("unresolved", UNRES, {"gpa": 4.5},
     {"status": "pending", "have": "", "gap": "지원 자격 확인 중", "chip": "지원 자격 확인 중",
      "tip": "지원 자격 확인 중", "field": None, "ask": None}),
    ("lang one test ask", cond("lang", {"any_of": {"TOEIC": 800}}), {"langs": {}},
     {"ask": "TOEIC 성적 갖고 계신가요?"}),
    ("lang first passing in any_of order", LANG, {"langs": {"IELTS": "7.0", "TOEIC": "900"}},
     {"status": "pass", "have": "TOEIC 900", "chip": "TOEIC 800 이상"}),
    ("lang fail lists every held test", LANG, {"langs": {"TOEIC": "700", "OPIc": "IH"}},
     {"status": "fail", "have": "TOEIC 700, OPIc IH", "chip": "TOEIC 800 이상"}),
    ("lang ielts one decimal", cond("lang", {"any_of": {"IELTS": 6}}), {"langs": {"IELTS": "5.5"}},
     {"status": "fail", "chip": "IELTS 6.0 이상", "gap": "IELTS 6.0 필요",
      "tip": "IELTS 6.0 이상"}),
    ("lang opic below", cond("lang", {"any_of": {"OPIc": "IM2"}}), {"langs": {"OPIc": "IM1"}},
     {"status": "fail"}),
    ("topik null", TOPIK, {},
     {"status": "missing", "field": "topik", "gap": "한국어능력(TOPIK) 정보 필요",
      "ask": "TOPIK 성적 갖고 계신가요?"}),
]


@pytest.mark.parametrize("c, profile, expected", [case[1:] for case in CASES],
                         ids=[case[0] for case in CASES])
def test_condition(c, profile, expected):
    row = judge_condition(c, profile)
    assert list(row) == ROW_KEYS
    assert {k: row[k] for k in expected} == expected
    assert (row["type"], row["label"], row["need"]) == (c["type"], c["label"], c["need"])


def group(result):
    """The screen's four groups (SPEC 8.1), read from rows only."""
    if result["eligible"]:
        return 1
    if any(r["status"] == "fail" for r in result["rows"]):
        return 2
    if any(r["ask"] for r in result["rows"]):
        return 3
    return 4


P = {"semesters": 5, "major": "경영학부"}  # SEM4 pass, GPA_LAST missing, MAJOR fail
MISS = GPA_LAST

CARDS = [
    ("no conditions", [], True, None, 1),
    ("all pass", [SEM4, cond("none", {})], True, None, 1),
    # J16
    ("J16 pass+missing", [SEM4, MISS], False, "직전 학기 평점 정보 필요", 3),
    ("J16 pass+pending", [SEM4, UNRES], False, "지원 자격 확인 중", 4),
    ("J16 missing+fail", [MISS, MAJOR], False, "직전 학기 평점 정보 필요", 2),
    ("J16 pending+missing", [UNRES, MISS], False, "지원 자격 확인 중", 3),
]


@pytest.mark.parametrize("conds, eligible, gap, grp", [case[1:] for case in CARDS],
                         ids=[case[0] for case in CARDS])
def test_card(conds, eligible, gap, grp):
    result = judge_card({"conditions": json.dumps(conds, ensure_ascii=False)}, P)
    assert (result["eligible"], result["gap"], group(result)) == (eligible, gap, grp)
    assert len(result["rows"]) == len(conds)
