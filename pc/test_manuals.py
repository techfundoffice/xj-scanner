"""Tests for FJ Manuals & PDFs catalogue, local folder, CLI and the manuals text index."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

PC_DIR = os.path.dirname(os.path.abspath(__file__))
if PC_DIR not in sys.path:
    sys.path.insert(0, PC_DIR)

import manuals
import manuals_index


def make_pdf(path, pages):
    """Write a minimal valid PDF with one text line per page (no external libraries)."""
    objs = []
    n = len(pages)
    kids = " ".join(f"{3 + 2 * i} 0 R" for i in range(n))
    objs.append("<< /Type /Catalog /Pages 2 0 R >>")
    objs.append(f"<< /Type /Pages /Kids [{kids}] /Count {n} >>")
    for i, text in enumerate(pages):
        safe = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        stream = f"BT /F1 12 Tf 72 720 Td ({safe}) Tj ET"
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents {4 + 2 * i} 0 R "
                    f"/Resources << /Font << /F1 << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> >> >> >>")
        objs.append(f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream")
    out = "%PDF-1.4\n"
    offsets = []
    for i, o in enumerate(objs, start=1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n{o}\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n"
    for off in offsets:
        out += f"{off:010d} 00000 n \n"
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n"
    with open(path, "wb") as fh:
        fh.write(out.encode("latin-1"))


def run_cli(*args, env=None):
    e = dict(os.environ)
    e.update(env or {})
    return subprocess.run([sys.executable, os.path.join(PC_DIR, "xj_scan.py"), *args],
                          capture_output=True, text=True, env=e, timeout=120)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="xjman-test-")
        self.old = os.environ.get("XJ_MANUALS_DIR")
        os.environ["XJ_MANUALS_DIR"] = self.tmp

    def tearDown(self):
        if self.old is None:
            os.environ.pop("XJ_MANUALS_DIR", None)
        else:
            os.environ["XJ_MANUALS_DIR"] = self.old
        shutil.rmtree(self.tmp, ignore_errors=True)


class TestCatalogue(unittest.TestCase):
    def setUp(self):
        with open(os.path.join(PC_DIR, "reference", "fj_pdfs.json"), encoding="utf-8") as fh:
            self.data = json.load(fh)

    def test_counts(self):
        self.assertEqual(len(self.data["owners_manuals"]), 3)
        self.assertEqual(len(self.data["recall_documents"]), 40)
        self.assertEqual(len(self.data["tsbs"]), 237)

    def test_urls_are_https_pdfs_and_ids_unique(self):
        docs = self.data["owners_manuals"] + self.data["recall_documents"] + self.data["tsbs"]
        ids = [d["id"] for d in docs]
        self.assertEqual(len(ids), len(set(ids)))
        for d in docs:
            self.assertTrue(d["url"].startswith("https://"), d["id"])
            self.assertTrue(d["url"].lower().endswith(".pdf"), d["id"])

    def test_section_links(self):
        links = {l["doc"]: l for l in manuals.section_links("fuses_relays", "fj")}
        self.assertEqual(links["om-us"]["page"], 415)
        self.assertEqual(manuals.section_links("maintenance_schedule", "fj")[0]["page"], 370)
        self.assertIn("#page=415", manuals.page_url("https://x/y.pdf", 415))

    def test_only_fj(self):
        self.assertIsNone(manuals.load_pdf_data("trx"))


class TestLocal(Base):
    def test_add_my_manual(self):
        outside = tempfile.mkdtemp()
        src = os.path.join(outside, "src.pdf")
        make_pdf(src, ["hello"])
        dest = manuals.add_my_manual(src)
        self.assertTrue(os.path.isfile(dest))
        dest2 = manuals.add_my_manual(src)
        self.assertNotEqual(dest, dest2)
        mine = manuals.my_manuals()
        self.assertEqual(len(mine), 2)
        self.assertTrue(all(m["id"].startswith("mine:") for m in mine))

    def test_reject_non_pdf(self):
        bad = os.path.join(self.tmp, "bad.pdf")
        with open(bad, "w") as fh:
            fh.write("not a pdf")
        with self.assertRaises(Exception):
            manuals.add_my_manual(bad)

    def test_cli_list_and_errors(self):
        env = {"XJ_MANUALS_DIR": self.tmp}
        r = run_cli("--manuals", env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Owner's Manual", r.stdout)
        self.assertIn("My Manuals", r.stdout)
        r = run_cli("--vehicle", "trx", "--manuals", env=env)
        self.assertEqual(r.returncode, 1)
        r = run_cli("--manuals", "open", "no-such-id", env=env)
        self.assertEqual(r.returncode, 2)


@unittest.skipIf(manuals_index.extractor_name() is None, "no PDF text extractor")
class TestIndex(Base):
    def add_mine(self):
        src = os.path.join(self.tmp, "shop-notes.pdf")
        make_pdf(src, ["Spark plug gap and ignition coil inspection notes for the engine.",
                       "Brake fluid reservoir and parking brake adjustment procedure.",
                       "The flux capacitor whirs quietly."])
        return manuals.add_my_manual(src)

    def test_ingest_search_export(self):
        dest = self.add_mine()
        doc_id = "mine:" + os.path.basename(dest)
        res = manuals_index.ingest(doc_id)
        self.assertTrue(os.path.isfile(manuals_index.index_path()))
        hits = manuals_index.search("brake fluid", limit=5)
        self.assertTrue(hits)
        self.assertEqual(hits[0]["doc_id"], doc_id)
        self.assertEqual(hits[0]["page"], 2)
        self.assertTrue(hits[0]["page_url"].endswith("#page=2"))
        out = os.path.join(self.tmp, "chunks.jsonl")
        manuals_index.export_jsonl(out)
        with open(out, encoding="utf-8") as fh:
            rows = [json.loads(l) for l in fh if l.strip()]
        self.assertEqual(len(rows), manuals_index.stats()["chunks"])
        self.assertIn("page", rows[0])
        # re-ingest replaces, not duplicates
        before = manuals_index.stats()["chunks"]
        manuals_index.ingest(doc_id)
        self.assertEqual(manuals_index.stats()["chunks"], before)

    def test_cli_search_json(self):
        dest = self.add_mine()
        env = {"XJ_MANUALS_DIR": self.tmp}
        r = run_cli("--manuals", "ingest", "mine:" + os.path.basename(dest), env=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        r = run_cli("--manuals", "search", "flux", "capacitor", "--json", env=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        data = json.loads(r.stdout)
        self.assertEqual(data["results"][0]["page"], 3)
        r = run_cli("--manuals", "export-jsonl", os.path.join(self.tmp, "e.jsonl"), env=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_search_without_index(self):
        with self.assertRaises(manuals_index.IndexError_):
            manuals_index.search("anything")
        r = run_cli("--manuals", "search", "anything", env={"XJ_MANUALS_DIR": self.tmp})
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("ingest", r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()

