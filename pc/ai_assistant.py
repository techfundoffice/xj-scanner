"""AI mechanic assistant for the 2012 Toyota FJ Cruiser ("Ask" tab and --ask).

Uses any OpenAI-compatible /chat/completions endpoint (OpenAI, xAI/Grok, or a
custom server) through urllib, so no SDK is required.  Answers are grounded in
the local manuals index (manuals_index) and cite sources as
[title p.N](url#page=N).

API keys: environment variables OPENAI_API_KEY / XAI_API_KEY win; otherwise the
OS keyring via the optional 'keyring' package; otherwise
~/.config/xj-scanner/ai.json written with mode 600 and only if the user ticks
"Save key".  Keys are never logged or printed.
"""

from __future__ import annotations

import json
import os
import re
import stat
import sys
import urllib.error
import urllib.request
from pathlib import Path

import manuals
import manuals_index

PROVIDERS = {
    "openai": {"label": "OpenAI", "base_url": "https://api.openai.com/v1", "model": "gpt-4o-mini", "env": "OPENAI_API_KEY"},
    "xai": {"label": "xAI / Grok", "base_url": "https://api.x.ai/v1", "model": "grok-4", "env": "XAI_API_KEY"},
    "custom": {"label": "Custom OpenAI-compatible", "base_url": "", "model": "", "env": ""},
}
PROVIDER_LABELS = {v["label"]: k for k, v in PROVIDERS.items()}
KEYRING_SERVICE = "xj-scanner-ai"

SYSTEM_PROMPT = """You are a mechanic's assistant for the 2012 Toyota FJ Cruiser (4.0L 1GR-FE V6, A750F 5-speed automatic).
Use the manual excerpts and vehicle data provided in the context. Cite the sources you rely on as
markdown links in the form [title p.N](url#page=N), using exactly the title, page and link given in the excerpts.
If a specification is not in the provided excerpts or data, say "verify in FSM" (factory service manual) instead of guessing.
Be concise and practical: likely causes, checks in order, and safety notes.
Never suggest writing, coding, clearing adaptations or bypassing the security gateway on a TRX; on a TRX only read-only checks are appropriate.
If no manual excerpts are available, say so and answer from general knowledge, marked as such."""

VEHICLE_NAMES = {"fj": "2012 Toyota FJ Cruiser (1GR-FE, A750F)", "trx": "2023 Ram 1500 TRX", "xj": "1991-95 Jeep Cherokee XJ"}


class AIError(Exception):
    pass


# -- settings & keys ----------------------------------------------------------

def config_dir() -> Path:
    override = os.environ.get("XJ_CONFIG_DIR")
    if override:
        return Path(override)
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "xj-scanner"


def settings_path() -> Path:
    return config_dir() / "ai.json"


def load_settings() -> dict:
    p = settings_path()
    data = {}
    if p.is_file():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            data = {}
    provider = data.get("provider", "openai")
    if provider not in PROVIDERS:
        provider = "openai"
    return {
        "provider": provider,
        "base_url": data.get("base_url") or PROVIDERS[provider]["base_url"],
        "model": data.get("model") or PROVIDERS[provider]["model"],
        "save_key": bool(data.get("save_key", False)),
        "_keys": data.get("keys", {}) if isinstance(data.get("keys", {}), dict) else {},
    }


def _write_settings(data: dict) -> None:
    p = settings_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(p), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=1)
    try:
        os.chmod(p, 0o600)
    except OSError:
        pass


def _keyring():
    if os.environ.get("XJ_NO_KEYRING"):
        return None
    try:
        import keyring
        kr = keyring.get_keyring()
        if "fail" in type(kr).__module__ or "null" in type(kr).__name__.lower():
            return None
        return keyring
    except Exception:
        return None


def key_storage_name() -> str:
    return "OS keyring" if _keyring() else str(settings_path())


def save_settings(provider: str, base_url: str, model: str, api_key: str = "", save_key: bool = False) -> str:
    """Persist provider settings and, if save_key, the key. Returns where the key went (never the key)."""
    cur = load_settings()
    keys = dict(cur["_keys"])
    where = "not saved"
    kr = _keyring()
    if save_key and api_key:
        if kr:
            try:
                kr.set_password(KEYRING_SERVICE, provider, api_key)
                keys.pop(provider, None)
                where = "OS keyring"
            except Exception:
                keys[provider] = api_key
                where = str(settings_path())
        else:
            keys[provider] = api_key
            where = str(settings_path())
    elif not save_key:
        keys.pop(provider, None)
        if kr:
            try:
                kr.delete_password(KEYRING_SERVICE, provider)
            except Exception:
                pass
        where = "not saved"
    _write_settings({"provider": provider, "base_url": base_url, "model": model,
                     "save_key": bool(save_key), "keys": keys})
    return where


