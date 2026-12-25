"""End-to-end tests: run the real server on a scratch data directory."""
import http.client
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PORT = 26597
BASE = f"http://127.0.0.1:{PORT}/testkey1"
HTML = '<!doctype html><link rel="stylesheet" href="style.css"><h1>page</h1>'


def req(method, path, body=None, headers=None):
    request = urllib.request.Request(
        BASE + path, method=method,
        data=body.encode() if body else None, headers=headers or {})
    try:
        with urllib.request.urlopen(request, timeout=5) as resp:
            return resp.status, resp.headers, resp.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read().decode()


class DocShareTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        env = dict(os.environ, DOCSHARE_KEY="testkey1",
                   DOCSHARE_PORT=str(PORT),
                   DOCSHARE_DATA=tempfile.mkdtemp(prefix="doc-share-test-"))
        cls.proc = subprocess.Popen(
            [sys.executable, os.path.join(ROOT, "app.py")], env=env,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(100):
            try:
                with urllib.request.urlopen(
                        f"http://127.0.0.1:{PORT}/healthz", timeout=2) as r:
                    if r.status == 200:
                        return
            except Exception:
                time.sleep(0.1)
        raise RuntimeError("server did not start")

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()

    def test_root_and_project_directory_files(self):
        status, _, body = req("PUT", "/note.md", "# root", {"X-Agent": "test"})
        self.assertEqual(status, 201)
        status, _, body = req("PUT", "/my-project/index.html", HTML,
                              {"X-Agent": "test"})
        self.assertEqual(status, 201)
        self.assertTrue(json.loads(body)["url"].endswith("/my-project/index.html"))
        req("PUT", "/my-project/style.css", "h1{color:red}", {"X-Agent": "test"})

    def test_html_renders_for_browsers_raw_for_clients(self):
        req("PUT", "/page.html", HTML, {"X-Agent": "test"})
        status, headers, body = req("GET", "/page.html",
                                    headers={"Accept": "text/html"})
        self.assertEqual((status, body), (200, HTML))
        self.assertEqual(headers.get_content_type(), "text/html")
        self.assertIn("sandbox", headers.get("Content-Security-Policy", ""))
        status, headers, body = req("GET", "/page.html",
                                    headers={"Accept": "*/*"})
        self.assertEqual(headers.get_content_type(), "text/plain")
        status, headers, _ = req("GET", "/page.html?raw=1",
                                 headers={"Accept": "text/html"})
        self.assertEqual(headers.get_content_type(), "text/plain")

    def test_version_checked_update_append_versions_trash(self):
        req("PUT", "/doc.md", "v1", {"X-Agent": "test"})
        status, _, _ = req("PUT", "/doc.md", "stale",
                           {"X-Agent": "test", "If-Match": '"v9"'})
        self.assertEqual(status, 409)
        status, _, body = req("PUT", "/doc.md", "v2",
                              {"X-Agent": "test", "If-Match": '"v1"'})
        self.assertEqual(json.loads(body)["version"], 2)
        status, _, body = req("POST", "/doc.md/append", "more",
                              {"X-Agent": "test"})
        self.assertEqual(json.loads(body)["version"], 3)
        status, _, body = req("GET", "/doc.md/versions")
        self.assertEqual(json.loads(body)["version"], 3)
        status, _, _ = req("POST", "/doc.md/trash", "", {"X-Agent": "test"})
        self.assertEqual(status, 200)
        status, _, _ = req("GET", "/doc.md", headers={"Accept": "*/*"})
        self.assertEqual(status, 404)

    def test_rejections_and_cross_origin_writes(self):
        for path in ("/a/b/c.md", "/view/x.md", "/x.exe"):
            status, _, _ = req("PUT", path, "x", {"X-Agent": "test"})
            self.assertEqual(status, 400, path)
        status, _, _ = req("POST", "/note.md/append", "evil",
                           {"Origin": "null", "Content-Type": "text/plain"})
        self.assertEqual(status, 403)
        request = urllib.request.Request(
            f"http://127.0.0.1:{PORT}/wrongkey/note.md")
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(request, timeout=5)
        self.assertEqual(ctx.exception.code, 404)

    def test_early_rejection_does_not_poison_connection(self):
        req("PUT", "/keepalive.md", "x", {"X-Agent": "test"})
        conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=5)
        conn.request("PUT", "/testkey1/a/b/c.md", body="leftover",
                     headers={"X-Agent": "test"})
        first = conn.getresponse()
        first.read()
        conn.request("GET", "/testkey1/keepalive.md/versions")
        second = conn.getresponse()
        second.read()
        conn.close()
        self.assertEqual((first.status, second.status), (400, 200))


if __name__ == "__main__":
    unittest.main()
