import json

import pytest
from fastapi.testclient import TestClient

from app import db
from app.main import app


@pytest.fixture
def conn(tmp_path, monkeypatch):
    path = str(tmp_path / "api.db")
    monkeypatch.setenv("DB_PATH", path)
    monkeypatch.setenv("DEMO_TODAY", "2026-03-16")
    db.init(path)
    c = db.connect(path)
    yield c
    c.close()


@pytest.fixture
def client(conn):
    return TestClient(app)


def add_notice(conn, key, posted="2026-03-02"):
    source = key.split(":")[0]
    conn.execute("INSERT INTO notice VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                 (key, source, source, f"https://x/{key}", key, posted, None, "", "[]", "h", "2026-09-16"))
    conn.commit()


def test_config(conn, client):
    add_notice(conn, "hq:1")
    add_notice(conn, "hq:2")
    add_notice(conn, "sw:1")
    conn.execute("INSERT INTO meta VALUES ('suggested_questions', ?)", (json.dumps(["장학금 있어?"]),))
    conn.commit()
    assert client.get("/api/config").json() == {
        "today": "2026-03-16", "sources": 2, "suggested_questions": ["장학금 있어?"]}


def test_config_without_questions(client):
    assert client.get("/api/config").json()["suggested_questions"] == []


def test_index_serves_screen(client):
    r = client.get("/")
    assert r.status_code == 200 and "UniQ" in r.text
