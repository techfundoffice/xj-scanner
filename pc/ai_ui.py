"""Ask tab: chat with an AI mechanic assistant grounded in the FJ manuals index."""

from __future__ import annotations

import queue
import threading
import tkinter as tk
import webbrowser
from tkinter import ttk

import ai_assistant as ai
import manuals


class AskPanel(ttk.Frame):
    def __init__(self, master, get_snapshot=None, say=None):
        super().__init__(master, padding=6)
        self.get_snapshot = get_snapshot or (lambda: {"vehicle": "fj", "connected": False})
        self.say = say or (lambda _m: None)
        self.history = []
        self.events = queue.Queue()
        self.busy = False
        self._build()
        self.after(80, self._pump)

    # -- layout ---------------------------------------------------------------
    def _build(self):
        s = ai.load_settings()
        settings = ttk.LabelFrame(self, text="AI connection", padding=6)
        settings.pack(fill="x")

        ttk.Label(settings, text="Provider").grid(row=0, column=0, sticky="w")
        self.provider_var = tk.StringVar(value=ai.PROVIDERS[s["provider"]]["label"])
        self.provider_box = ttk.Combobox(settings, textvariable=self.provider_var, state="readonly", width=24,
                                         values=[v["label"] for v in ai.PROVIDERS.values()])
        self.provider_box.grid(row=0, column=1, sticky="w", padx=4)
        self.provider_box.bind("<<ComboboxSelected>>", self._provider_changed)

        ttk.Label(settings, text="Base URL").grid(row=0, column=2, sticky="w", padx=(10, 0))
        self.base_var = tk.StringVar(value=s["base_url"])
        ttk.Entry(settings, textvariable=self.base_var, width=34).grid(row=0, column=3, sticky="we", padx=4)

        ttk.Label(settings, text="Model").grid(row=0, column=4, sticky="w", padx=(10, 0))
        self.model_var = tk.StringVar(value=s["model"])
        ttk.Entry(settings, textvariable=self.model_var, width=18).grid(row=0, column=5, sticky="w", padx=4)

        ttk.Label(settings, text="API key").grid(row=1, column=0, sticky="w", pady=(6, 0))
        self.key_var = tk.StringVar()
        self.key_entry = ttk.Entry(settings, textvariable=self.key_var, width=30, show="*")
        self.key_entry.grid(row=1, column=1, sticky="we", padx=4, pady=(6, 0))
        self.show_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(settings, text="Show", variable=self.show_var, command=self._toggle_show).grid(
            row=1, column=2, sticky="w", padx=(10, 0), pady=(6, 0))
        self.save_var = tk.BooleanVar(value=s["save_key"])
        ttk.Checkbutton(settings, text="Save key", variable=self.save_var).grid(row=1, column=3, sticky="w", padx=4,
                                                                                 pady=(6, 0))
        btns = ttk.Frame(settings)
        btns.grid(row=1, column=4, columnspan=2, sticky="w", pady=(6, 0))
        self.test_btn = ttk.Button(btns, text="Test connection", command=self.test_connection)
        self.test_btn.pack(side="left", padx=2)
        ttk.Button(btns, text="Save settings", command=self.save_settings).pack(side="left", padx=2)
        settings.columnconfigure(3, weight=1)

        self.key_status = tk.StringVar()
        ttk.Label(settings, textvariable=self.key_status, foreground="#555").grid(
            row=2, column=0, columnspan=6, sticky="w", pady=(4, 0))
        self._refresh_key_status()

        # transcript
        body = ttk.Frame(self)
        body.pack(fill="both", expand=True, pady=(6, 4))
        self.transcript = tk.Text(body, wrap="word", state="disabled", padx=10, pady=8,
                                  background="#f7f7f8", relief="flat", font=("Segoe UI", 10))
        sb = ttk.Scrollbar(body, orient="vertical", command=self.transcript.yview)
        self.transcript.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.transcript.pack(side="left", fill="both", expand=True)
        t = self.transcript
        t.tag_configure("user", background="#d7e8ff", lmargin1=220, lmargin2=220, rmargin=10,
                        spacing1=6, spacing3=6)
        t.tag_configure("assistant", background="#ffffff", lmargin1=10, lmargin2=10, rmargin=160,
                        spacing1=6, spacing3=6)
        t.tag_configure("error", background="#fde2e1", foreground="#8a1c13", lmargin1=10, lmargin2=10,
                        rmargin=160, spacing1=6, spacing3=6)
        t.tag_configure("who_user", justify="right", foreground="#3355aa", lmargin1=220, spacing1=8)
        t.tag_configure("who_assistant", foreground="#2e7d32", lmargin1=10, spacing1=8)
        t.tag_configure("link", foreground="#1a5fb4", underline=True)
        t.tag_configure("status", foreground="#777", font=("Segoe UI", 9, "italic"), lmargin1=10)
        self._link_count = 0

        row = ttk.Frame(self)
        row.pack(fill="x")
        self.input = tk.Text(row, height=3, wrap="word", font=("Segoe UI", 10))
        self.input.pack(side="left", fill="x", expand=True)
        self.input.bind("<Return>", self._on_return)
        col = ttk.Frame(row)
        col.pack(side="left", fill="y", padx=(6, 0))
        self.send_btn = ttk.Button(col, text="Send", command=self.send)
        self.send_btn.pack(fill="x")
        ttk.Button(col, text="Clear", command=self.clear).pack(fill="x", pady=(4, 0))
        self.status_var = tk.StringVar(value="Ask about the 2012 FJ Cruiser. Answers cite the manuals index.")
        ttk.Label(self, textvariable=self.status_var, foreground="#555").pack(anchor="w", pady=(3, 0))

        self.add_message("assistant", "Hi! Ask me about the 2012 FJ Cruiser (1GR-FE / A750F). I search the "
                         "ingested manuals and, when the scanner is connected or in DEMO, include live data, "
                         "DTCs and freeze frame. Connect an AI provider above to get started.")

    # -- settings -------------------------------------------------------------
    def provider(self) -> str:
        return ai.PROVIDER_LABELS.get(self.provider_var.get(), "openai")

    def _provider_changed(self, _e=None):
        p = ai.PROVIDERS[self.provider()]
        if p["base_url"]:
            self.base_var.set(p["base_url"])
        if p["model"]:
            self.model_var.set(p["model"])
        self.key_var.set("")
        self._refresh_key_status()

    def _toggle_show(self):
        self.key_entry.configure(show="" if self.show_var.get() else "*")

    def _refresh_key_status(self):
        key, src = ai.get_api_key(self.provider())
        if key:
            self.key_status.set(f"API key available from {src}. Keys are never shown in logs.")
        else:
            env = ai.PROVIDERS[self.provider()]["env"]
            self.key_status.set("No API key saved." + (f" You can also set {env}." if env else "")
                                + f" Storage: {ai.key_storage_name()}")

    def save_settings(self):
        where = ai.save_settings(self.provider(), self.base_var.get().strip(), self.model_var.get().strip(),
                                 self.key_var.get().strip(), self.save_var.get())
        self.status_var.set(f"Settings saved. Key: {where}.")
        self._refresh_key_status()

    def _config(self):
        return dict(provider=self.provider(), base_url=self.base_var.get().strip(),
                    model=self.model_var.get().strip(), api_key=self.key_var.get().strip())

    def test_connection(self):
        if self.busy:
            return
        cfg = self._config()
        key = cfg["api_key"] or ai.get_api_key(cfg["provider"])[0]
        self.test_btn["state"] = "disabled"
        self.status_var.set("Testing connection...")

        def work():
            try:
                msg = ai.test_connection(cfg["base_url"], cfg["model"], key)
                self.events.put(("test", True, msg))
            except ai.AIError as exc:
                self.events.put(("test", False, str(exc)))
            except Exception as exc:
                self.events.put(("test", False, f"Test failed: {exc}"))
        threading.Thread(target=work, daemon=True).start()

    # -- chat -----------------------------------------------------------------
    def _on_return(self, event):
        if event.state & 0x0001:  # Shift+Enter = newline
            return None
        self.send()
        return "break"

    def add_message(self, role, text):
        t = self.transcript
        t.configure(state="normal")
        who = {"user": "You", "assistant": "Assistant", "error": "Error"}[role]
        t.insert("end", who + "\n", "who_user" if role == "user" else "who_assistant")
        tag = role
        for chunk, url in ai.split_links(text):
            if url:
                self._link_count += 1
                ltag = f"lnk{self._link_count}"
                t.tag_configure(ltag)
                t.tag_bind(ltag, "<Button-1>", lambda _e, u=url: self._open(u))
                t.tag_bind(ltag, "<Enter>", lambda _e: t.configure(cursor="hand2"))
                t.tag_bind(ltag, "<Leave>", lambda _e: t.configure(cursor=""))
                t.insert("end", chunk, (tag, "link", ltag))
            else:
                t.insert("end", chunk, (tag,))
        t.insert("end", "\n")
        t.configure(state="disabled")
        t.see("end")

    def _open(self, url):
        try:
            if url.startswith(("http://", "https://", "file://")):
                webbrowser.open(url)
        except Exception as exc:
            self.status_var.set(f"Could not open link: {exc}")

    def send(self):
        if self.busy:
            return
        q = self.input.get("1.0", "end").strip()
        if not q:
            return
        self.input.delete("1.0", "end")
        self.add_message("user", q)
        cfg = self._config()
        snapshot = self.get_snapshot()
        history = list(self.history)
        self.history.append({"role": "user", "content": q})
        self.busy = True
        self.send_btn["state"] = "disabled"
        self.status_var.set("Thinking... (searching manuals and asking the AI)")

        def work():
            try:
                res = ai.ask(q, history=history, snapshot=snapshot, stream=True,
                             on_delta=None, **cfg)
                self.events.put(("answer", res))
            except ai.AIError as exc:
                self.events.put(("error", str(exc)))
            except Exception as exc:
                self.events.put(("error", f"Unexpected error: {type(exc).__name__}: {exc}"))
        threading.Thread(target=work, daemon=True).start()

    def clear(self):
        self.history.clear()
        self.transcript.configure(state="normal")
        self.transcript.delete("1.0", "end")
        self.transcript.configure(state="disabled")
        self.status_var.set("Chat cleared.")

    def _pump(self):
        while True:
            try:
                ev = self.events.get_nowait()
            except queue.Empty:
                break
            if ev[0] == "answer":
                res = ev[1]
                self.add_message("assistant", res["answer"])
                self.history.append({"role": "assistant", "content": res["answer"]})
                n = len(res["sources"])
                self.status_var.set(f"Answered by {res['model']} with {n} manual excerpt(s) in context."
                                    + (f" {res['index_note']}" if res["index_note"] else ""))
                self.busy = False
                self.send_btn["state"] = "normal"
            elif ev[0] == "error":
                self.add_message("error", ev[1])
                self.status_var.set(ev[1])
                self.busy = False
                self.send_btn["state"] = "normal"
            elif ev[0] == "test":
                self.status_var.set(ev[2])
                self.test_btn["state"] = "normal"
        try:
            self.after(80, self._pump)
        except tk.TclError:
            pass

