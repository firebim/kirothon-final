"""Eligibility judgment (SPEC 8.1). Pure functions: a card dict and a profile dict in,
screen rows out. Knows nothing about the DB or the LLM."""
import json
from datetime import date, timedelta

OPIC = ["NL", "NM", "NH", "IL", "IM1", "IM2", "IM3", "IH", "AL"]  # low to high (SPEC 6.2)
FOREIGN = "외국인 유학생"

# Fixed ask-back question per student key (SPEC 8.1). history uses HISTORY_QUESTION.
# The order is the SPEC 6.4 table order, which breaks ask-back ties.
QUESTIONS = {
    "gpa_last": "직전 학기 평점이 어느 구간인가요?",
    "credits_last": "직전 학기에 몇 학점을 이수했나요?",
    "credits_total": "지금까지 이수한 학점은 어느 구간인가요?",
    "income_bracket": "소득 분위가 어느 구간인가요?",
    "admission_year": "입학 연도가 언제인가요?",
}
HISTORY_QUESTION = "'{flag}'에 해당하나요?"
# Onboarding keys are never asked back; the row sends the student to 내 정보 instead.
ONBOARDING_ASKS = {
    "gpa": "평균 학점을 알려주시면 판단할 수 있어요",
    "major": "학과 정보를 입력해 주시면 확인할 수 있어요",
    "topik": "TOPIK 성적 갖고 계신가요?",
    f"history:{FOREIGN}": "신분 정보를 입력해 주시면 확인할 수 있어요",
}


# Ends of the number keys a range can hold (SPEC 7 validation, same numbers as app.main.NUMBERS).
LIMITS = {"gpa": (0, 4.5), "gpa_last": (0, 4.5), "credits_last": (0, None), "credits_total": (0, None),
          "income_bracket": (0, 10), "admission_year": (2000, 2026)}


def closed(value, key: str):
    """A range's null end is the key's own end (SPEC 6.4): "7분위 이상" means 7 ~ 10."""
    if not isinstance(value, dict):
        return value
    lo, hi = LIMITS[key]
    return {"min": lo if value.get("min") is None else value["min"],
            "max": hi if value.get("max") is None else value["max"]}


def at_least(value, need: float) -> str:
    """value >= need? value is a number, an ask-back range {"min", "max"}, or None."""
    if value is None:
        return "missing"
    if isinstance(value, dict):
        if value.get("min") is not None and value["min"] >= need:
            return "pass"
        if value.get("max") is not None and value["max"] < need:
            return "fail"
        return "missing"  # the range straddles the threshold
    return "pass" if value >= need else "fail"


def at_most(value, limit: float) -> str:
    """value <= limit? Same value shapes as at_least."""
    if value is None:
        return "missing"
    if isinstance(value, dict):
        if value.get("max") is not None and value["max"] <= limit:
            return "pass"
        if value.get("min") is not None and value["min"] > limit:
            return "fail"
        return "missing"
    return "pass" if value <= limit else "fail"


def between(value, lo, hi) -> str:
    """lo <= value <= hi, either end None for open."""
    got = [at_least(value, lo) if lo is not None else "pass",
           at_most(value, hi) if hi is not None else "pass"]
    return "fail" if "fail" in got else "missing" if "missing" in got else "pass"


def gpa_num(x: float) -> str:
    """Range ends and choices: 3.80 -> "3.8", 2.00 -> "2.0", 3.79 -> "3.79" (SPEC 8.1 평점 숫자)."""
    s = f"{x:.2f}"
    return s[:-1] if s.endswith("0") else s


def shown(value, unit="", gpa=False) -> str:
    """have text for a number, an ask-back range, or None."""
    if value is None:
        return ""
    if not isinstance(value, dict):
        return f"{value:.2f}" if gpa else f"{value:g}{unit}"
    num = gpa_num if gpa else (lambda x: f"{x:g}")
    lo, hi = value.get("min"), value.get("max")
    if lo is not None and hi is not None:
        return f"{num(lo)}{unit}" if lo == hi else f"{num(lo)} ~ {num(hi)}{unit}"
    if lo is not None:
        return f"{num(lo)}{unit} 이상"
    if hi is not None:
        return f"{num(hi)}{unit} 이하"
    return ""


