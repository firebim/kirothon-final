"""Collector, scheduler, and notice linking (SPEC 8.7, tier 2). The app never starts it, and the demo
never runs it: the demo's notices were crawled beforehand.

    python -m app.collector --once [--dry-run]
    python -m app.collector --schedule 3600
"""
import asyncio
import json
import logging
import re
import sys
import time
from datetime import date, datetime
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin

import httpx

from app import db, interpret, llm

log = logging.getLogger(__name__)
SITES = json.loads((Path(__file__).resolve().parent / "sites.json").read_text(encoding="utf-8"))
VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
BLOCKS = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "table"}
FILE_NAME = re.compile(r"\.(pdf|hwpx?|docx?|xlsx?|pptx?|zip|jpe?g|png|gif|txt)\s*$", re.I)
DATE = re.compile(r"\s*(\d{4})[.\-/](\d{1,2})[.\-/](\d{1,2})\.?\s*")


def fetch(url: str) -> str:
    r = httpx.get(url, timeout=30, follow_redirects=True)
    r.raise_for_status()
    return r.text


# --- engine A pages (SPEC 8.7: both rules are guesses until a real --once --dry-run) ---

def as_date(text: str) -> str | None:
    """"2026.04.30" (or - / separators, a trailing dot) -> "2026-04-30"; None unless the text is only a date."""
    m = DATE.fullmatch(text)
    if not m:
        return None
    try:
        return date(*map(int, m.groups())).isoformat()
    except ValueError:
        return None


class ListPage(HTMLParser):
    """Text chunks in page order, and every link with the chunks inside it."""

    def __init__(self):
        super().__init__()
        self.chunks, self.links, self.open = [], [], None  # links: {"href", "start" chunk index, "texts"}

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.open = {"href": dict(attrs).get("href") or "", "start": len(self.chunks), "texts": []}
            self.links.append(self.open)

    def handle_endtag(self, tag):
        if tag == "a":
            self.open = None

    def handle_data(self, data):
        if data.strip():
            self.chunks.append(data.strip())
            if self.open is not None:
                self.open["texts"].append(data.strip())


def parse_list(html: str, list_url: str, board: str) -> list[dict]:
    """Rows of an engine A list page: one per `{board}/{id}/view.do` link, first seen first.
    Title is the longest text in the link; the date is the first date-only chunk from the link
    up to the next row link (a table cell after the title, or a span inside the link)."""
    page = ListPage()
    page.feed(html)
    pattern = re.compile(rf"/notice/{re.escape(board)}/(\d+)/view\.do")
    hits = [(link, pattern.search(urljoin(list_url, link["href"]))) for link in page.links]
    hits = [(link, m) for link, m in hits if m]
    rows = {}
    for i, (link, m) in enumerate(hits):
        end = hits[i + 1][0]["start"] if i + 1 < len(hits) else len(page.chunks)
        titles = [t for t in link["texts"] if not DATE.fullmatch(t)]  # a date-shaped chunk is never the title
        row = rows.setdefault(m.group(1), {"id": m.group(1), "url": urljoin(list_url, link["href"]),
                                           "title": "", "posted_date": None})
        if titles and len(max(titles, key=len)) > len(row["title"]):
            row["title"] = max(titles, key=len)
        row["posted_date"] = row["posted_date"] or next(
            (d for d in map(as_date, page.chunks[link["start"]:end]) if d), None)
    return list(rows.values())


class DetailPage(HTMLParser):
    """Text of the first element whose class looks like view_cont, and links whose text is a file name."""

    def __init__(self):
        super().__init__()
        self.body, self.depth, self.done, self.skip = [], 0, False, 0
        self.files, self.link = [], None  # link: [href, texts]

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag in ("script", "style"):
            self.skip += 1
        if tag == "a":
            self.link = [attrs.get("href") or "", []]
        if self.depth:
            if tag not in VOID:
                self.depth += 1
            if tag in BLOCKS:
                self.body.append("\n")
        elif not self.done and tag not in VOID and re.search(r"view[_-]?cont", attrs.get("class") or ""):
            self.depth = 1  # ponytail: an unclosed tag inside keeps capturing to the page end; fix after a real run

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self.skip:
            self.skip -= 1
        if tag == "a" and self.link:
            name = " ".join(self.link[1]).strip()
            if FILE_NAME.search(name) and self.link[0]:
                self.files.append((name, self.link[0]))
            self.link = None
        if self.depth and tag not in VOID:
            self.depth -= 1
            self.done = self.done or self.depth == 0

    def handle_data(self, data):
        if self.link is not None and data.strip():
            self.link[1].append(data.strip())
        if self.depth and not self.skip:
            self.body.append(data)


