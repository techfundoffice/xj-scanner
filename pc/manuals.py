"""Manuals & PDFs for the 2012 Toyota FJ Cruiser.

Lists the official public PDFs recorded in pc/reference/fj_pdfs.json (Toyota
owner's manuals, NHTSA recall campaign documents and NHTSA TSBs), opens them in
the system browser / PDF viewer, and caches downloads under the user's local
manuals folder.  PDFs the user adds themselves ("My Manuals") live in the same
folder and are never part of the repository.

Local folder (override with XJ_MANUALS_DIR, used by tests):
  Linux/other  ~/.config/xj-scanner/manuals/fj/
  macOS        ~/Library/Application Support/xj-scanner/manuals/fj/
  Windows      %APPDATA%\\xj-scanner\\manuals\\fj\\
Downloads go to <folder>/cache/.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
import urllib.request
import webbrowser
from pathlib import Path

HERE = Path(__file__).resolve().parent
PDFS_FILE = HERE / "reference" / "fj_pdfs.json"
NO_MANUALS_MSG = "Manuals & PDFs are only available for the 2012 Toyota FJ Cruiser (--vehicle fj)."

GROUP_TITLES = {
    "owners_manual": "Owner's Manual",
    "recall": "Recalls",
    "tsb": "TSBs",
    "mine": "My Manuals",
}

_DATA_CACHE: dict = {}


class ManualsError(Exception):
    pass


# -- data ---------------------------------------------------------------------

def load_pdf_data(vehicle_id: str = "fj"):
    """Return the fj_pdfs.json dict for the FJ, or None for other vehicles."""
    if str(vehicle_id).strip().lower() != "fj":
        return None
    if "data" not in _DATA_CACHE:
        if not PDFS_FILE.is_file():
            return None
        with open(PDFS_FILE, "r", encoding="utf-8") as fh:
            _DATA_CACHE["data"] = json.load(fh)
    return _DATA_CACHE["data"]


def official_documents(vehicle_id: str = "fj") -> list:
    data = load_pdf_data(vehicle_id)
    if not data:
        return []
    return list(data.get("owners_manuals", [])) + list(data.get("recall_documents", [])) + list(data.get("tsbs", []))


def section_links(section_key: str, vehicle_id: str = "fj") -> list:
    """Return [{'label', 'doc', 'page', 'url'}] jump links for a Reference section."""
    data = load_pdf_data(vehicle_id)
    if not data:
        return []
    out = []
    for link in data.get("section_links", {}).get(section_key, []):
        doc = find_document(link["doc"], vehicle_id)
        if doc and doc.get("url"):
            out.append({**link, "url": page_url(doc["url"], link.get("page"))})
    return out


def page_url(url: str, page=None) -> str:
    if page:
        return f"{url}#page={int(page)}"
    return url


# -- local folders ------------------------------------------------------------

def manuals_dir() -> Path:
    override = os.environ.get("XJ_MANUALS_DIR")
    if override:
        return Path(override)
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "xj-scanner" / "manuals" / "fj"


def cache_dir() -> Path:
    return manuals_dir() / "cache"


def _safe_name(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", text)


def cached_path(doc: dict):
    """Path of the cached copy of an official document, or None."""
    if doc.get("category") == "mine":
        return None
    p = cache_dir() / f"{_safe_name(doc['id'])}.pdf"
    return p if p.is_file() else None


def my_manuals() -> list:
    """PDFs the user placed in the local manuals folder (not the cache)."""
    folder = manuals_dir()
    if not folder.is_dir():
        return []
    out = []
    for p in sorted(folder.iterdir(), key=lambda q: q.name.lower()):
        if p.is_file() and p.suffix.lower() == ".pdf":
            out.append({
                "id": "mine:" + p.name,
                "title": p.stem,
                "category": "mine",
                "path": str(p),
                "source": "My Manuals (local file)",
            })
    return out


def add_my_manual(src) -> Path:
    """Copy a user PDF into the local manuals folder. Returns the new path."""
    src = Path(src)
    if not src.is_file():
        raise ManualsError(f"File not found: {src}")
    with open(src, "rb") as fh:
        if fh.read(5) != b"%PDF-":
            raise ManualsError(f"Not a PDF file: {src}")
    folder = manuals_dir()
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / src.name
    n = 1
    while dest.exists() and dest.resolve() != src.resolve():
        dest = folder / f"{src.stem} ({n}){src.suffix}"
        n += 1
    if dest.resolve() != src.resolve():
        shutil.copy2(src, dest)
    return dest


# -- lookup / search ----------------------------------------------------------

def all_documents(vehicle_id: str = "fj") -> list:
    return official_documents(vehicle_id) + (my_manuals() if str(vehicle_id).lower() == "fj" else [])


def find_document(doc_id: str, vehicle_id: str = "fj"):
    want = str(doc_id).strip()
    for d in all_documents(vehicle_id):
        if d["id"].lower() == want.lower():
            return d
    # convenience: bare NHTSA TSB id or recall campaign document file stem
    for d in all_documents(vehicle_id):
        if d.get("nhtsa_id") == want or d["id"].lower() == ("tsb-" + want).lower():
            return d
    return None


def search_documents(docs: list, query: str = "", component: str = "") -> list:
    """Filter documents: every word of query must appear; component must match."""
    words = [w for w in re.split(r"\s+", (query or "").strip().lower()) if w]
    comp = (component or "").strip().lower()
    out = []
    for d in docs:
        blob = " ".join(str(v) for v in (
            d.get("id", ""), d.get("title", ""), d.get("bulletin", ""), d.get("date", ""),
            d.get("summary", ""), d.get("campaign", ""), d.get("doc_type", ""),
            " ".join(d.get("components", []) or []), d.get("nhtsa_id", ""),
        )).lower()
        if words and not all(w in blob for w in words):
            continue
        if comp and comp not in " ".join(d.get("components", []) or []).lower():
            continue
        out.append(d)
    return out


def tsb_components(vehicle_id: str = "fj") -> list:
    data = load_pdf_data(vehicle_id)
    comps = set()
    for d in (data or {}).get("tsbs", []):
        for c in d.get("components", []) or []:
            top = c.split(":")[0].strip()
            if top:
                comps.add(top)
    return sorted(comps)


# -- actions ------------------------------------------------------------------

def download_document(doc: dict, timeout: float = 60.0) -> Path:
    """Download an official PDF into the cache. Returns the cached path."""
    if doc.get("category") == "mine":
        return Path(doc["path"])
    url = doc.get("url")
    if not url or not url.lower().startswith("https://"):
        raise ManualsError(f"No downloadable URL for {doc.get('id')}")
    folder = cache_dir()
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / f"{_safe_name(doc['id'])}.pdf"
    tmp = dest.with_suffix(".part")
    req = urllib.request.Request(url, headers={"User-Agent": "xj-scanner manuals"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp, open(tmp, "wb") as fh:
            shutil.copyfileobj(resp, fh)
    except Exception as exc:
        if tmp.exists():
            tmp.unlink()
        raise ManualsError(f"Download failed for {doc.get('id')}: {exc}") from exc
    with open(tmp, "rb") as fh:
        head = fh.read(5)
    if head != b"%PDF-":
        tmp.unlink()
        raise ManualsError(f"Downloaded file for {doc.get('id')} is not a PDF")
    os.replace(tmp, dest)
    return dest


def open_document(doc: dict, page=None, prefer_cache: bool = True) -> str:
    """Open a document in the system browser / PDF viewer. Returns what was opened."""
    if doc.get("category") == "mine":
        target = Path(doc["path"]).resolve().as_uri()
    else:
        cached = cached_path(doc) if prefer_cache else None
        if cached:
            target = cached.resolve().as_uri() + (f"#page={int(page)}" if page else "")
        else:
            target = page_url(doc["url"], page)
    webbrowser.open(target)
    return target


def open_folder() -> str:
    folder = manuals_dir()
    folder.mkdir(parents=True, exist_ok=True)
    uri = folder.resolve().as_uri()
    webbrowser.open(uri)
    return uri


# -- CLI ----------------------------------------------------------------------

def _status(doc: dict) -> str:
    if doc.get("category") == "mine":
        return "local"
    return "cached" if cached_path(doc) else ""


def format_manuals_list(vehicle_id: str = "fj", query: str = "") -> str:
    data = load_pdf_data(vehicle_id)
    if not data:
        return NO_MANUALS_MSG
    lines = [f"Manuals & PDFs: {data.get('vehicle', 'FJ Cruiser')}", ""]
    lines.append(f"Owner's Manual ({len(data.get('owners_manuals', []))})")
    for d in data.get("owners_manuals", []):
        lines.append(f"  {d['id']:22s} {d['title']}  [{_status(d) or 'online'}]")
        lines.append(f"  {'':22s} {d['url']}")
    lines.append("")
    rec = data.get("recall_documents", [])
    lines.append(f"Recalls ({len(rec)} PDFs)")
    for camp in data.get("recall_campaigns", []):
        lines.append(f"  Campaign {camp['campaign']} ({camp.get('date', '')}) {camp.get('component', '')}")
        for d in rec:
            if d["campaign"] == camp["campaign"]:
                lines.append(f"    {d['id']:30s} {d['doc_type']}  [{_status(d) or 'online'}]")
    lines.append("")
    tsbs = search_documents(data.get("tsbs", []), query)
    lines.append(f"TSBs ({len(tsbs)} PDFs" + (f" matching {query!r}" if query else "") + ")")
    for d in tsbs:
        lines.append(f"  {d['id']:16s} {d['date']} {d['bulletin']:18s} {d['summary'][:80]}  [{_status(d) or 'online'}]")
    lines.append("")
    mine = my_manuals()
    lines.append(f"My Manuals ({len(mine)}) in {manuals_dir()}")
    for d in mine:
        lines.append(f"  {d['id']:30s} {d['path']}")
    lines.append("")
    lines.append("Open: --manuals open ID [--page N]    Download: --manuals download ID | --manuals download-all")
    return "\n".join(lines)


def run_manuals_cli(args: list, vehicle_id: str = "fj", page=None, query: str = "", out=print,
                    limit: int = 5, as_json: bool = False) -> int:
    """Implements --manuals. args is the list after --manuals (may be empty)."""
    if str(vehicle_id).lower() != "fj":
        out(NO_MANUALS_MSG)
        return 1
    action = (args[0].lower() if args else "list")
    if action == "list":
        out(format_manuals_list(vehicle_id, query))
        return 0
    if action in ("open", "download"):
        if len(args) < 2:
            out(f"--manuals {action} needs a document ID (see --manuals list)")
            return 2
        doc = find_document(args[1], vehicle_id)
        if not doc:
            out(f"Unknown manual ID {args[1]!r} (see --manuals list)")
            return 2
        try:
            if action == "open":
                out(f"Opening {doc['id']}: {open_document(doc, page)}")
            else:
                out(f"Downloaded {doc['id']} -> {download_document(doc)}")
        except ManualsError as exc:
            out(str(exc))
            return 1
        return 0
    if action == "download-all":
        ok = fail = 0
        for doc in official_documents(vehicle_id):
            if cached_path(doc):
                ok += 1
                continue
            try:
                download_document(doc)
                ok += 1
            except ManualsError as exc:
                fail += 1
                out(str(exc))
        out(f"Downloaded/cached {ok} PDFs into {cache_dir()}" + (f", {fail} failed" if fail else ""))
        return 1 if fail else 0
    if action in ("ingest", "search", "export-jsonl", "index-stats"):
        import manuals_index as mi
        try:
            if action == "ingest":
                which = args[1] if len(args) > 1 else "all"
                res = mi.ingest(which, vehicle_id, log=(lambda m: None) if as_json else out)
                if as_json:
                    out(json.dumps(res, indent=1, ensure_ascii=False))
                else:
                    out(f"Ingested {res['doc_count']} document(s), {res['pages']} pages, {res['chunks']} chunks "
                        f"into {res['index']} (extractor: {res['extractor']})")
                    for g, v in res["by_group"].items():
                        out(f"  {g}: {v['docs']} docs, {v['pages']} pages, {v['chunks']} chunks")
                    if res["errors"]:
                        out(f"  {len(res['errors'])} document(s) failed")
                return 1 if res["errors"] and not res["docs"] else 0
            if action == "search":
                q = " ".join(args[1:]).strip() or query
                if not q:
                    out('--manuals search needs a query, e.g. --manuals search "fuse"')
                    return 2
                res = mi.search(q, limit=limit)
                if as_json:
                    out(json.dumps({"query": q, "results": res}, indent=1, ensure_ascii=False))
                else:
                    out(mi.format_results(res, q))
                return 0
            if action == "export-jsonl":
                if len(args) < 2:
                    out("--manuals export-jsonl needs a PATH")
                    return 2
                n = mi.export_jsonl(args[1])
                out(json.dumps({"path": args[1], "chunks": n}) if as_json else f"Wrote {n} chunks to {args[1]}")
                return 0
            st = mi.stats()
            out(json.dumps(st, indent=1, ensure_ascii=False) if as_json else
                f"Index {st['index']}: {st['docs']} docs, {st['chunks']} chunks")
            return 0
        except mi.IndexError_ as exc:
            out(json.dumps({"error": str(exc)}) if as_json else str(exc))
            return 1
    out(f"Unknown --manuals action {action!r}. Use: list | open ID | download ID | download-all | ingest [ID|all] | search QUERY | export-jsonl PATH")
    return 2