def get_api_key(provider: str, typed: str = "") -> tuple:
    """Return (key, source). typed (from the GUI entry) wins, then env, then keyring, then ai.json."""
    if typed:
        return typed, "entered"
    env = PROVIDERS.get(provider, {}).get("env")
    if env and os.environ.get(env):
        return os.environ[env], env
    kr = _keyring()
    if kr:
        try:
            k = kr.get_password(KEYRING_SERVICE, provider)
            if k:
                return k, "OS keyring"
        except Exception:
            pass
    k = load_settings()["_keys"].get(provider, "")
    if k:
        return k, str(settings_path())
    return "", "none"


def redact(text: str, key: str) -> str:
    if key and len(key) >= 6:
        text = text.replace(key, "***")
    return re.sub(r"(Bearer\s+)[A-Za-z0-9._\-]+", r"\1***", text)


# -- HTTP ---------------------------------------------------------------------

def _endpoint(base_url: str) -> str:
    base = (base_url or "").strip().rstrip("/")
    if not base:
        raise AIError("No base URL set. Pick a provider or enter a base URL.")
    if base.endswith("/chat/completions"):
        return base
    return base + "/chat/completions"


def _http_error(exc: urllib.error.HTTPError, key: str) -> AIError:
    try:
        body = exc.read().decode("utf-8", "replace")[:400]
    except Exception:
        body = ""
    if exc.code in (401, 403):
        msg = f"The API rejected the key (HTTP {exc.code}). Check the API key and provider."
    elif exc.code == 404:
        msg = "Endpoint or model not found (HTTP 404). Check the base URL and model name."
    elif exc.code == 429:
        msg = "Rate limited or out of credit (HTTP 429). Try again later or check the account's billing."
    else:
        msg = f"The AI service returned HTTP {exc.code}."
    return AIError(redact(msg + (f" {body}" if body and exc.code not in (401, 403) else ""), key))