def parse_detail(html: str, url: str) -> dict:
    """{"body_text", "attachments": [{"name", "url"}]} of an engine A notice page."""
    page = DetailPage()
    page.feed(html)
    body = "\n".join(line.strip() for line in "".join(page.body).splitlines() if line.strip())
    files = {}
    for name, href in page.files:
        files.setdefault(name, urljoin(url, href))
    return {"body_text": body, "attachments": [{"name": n, "url": u} for n, u in files.items()]}


# --- collecting ---

def changes(found: list[dict], known: dict) -> dict:
    """{"new": keys not in known, "changed": keys whose body_hash differs}; found rows have key and body_hash."""
    return {"new": [n["key"] for n in found if n["key"] not in known],
            "changed": [n["key"] for n in found if n["key"] in known and known[n["key"]] != n["body_hash"]]}


def board(site: dict) -> str:
    return re.search(r"/notice/(\d+)/index\.do", site["list_url"]).group(1)


def collect_once(conn) -> dict:
    """First list page of every engine A board, then each listed notice's page (body_hash needs the
    body). Inserts new keys and updates changed ones; returns {"new": [key], "changed": [key]}."""
    found = []
    for site in SITES:
        if site["engine"] != "A":
            log.info("skip %s: no parser for engine %s", site["source_id"], site["engine"])
            continue
        try:
            rows = parse_list(fetch(site["list_url"]), site["list_url"], board(site))
        except httpx.HTTPError as e:
            log.warning("list of %s failed: %s", site["source_id"], e)
            continue
        for row in rows:
            if not (row["title"] and row["posted_date"]):
                log.warning("skip %s row %s: no title or date", site["source_id"], row["id"])
                continue
            try:
                page = parse_detail(fetch(row["url"]), row["url"])
            except httpx.HTTPError as e:
                log.warning("notice %s failed: %s", row["url"], e)
                continue
            found.append({"key": f"{site['source_id']}:{row['id']}", "source_id": site["source_id"],
                          "source_name": site["name"], "url": row["url"], "title": row["title"],
                          "posted_date": row["posted_date"], "body_text": page["body_text"],
                          "attachments": json.dumps(page["attachments"], ensure_ascii=False),
                          "body_hash": db.body_hash(row["title"], page["body_text"])})
    keys = [n["key"] for n in found]
    known = dict(conn.execute(f"SELECT key, body_hash FROM notice WHERE key IN ({','.join('?' * len(keys))})",
                              keys).fetchall()) if keys else {}
    out = changes(found, known)
    now = datetime.now().isoformat(timespec="seconds")
    new, changed = set(out["new"]), set(out["changed"])
    with conn:
        for n in found:
            if n["key"] in new:  # department stays NULL for engine A (SPEC 8.7)
                conn.execute("INSERT INTO notice (key, source_id, source_name, url, title, posted_date, body_text,"
                             " attachments, body_hash, crawled_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                             (n["key"], n["source_id"], n["source_name"], n["url"], n["title"], n["posted_date"],
                              n["body_text"], n["attachments"], n["body_hash"], now))
            elif n["key"] in changed:  # the card stays; rerun app.interpret to refresh it
                conn.execute("UPDATE notice SET title = ?, body_text = ?, attachments = ?, body_hash = ?,"
                             " crawled_at = ? WHERE key = ?",
                             (n["title"], n["body_text"], n["attachments"], n["body_hash"], now, n["key"]))
    return out


# --- linking the same program (SPEC 8.7 공지 연결) ---

def normalize(title: str) -> str:
    """Drop bracketed groups, "학년도", spaces, and symbols; lowercase. "2026학년도 1학기" == "2026-1학기"."""
    t = re.sub(r"\[[^\]]*\]|\([^)]*\)|<[^>]*>|【[^】]*】", "", title).replace("학년도", "")
    return re.sub(r"[\W_]+", "", t).lower()


def bigrams(text: str) -> set:
    return {text[i:i + 2] for i in range(len(text) - 1)}


def similarity(a: str, b: str) -> float:
    """1 for equal normalized titles, else the Jaccard index of their bigrams."""
    a, b = normalize(a), normalize(b)
    if a == b:
        return 1.0
    x, y = bigrams(a), bigrams(b)
    return len(x & y) / len(x | y) if x | y else 0.0


