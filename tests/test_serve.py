import http.client
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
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

    def _assert_call_errors_answered(self, method, path, body=None):
        cases = [
            SystemExit("Discogs rejected the token (401). Run: python3 crate.py setup"),
            TimeoutError(),
            http.client.RemoteDisconnected("Remote end closed connection without response"),
            json.JSONDecodeError("Expecting value", "", 0),
        ]
        for exc in cases:
            with self.subTest(error=type(exc).__name__):
                def responder(method, path, params, exc=exc):
                    raise exc

                added = {456: (123, None)}
                log = _StubLog()
                ip, port, key, _ = self._start_server((set(), set()), responder, log=log, added=added)
                out = io.StringIO()
                with redirect_stdout(out):
                    status, resp = self._request(ip, port, key, method, path, body)

                self.assertEqual(status, 200)
                self.assertEqual(list(resp), ["error"])
                self.assertTrue(resp["error"].strip())
                lines = out.getvalue().splitlines()
                self.assertEqual(len(lines), 1, lines)
                self.assertIn(path.split("?")[0], lines[0])
                self.assertEqual(added, {456: (123, None)})
                self.assertEqual(log.rows, [])
                warned = "may have been added" in resp["error"]
                self.assertEqual(warned, path == "/api/add" and isinstance(exc, TimeoutError))

    def test_s6_find_answers_when_call_raises(self):
        self._assert_call_errors_answered("GET", "/api/find?q=Artist%20-%20Album")

    def test_s6_add_answers_when_call_raises(self):
        self._assert_call_errors_answered("POST", "/api/add", {"ref": "r100", "line": "Artist - Album"})

    def test_s6_undo_answers_when_call_raises(self):
        self._assert_call_errors_answered("POST", "/api/undo", {"id": 456})