def chat_completion(messages: list, base_url: str, model: str, api_key: str, timeout: float = 90.0,
                    stream: bool = False, on_delta=None) -> str:
    if not model:
        raise AIError("No model set.")
    payload = {"model": model, "messages": messages, "stream": bool(stream)}
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(_endpoint(base_url), data=json.dumps(payload).encode("utf-8"),
                                 headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if stream:
                parts = []
                for raw in resp:
                    line = raw.decode("utf-8", "replace").strip()
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    try:
                        obj = json.loads(data)
                    except ValueError:
                        continue
                    delta = ((obj.get("choices") or [{}])[0].get("delta") or {}).get("content")
                    if delta:
                        parts.append(delta)
                        if on_delta:
                            on_delta(delta)
                return "".join(parts)
            obj = json.loads(resp.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        raise _http_error(exc, api_key) from None
    except urllib.error.URLError as exc:
        raise AIError(redact(f"Could not reach the AI service: {exc.reason}", api_key)) from None
    except TimeoutError:
        raise AIError("The AI service timed out.") from None
    except ValueError:
        raise AIError("The AI service returned a response that is not JSON.") from None
    try:
        return obj["choices"][0]["message"].get("content") or ""
    except (KeyError, IndexError, TypeError):
        raise AIError("Unexpected response format from the AI service.") from None


def test_connection(base_url: str, model: str, api_key: str, timeout: float = 30.0) -> str:
    chat_completion([{"role": "user", "content": "Reply with OK."}], base_url, model, api_key, timeout=timeout)
    return f"Connection OK ({model})."


# -- retrieval & context ------------------------------------------------------

def retrieve(question: str, limit: int = 6) -> tuple:
    """Return (chunks, note). note explains when the index is missing."""
    try:
        return manuals_index.search(question, limit=limit), ""
    except manuals_index.IndexError_ as exc:
        return [], str(exc)


def format_context(question: str, chunks: list, snapshot: dict | None = None, index_note: str = "") -> str:
    parts = []
    snap = snapshot or {}
    veh = snap.get("vehicle", "fj")
    parts.append(f"Current vehicle: {VEHICLE_NAMES.get(veh, veh)}")
    if snap.get("connected"):
        parts.append("Scanner session: connected" + (" (DEMO simulation)" if snap.get("demo") else ""))
        live = snap.get("live") or []
        if live:
            parts.append("Live data snapshot:\n" + "\n".join(f"- {n}: {v} {u}".rstrip() for n, v, u in live))
        for key, label in (("stored", "Stored DTCs"), ("pending", "Pending DTCs"), ("permanent", "Permanent DTCs")):
            if key in snap:
                parts.append(f"{label}: " + (", ".join(snap[key]) if snap[key] else "none"))
        ff = snap.get("freeze_frame")
        if ff:
            parts.append("Freeze frame: " + ff)
    else:
        parts.append("Scanner session: not connected (no live data).")
    if chunks:
        parts.append("Manual excerpts:")
        for i, c in enumerate(chunks, start=1):
            text = c["text"] if len(c["text"]) <= 1800 else c["text"][:1800] + "..."
            parts.append(f"[{i}] title: {c['title']} | page: {c['page']} | link: {c['page_url']}\n{text}")
    else:
        parts.append("Manual excerpts: none available." + (f" ({index_note})" if index_note else ""))
    parts.append(f"Question: {question}")
    return "\n\n".join(parts)


def ask(question: str, history: list | None = None, snapshot: dict | None = None, provider: str = "",
        base_url: str = "", model: str = "", api_key: str = "", stream: bool = False, on_delta=None,
        limit: int = 6) -> dict:
    settings = load_settings()
    provider = provider or settings["provider"]
    base_url = base_url or settings["base_url"]
    model = model or settings["model"]
    key, key_source = (api_key, "entered") if api_key else get_api_key(provider)
    if not key and provider != "custom":
        env = PROVIDERS.get(provider, {}).get("env", "")
        raise AIError(f"No API key for {PROVIDERS.get(provider, {}).get('label', provider)}. "
                      f"Enter one in the Ask tab or set {env}.")
    chunks, note = retrieve(question, limit=limit)
    messages = [{"role": "system", "content": SYSTEM_PROMPT}]
    for h in (history or [])[-8:]:
        messages.append({"role": h["role"], "content": h["content"]})
    messages.append({"role": "user", "content": format_context(question, chunks, snapshot, note)})
    answer = chat_completion(messages, base_url, model, key, stream=stream, on_delta=on_delta)
    return {"question": question, "answer": answer, "provider": provider, "model": model,
            "sources": [{"title": c["title"], "page": c["page"], "page_url": c["page_url"], "doc_id": c["doc_id"]}
                        for c in chunks],
            "index_note": note, "key_source": key_source}


LINK_RE = re.compile(r"\[([^\]]+)\]\(([^)\s]+)\)")


def split_links(text: str) -> list:
    """Split markdown into [(text, url_or_None)] for rendering clickable citations."""
    out, pos = [], 0
    for m in LINK_RE.finditer(text or ""):
        if m.start() > pos:
            out.append((text[pos:m.start()], None))
        out.append((m.group(1), m.group(2)))
        pos = m.end()
    if pos < len(text or ""):
        out.append((text[pos:], None))
    return out



def snapshot_from_link(link, vehicle: str, demo: bool = False) -> dict:
    """Read live PIDs, DTCs and freeze frame from an open scanner link (used by --ask --cli)."""
    snap = {"vehicle": vehicle, "connected": True, "demo": bool(demo)}
    try:
        from pro_obd import read_all_dtcs, read_freeze_frame, read_live_snapshot
    except Exception:
        return snap
    try:
        snap["live"] = [(r["name"], r["value"], r.get("unit", "")) for r in read_live_snapshot(link, vehicle)]
    except Exception:
        pass
    try:
        dtcs = read_all_dtcs(link, vehicle)
        for key in ("stored", "pending", "permanent"):
            snap[key] = [f"{d['code']} {d.get('description', '')}".strip() for d in dtcs.get(key, [])]
    except Exception:
        pass
    try:
        ff = read_freeze_frame(link, vehicle)
        snap["freeze_frame"] = describe_freeze_frame(ff)
    except Exception:
        pass
    return snap


def describe_freeze_frame(ff) -> str:
    if not ff or not isinstance(ff, dict):
        return ""
    if not ff.get("supported") or not ff.get("dtc"):
        return ff.get("note") or "No freeze frame stored."
    vals = ", ".join(f"{r['name']} {_fmt(r['value'])} {r.get('unit', '')}".rstrip() for r in ff.get("readings", []))
    return f"trigger {ff['dtc']} {ff.get('dtc_description', '')}".strip() + (f"; {vals}" if vals else "")


def _fmt(v):
    if isinstance(v, float):
        return f"{v:.1f}"
    return str(v)


def run_ask_cli(question: str, vehicle: str = "fj", port: str = "", adapter: str = "auto", as_json: bool = False,
               open_link=None, out=print) -> int:
    snapshot = {"vehicle": vehicle, "connected": False}
    link = None
    try:
        if port and open_link:
            link = open_link(port)
            snapshot = snapshot_from_link(link, vehicle, demo=port.upper() == "DEMO")
        result = ask(question, snapshot=snapshot)
    except AIError as exc:
        if as_json:
            out(json.dumps({"error": str(exc)}))
        else:
            out(f"ERROR: {exc}")
        return 1
    except Exception as exc:
        msg = f"Could not open {port}: {exc}"
        out(json.dumps({"error": msg}) if as_json else f"ERROR: {msg}")
        return 1
    finally:
        if link is not None:
            try:
                link.close()
            except Exception:
                pass
    if as_json:
        out(json.dumps(result, indent=2, ensure_ascii=False))
    else:
        out(result["answer"])
        if result["index_note"]:
            out(f"(Note: {result['index_note']})")
    return 0
