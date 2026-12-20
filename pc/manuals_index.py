"""Full-text index of the FJ manuals for AI agents and the Ask tab.

Downloads PDFs if needed (reusing the manuals cache), extracts text page by
page, splits each page into chunks of roughly 1,000-2,000 characters and stores
them in a local SQLite database with an FTS5 index:

    ~/.config/xj-scanner/manuals/fj/index.sqlite

The database is local only and never part of the repository.

Text extraction uses pypdf or pdfminer.six when installed (optional), otherwise
the pdftotext command from poppler-utils.
"""

from __future__ import annotations

import json
import re
import shutil
import sqlite3
import subprocess
from pathlib import Path

import manuals

CHUNK_TARGET = 1500
CHUNK_MAX = 2000
CHUNK_MIN = 1000

MISSING_EXTRACTOR_MSG = (
    "No PDF text extractor found. Install one with:  pip install pypdf\n"
    "(or: pip install pdfminer.six), or install poppler-utils for the pdftotext command."
)


class IndexError_(Exception):
    pass


def index_path() -> Path:
    return manuals.manuals_dir() / "index.sqlite"


# -- text extraction ----------------------------------------------------------

def extractor_name():
    try:
        import pypdf  # noqa: F401
        return "pypdf"
    except Exception:
        pass
    try:
        import pdfminer  # noqa: F401
        return "pdfminer"
    except Exception:
        pass
    if shutil.which("pdftotext"):
        return "pdftotext"
    return None


def extract_pages(path) -> list:
    """Return a list of page texts (index 0 = page 1)."""
    name = extractor_name()
    path = str(path)
    if name == "pypdf":
        import pypdf
        reader = pypdf.PdfReader(path)
        return [(p.extract_text() or "") for p in reader.pages]
    if name == "pdfminer":
        from pdfminer.high_level import extract_text
        text = extract_text(path) or ""
        pages = text.split("\f")
        if pages and not pages[-1].strip():
            pages.pop()
        return pages
    if name == "pdftotext":
        res = subprocess.run(["pdftotext", "-layout", path, "-"], capture_output=True, timeout=300)
        if res.returncode != 0:
            raise IndexError_(f"pdftotext failed on {path}: {res.stderr.decode('utf-8', 'replace').strip()}")
        pages = res.stdout.decode("utf-8", "replace").split("\f")
        if pages and not pages[-1].strip():
            pages.pop()
        return pages
    raise IndexError_(MISSING_EXTRACTOR_MSG)


def _clean(text: str) -> str:
    text = text.replace("\u00a0", " ")
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in text.splitlines()]
    out, blank = [], False
    for ln in lines:
        if not ln:
            if not blank and out:
                out.append("")
            blank = True
        else:
            out.append(ln)
            blank = False
    return "\n".join(out).strip()


def chunk_text(text: str, target: int = CHUNK_TARGET, max_len: int = CHUNK_MAX) -> list:
    """Split text into chunks of about target chars (at most max_len), on paragraph/line/sentence breaks."""
    text = _clean(text)
    if not text:
        return []
    units = []
    for para in re.split(r"\n\s*\n", text):
        para = para.strip()
        if not para:
            continue
        if len(para) <= max_len:
            units.append(para)
            continue
        for line in para.split("\n"):
            line = line.strip()
            if len(line) <= max_len:
                units.append(line)
                continue
            for sent in re.split(r"(?<=[.;:!?])\s+", line):
                while len(sent) > max_len:
                    cut = sent.rfind(" ", 0, max_len)
                    cut = cut if cut > max_len // 2 else max_len
                    units.append(sent[:cut].strip())
                    sent = sent[cut:].strip()
                if sent:
                    units.append(sent)
    chunks, cur = [], ""
    for u in units:
        if not cur:
            cur = u
        elif len(cur) + 1 + len(u) <= max_len and (len(cur) < target or len(cur) < CHUNK_MIN):
            cur = cur + "\n" + u
        else:
            chunks.append(cur)
            cur = u
    if cur:
        chunks.append(cur)
    if len(chunks) >= 2 and len(chunks[-1]) < 200 and len(chunks[-2]) + 1 + len(chunks[-1]) <= max_len:
        chunks[-2] = chunks[-2] + "\n" + chunks[-1]
        chunks.pop()
    return chunks


# -- database -----------------------------------------------------------------

