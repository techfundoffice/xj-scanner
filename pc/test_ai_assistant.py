"""Tests for the AI assistant (Ask tab / --ask). Uses a local mock HTTP server; no real keys or network."""

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PC_DIR = os.path.dirname(os.path.abspath(__file__))
if PC_DIR not in sys.path:
    sys.path.insert(0, PC_DIR)

import ai_assistant as ai
import manuals
import manuals_index
from test_manuals import make_pdf

FAKE_KEY = "test-key-not-real-123"


class MockHandler(BaseHTTPRequestHandler):
    requests = []
    status = 200
    stream = False

    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        MockHandler.requests.append({"path": self.path, "auth": self.headers.get("Authorization"), "body": body})
        if MockHandler.status != 200:
            self.send_response(MockHandler.status)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"error": {"message": "bad"}}).encode())
            return
        answer = ("Check the fuse box. See [Shop Notes p.1](file:///notes.pdf#page=1). "
                  "Torque: verify in FSM.")
        self.send_response(200)
        if body.get("stream"):
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for part in (answer[:20], answer[20:]):
                self.wfile.write(("data: " + json.dumps({"choices": [{"delta": {"content": part}}]}) + "\n\n").encode())
            self.wfile.write(b"data: [DONE]\n\n")
        else:
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"choices": [{"message": {"role": "assistant", "content": answer}}]}).encode())


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), MockHandler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}/v1"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="xjai-test-")
        self.saved = {k: os.environ.get(k) for k in
                      ("XJ_CONFIG_DIR", "XJ_MANUALS_DIR", "XJ_NO_KEYRING", "OPENAI_API_KEY", "XAI_API_KEY")}
        os.environ["XJ_CONFIG_DIR"] = os.path.join(self.tmp, "cfg")
        os.environ["XJ_MANUALS_DIR"] = os.path.join(self.tmp, "man")
        os.environ["XJ_NO_KEYRING"] = "1"
        os.environ.pop("OPENAI_API_KEY", None)
        os.environ.pop("XAI_API_KEY", None)
        MockHandler.requests = []
        MockHandler.status = 200
        os.makedirs(os.environ["XJ_MANUALS_DIR"], exist_ok=True)

    def tearDown(self):
        for k, v in self.saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.tmp, ignore_errors=True)

    def ingest_notes(self):
        if manuals_index.extractor_name() is None:
            self.skipTest("no PDF text extractor")
        src = os.path.join(self.tmp, "shop-notes.pdf")
        make_pdf(src, ["Fuse box: the dome lamp fuse is 10 A. Check the fuse box lid for ratings."])
        dest = manuals.add_my_manual(src)
        manuals_index.ingest("mine:" + os.path.basename(dest))


class TestKeys(Base):
    def test_save_file_mode_600_and_not_saved_when_unchecked(self):
        where = ai.save_settings("openai", self.base, "m", FAKE_KEY, save_key=True)
        self.assertEqual(where, str(ai.settings_path()))
        mode = stat.S_IMODE(os.stat(ai.settings_path()).st_mode)
        self.assertEqual(mode, 0o600)
        self.assertEqual(ai.get_api_key("openai"), (FAKE_KEY, str(ai.settings_path())))
        ai.save_settings("openai", self.base, "m", FAKE_KEY, save_key=False)
        self.assertEqual(ai.get_api_key("openai")[0], "")
        self.assertNotIn(FAKE_KEY, ai.settings_path().read_text())

    def test_env_var(self):
        os.environ["XAI_API_KEY"] = "env-key-abcdef"
        self.assertEqual(ai.get_api_key("xai"), ("env-key-abcdef", "XAI_API_KEY"))
        self.assertEqual(ai.get_api_key("xai", typed="typed-key")[0], "typed-key")

    def test_defaults(self):
        self.assertEqual(ai.PROVIDERS["openai"]["base_url"], "https://api.openai.com/v1")
        self.assertEqual(ai.PROVIDERS["xai"]["base_url"], "https://api.x.ai/v1")
        self.assertEqual(ai.load_settings()["provider"], "openai")

    def test_redact(self):
        self.assertNotIn(FAKE_KEY, ai.redact(f"oops {FAKE_KEY} Bearer {FAKE_KEY}", FAKE_KEY))


