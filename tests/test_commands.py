import http.client
import io
import json
import re
import shutil
import subprocess
import sys
import threading
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import crate  # noqa: E402


def cand(ref, title, release_id=None, master_id=None, year=None):
    return {"ref": ref, "title": title, "release_id": release_id, "master_id": master_id, "year": year}


class QuickPick(unittest.TestCase):
    def setUp(self):
        self.dc = mock.Mock()
        self.dc.main_release.return_value = 999
        self.cands = [cand("r1", "A - One", release_id=1, year=1990), cand("r2", "B - Two", release_id=2)]
        self.coll = (set(), set())

    def pick(self, choice, cands=None, coll=None):
        buf = io.StringIO()
        with redirect_stdout(buf):
            res = crate._quick_pick(self.dc, choice, self.cands if cands is None else cands,
                                    self.coll if coll is None else coll)
        return res, buf.getvalue()

    def test_enter_picks_first(self):
        res, _ = self.pick("")
        self.assertEqual(res, (1, None, "r1 · A - One (1990)"))

    def test_out_of_range_skips(self):
        res, out = self.pick("3")
        self.assertIsNone(res)
        self.assertEqual(out, "  no such option, skipped\n\n")

    def test_s_skips(self):
        res, out = self.pick("s")
        self.assertIsNone(res)
        self.assertEqual(out, "  skipped\n\n")

    def test_owned_declined(self):
        with mock.patch("builtins.input", return_value="n") as inp:
            res, out = self.pick("1", coll=({1}, set()))
        self.assertIsNone(res)
        self.assertEqual(out, "  skipped\n\n")
        inp.assert_called_once_with("  Already owned. Add a second copy? [y/N] ")

    def test_owned_accepted(self):
        with mock.patch("builtins.input", return_value="y"):
            res, _ = self.pick("1", coll=({1}, set()))
        self.assertEqual(res[0], 1)

    def test_master_candidate(self):
        cands = [cand("m50", "C - Three", master_id=50)]
        res, _ = self.pick("1", cands=cands)
        self.dc.main_release.assert_called_once_with(50)
        self.assertEqual(res, (999, 50, "m50 · C - Three"))

    def test_url(self):
        url = "https://www.discogs.com/release/123-x"
        res, _ = self.pick(url)
        self.assertEqual(res, (123, None, url))

    def test_bad_pick_raises(self):
        with self.assertRaises(ValueError):
            self.pick("zzz")


def item(rid, artist, title, master_id=0, formats=None, instance_id=None):
    bi = {"id": rid, "master_id": master_id, "artists": [{"name": artist}], "title": title,
          "year": 2000, "labels": [{"name": "Lbl"}]}
    if formats is not None:
        bi["formats"] = formats
    return {"id": rid, "instance_id": instance_id, "folder_id": 1, "basic_information": bi}


class DupeGroups(unittest.TestCase):
    def test_master_group_and_single(self):
        items = [item(1, "A", "X", master_id=7), item(2, "A", "X", master_id=7), item(3, "B", "Y")]
        groups = crate._dupe_groups(items)
        self.assertEqual(len(groups), 1)
        self.assertEqual([it["id"] for it in groups[0]], [1, 2])

    def test_same_release_no_master(self):
        items = [item(5, "A", "X", instance_id=1), item(5, "A", "X", instance_id=2)]
        groups = crate._dupe_groups(items)
        self.assertEqual(len(groups), 1)
        self.assertEqual(len(groups[0]), 2)

    def test_sorted_by_artist_then_title(self):
        items = [item(1, "b", "Z", master_id=1), item(2, "b", "Z", master_id=1),
                 item(3, "A", "Y", master_id=2), item(4, "A", "Y", master_id=2)]
        groups = crate._dupe_groups(items)
        self.assertEqual([g[0]["id"] for g in groups], [3, 1])


class DupeRow(unittest.TestCase):
    def test_format_with_descriptions(self):
        it = item(10, "A", "X", formats=[{"name": "Vinyl", "descriptions": ["LP", "Album"]}])
        row = crate._dupe_row(it, [it, it])
        self.assertEqual(len(row), 11)
        self.assertEqual(row[9], "Vinyl LP, Album")
        self.assertEqual(row[2], 2)
        self.assertEqual(row[3], "yes")

    def test_no_formats(self):
        it = item(11, "A", "X")
        other = item(12, "A", "X")
        row = crate._dupe_row(it, [it, other])
        self.assertEqual(row[9], "")
        self.assertEqual(row[3], "no")

    def test_url(self):
        it = item(42, "A", "X")
        self.assertEqual(crate._dupe_row(it, [it])[10], "https://www.discogs.com/release/42")