SCHEMA = """
CREATE TABLE IF NOT EXISTS docs (
    doc_id TEXT PRIMARY KEY,
    title TEXT, grp TEXT, url TEXT, path TEXT,
    pages INTEGER, chunks INTEGER, extractor TEXT, ingested_at TEXT
);
CREATE TABLE IF NOT EXISTS chunks (
    id INTEGER PRIMARY KEY,
    doc_id TEXT, title TEXT, grp TEXT, page INTEGER, chunk_no INTEGER,
    url TEXT, page_url TEXT, text TEXT
);
CREATE INDEX IF NOT EXISTS chunks_doc ON chunks(doc_id);
"""


def _connect(create=True):
    p = index_path()
    if not create and not p.is_file():
        return None
    p.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(p))
    try:
        con.executescript(SCHEMA)
        con.execute("CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(text, title, content='chunks', content_rowid='id')")
    except sqlite3.OperationalError as exc:
        con.close()
        raise IndexError_(f"This SQLite build has no FTS5 full-text search ({exc}).") from exc
    return con


def index_exists() -> bool:
    p = index_path()
    if not p.is_file():
        return False
    try:
        con = sqlite3.connect(str(p))
        n = con.execute("SELECT count(*) FROM chunks").fetchone()[0]
        con.close()
        return n > 0
    except sqlite3.Error:
        return False


def _group_name(doc: dict) -> str:
    return manuals.GROUP_TITLES.get(doc.get("category"), doc.get("category", ""))


def _local_pdf(doc: dict):
    if doc.get("category") == "mine":
        return Path(doc["path"])
    cached = manuals.cached_path(doc)
    if cached:
        return cached
    return manuals.download_document(doc)


def ingest_document(con, doc: dict) -> dict:
    import datetime
    pdf = _local_pdf(doc)
    pages = extract_pages(pdf)
    doc_id = doc["id"]
    title = doc.get("title") or doc_id
    grp = _group_name(doc)
    url = doc.get("url") or Path(doc["path"]).resolve().as_uri()
    old = con.execute("SELECT id, text, title FROM chunks WHERE doc_id=?", (doc_id,)).fetchall()
    for cid, text, t in old:
        con.execute("INSERT INTO chunks_fts(chunks_fts, rowid, text, title) VALUES('delete', ?, ?, ?)", (cid, text, t))
    con.execute("DELETE FROM chunks WHERE doc_id=?", (doc_id,))
    n = 0
    for pno, ptext in enumerate(pages, start=1):
        for cno, ch in enumerate(chunk_text(ptext), start=1):
            page_url = f"{url}#page={pno}"
            cur = con.execute(
                "INSERT INTO chunks(doc_id, title, grp, page, chunk_no, url, page_url, text) VALUES (?,?,?,?,?,?,?,?)",
                (doc_id, title, grp, pno, cno, url, page_url, ch))
            con.execute("INSERT INTO chunks_fts(rowid, text, title) VALUES (?,?,?)", (cur.lastrowid, ch, title))
            n += 1
    con.execute(
        "INSERT OR REPLACE INTO docs(doc_id, title, grp, url, path, pages, chunks, extractor, ingested_at) VALUES (?,?,?,?,?,?,?,?,?)",
        (doc_id, title, grp, url, str(pdf), len(pages), n, extractor_name(), datetime.datetime.now().isoformat(timespec="seconds")))
    return {"doc_id": doc_id, "title": title, "group": grp, "pages": len(pages), "chunks": n}


def ingest(which: str = "all", vehicle_id: str = "fj", log=print) -> dict:
    if str(vehicle_id).lower() != "fj":
        raise IndexError_(manuals.NO_MANUALS_MSG)
    if extractor_name() is None:
        raise IndexError_(MISSING_EXTRACTOR_MSG)
    which = (which or "all").strip()
    if which.lower() == "all":
        docs = manuals.all_documents("fj")
    else:
        d = manuals.find_document(which, "fj")
        if not d:
            raise IndexError_(f"Unknown manual ID {which!r} (see --manuals list)")
        docs = [d]
    con = _connect()
    results, errors = [], []
    try:
        for d in docs:
            try:
                r = ingest_document(con, d)
                con.commit()
                results.append(r)
            except Exception as exc:
                con.rollback()
                errors.append({"doc_id": d["id"], "error": str(exc)})
                log(f"  ! {d['id']}: {exc}")
    finally:
        con.close()
    groups = {}
    for r in results:
        g = groups.setdefault(r["group"], {"docs": 0, "pages": 0, "chunks": 0})
        g["docs"] += 1
        g["pages"] += r["pages"]
        g["chunks"] += r["chunks"]
    return {"index": str(index_path()), "extractor": extractor_name(), "docs": results,
            "errors": errors, "doc_count": len(results), "by_group": groups,
            "pages": sum(r["pages"] for r in results), "chunks": sum(r["chunks"] for r in results)}