class TestPipeline(Base):
    def cfg(self):
        return dict(provider="custom", base_url=self.base, model="mock-model", api_key=FAKE_KEY)

    def test_ask_with_retrieval_and_snapshot(self):
        self.ingest_notes()
        snap = {"vehicle": "fj", "connected": True, "demo": True,
                "live": [("Engine RPM", 751, "rpm")], "stored": ["P0301 Cylinder 1 Misfire"], "pending": [],
                "freeze_frame": "trigger P0301; Engine RPM 800 rpm"}
        res = ai.ask("dome lamp fuse rating", snapshot=snap, **self.cfg())
        self.assertIn("p.1", res["answer"])
        self.assertEqual(len(MockHandler.requests), 1)
        req = MockHandler.requests[0]
        self.assertEqual(req["path"], "/v1/chat/completions")
        self.assertEqual(req["auth"], f"Bearer {FAKE_KEY}")
        msgs = req["body"]["messages"]
        self.assertEqual(msgs[0]["role"], "system")
        self.assertIn("1GR-FE", msgs[0]["content"])
        self.assertIn("verify in FSM", msgs[0]["content"])
        self.assertIn("TRX", msgs[0]["content"])
        ctx = msgs[-1]["content"]
        self.assertIn("dome lamp fuse is 10 A", ctx)
        self.assertIn("#page=1", ctx)
        self.assertIn("P0301", ctx)
        self.assertIn("Engine RPM: 751 rpm", ctx)
        self.assertIn("DEMO", ctx)
        self.assertTrue(res["sources"])

    def test_streaming(self):
        got = []
        res = ai.ask("hello", stream=True, on_delta=got.append, **self.cfg())
        self.assertEqual("".join(got), res["answer"])
        self.assertIn("Shop Notes", res["answer"])

    def test_no_index_still_answers_with_note(self):
        res = ai.ask("anything", **self.cfg())
        self.assertIn("ingest", res["index_note"])
        self.assertIn("none available", MockHandler.requests[0]["body"]["messages"][-1]["content"])

    def test_bad_key(self):
        MockHandler.status = 401
        with self.assertRaises(ai.AIError) as cm:
            ai.ask("hi", **self.cfg())
        self.assertIn("rejected the key", str(cm.exception))
        self.assertNotIn(FAKE_KEY, str(cm.exception))

    def test_missing_key(self):
        with self.assertRaises(ai.AIError) as cm:
            ai.ask("hi", provider="openai", base_url=self.base, model="m")
        self.assertIn("No API key", str(cm.exception))

    def test_unreachable(self):
        with self.assertRaises(ai.AIError) as cm:
            ai.chat_completion([{"role": "user", "content": "x"}], "http://127.0.0.1:9/v1", "m", FAKE_KEY, timeout=5)
        self.assertIn("Could not reach", str(cm.exception))

    def test_test_connection(self):
        self.assertIn("OK", ai.test_connection(self.base, "mock-model", FAKE_KEY))

    def test_split_links(self):
        parts = ai.split_links("See [OM p.415](https://x/om.pdf#page=415) now.")
        self.assertEqual(parts[1], ("OM p.415", "https://x/om.pdf#page=415"))

    def test_cli_ask_json(self):
        self.ingest_notes()
        ai.save_settings("custom", self.base, "mock-model", FAKE_KEY, save_key=True)
        env = dict(os.environ)
        r = subprocess.run([sys.executable, os.path.join(PC_DIR, "xj_scan.py"), "--ask", "fuse rating", "--json"],
                           capture_output=True, text=True, env=env, timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        data = json.loads(r.stdout)
        self.assertIn("answer", data)
        self.assertTrue(data["sources"])
        self.assertNotIn(FAKE_KEY, r.stdout + r.stderr)
        r = subprocess.run([sys.executable, os.path.join(PC_DIR, "xj_scan.py"), "--ask", "fuse", "--cli", "DEMO"],
                           capture_output=True, text=True, env=env, timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        ctx = MockHandler.requests[-1]["body"]["messages"][-1]["content"]
        self.assertIn("Scanner session: connected (DEMO", ctx)
        self.assertIn("Stored DTCs", ctx)


if __name__ == "__main__":
    unittest.main()

