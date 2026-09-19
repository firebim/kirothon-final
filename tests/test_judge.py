"""SPEC 8.1 judgment. Expected values come from SPEC 10.1 (J lines) and 8.1, not from the code."""
import copy
import json

import pytest

from app.judge import alerts, ask, judge_card, judge_condition, with_overrides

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
     {"status": "missing", "have": "", "field": "langs", "gap": "어학 정보 필요",
      "tip": "입력하지 않음", "ask": "TOEIC이나 IELTS 성적 갖고 계신가요?"}),
    ("J12 pass", LANG, {"langs": {"TOEIC": "700", "IELTS": "6.5"}},
     {"status": "pass", "chip": "IELTS 6.0 이상", "have": "IELTS 6.5",
      "tip": "내 어학 성적 IELTS 6.5"}),
    ("J12 fail", LANG, {"langs": {"TOEIC": "700"}},
     {"status": "fail", "gap": "TOEIC 800 필요", "tip": "TOEIC 800 이상 / IELTS 6.0 이상"}),
    ("J12 other test", LANG, {"langs": {"OPIc": "IH"}},
     {"status": "missing", "field": None, "ask": None, "have": "OPIc IH",
      "gap": "TOEIC 등 어학 기준 확인 필요",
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
    # range ends sitting on the threshold
    ("gpa range max on threshold", GPA_LAST, {"gpa_last": {"min": 3.0, "max": 3.5}},
     {"status": "missing", "field": "gpa_last"}),
    ("gpa range min on threshold", GPA_LAST, {"gpa_last": {"min": 3.5, "max": 3.79}},
     {"status": "pass"}),
    ("income range across max", cond("income", {"max": 6}), {"income_bracket": {"min": 5, "max": 7}},
     {"status": "missing", "field": "income_bracket"}),
    ("income range min on max", cond("income", {"max": 6}), {"income_bracket": {"min": 6, "max": 7}},
     {"status": "missing", "field": "income_bracket"}),
    ("income range max on max", cond("income", {"max": 6}), {"income_bracket": {"min": 5, "max": 6}},
     {"status": "pass"}),
    # a null range end is the key's own end (SPEC 6.4)
    ("J20 admission open top inside the key", cond("admission_year", {"min": 2023, "max": 2026}),
     {"admission_year": {"min": 2023, "max": None}}, {"status": "pass", "have": "2023년 이상"}),
    ("admission open bottom inside the key", cond("admission_year", {"min": 2000, "max": 2020}),
     {"admission_year": {"min": None, "max": 2020}}, {"status": "pass"}),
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


def card(*conds, key="k", title="공지", apply_end="2026-03-30"):
    return {"notice_key": key, "title": title, "apply_end": apply_end, "conditions": list(conds)}


def hist(flag):
    return cond("history", {"flag": flag, "must": False}, flag, "없음")


def need(type_, **params):
    return cond(type_, params)


YES_NO = [{"label": "예", "value": True}, {"label": "아니오", "value": False}]
INC5, INC6 = need("income", max=5), need("income", max=6)
GL = need("gpa", min=3.0, scope="last")
ADM = need("admission_year", min=2024, max=None)

ASKS = [
    # SPEC 10.1 J lines
    ("J7 A then B", [card(hist("A"), hist("B"))], {}, None, {"field": "history:A", "choices": YES_NO}),
    ("J7 B then A", [card(hist("B"), hist("A"))], {}, None, {"field": "history:B", "choices": YES_NO}),
    ("J8 count first", [card(hist("X")), card(hist("X")), card(GL)], {}, None,
     {"field": "history:X", "unlock": 2}),
    ("J9 income vs gpa_last", [card(INC5), card(GL)], {}, None, {"field": "gpa_last"}),
    ("J9 history vs admission", [card(hist("X")), card(ADM)], {}, None, {"field": "admission_year"}),
    ("J10", [card(need("credits", min=12, scope="last")), card(need("credits", min=15, scope="last"))],
     {"credits_last": {"min": 10, "max": 14}}, None,
     {"field": "credits_last", "unlock": 1,
      "choices": [{"label": "12학점 이상", "value": {"min": 12, "max": 14}},
                  {"label": "12학점 미만", "value": {"min": 10, "max": 11}}]}),
    ("J19", [card(INC5), card(INC6)], {"income_bracket": None}, None,
     {"field": "income_bracket", "question": "소득 분위가 어느 구간인가요?", "unlock": 2,
      "choices": [{"label": "7분위 이상", "value": {"min": 7, "max": None}},
                  {"label": "6분위", "value": {"min": 6, "max": 6}},
                  {"label": "6분위 미만", "value": {"min": None, "max": 5}}]}),

    # SPEC 7 ask-back card example and the other 8.1 rules
    ("SPEC 7 example", [card(need("gpa", min=3.8, scope="last")), card(need("gpa", min=3.5, scope="last"))],
     {}, None,
     {"field": "gpa_last", "question": "직전 학기 평점이 어느 구간인가요?", "unlock": 2,
      "choices": [{"label": "3.8 이상", "value": {"min": 3.8, "max": None}},
                  {"label": "3.5 ~ 3.8", "value": {"min": 3.5, "max": 3.79}},
                  {"label": "3.5 미만", "value": {"min": None, "max": 3.49}}]}),
    ("credits_last before credits_total",
     [card(need("credits", min=60, scope="total")), card(need("credits", min=12, scope="last"))],
     {}, None, {"field": "credits_last", "question": "직전 학기에 몇 학점을 이수했나요?"}),
    ("admission year choices", [card(ADM)], {}, None,
     {"question": "입학 연도가 언제인가요?",
      "choices": [{"label": "2024년 이상", "value": {"min": 2024, "max": None}},
                  {"label": "2024년 미만", "value": {"min": None, "max": 2023}}]}),
    ("history question", [card(hist("교내장학 수혜"))], {}, None,
     {"question": "'교내장학 수혜'에 해당하나요?", "unlock": 1}),
    ("card with a fail is skipped", [card(GL, MAJOR)], {"major": "경영학부"}, None, None),
    ("onboarding keys are not asked", [card(GPA), card(MAJOR), card(hist("외국인 유학생"))], {}, None,
     None),
    ("nothing pending", [card(SEM4), card(UNRES)], {"semesters": 4}, None, None),
    ("field keeps the fail card", [card(GL, MAJOR)], {"major": "경영학부"}, "gpa_last",
     {"field": "gpa_last", "unlock": 1}),
    ("field beats the count", [card(INC5), card(INC5), card(GL)], {}, "gpa_last",
     {"field": "gpa_last", "unlock": 1}),
    ("field history", [card(hist("A"), hist("B"))], {}, "history:B",
     {"field": "history:B", "choices": YES_NO}),
    ("field nobody misses", [card(GL)], {"gpa_last": 3.9}, "gpa_last", None),
    ("unlock counts cards, not rows",
     [card(need("gpa", min=3.0, scope="last"), need("gpa", min=3.5, scope="last"))], {}, None,
     {"field": "gpa_last", "unlock": 1,
      "choices": [{"label": "3.5 이상", "value": {"min": 3.5, "max": None}},
                  {"label": "3.0 ~ 3.5", "value": {"min": 3.0, "max": 3.49}},
                  {"label": "3.0 미만", "value": {"min": None, "max": 2.99}}]}),
    # SPEC 8.1 되묻기 3: cuts outside the key's ends are dropped
    ("J20 admission max at the key's top", [card(need("admission_year", min=2023, max=2026))], {}, None,
     {"field": "admission_year", "unlock": 1,
      "choices": [{"label": "2023년 이상", "value": {"min": 2023, "max": None}},
                  {"label": "2023년 미만", "value": {"min": None, "max": 2022}}]}),
    ("J20 income max at the key's top still counts", [card(need("income", max=10)), card(INC5)], {}, None,
     {"field": "income_bracket", "unlock": 2,
      "choices": [{"label": "6분위 이상", "value": {"min": 6, "max": None}},
                  {"label": "6분위 미만", "value": {"min": None, "max": 5}}]}),
    ("no cut left: not asked", [card(need("income", max=10)), card(hist("A"))], {}, None,
     {"field": "history:A"}),
    ("J20 no cut left: field is null", [card(need("income", max=10))], {}, "income_bracket", None),
    ("no cut left: gpa min 0", [card(need("gpa", min=0, scope="last"))], {}, None, None),
]


@pytest.mark.parametrize("cards, profile, field, expected", [a[1:] for a in ASKS],
                         ids=[a[0] for a in ASKS])
def test_ask(cards, profile, field, expected):
    got = ask(cards, profile, field)
    if expected is None:
        assert got is None
    else:
        assert list(got) == ["field", "question", "unlock", "choices"]
        assert {k: got[k] for k in expected} == expected


@pytest.mark.parametrize("field", ["gpa", "langs", "major", "topik", "history:외국인 유학생",
                                   "history:", "없는키"])
def test_ask_field_without_template(field):
    with pytest.raises(ValueError):
        ask([card(GL)], {}, field)


ODD_LIMITS = [
    [card(need("admission_year", min=2023, max=2026))],
    [card(need("admission_year", min=2000, max=2020))],
    [card(need("income", max=10)), card(INC5), card(INC6)],
    [card(need("income", max=0))],
    [card(need("credits", min=0, scope="total")), card(need("credits", min=60, scope="total"))],
    [card(need("gpa", min=4.5, scope="last")), card(need("gpa", min=0, scope="last"))],
]


@pytest.mark.parametrize("cards", ODD_LIMITS)
def test_every_choice_is_valid_and_settles_its_rows(cards):
    """J20, SPEC 8.1 되묻기 3-4: each choice passes the SPEC 7 PATCH rules and decides every row."""
    from app.main import check_profile
    got = ask(cards, {})
    for choice in got["choices"]:
        check_profile({got["field"]: choice["value"]})  # raises on a 422 value
        for c in cards:
            for x in c["conditions"]:
                row = judge_condition(x, {got["field"]: choice["value"]})
                assert row["status"] in ("pass", "fail"), (choice, x)


def test_J11_overrides_leave_the_profile_alone():
    profile = {"gpa": 3.52, "langs": {"TOEIC": "850"}, "history": {"A": True}}
    before = copy.deepcopy(profile)
    merged = with_overrides(profile, {"gpa": 2.8, "langs": {"OPIc": "IM2"}, "history": {"B": False}})
    assert judge_card(card(GPA), merged)["eligible"] is False
    assert profile == before
    assert merged["history"] == {"A": True, "B": False}  # merged key by key, like PATCH
    assert merged["langs"] == {"OPIc": "IM2"}  # replaced whole, like PATCH


TODAY = "2026-03-16"


def test_alerts_all_three_in_order():
    new = card(SEM4, key="n", title="새 장학금")
    plan = [card(key="p1", title="현장실습", apply_end="2026-03-19"), card(key="p2", apply_end="2026-03-30")]
    tasks = [{"notice_key": "p2", "title": "성적증명서 발급", "due": TODAY, "done": False}]
    assert alerts({"semesters": 5}, TODAY, [new], plan, tasks) == [
        {"kind": "new", "title": "새 기회를 찾았어요", "body": "새 장학금 · 내 조건으로 지원할 수 있어요",
         "notice_key": "n"},
        {"kind": "deadline", "title": "현장실습 마감이 3일 남았어요", "body": "", "notice_key": "p1"},
        {"kind": "today", "title": "오늘 할 일", "body": "성적증명서 발급", "notice_key": "p2"},
    ]


def test_alerts_only_when_they_apply():
    new = card(SEM4, key="n")  # not eligible for a 2-semester student
    plan = [card(key="p1", apply_end="2026-03-18"), card(key="p2", apply_end="2026-03-20")]
    tasks = [{"notice_key": "p1", "title": "done already", "due": TODAY, "done": True},
             {"notice_key": "p1", "title": "tomorrow", "due": "2026-03-17", "done": False},
             {"notice_key": "x", "title": "not in the plan", "due": TODAY, "done": False}]
    assert alerts({"semesters": 2}, TODAY, [new], plan, tasks) == []


def test_limits_match_the_profile_validation():
    from app.judge import LIMITS
    from app.main import NUMBERS
    assert LIMITS == {k: NUMBERS[k] for k in LIMITS}
