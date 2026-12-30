import http.client
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import crate  # noqa: E402


class _StubLog:
    def __init__(self):
        self.rows = []

    def write(self, release_id, instance_id, text):
        self.rows.append((release_id, instance_id, text))


class ServeHandlerTests(unittest.TestCase):
    def _start_server(self, coll, responder, log=None, added=None):
        dc = crate.Discogs("token")
        dc._user = "testuser"
        calls = []

        def call(method, path, params=None):
            calls.append((method, path, params))
            return responder(method, path, params)

        dc.call = call
        log = log if log is not None else _StubLog()
        added = added if added is not None else {}
        lock = threading.Lock()
        key = "test-key"
        ip = "127.0.0.1"

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        orig_cwd = os.getcwd()
        os.chdir(tmp.name)
        self.addCleanup(os.chdir, orig_cwd)

        # Bind to port 0 first to get an ephemeral port, then build handler with that port
        # so Host header validation matches.
        srv = crate.ThreadingHTTPServer((ip, 0), crate._Handler)
        port = srv.server_address[1]
        srv.RequestHandlerClass = crate._make_handler(dc, coll, log, added, lock, key, ip, port, 1)
        self._last_st = srv.RequestHandlerClass.st

        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()

        def stop_server():
            srv.shutdown()
            srv.server_close()
            t.join(timeout=5)

        self.addCleanup(stop_server)
        return ip, port, key, calls

    def _request(self, ip, port, key, method, path, body=None):
        conn = http.client.HTTPConnection(ip, port, timeout=5)
        try:
            headers = {"Host": f"{ip}:{port}", "X-Crate-Key": key}
            payload = None
            if body is not None:
                payload = json.dumps(body).encode("utf-8")
                headers["Content-Type"] = "application/json"
                headers["Content-Length"] = str(len(payload))
            conn.request(method, path, body=payload, headers=headers)
            resp = conn.getresponse()
            data = resp.read().decode("utf-8")
            return resp.status, json.loads(data)
        finally:
            conn.close()

    def _make_responder(self, next_inst_start=1000, master_for_release=10):
        counter = {"inst": next_inst_start}

        def responder(method, path, params):
            if method == "GET" and path == "/database/search":
                if (params or {}).get("type") == "master":
                    return {"results": [{"id": 10, "title": "Artist - Album", "year": 2001}]}
                return {"results": []}
            if method == "GET" and path == "/masters/10":
                return {"id": 10, "main_release": 100}
            if method == "GET" and path == "/releases/100":
                out = {"id": 100, "formats": [{"name": "Vinyl"}]}
                if master_for_release is not None:
                    out["master_id"] = master_for_release
                return out
            if method == "POST" and path.startswith("/users/testuser/collection/folders/1/releases/"):
                counter["inst"] += 1
                return {"instance_id": counter["inst"]}
            if method == "DELETE" and "/instances/" in path:
                return {}
            raise AssertionError(f"Unexpected Discogs call: {method} {path} {params}")

        return responder

    def test_s5a_undo_second_copy_keeps_owned_true(self):
        ip, port, key, _ = self._start_server(({100}, {10}), self._make_responder())

        status, added = self._request(ip, port, key, "POST", "/api/add", {"ref": "m10", "line": "Artist - Album"})
        self.assertEqual(status, 200)
        self.assertTrue(added["ok"])

        status, undone = self._request(ip, port, key, "POST", "/api/undo", {"id": added["id"]})
        self.assertEqual(status, 200)
        self.assertTrue(undone["ok"])

        status, cands = self._request(ip, port, key, "GET", "/api/find?q=Artist%20-%20Album")
        self.assertEqual(status, 200)
        self.assertEqual(cands[0]["ref"], "m10")
        self.assertTrue(cands[0]["owned"])

    def test_s5a_undo_only_copy_sets_owned_false(self):
        ip, port, key, _ = self._start_server((set(), set()), self._make_responder())

        status, added = self._request(ip, port, key, "POST", "/api/add", {"ref": "m10", "line": "Artist - Album"})
        self.assertEqual(status, 200)
        self.assertTrue(added["ok"])

        status, cands = self._request(ip, port, key, "GET", "/api/find?q=Artist%20-%20Album")
        self.assertEqual(status, 200)
        self.assertTrue(cands[0]["owned"])

        status, undone = self._request(ip, port, key, "POST", "/api/undo", {"id": added["id"]})
        self.assertEqual(status, 200)
        self.assertTrue(undone["ok"])

        status, cands = self._request(ip, port, key, "GET", "/api/find?q=Artist%20-%20Album")
        self.assertEqual(status, 200)
        self.assertFalse(cands[0]["owned"])

    def test_s5b_add_release_records_master_without_extra_request(self):
        ip, port, key, calls = self._start_server((set(), set()), self._make_responder(master_for_release=10))

        status, added = self._request(ip, port, key, "POST", "/api/add", {"ref": "r100", "line": "Artist - Album"})
        self.assertEqual(status, 200)
        self.assertTrue(added["ok"])

        release_gets = [c for c in calls if c[0] == "GET" and c[1] == "/releases/100"]
        self.assertEqual(len(release_gets), 1)

        status, cands = self._request(ip, port, key, "GET", "/api/find?q=Artist%20-%20Album")
        self.assertEqual(status, 200)
        self.assertEqual(cands[0]["ref"], "m10")
        self.assertTrue(cands[0]["owned"])

        status, undone = self._request(ip, port, key, "POST", "/api/undo", {"id": added["id"]})
        self.assertEqual(status, 200)
        self.assertTrue(undone["ok"])

        status, cands = self._request(ip, port, key, "GET", "/api/find?q=Artist%20-%20Album")
        self.assertEqual(status, 200)
        self.assertFalse(cands[0]["owned"])

    def test_s4_undo_retry_after_failure(self):
        base_responder = self._make_responder()
        fail_delete = {"active": True}

        def responder(method, path, params):
            if method == "DELETE" and fail_delete["active"]:
                raise RuntimeError("HTTP 502")
            return base_responder(method, path, params)

        ip, port, key, calls = self._start_server((set(), set()), responder)

        status, added = self._request(ip, port, key, "POST", "/api/add", {"ref": "m10", "line": "Artist - Album"})
        self.assertEqual(status, 200)
        self.assertTrue(added["ok"])

        status, first_undo = self._request(ip, port, key, "POST", "/api/undo", {"id": added["id"]})
        self.assertEqual(status, 200)
        self.assertEqual(first_undo, {"error": "HTTP 502"})

        status, cands = self._request(ip, port, key, "GET", "/api/find?q=Artist%20-%20Album")
        self.assertEqual(status, 200)
        self.assertTrue(cands[0]["owned"])

        fail_delete["active"] = False
        status, second_undo = self._request(ip, port, key, "POST", "/api/undo", {"id": added["id"]})
        self.assertEqual(status, 200)
        self.assertEqual(second_undo, {"ok": True})

        delete_calls = [c for c in calls if c[0] == "DELETE"]
        self.assertEqual(len(delete_calls), 2)

        status, cands = self._request(ip, port, key, "GET", "/api/find?q=Artist%20-%20Album")
        self.assertEqual(status, 200)
        self.assertFalse(cands[0]["owned"])

    def test_s4_undo_unknown_id(self):
        ip, port, key, calls = self._start_server((set(), set()), self._make_responder())

        status, undone = self._request(ip, port, key, "POST", "/api/undo", {"id": 9999})
        self.assertEqual(status, 200)
        self.assertEqual(undone, {"error": "That record isn't in this run's list."})

        delete_calls = [c for c in calls if c[0] == "DELETE"]
        self.assertEqual(delete_calls, [])

    def test_s3_discogs_add_raises_on_none_or_missing_instance_id(self):
        dc = crate.Discogs("token")
        dc._user = "testuser"
        post_reply = [None]

        def call(method, path, params=None):
            if method == "GET" and path == "/releases/100":
                return {"formats": [{"name": "Vinyl"}], "master_id": 10}
            if method == "POST":
                return post_reply[0]
            raise AssertionError(f"Unexpected call: {method} {path}")

        dc.call = call
        with self.assertRaises(RuntimeError):
            dc.add(100, 999)

        post_reply[0] = {}
        with self.assertRaises(RuntimeError):
            dc.add(100, 999)

    def test_s3_discogs_remove_raises_on_none(self):
        dc = crate.Discogs("token")
        dc._user = "testuser"
        dc.call = lambda method, path, params=None: None

        with self.assertRaisesRegex(RuntimeError, "folder"):
            dc.remove(100, 1, 904)

    def test_s3_api_add_404_returns_error_and_mutates_nothing(self):
        base_responder = self._make_responder()

        def responder(method, path, params):
            if method == "POST":
                return None
            return base_responder(method, path, params)

        log = _StubLog()
        added = {}
        ip, port, key, _ = self._start_server((set(), set()), responder, log=log, added=added)

        status, resp = self._request(ip, port, key, "POST", "/api/add", {"ref": "m10", "line": "Artist - Album"})
        self.assertEqual(status, 200)
        self.assertIn("error", resp)
        self.assertNotIn("ok", resp)
        self.assertEqual(log.rows, [])
        self.assertEqual(added, {})
        self.assertEqual(self._last_st.coll, ({}, {}))

    def test_s3_api_undo_404_returns_error_and_keeps_state(self):
        base_responder = self._make_responder()
        delete_returns_none = {"active": False}

        def responder(method, path, params):
            if method == "DELETE" and delete_returns_none["active"]:
                return None
            return base_responder(method, path, params)

        log = _StubLog()
        added = {}
        ip, port, key, _ = self._start_server((set(), set()), responder, log=log, added=added)

        status, added_resp = self._request(ip, port, key, "POST", "/api/add", {"ref": "m10", "line": "Artist - Album"})
        self.assertEqual(status, 200)
        self.assertTrue(added_resp["ok"])
        inst_id = added_resp["id"]

        delete_returns_none["active"] = True
        status, undo_resp = self._request(ip, port, key, "POST", "/api/undo", {"id": inst_id})
        self.assertEqual(status, 200)
        self.assertIn("error", undo_resp)
        self.assertNotIn("ok", undo_resp)
        self.assertIn(inst_id, added)
        self.assertEqual(self._last_st.coll, ({100: 1}, {10: 1}))


if __name__ == "__main__":
    unittest.main()