def candidates(me: dict, others: list[dict]) -> list[str]:
    """Up to 5 keys, most similar first: equal normalized title or bigram Jaccard >= 0.6,
    posted within 30 days. Items have key, title (notice.title), posted_date."""
    day = date.fromisoformat(me["posted_date"])
    scored = [(similarity(me["title"], o["title"]), o["key"]) for o in others
              if abs((date.fromisoformat(o["posted_date"]) - day).days) <= 30]
    return [k for s, k in sorted((x for x in scored if x[0] >= 0.6), key=lambda x: (-x[0], x[1]))][:5]


def representative(group: list[dict]) -> str:
    """Shown before hidden, checked before unchecked, then more conditions, then the longer body."""
    return min(group, key=lambda c: (bool(c["hidden"]), c["check_ok"] != 1, -len(json.loads(c["conditions"])),
                                     -c["body_len"], c["key"]))["key"]


LINK_SYSTEM = """새 공지가 아래 후보 중 하나와 같은 프로그램(같은 모집의 연장, 추가 모집, 정정 공지 등)인지 고른다.
JSON 객체 하나만 낸다: {"same": "후보 key"} 또는 {"same": null}. 이름이 비슷해도 다른 프로그램이면 null이다.

후보:
"""


async def link(conn, key: str) -> str | None:
    """Ask the LLM once whether card key belongs with a candidate; if so, rewrite the whole group's
    linked_to to its representative. Returns the representative key, or None when nothing is linked."""
    cards = [dict(r) for r in conn.execute(
        "SELECT c.notice_key AS key, c.linked_to, c.hidden, c.check_ok, c.conditions, n.title, n.posted_date,"
        " length(n.body_text) AS body_len FROM card c JOIN notice n ON n.key = c.notice_key")]
    by = {c["key"]: c for c in cards}
    if key not in by:
        return None
    keys = candidates(by[key], [c for c in cards if c["key"] != key])
    if not keys:
        return None
    lines = "\n".join(f"- {k}: {by[k]['title']} ({by[k]['posted_date']} 게시)" for k in keys)
    out = await llm.chat([{"role": "system", "content": LINK_SYSTEM + lines},
                          {"role": "user", "content": f"새 공지 {key}: {by[key]['title']} ({by[key]['posted_date']} 게시)"}])
    obj = interpret.first_object(out["text"])
    same = obj.get("same") if obj else None
    if not isinstance(same, str) or same not in keys:  # broken JSON, null, or a key outside the candidates
        return None
    head = by[same]["linked_to"] or same
    group = [c for c in cards if c["key"] in (key, head) or c["linked_to"] == head]
    rep = representative(group)
    with conn:
        conn.executemany("UPDATE card SET linked_to = ? WHERE notice_key = ?",
                         [(None if c["key"] == rep else rep, c["key"]) for c in group])
    return rep


# --- running ---

async def cycle(conn) -> dict:
    """One --schedule round: collect, then interpret and link each new key. A failing notice is logged
    and not retried (next round it is no longer new)."""
    found = collect_once(conn)
    for key in found["new"]:
        try:
            result = await interpret.interpret(conn, key)
            if "skipped" not in result:
                await link(conn, key)
        except Exception:
            log.exception("interpreting or linking %s failed", key)
    return found


def dry_run() -> None:
    """List pages only: no notice pages, no DB."""
    for site in SITES:
        if site["engine"] != "A":
            continue
        try:
            rows = parse_list(fetch(site["list_url"]), site["list_url"], board(site))
        except httpx.HTTPError as e:
            print(f"{site['source_id']}: {e}")
            continue
        for r in rows:
            print(f"{site['source_id']}:{r['id']}\t{r['posted_date']}\t{r['title']}")


def main(argv: list[str]) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if argv[:1] == ["--once"] and "--dry-run" in argv:
        dry_run()
        return 0
    every = int(argv[1]) if argv[:1] == ["--schedule"] and len(argv) > 1 and argv[1].isdigit() else None
    if argv[:1] != ["--once"] and not every:
        print("usage: python -m app.collector --once [--dry-run] | --schedule SECONDS", file=sys.stderr)
        return 2
    conn = db.connect()
    try:
        while True:
            try:
                log.info("round: %s", asyncio.run(cycle(conn)))
            except Exception:
                log.exception("collect round failed")
            if not every:
                return 0
            time.sleep(every)
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
