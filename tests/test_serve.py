import http.client
import io
import json
import sys
import threading
import unittest
from contextlib import closing, redirect_stdout
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import crate  # noqa: E402


CASES = [
    ("system_exit", SystemExit("Discogs rejected the token (401). Run: python3 crate.py setup")),
    ("timeout", TimeoutError()),
    ("remote_disconnected", http.client.RemoteDisconnected("Remote end closed connection without response")),
    ("json_decode_error", json.JSONDecodeError("Expecting value", "", 0)),
]


class ServeHandlerErrors(unittest.TestCase):
    def setUp(self):
        self.dc = crate.Discogs("tok")
        self.dc._user = "u"
        self.coll = (set(), set())
        self.added = {456: (123, None)}
        self.lock = threading.Lock()
        self.key = "test-key"
        self.log = mock.Mock()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), crate._Handler)
        self.port = self.server.server_address[1]
        self.server.RequestHandlerClass = crate._make_handler(
            self.dc, self.coll, self.log, self.added, self.lock, self.key, "127.0.0.1", self.port, 1
        )
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def _request(self, method, path, payload=None):
        headers = {
            "Host": f"127.0.0.1:{self.port}",
            "X-Crate-Key": self.key,
        }
        body = None
        if payload is not None:
            body = json.dumps(payload).encode()
            headers["Content-Type"] = "application/json"
            headers["Content-Length"] = str(len(body))
        buf = io.StringIO()
        with redirect_stdout(buf):
            with closing(http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)) as conn:
                conn.request(method, path, body=body, headers=headers)
                resp = conn.getresponse()
                data = resp.read().decode("utf-8")
        return resp.status, json.loads(data), buf.getvalue()

    def test_find_errors_return_200_json_and_log_one_line(self):
        for name, exc in CASES:
            with self.subTest(case=name):
                self.dc.call = mock.Mock(side_effect=exc)
                status, data, out = self._request("GET", "/api/find?q=Miles+Davis+-+Kind+of+Blue")
                self.assertEqual(status, 200)
                self.assertIsInstance(data, dict)
                self.assertIsInstance(data.get("error"), str)
                self.assertTrue(data["error"].strip())
                lines = [ln for ln in out.splitlines() if ln.strip()]
                self.assertEqual(len(lines), 1)
                self.assertIn("/api/find", lines[0])

    def test_add_errors_return_200_json_and_log_one_line(self):
        for name, exc in CASES:
            with self.subTest(case=name):
                self.dc.call = mock.Mock(side_effect=exc)
                status, data, out = self._request("POST", "/api/add", {"ref": "r123", "line": "A - B"})
                self.assertEqual(status, 200)
                self.assertIsInstance(data, dict)
                self.assertIsInstance(data.get("error"), str)
                self.assertTrue(data["error"].strip())
                if isinstance(exc, TimeoutError):
                    self.assertIn("may have been added", data["error"].lower())
                lines = [ln for ln in out.splitlines() if ln.strip()]
                self.assertEqual(len(lines), 1)
                self.assertIn("/api/add", lines[0])

    def test_undo_errors_return_200_json_and_log_one_line(self):
        for name, exc in CASES:
            with self.subTest(case=name):
                self.added[456] = (123, None)
                self.dc.call = mock.Mock(side_effect=exc)
                status, data, out = self._request("POST", "/api/undo", {"id": 456})
                self.assertEqual(status, 200)
                self.assertIsInstance(data, dict)
                self.assertIsInstance(data.get("error"), str)
                self.assertTrue(data["error"].strip())
                if isinstance(exc, TimeoutError):
                    self.assertNotIn("may have been added", data["error"].lower())
                lines = [ln for ln in out.splitlines() if ln.strip()]
                self.assertEqual(len(lines), 1)
                self.assertIn("/api/undo", lines[0])


if __name__ == "__main__":
    unittest.main()