# -- search -------------------------------------------------------------------

def _fts_query(q: str) -> str:
    terms = [t for t in re.findall(r"[\w\-]+", q or "") if t.strip("-")]
    return " OR ".join('"' + t.replace('"', '') + '"' for t in terms)


STOPWORDS = set("a an the and or of to in on for is are was were be do does how what which where when why "
                "my me i it its this that with from at by can should would could you your".split())


def search(query: str, limit: int = 5, group: str = "") -> list:
    """Ranked chunks: [{'doc_id','title','group','page','url','page_url','text','score'}]."""
    con = _connect(create=False)
    if con is None:
        raise IndexError_("No manuals index yet. Run:  xj_scan.py --manuals ingest all")
    try:
        words = [w for w in re.findall(r"[\w\-]+", query or "") if w.strip("-")]
        kept = [w for w in words if w.lower() not in STOPWORDS] or words
        fq = _fts_query(" ".join(kept))
        if not fq:
            return []
        sql = ("SELECT c.doc_id, c.title, c.grp, c.page, c.url, c.page_url, c.text, bm25(chunks_fts) AS score "
               "FROM chunks_fts JOIN chunks c ON c.id = chunks_fts.rowid WHERE chunks_fts MATCH ? ")
        params = [fq]
        if group:
            sql += "AND c.grp = ? "
            params.append(group)
        sql += "ORDER BY score LIMIT ?"
        params.append(int(limit))
        rows = con.execute(sql, params).fetchall()
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc):
            raise IndexError_("No manuals index yet. Run:  xj_scan.py --manuals ingest all") from exc
        raise
    finally:
        con.close()
    return [{"doc_id": r[0], "title": r[1], "group": r[2], "page": r[3], "url": r[4], "page_url": r[5],
             "text": r[6], "score": round(-r[7], 4)} for r in rows]


def stats() -> dict:
    con = _connect(create=False)
    if con is None:
        return {"docs": 0, "chunks": 0, "index": str(index_path())}
    try:
        docs = con.execute("SELECT doc_id, title, grp, pages, chunks FROM docs ORDER BY grp, title").fetchall()
        chunks = con.execute("SELECT count(*) FROM chunks").fetchone()[0]
    except sqlite3.Error:
        return {"docs": 0, "chunks": 0, "index": str(index_path())}
    finally:
        con.close()
    groups = {}
    for d in docs:
        g = groups.setdefault(d[2], {"docs": 0, "chunks": 0})
        g["docs"] += 1
        g["chunks"] += d[4] or 0
    return {"index": str(index_path()), "docs": len(docs), "chunks": chunks, "by_group": groups,
            "documents": [{"doc_id": d[0], "title": d[1], "group": d[2], "pages": d[3], "chunks": d[4]} for d in docs]}


def export_jsonl(path) -> int:
    con = _connect(create=False)
    if con is None:
        raise IndexError_("No manuals index yet. Run:  xj_scan.py --manuals ingest all")
    n = 0
    try:
        with open(path, "w", encoding="utf-8") as fh:
            for r in con.execute("SELECT id, doc_id, title, grp, page, chunk_no, url, page_url, text FROM chunks ORDER BY doc_id, page, chunk_no"):
                fh.write(json.dumps({"id": r[0], "doc_id": r[1], "title": r[2], "group": r[3], "page": r[4],
                                     "chunk": r[5], "url": r[6], "page_url": r[7], "text": r[8]}, ensure_ascii=False) + "\n")
                n += 1
    finally:
        con.close()
    return n


def format_results(results: list, query: str) -> str:
    if not results:
        return f"No matches for {query!r}."
    lines = []
    for i, r in enumerate(results, start=1):
        snippet = re.sub(r"\s+", " ", r["text"])
        if len(snippet) > 300:
            snippet = snippet[:300] + "..."
        lines.append(f"{i}. {r['title']} p.{r['page']}  [{r['group']}]  score {r['score']}")
        lines.append(f"   {r['page_url']}")
        lines.append(f"   {snippet}")
    return "\n".join(lines)