class ServePageScriptTests(unittest.TestCase):
    @staticmethod
    def _extract_script():
        m = re.search(r"<script>(.*)</script>", crate.PAGE, re.DOTALL)
        if not m:
            raise AssertionError("Could not find <script> block in crate.PAGE")
        return m.group(1)

    def _run_page_scenarios(self, scenarios_js):
        script = self._extract_script()
        harness = f"""
class El {{
  constructor(tag, id = '') {{
    this.tagName = tag;
    this.id = id;
    this.children = [];
    this._textContent = '';
    this.parent = null;
    this.disabled = false;
    this.checked = false;
    this.value = '';
    this.className = '';
    this.src = '';
    this.loading = '';
    this.onclick = null;
    this.onsubmit = null;
    this.onchange = null;
  }}
  get textContent() {{
    if (this.children.length) {{
      return this.children.map(ch => ch.textContent).join('');
    }}
    return this._textContent;
  }}
  set textContent(v) {{
    this._textContent = String(v);
    this.children = [];
  }}
  appendChild(ch) {{
    this.children.push(ch);
    ch.parent = this;
    return ch;
  }}
  prepend(ch) {{
    this.children.unshift(ch);
    ch.parent = this;
  }}
  remove() {{
    if (this.parent) {{
      this.parent.children = this.parent.children.filter(x => x !== this);
      this.parent = null;
    }}
  }}
  focus() {{}}
}}

const elements = {{
  q: new El('input', 'q'),
  c: new El('div', 'c'),
  log: new El('div', 'log'),
  cov: new El('input', 'cov'),
  f: new El('form', 'f'),
}};

globalThis.document = {{
  getElementById(id) {{ return elements[id] || null; }},
  createElement(tag) {{ return new El(tag); }},
}};
globalThis.location = {{ hash: '#k=test-key' }};
globalThis.localStorage = {{}};
globalThis.confirm = () => true;
globalThis.fetch = async () => {{ throw new Error('fetch not mocked'); }};

{script}

(async () => {{
  {scenarios_js}
}})().catch(err => {{
  console.error(err);
  process.exit(1);
}});
"""
        proc = subprocess.run(
            ["node", "-e", harness],
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"node failed (rc={proc.returncode}):\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}",
        )
        return json.loads(proc.stdout)

    def test_find_handles_403_413_rejected_fetch_and_bad_json(self):
        out = self._run_page_scenarios("""
const results = {};
async function runFind(mockFetch) {
  globalThis.fetch = mockFetch;
  elements.q.value = 'Miles Davis - Kind of Blue';
  elements.c.textContent = '';
  try {
    await elements.f.onsubmit({ preventDefault() {} });
    return { text: elements.c.textContent, err: null };
  } catch (e) {
    return { text: elements.c.textContent, err: String(e) };
  }
}

results.s403 = await runFind(async () => ({ status: 403, ok: false, json: async () => ({}) }));
results.s413 = await runFind(async () => ({ status: 413, ok: false, json: async () => ({}) }));
results.net = await runFind(async () => { throw new TypeError('Failed to fetch'); });
results.badjson = await runFind(async () => ({ status: 200, ok: true, json: async () => { throw new SyntaxError('bad'); } }));
console.log(JSON.stringify(results));
""")
        for key in ("s403", "s413", "net", "badjson"):
            self.assertIsNone(out[key]["err"], f"{key} threw: {out[key]['err']}")
            self.assertNotIn("No match", out[key]["text"])
            self.assertNotIn("Searching...", out[key]["text"])
            self.assertTrue(out[key]["text"], f"{key} left empty status")
        self.assertEqual(
            out["s403"]["text"],
            "This page is from an earlier run. Open the new link from the computer.",
        )
        self.assertIn("413", out["s413"]["text"])

    def test_add_handles_403_413_rejected_fetch_and_bad_json(self):
        out = self._run_page_scenarios("""
const results = {};
async function runAdd(mockFetch) {
  globalThis.fetch = mockFetch;
  elements.log.children = [];
  elements.c.textContent = '';
  try {
    await add('m10', 'Artist - Album');
    const row = elements.log.children[0];
    return {
      cText: elements.c.textContent,
      logText: row ? row.children[0].textContent : '',
      hasUndo: row ? row.children.length > 1 : false,
      err: null,
    };
  } catch (e) {
    return { cText: elements.c.textContent, logText: '', hasUndo: false, err: String(e) };
  }
}

results.s403 = await runAdd(async () => ({ status: 403, ok: false, json: async () => ({}) }));
results.s413 = await runAdd(async () => ({ status: 413, ok: false, json: async () => ({}) }));
results.net = await runAdd(async () => { throw new TypeError('Failed to fetch'); });
results.badjson = await runAdd(async () => ({ status: 200, ok: true, json: async () => { throw new SyntaxError('bad'); } }));
console.log(JSON.stringify(results));
""")
        for key in ("s403", "s413", "net", "badjson"):
            self.assertIsNone(out[key]["err"], f"{key} threw: {out[key]['err']}")
            self.assertNotIn("Added", out[key]["logText"])
            self.assertNotIn("Adding...", out[key]["cText"])
            self.assertFalse(out[key]["hasUndo"], f"{key} should not attach Undo button on error")
            self.assertTrue(out[key]["logText"].startswith("ERROR: "), out[key]["logText"])
        self.assertIn(
            "This page is from an earlier run. Open the new link from the computer.",
            out["s403"]["logText"],
        )
        self.assertIn("413", out["s413"]["logText"])
        self.assertIn("may have been added", out["net"]["logText"].lower())
        self.assertIn("search again", out["net"]["logText"].lower())

    def test_undo_handles_403_413_rejected_fetch_and_reenables_button(self):
        out = self._run_page_scenarios("""
const results = {};
async function runUndo(mockFetch) {
  elements.log.children = [];
  note('Added: Artist - Album', 42);
  const row = elements.log.children[0];
  const span = row.children[0];
  const btn = row.children[1];
  globalThis.fetch = mockFetch;
  try {
    await btn.onclick();
    return {
      text: span.textContent,
      disabled: btn.disabled,
      stillInDom: row.children.includes(btn),
      err: null,
    };
  } catch (e) {
    return {
      text: span.textContent,
      disabled: btn.disabled,
      stillInDom: row.children.includes(btn),
      err: String(e),
    };
  }
}

results.s403 = await runUndo(async () => ({ status: 403, ok: false, json: async () => ({}) }));
results.s413 = await runUndo(async () => ({ status: 413, ok: false, json: async () => ({}) }));
results.net = await runUndo(async () => { throw new TypeError('Failed to fetch'); });
console.log(JSON.stringify(results));
""")
        for key in ("s403", "s413", "net"):
            self.assertIsNone(out[key]["err"], f"{key} threw: {out[key]['err']}")
            self.assertNotIn("Removed", out[key]["text"])
            self.assertFalse(out[key]["disabled"], f"{key} left Undo button disabled")
            self.assertTrue(out[key]["stillInDom"], f"{key} removed Undo button on failure")
            self.assertTrue(out[key]["text"].startswith("ERROR: "), out[key]["text"])
        self.assertIn(
            "This page is from an earlier run. Open the new link from the computer.",
            out["s403"]["text"],
        )
        self.assertIn("413", out["s413"]["text"])

    def test_happy_path_find_add_undo(self):
        out = self._run_page_scenarios("""
globalThis.fetch = async (url, opts) => {
  if (url.startsWith('/api/find')) {
    return { status: 200, ok: true, json: async () => ([{ ref: 'm10', label: 'Artist - Album', owned: false }]) };
  }
  if (url === '/api/add') {
    return { status: 200, ok: true, json: async () => ({ ok: true, id: 77 }) };
  }
  if (url === '/api/undo') {
    return { status: 200, ok: true, json: async () => ({ ok: true }) };
  }
  throw new Error('unexpected url: ' + url);
};
elements.q.value = 'Artist - Album';
await elements.f.onsubmit({ preventDefault() {} });
const candCount = elements.c.children.length;
elements.c.children[0].onclick();
await new Promise(r => setTimeout(r, 0));
const afterAdd = elements.log.children[0].children[0].textContent;
const undoBtn = elements.log.children[0].children[1];
await undoBtn.onclick();
const afterUndo = elements.log.children[0].children[0].textContent;
const undoRemoved = !elements.log.children[0].children.includes(undoBtn);
console.log(JSON.stringify({ candCount, afterAdd, afterUndo, undoRemoved }));
""")
        self.assertEqual(out["candCount"], 2)  # candidate button + Skip button
        self.assertEqual(out["afterAdd"], "Added: Artist - Album")
        self.assertEqual(out["afterUndo"], "Removed: Artist - Album")
        self.assertTrue(out["undoRemoved"])


if __name__ == "__main__":
    unittest.main()