class FindUrl(unittest.TestCase):
    def setUp(self):
        self.dc = mock.Mock()

    def test_release_url_returns_single_candidate_without_itunes(self):
        self.dc.call.return_value = {
            "id": 123,
            "artists": [{"name": "A"}],
            "title": "B",
            "year": 1999,
            "master_id": 10,
        }
        with mock.patch.object(crate, "spell_fix", side_effect=AssertionError("spell_fix called")):
            cands = crate.find(self.dc, "https://www.discogs.com/release/123-A-B")
        self.dc.call.assert_called_once_with("GET", "/releases/123")
        self.dc.search.assert_not_called()
        self.assertEqual(len(cands), 1)
        self.assertEqual(cands[0]["ref"], "r123")
        self.assertEqual(cands[0]["release_id"], 123)
        self.assertEqual(cands[0]["master_id"], 10)
        self.assertEqual(cands[0]["title"], "A - B")
        self.assertEqual(cands[0]["year"], 1999)

    def test_master_url_returns_single_candidate_without_itunes(self):
        self.dc.call.return_value = {
            "id": 456,
            "artists": [{"name": "C"}],
            "title": "D",
            "year": 2001,
        }
        with mock.patch.object(crate, "spell_fix", side_effect=AssertionError("spell_fix called")):
            cands = crate.find(self.dc, "https://www.discogs.com/fr/master/456-C-D")
        self.dc.call.assert_called_once_with("GET", "/masters/456")
        self.dc.search.assert_not_called()
        self.assertEqual(len(cands), 1)
        self.assertEqual(cands[0]["ref"], "m456")
        self.assertEqual(cands[0]["master_id"], 456)
        self.assertIsNone(cands[0]["release_id"])

    def test_url_404_returns_empty_without_itunes(self):
        self.dc.call.return_value = None
        with mock.patch.object(crate, "spell_fix", side_effect=AssertionError("spell_fix called")):
            cands = crate.find(self.dc, "https://www.discogs.com/release/999-missing")
        self.assertEqual(cands, [])
        self.dc.search.assert_not_called()


class ServeHandlerAndHost(unittest.TestCase):
    def test_api_find_release_url_returns_r123_no_itunes(self):
        dc = mock.Mock()
        dc.call.return_value = {"id": 123, "artists": [{"name": "A"}], "title": "B", "year": 1999}
        handler = crate._make_handler(
            dc, (set(), set()), mock.Mock(), {}, threading.Lock(), "secret-key", "127.0.0.1", 0, 1
        )
        with crate.ThreadingHTTPServer(("127.0.0.1", 0), handler) as srv:
            port = srv.server_address[1]
            handler.st.port = port
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                try:
                    with mock.patch.object(crate, "spell_fix", side_effect=AssertionError("spell_fix called")):
                        conn.request(
                            "GET",
                            "/api/find?q=https%3A%2F%2Fwww.discogs.com%2Frelease%2F123-A-B",
                            headers={"Host": f"127.0.0.1:{port}", "X-Crate-Key": "secret-key"},
                        )
                        resp = conn.getresponse()
                        body = json.loads(resp.read().decode("utf-8"))
                finally:
                    conn.close()
            finally:
                srv.shutdown()
                t.join(timeout=5)
        self.assertEqual(resp.status, 200)
        self.assertEqual(body, [{"ref": "r123", "label": "r123 · A - B (1999)", "owned": False, "thumb": ""}])

    def _run_cmd_serve(self, host, port=8765):
        dc = mock.Mock()
        dc.username = "u"
        dc.collection_index.return_value = (set(), set())
        captured = {}

        def fake_server(addr, handler):
            captured["addr"] = addr
            captured["handler"] = handler
            srv = mock.MagicMock()
            srv.__enter__.return_value = srv
            srv.serve_forever.side_effect = KeyboardInterrupt
            return srv

        buf = io.StringIO()
        with (
            mock.patch.object(crate, "client", return_value=dc),
            mock.patch.object(crate, "lan_ip", return_value="192.168.1.5"),
            mock.patch.object(crate, "AddLog") as log_cls,
            mock.patch.object(crate, "ThreadingHTTPServer", side_effect=fake_server),
            redirect_stdout(buf),
        ):
            log_cls.return_value.__enter__.return_value = mock.Mock()
            crate.cmd_serve(SimpleNamespace(host=host, port=port, folder=1))
        return buf.getvalue(), captured["handler"]

    def test_cmd_serve_localhost_prints_127_without_phone_wording(self):
        out, handler = self._run_cmd_serve("127.0.0.1")
        self.assertIn("http://127.0.0.1:8765/#k=", out)
        self.assertNotIn("phone", out.lower())
        self.assertNotIn("192.168.1.5", out)
        self.assertTrue(crate.host_ok("127.0.0.1:8765", handler.st.ip, 8765))

    def test_cmd_serve_custom_host_prints_and_accepts_host(self):
        out, handler = self._run_cmd_serve("100.64.0.9")
        self.assertIn("http://100.64.0.9:8765/#k=", out)
        self.assertTrue(crate.host_ok("100.64.0.9:8765", handler.st.ip, 8765))


