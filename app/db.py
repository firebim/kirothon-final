"""Schema, connection, and the init/load CLI (SPEC 6.1).

    python -m app.db init
    python -m app.db load data/notices/_all.json
"""
import hashlib
import json
import os
import sqlite3
import sys

from dotenv import load_dotenv

load_dotenv()

# SPEC 6.1, letter for letter. init() runs it with CREATE TABLE IF NOT EXISTS.
SCHEMA = """
PRAGMA journal_mode = WAL;

CREATE TABLE notice (             -- 수집한 공지 원본. _all.json 한 항목 = 한 행
  key          TEXT PRIMARY KEY,  -- "{source_id}:{notice_id}"
  source_id    TEXT NOT NULL,
  source_name  TEXT NOT NULL,
  url          TEXT NOT NULL,
  title        TEXT NOT NULL,
  posted_date  TEXT NOT NULL,     -- YYYY-MM-DD
  department   TEXT,
  body_text    TEXT NOT NULL DEFAULT '',
  attachments  TEXT NOT NULL DEFAULT '[]',  -- JSON [{"name", "url"}]
  body_hash    TEXT NOT NULL,     -- sha1(title + "\\n" + body_text). 수정 감지용
  crawled_at   TEXT NOT NULL
);

CREATE TABLE card (               -- 공지 해석 결과. 기회성 공지만 카드가 있다
  notice_key     TEXT PRIMARY KEY REFERENCES notice(key),
  title          TEXT NOT NULL,
  sub            TEXT NOT NULL DEFAULT '',  -- 목록 부제. 예: "2학기 · 주 10시간 내외"
  dept           TEXT NOT NULL,             -- 표시용 부서명
  category       TEXT NOT NULL,             -- 6.3의 9종 중 하나
  apply_start    TEXT,                      -- YYYY-MM-DD
  apply_end      TEXT,                      -- YYYY-MM-DD. NULL이면 목록에 안 나온다
  conditions     TEXT NOT NULL DEFAULT '[]',-- JSON. 6.2 조건 스키마
  fields         TEXT NOT NULL DEFAULT '[]',-- JSON [["제출 서류", "..."], ...] 공지 요약
  trace          TEXT NOT NULL DEFAULT '[]',-- JSON [{"tool", "arg", "result"}] 해석 과정
  linked_to      TEXT REFERENCES card(notice_key),  -- 같은 프로그램의 대표 카드. 대표면 NULL
  check_ok       INTEGER,                   -- 팀 점검: 1 맞음, 0 틀림, NULL 미점검
  hidden         INTEGER NOT NULL DEFAULT 0,
  demo_new       INTEGER NOT NULL DEFAULT 0,-- 1이면 "새 공지 확인"을 누른 학생에게만 보인다
  interpreted_by TEXT NOT NULL              -- 'claude-prep' | 'agent'
);

CREATE TABLE raw_source (         -- 원문 저장본. 해석 때 읽은 것을 그대로 저장. 인용 대조의 기준
  id          INTEGER PRIMARY KEY,
  notice_key  TEXT NOT NULL REFERENCES notice(key),
  ord         INTEGER NOT NULL,   -- 해석 때 연 순서
  kind        TEXT NOT NULL,      -- body | attachment | image | link
  label       TEXT NOT NULL,      -- "본문", 파일명, "이미지 2", 링크 제목
  url         TEXT NOT NULL,      -- 출처 링크
  text        TEXT NOT NULL,
  confidence  TEXT                -- image만: high | low
);

CREATE TABLE task_template (      -- 준비할 일 틀. 공지당 하나, 날짜는 미리 계산
  id          INTEGER PRIMARY KEY,
  notice_key  TEXT NOT NULL REFERENCES card(notice_key),
  ord         INTEGER NOT NULL,
  title       TEXT NOT NULL,
  due         TEXT NOT NULL       -- YYYY-MM-DD = 마감 - 서류별 준비 기간
);

CREATE TABLE review (             -- 검토 대기열
  id           INTEGER PRIMARY KEY,
  notice_key   TEXT NOT NULL REFERENCES notice(key),
  condition_id TEXT,              -- 확인 중 조건의 id. 카드 전체 문제면 NULL
  reason       TEXT NOT NULL,     -- 못 찾음 | 열람 불가 | 판독 저신뢰
  note         TEXT NOT NULL DEFAULT '',
  resolved     INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE student (
  id           TEXT PRIMARY KEY,  -- 서버 발급 secrets.token_urlsafe(16)
  profile      TEXT NOT NULL DEFAULT '{}',  -- JSON. 6.4 학생 정보 키
  revealed_new INTEGER NOT NULL DEFAULT 0,
  is_seed      INTEGER NOT NULL DEFAULT 0,  -- 미리 넣은 학생 (admin 재판정 장면용)
  created_at   TEXT NOT NULL
);

CREATE TABLE plan (
  student_id  TEXT NOT NULL REFERENCES student(id),
  notice_key  TEXT NOT NULL REFERENCES card(notice_key),
  added_at    TEXT NOT NULL,
  PRIMARY KEY (student_id, notice_key)
);

CREATE TABLE task_done (
  student_id  TEXT NOT NULL REFERENCES student(id),
  task_id     INTEGER NOT NULL REFERENCES task_template(id),
  PRIMARY KEY (student_id, task_id)
);

CREATE TABLE chat_miss (          -- 대화에서 답하지 못한 질문. 검토 대기열과 따로 쌓는다
  id          INTEGER PRIMARY KEY,
  student_id  TEXT,
  question    TEXT NOT NULL,
  created_at  TEXT NOT NULL
);

CREATE TABLE meta (
  key   TEXT PRIMARY KEY,         -- suggested_questions: JSON 문자열 배열 6개
  value TEXT NOT NULL
);
"""


def db_path() -> str:
    return os.environ.get("DB_PATH") or "data/kmu.db"


def connect(path: str | None = None) -> sqlite3.Connection:
    conn = sqlite3.connect(path or db_path(), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def init(path: str | None = None) -> None:
    """Create missing tables. Never drops or rewrites an existing table."""
    conn = connect(path)
    conn.executescript(SCHEMA.replace("CREATE TABLE ", "CREATE TABLE IF NOT EXISTS "))
    conn.close()


def body_hash(title: str, body_text: str) -> str:
    return hashlib.sha1((title + "\n" + body_text).encode("utf-8")).hexdigest()


def load(json_path: str, path: str | None = None) -> int:
    """Insert _all.json notices; keys already in the table are skipped. Returns rows added."""
    with open(json_path, encoding="utf-8") as f:
        notices = json.load(f)["notices"]
    rows = [
        (
            f"{n['source_id']}:{n['notice_id']}", n["source_id"], n["source_name"], n["url"],
            n["title"], n["posted_date"], n.get("department"), n.get("body_text") or "",
            json.dumps(n.get("attachments") or [], ensure_ascii=False),
            body_hash(n["title"], n.get("body_text") or ""), n["crawled_at"],
        )
        for n in notices
    ]
    conn = connect(path)
    with conn:
        added = conn.executemany("INSERT OR IGNORE INTO notice VALUES (?,?,?,?,?,?,?,?,?,?,?)", rows).rowcount
    conn.close()
    return added


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "init":
        init()
        print(f"schema ready: {db_path()}")
    elif cmd == "load" and len(sys.argv) > 2:
        init()
        print(f"added {load(sys.argv[2])} notices to {db_path()}")
    else:
        sys.exit("usage: python -m app.db init | load <_all.json>")
