"""Tk panel for the FJ "Manuals & PDFs" Reference section."""

from __future__ import annotations

import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import manuals


class ManualsPanel(ttk.Frame):
    """Grouped list (Owner's Manual / Recalls / TSBs / My Manuals) with Open + Download."""

    def __init__(self, parent, say=None):
        super().__init__(parent)
        self.say = say or (lambda _m: None)
        self.rows = {}  # tree iid -> (doc, page)

        bar = ttk.Frame(self)
        bar.pack(fill="x", pady=(0, 4))
        ttk.Label(bar, text="Search TSBs").pack(side="left")
        self.search_var = tk.StringVar(value="")
        self.search_entry = ttk.Entry(bar, textvariable=self.search_var, width=24)
        self.search_entry.pack(side="left", padx=4)
        ttk.Label(bar, text="Component").pack(side="left", padx=(8, 0))
        self.component_var = tk.StringVar(value="All")
        self.component_box = ttk.Combobox(bar, textvariable=self.component_var, state="readonly", width=26,
                                          values=["All"] + manuals.tsb_components())
        self.component_box.pack(side="left", padx=4)
        ttk.Label(bar, text="Search manual text").pack(side="left", padx=(12, 0))
        self.fts_var = tk.StringVar(value="")
        self.fts_entry = ttk.Entry(bar, textvariable=self.fts_var, width=22)
        self.fts_entry.pack(side="left", padx=4)
        self.fts_entry.bind("<Return>", lambda _e: self.search_text())
        ttk.Button(bar, text="Search", command=self.search_text).pack(side="left")
        ttk.Button(bar, text="Add PDF...", command=self.add_pdf).pack(side="right")
        ttk.Button(bar, text="Open folder", command=self.open_folder).pack(side="right", padx=4)

        body = ttk.Frame(self)
        body.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(body, columns=("info", "status"), show="tree headings", selectmode="browse")
        self.tree.heading("#0", text="Document")
        self.tree.heading("info", text="Details")
        self.tree.heading("status", text="Offline")
        self.tree.column("#0", width=520, stretch=True)
        self.tree.column("info", width=260, stretch=True)
        self.tree.column("status", width=70, anchor="center", stretch=False)
        vs = ttk.Scrollbar(body, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=vs.set)
        vs.pack(side="right", fill="y")
        self.tree.pack(side="left", fill="both", expand=True)
        self.tree.bind("<Double-1>", lambda _e: self.open_selected())
        self.tree.bind("<<TreeviewSelect>>", lambda _e: self.show_details())

        self.detail_var = tk.StringVar(value="Select a document, then Open or Download. Double-click opens it.")
        ttk.Label(self, textvariable=self.detail_var, wraplength=900, justify="left").pack(fill="x", pady=(4, 2))

        btns = ttk.Frame(self)
        btns.pack(fill="x")
        self.open_btn = ttk.Button(btns, text="Open", command=self.open_selected)
        self.open_btn.pack(side="left")
        self.download_btn = ttk.Button(btns, text="Download", command=self.download_selected)
        self.download_btn.pack(side="left", padx=4)
        self.status_var = tk.StringVar(value="")
        ttk.Label(btns, textvariable=self.status_var).pack(side="left", padx=8)

        self.search_var.trace_add("write", lambda *_a: self.refresh())
        self.component_var.trace_add("write", lambda *_a: self.refresh())
        self.refresh()

    # -- content -------------------------------------------------------------

    def _add(self, parent, doc, text, info="", page=None, open_=False):
        status = "local" if doc.get("category") == "mine" else ("cached" if manuals.cached_path(doc) else "")
        iid = self.tree.insert(parent, "end", text=text, values=(info, status), open=open_)
        self.rows[iid] = (doc, page)
        return iid

    def search_text(self):
        """Full-text search over the ingested manuals index (same index as --manuals search)."""
        import manuals_index
        q = self.fts_var.get().strip()
        if not q:
            self.refresh()
            return
        try:
            results = manuals_index.search(q, limit=25)
        except manuals_index.IndexError_ as exc:
            self.status_var.set(str(exc))
            return
        self.tree.delete(*self.tree.get_children())
        self.rows.clear()
        g = self.tree.insert("", "end", text=f"Manual text matches for '{q}' ({len(results)})", open=True)
        for r in results:
            doc = manuals.find_document(r["doc_id"]) or {"id": r["doc_id"], "title": r["title"],
                                                      "url": r["url"], "category": "mine" if str(r["doc_id"]).startswith("mine:") else ""}
            snippet = " ".join(r["text"].split())
            if len(snippet) > 160:
                snippet = snippet[:160] + "..."
            iid = self.tree.insert(g, "end", text=f"{r['title']}  p.{r['page']}", values=(snippet, ""))
            self.rows[iid] = (doc, r["page"])
        self.status_var.set(f"{len(results)} match(es) in the manuals index." if results else "No matches in the manuals index.")

    def refresh(self):
        selected = self.selected_doc_id()
        self.tree.delete(*self.tree.get_children())
        self.rows.clear()
        data = manuals.load_pdf_data("fj") or {}
        query = self.search_var.get()
        comp = self.component_var.get()
        comp = "" if comp in ("", "All") else comp

        oms = manuals.search_documents(data.get("owners_manuals", []), query) if not comp else []
        g = self.tree.insert("", "end", text=f"Owner's Manual ({len(oms)})", open=True)
        for d in oms:
            self._add(g, d, d["title"], d.get("source", ""))
        if not comp:
            for link in data.get("manual_links", []):
                doc = manuals.find_document(link["doc"])
                if doc:
                    self._add(g, doc, "    -> " + link["label"], f"opens page {link['page']}", page=link["page"])

        rec_docs = data.get("recall_documents", [])
        camps = data.get("recall_campaigns", [])
        shown_total = 0
        groups = []
        for camp in camps:
            docs = [d for d in rec_docs if d["campaign"] == camp["campaign"]]
            docs = manuals.search_documents(docs, query) if not comp else []
            if docs or (not query and not comp):
                groups.append((camp, docs))
                shown_total += len(docs)
        g = self.tree.insert("", "end", text=f"Recalls ({shown_total} PDFs)", open=True)
        for camp, docs in groups:
            c = self.tree.insert(g, "end", text=f"{camp['campaign']} ({camp.get('date', '')}) {camp.get('component', '')}",
                                 values=(f"{len(docs)} PDFs", ""), open=bool(query))
            for d in docs:
                self._add(c, d, d["doc_type"], d["url"].rsplit("/", 1)[1])

        tsbs = manuals.search_documents(data.get("tsbs", []), query, comp)
        g = self.tree.insert("", "end", text=f"TSBs ({len(tsbs)} of {len(data.get('tsbs', []))} PDFs)",
                             open=bool(query or comp))
        for d in tsbs:
            comps = ", ".join(sorted({c.split(":")[0].strip() for c in d.get("components", []) or []}))
            self._add(g, d, f"{d['bulletin']}  {d['summary'][:90]}", f"{d['date']}  {comps}")

        mine = manuals.search_documents(manuals.my_manuals(), query) if not comp else []
        g = self.tree.insert("", "end", text=f"My Manuals ({len(mine)})", open=True)
        if not mine:
            self.tree.insert(g, "end", text="No local PDFs yet. Use Add PDF... or copy files into "
                             + str(manuals.manuals_dir()), values=("", ""))
        for d in mine:
            self._add(g, d, d["title"], d["path"])

        if selected:
            for iid, (doc, _p) in self.rows.items():
                if doc["id"] == selected:
                    self.tree.selection_set(iid)
                    break

    def selected(self):
        sel = self.tree.selection()
        if sel and sel[0] in self.rows:
            return self.rows[sel[0]]
        return None

    def selected_doc_id(self):
        s = self.selected()
        return s[0]["id"] if s else None

    def show_details(self):
        s = self.selected()
        if not s:
            return
        doc, page = s
        if doc.get("category") == "mine":
            self.detail_var.set(f"{doc['title']}  |  {doc['path']}")
        else:
            text = doc.get("summary") or doc.get("title", "")
            self.detail_var.set(f"{doc['id']}  |  {text[:400]}  |  {manuals.page_url(doc['url'], page)}")

    # -- actions -------------------------------------------------------------

    def open_selected(self):
        s = self.selected()
        if not s:
            self.status_var.set("Select a document first.")
            return
        doc, page = s
        try:
            target = manuals.open_document(doc, page)
            self.status_var.set(f"Opened {doc['id']}")
            self.say(f"Opened manual {doc['id']}: {target}")
        except Exception as exc:  # viewer problems should not crash the window
            self.status_var.set(f"Could not open: {exc}")

    def download_selected(self):
        s = self.selected()
        if not s:
            self.status_var.set("Select a document first.")
            return
        doc, _page = s
        if doc.get("category") == "mine":
            self.status_var.set("Already a local file.")
            return
        self.status_var.set(f"Downloading {doc['id']}...")
        self.download_btn.state(["disabled"])

        def work():
            try:
                path = manuals.download_document(doc)
                msg = f"Saved {doc['id']} to {path}"
            except manuals.ManualsError as exc:
                msg = str(exc)
            self.after(0, lambda: self._download_done(msg))

        threading.Thread(target=work, daemon=True).start()

    def _download_done(self, msg):
        self.download_btn.state(["!disabled"])
        self.status_var.set(msg)
        self.say(msg)
        self.refresh()

    def add_pdf(self):
        paths = filedialog.askopenfilenames(title="Add PDF to My Manuals",
                                            filetypes=[("PDF files", "*.pdf"), ("All files", "*.*")])
        added = 0
        for p in paths:
            try:
                dest = manuals.add_my_manual(p)
                added += 1
                self.say(f"Added to My Manuals: {dest}")
            except manuals.ManualsError as exc:
                messagebox.showerror("Add PDF", str(exc))
        if added:
            self.status_var.set(f"Added {added} PDF(s) to My Manuals")
            self.refresh()

    def open_folder(self):
        try:
            manuals.open_folder()
        except Exception as exc:
            self.status_var.set(f"Could not open folder: {exc}")
