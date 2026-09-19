"""FastAPI app: the student screen and the /api routes (SPEC 7, 8.2)."""
import json
import os
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse

from app import db

STATIC = Path(__file__).resolve().parent.parent / "static"

app = FastAPI()


def today() -> str:
    return os.environ.get("DEMO_TODAY") or "2026-03-16"


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/api/config")
def config():
    conn = db.connect()
    try:
        sources = conn.execute("SELECT count(DISTINCT source_id) FROM notice").fetchone()[0]
        row = conn.execute("SELECT value FROM meta WHERE key = 'suggested_questions'").fetchone()
    finally:
        conn.close()
    return {"today": today(), "sources": sources,
            "suggested_questions": json.loads(row["value"]) if row else []}