class ServePageJs(unittest.TestCase):
    def test_slow_add_preserves_next_title_and_stale_search_ignored(self):
        m = re.search(r"<script>(.*?)</script>", crate.PAGE, re.S)
        self.assertIsNotNone(m)
        script = m.group(1)
        node = shutil.which("node")
        self.assertIsNotNone(node, "node is required to execute PAGE JS race-condition tests")

        harness = r"""
const assert = require('assert');
function mkEl(tag) {
  const el = {
    tagName: tag,
    value: '',
    textContent: '',
    checked: false,
    disabled: false,
    className: '',
    children: [],
    appendChild(ch) { this.children.push(ch); return ch; },
    prepend(ch) { this.children.unshift(ch); return ch; },
    remove() {},
    focus() {},
  };
  return el;
}
const els = { q: mkEl('input'), c: mkEl('div'), log: mkEl('div'), f: mkEl('form'), cov: mkEl('input') };
const document = {
  getElementById(id) { return els[id]; },
  createElement(tag) { return mkEl(tag); },
};
const location = { hash: '#k=testkey' };
const localStorage = {};
const confirm = () => true;
const pending = [];
function fetch(url, opts) {
  return new Promise(resolve => { pending.push({ url, opts, resolve }); });
}
const tick = () => new Promise(r => setImmediate(r));

eval(process.env.PAGE_SCRIPT);

(async () => {
  // 1. Overlapping searches: A then B, B answers first, A answers last.
  els.q.value = 'A';
  els.f.onsubmit({ preventDefault() {} });
  els.q.value = 'B';
  els.f.onsubmit({ preventDefault() {} });
  assert.strictEqual(pending.length, 2);

  // Resolve B first
  pending[1].resolve({ json: async () => [{ ref: 'r2', label: 'r2 · B', owned: false, thumb: '' }] });
  await tick();
  // Resolve A second (stale)
  pending[0].resolve({ json: async () => [{ ref: 'r1', label: 'r1 · A', owned: false, thumb: '' }] });
  await tick();

  const candBtns = els.c.children.filter(ch => ch.className.includes('cand'));
  assert.strictEqual(candBtns.length, 1);
  assert.strictEqual(candBtns[0].children[0].textContent, 'r2 · B');

  // 2. Slow add: tapping candidate clears #q at start; typing next title during add is preserved.
  candBtns[0].onclick();
  assert.strictEqual(els.q.value, '', 'q.value must be cleared when add() starts');
  els.q.value = 'Next Artist - Next';
  assert.strictEqual(pending.length, 3);
  const addBody = JSON.parse(pending[2].opts.body);
  assert.deepStrictEqual(addBody, { line: 'B', ref: 'r2' });

  pending[2].resolve({ json: async () => ({ ok: true, id: 77 }) });
  await tick();
  assert.strictEqual(els.q.value, 'Next Artist - Next', 'typing during slow add must not be wiped');
})().catch(e => { console.error(e); process.exit(1); });
"""
        res = subprocess.run(
            [node, "-e", harness],
            env={"PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin", "PAGE_SCRIPT": script},
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(res.returncode, 0, msg=res.stderr or res.stdout)


if __name__ == "__main__":
    unittest.main()
