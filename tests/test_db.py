import hashlib
import json
import os

import pytest

from app import db

# SPEC 6.1 column names, in order.
COLUMNS = {
    "notice": ["key", "source_id", "source_name", "url", "title", "posted_date", "department",
               "body_text", "attachments", "body_hash", "crawled_at"],
    "card": ["notice_key", "title", "sub", "dept", "category", "apply_start", "apply_end",
             "conditions", "fields", "trace", "linked_to", "check_ok", "hidden", "demo_new",
             "interpreted_by"],
    "raw_source": ["id", "notice_key", "ord", "kind", "label", "url", "text", "confidence"],
    "task_template": ["id", "notice_key", "ord", "title", "due"],
    "review": ["id", "notice_key", "condition_id", "reason", "note", "resolved"],
    "student": ["id", "profile", "revealed_new", "is_seed", "created_at"],
    "plan": ["student_id", "notice_key", "added_at"],
    "task_done": ["student_id", "task_id"],
    "chat_miss": ["id", "student_id", "question", "created_at"],
    "meta": ["key", "value"],
}

NOTICES = {"notices": [
    {"source_id": "hq", "notice_id": "1", "source_name": "본교", "url": "https://x/1", "title": "A",
     "posted_date": "2026-03-02", "department": None, "body_text": "본문",
     "attachments": [{"name": "a.pdf", "url": "https://x/a.pdf"}], "crawled_at": "2026-09-16"},
    {"source_id": "hq", "notice_id": "2", "source_name": "본교", "url": "https://x/2", "title": "B",
     "posted_date": "2026-03-03", "department": "학생지원팀", "body_text": "",
     "attachments": [], "crawled_at": "2026-09-16"},
]}


def test_init_creates_spec_tables_in_wal(tmp_path):
    path = str(tmp_path / "t.db")
    db.init(path)
    conn = db.connect(path)
    for table, cols in COLUMNS.items():
        assert [r["name"] for r in conn.execute(f"PRAGMA table_info({table})")] == cols
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    conn.close()


def test_init_keeps_existing_rows(tmp_path):
    path = str(tmp_path / "t.db")
    db.init(path)
    conn = db.connect(path)
    conn.execute("INSERT INTO meta VALUES ('k', 'v')")
    conn.commit()
    conn.close()
    db.init(path)
    conn = db.connect(path)
    assert conn.execute("SELECT value FROM meta").fetchone()[0] == "v"
    conn.close()


def test_load_is_idempotent_and_hashes(tmp_path):
    path = str(tmp_path / "t.db")
    src = tmp_path / "all.json"
    src.write_text(json.dumps(NOTICES, ensure_ascii=False), encoding="utf-8")
    db.init(path)
    assert db.load(str(src), path) == 2
    assert db.load(str(src), path) == 0
    conn = db.connect(path)
    row = conn.execute("SELECT * FROM notice WHERE key = 'hq:1'").fetchone()
    assert row["body_hash"] == hashlib.sha1("A\n본문".encode()).hexdigest()
    assert json.loads(row["attachments"]) == [{"name": "a.pdf", "url": "https://x/a.pdf"}]
    assert conn.execute("SELECT count(*) FROM notice").fetchone()[0] == 2
    conn.close()


@pytest.mark.skipif(not os.path.exists("data/notices/_all.json"), reason="no crawl data")
def test_load_real_crawl(tmp_path):
    path = str(tmp_path / "t.db")
    db.init(path)
    db.load("data/notices/_all.json", path)
    db.load("data/notices/_all.json", path)
    conn = db.connect(path)
    assert conn.execute("SELECT count(*) FROM notice").fetchone()[0] == 939
    conn.close()