def lang_need(test: str, need) -> str:
    """Threshold text. IELTS always keeps one decimal ("6.0")."""
    if test == "IELTS":
        return f"{float(need):.1f}"
    return need if test == "OPIc" else f"{need:g}"


def lang_ok(test: str, score: str, need) -> bool:
    if test == "OPIc":
        return OPIC.index(score) >= OPIC.index(need)
    return float(score) >= need


def ask_text(field, params):
    if field is None:
        return None
    if field in QUESTIONS:
        return QUESTIONS[field]
    if field in ONBOARDING_ASKS:
        return ONBOARDING_ASKS[field]
    if field == "langs":
        tests = list(params["any_of"])
        if len(tests) == 1:
            return f"{tests[0]} 성적 갖고 계신가요?"
        return f"{tests[0]}이나 {tests[1]} 성적 갖고 계신가요?"
    return HISTORY_QUESTION.format(flag=field.removeprefix("history:"))


def judge_condition(cond: dict, profile: dict) -> dict:
    """One condition -> one row of SPEC 7 `rows`, wording per SPEC 8.1."""
    t, p, label, need = cond["type"], cond["params"], cond["label"], cond["need"]
    history = profile.get("history") or {}
    foreign = history.get(FOREIGN) is True
    have, gap, field, chip = "", "", None, need

    if t == "semesters":
        v = profile.get("semesters")
        status, have = at_least(v, p["min"]), shown(v, "학기")
        if status == "fail":
            gap = f"이수 학기 {p['min'] - v}학기 부족"
    elif t == "grade":
        s = profile.get("semesters")
        v = None if s is None else min(4, s // 2 + 1)
        status, have = between(v, p["min"], p["max"]), shown(v, "학년")
    elif t == "status":
        v = profile.get("status")
        status = "missing" if v is None else "pass" if v in p["allowed"] else "fail"
        have = v or ""
    elif t == "gpa":
        chip = f"학점 {need}"
        field = "gpa" if p["scope"] == "cumulative" else "gpa_last"
        if foreign and field == "gpa":
            status, gap = "pending", "유학생 학점 기준은 별도 확인이 필요해요"
        else:
            v = profile.get(field)
            status, have = at_least(closed(v, field), p["min"]), shown(v, gpa=True)
            if status == "fail" and not isinstance(v, dict):
                gap = f"학점 {p['min'] - v:.2f} 부족"
    elif t == "credits":
        field = "credits_last" if p["scope"] == "last" else "credits_total"
        v = profile.get(field)
        status, have = at_least(closed(v, field), p["min"]), shown(v, "학점")
    elif t == "income":
        field = "income_bracket"
        v = profile.get(field)
        status, have = at_most(closed(v, field), p["max"]), shown(v, "분위")
    elif t == "admission_year":
        field = "admission_year"
        v = profile.get(field)
        status, have = between(closed(v, field), p["min"], p["max"]), shown(v, "년")
    elif t == "major":
        field = "major"
        v = profile.get("major")
        status = "missing" if v is None else "pass" if v in p["majors"] else "fail"
        have = v or ""
    elif t == "history":
        field = f"history:{p['flag']}"
        v = history.get(p["flag"])
        status = "missing" if v is None else "pass" if v == p["must"] else "fail"
        have = "" if v is None else "예" if v else "아니오"
        chip = f"{label}: {need}"
        if status == "fail":
            gap = chip
    elif t == "topik":
        field = "topik"
        v = profile.get("topik")
        if not v:  # null or 0 ("아직 없어요")
            status, gap = "missing", "한국어능력(TOPIK) 정보 필요"
        else:
            status, have = at_least(v, p["min"]), f"TOPIK {v}급"
            if status == "fail":
                gap = f"TOPIK {p['min']}급 이상 필요"
    elif t == "lang":
        any_of = p["any_of"]
        first = next(iter(any_of))
        chip = f"{first} {lang_need(first, any_of[first])} 이상"
        langs = profile.get("langs") or {}
        passed = [k for k in any_of if k in langs and lang_ok(k, langs[k], any_of[k])]
        if foreign:
            status, gap = "pending", "유학생 어학 기준은 별도 확인이 필요해요"
        elif not langs:
            status, gap, field = "missing", "어학 정보 필요", "langs"
        elif passed:
            k = passed[0]
            status, have, chip = "pass", f"{k} {langs[k]}", f"{k} {lang_need(k, any_of[k])} 이상"
        else:
            have = ", ".join(f"{k} {s}" for k, s in langs.items())
            if any(k in langs for k in any_of):
                status, gap = "fail", f"{first} {lang_need(first, any_of[first])} 필요"
            else:
                status, gap = "missing", f"{first} 등 어학 기준 확인 필요"
    elif t == "none":
        status = "pass"
    elif t == "unresolved":
        status, chip = "pending", f"{label} {need}"
    else:
        raise ValueError(f"unknown condition type: {t}")

    if status != "missing":
        field = None
    if status != "pass" and not gap:
        gap = {"missing": f"{label} 정보 필요", "pending": f"{label} 확인 중"}.get(status, f"{need} 대상")

    if t == "lang" and (status == "fail" or (status == "missing" and field is None)):
        tip = " / ".join(f"{k} {lang_need(k, x)} 이상" for k, x in p["any_of"].items())
    else:
        ok = f"{p['flag']}: {have}" if t == "history" else f"내 {label} {have}" if have else need
        tip = {"pass": ok, "fail": f"{ok} · {gap}",
               "missing": gap if have else "입력하지 않음", "pending": gap}[status]

    return {"type": t, "label": label, "need": need, "status": status, "have": have, "gap": gap,
            "chip": chip, "tip": tip, "field": field, "ask": ask_text(field, p)}


def judge_card(card: dict, profile: dict) -> dict:
    """{"eligible", "gap", "rows"}. conditions may still be the card column's JSON string."""
    conds = card["conditions"]
    if isinstance(conds, str):
        conds = json.loads(conds)
    rows = [judge_condition(c, profile) for c in conds]
    bad = next((r for r in rows if r["status"] != "pass"), None)
    return {"eligible": bad is None, "gap": None if bad is None else bad["gap"], "rows": rows}


UNITS = {"gpa_last": "", "credits_last": "학점", "credits_total": "학점",
         "income_bracket": "분위", "admission_year": "년"}


def is_ask_field(field) -> bool:
    """A key the ask-back card may ask: QUESTIONS or history:{flag}, but not the onboarding one."""
    if field is None:
        return False
    return field in QUESTIONS or (field.startswith("history:")
                                  and field.removeprefix("history:") not in ("", FOREIGN))


def cut_points(field: str, conds: list) -> list:
    """Choice boundaries from the conditions being unlocked, highest first (SPEC 8.1 되묻기 3).
    Only cuts inside the key's ends are kept, so every choice passes the SPEC 7 validation."""
    lo, hi = LIMITS[field]
    cuts = set()
    for c in conds:
        if c["params"].get("min") is not None:
            cuts.add(c["params"]["min"])
        if c["params"].get("max") is not None:  # income, admission_year: "at most" limits
            cuts.add(c["params"]["max"] + 1)
    return sorted((x for x in cuts if lo < x and (hi is None or x <= hi)), reverse=True)


def range_choices(field: str, cuts: list, have) -> list:
    """Choices for non-empty cuts (from cut_points), highest range first."""
    gpa = field == "gpa_last"
    step = 0.01 if gpa else 1
    num = gpa_num if gpa else (lambda x: f"{x:g}")
    unit = UNITS[field]

    choices = [(f"{num(cuts[0])}{unit} 이상", cuts[0], None)]
    for hi, lo in zip(cuts, cuts[1:]):
        top = hi if gpa else hi - 1  # the label shows the next cut for gpa, the range end otherwise
        label = f"{num(lo)}{unit}" if lo == top else f"{num(lo)} ~ {num(top)}{unit}"
        choices.append((label, lo, round(hi - step, 2)))
    choices.append((f"{num(cuts[-1])}{unit} 미만", None, round(cuts[-1] - step, 2)))

    out = []
    for label, lo, hi in choices:
        if isinstance(have, dict):  # never widen what an earlier answer told us
            if have.get("min") is not None and (lo is None or lo < have["min"]):
                lo = have["min"]
            if have.get("max") is not None and (hi is None or hi > have["max"]):
                hi = have["max"]
            if lo is not None and hi is not None and lo > hi:
                continue
        out.append({"label": label, "value": {"min": lo, "max": hi}})
    return out


def ask(cards: list, profile: dict, field=None):
    """Ask-back card (SPEC 7, 8.1 되묻기) over the visible cards in list order, or None.
    With field (키를 정한 되묻기) only that key counts, and cards with a fail row count too."""
    if field is not None and not is_ask_field(field):
        raise ValueError(f"no question template for {field!r}")
    hits = {}  # field -> {card index: [missing conditions]}, both in first-seen order
    for i, card in enumerate(cards):
        conds = card["conditions"]
        if isinstance(conds, str):
            conds = json.loads(conds)
        rows = [judge_condition(c, profile) for c in conds]
        if field is None and any(r["status"] == "fail" for r in rows):
            continue
        for c, r in zip(conds, rows):
            if r["status"] == "missing" and is_ask_field(r["field"]) \
                    and (field is None or r["field"] == field):
                hits.setdefault(r["field"], {}).setdefault(i, []).append(c)
    if field is None:
        order = [f for f in QUESTIONS if f in hits] + [f for f in hits if f.startswith("history:")]
    else:
        order = [field] if field in hits else []
    # A key whose limits all sit at or past its own ends splits nobody: any answer settles it.
    cuts = {f: [] if f.startswith("history:") else
            cut_points(f, [c for cs in hits[f].values() for c in cs]) for f in order}
    order = [f for f in order if f.startswith("history:") or cuts[f]]
    if not order:
        return None
    field = max(order, key=lambda f: len(hits[f]))  # max keeps the first of equals
    if field.startswith("history:"):
        question = HISTORY_QUESTION.format(flag=field.removeprefix("history:"))
        choices = [{"label": "예", "value": True}, {"label": "아니오", "value": False}]
    else:
        question = QUESTIONS[field]
        choices = range_choices(field, cuts[field], profile.get(field))
    return {"field": field, "question": question, "unlock": len(hits[field]), "choices": choices}


def with_overrides(profile: dict, overrides: dict) -> dict:
    """What-if profile (SPEC 8.1 가정 판정): a new dict, history merged key by key like PATCH.
    The input profile is left alone; nothing is saved."""
    merged = {**profile, **overrides}
    if "history" in overrides:
        merged["history"] = {**(profile.get("history") or {}), **(overrides["history"] or {})}
    return merged


def alerts(profile: dict, today: str, new_cards: list, plan_cards: list, tasks: list) -> list:
    """SPEC 8.1 알림 in kind order new, deadline, today; [] when there is none.
    new_cards: revealed demo_new cards. plan_cards: cards in the plan.
    tasks: {"notice_key", "title", "due", "done"} rows; only planned cards count."""
    in3 = (date.fromisoformat(today) + timedelta(days=3)).isoformat()
    planned = {c["notice_key"] for c in plan_cards}
    out = [{"kind": "new", "title": "새 기회를 찾았어요",
            "body": f"{c['title']} · 내 조건으로 지원할 수 있어요", "notice_key": c["notice_key"]}
           for c in new_cards if judge_card(c, profile)["eligible"]]
    out += [{"kind": "deadline", "title": f"{c['title']} 마감이 3일 남았어요", "body": "",
             "notice_key": c["notice_key"]}
            for c in plan_cards if c["apply_end"] == in3]
    out += [{"kind": "today", "title": "오늘 할 일", "body": t["title"], "notice_key": t["notice_key"]}
            for t in tasks if t["due"] == today and not t["done"] and t["notice_key"] in planned]
    return out
