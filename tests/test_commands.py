import csv
import http.client
import io
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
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


class QuickAndDupesCommands(unittest.TestCase):
    def test_ctrl_d_at_pick_prompt_exits_cleanly(self):
        dc = mock.Mock()
        dc.username = "u"
        dc.collection_index.return_value = (set(), set())
        cands = [cand("m1", "A - One", master_id=1)]
        with tempfile.TemporaryDirectory() as tmp:
            old_cwd = os.getcwd()
            os.chdir(tmp)
            try:
                with mock.patch.object(crate, "client", return_value=dc), \
                     mock.patch.object(crate, "find", return_value=cands), \
                     mock.patch("builtins.input", side_effect=["A - One", EOFError()]), \
                     redirect_stdout(io.StringIO()):
                    crate.cmd_quick(SimpleNamespace(folder=1))
            finally:
                os.chdir(old_cwd)
        dc.add.assert_not_called()

    def test_dupes_prints_copies_and_pressings_for_2_plus_1(self):
        dc = mock.Mock()
        dc.username = "u"
        dc.collection_items.return_value = [
            item(1, "A", "X", master_id=10, instance_id=101),
            item(1, "A", "X", master_id=10, instance_id=102),
            item(2, "A", "X", master_id=10, instance_id=103),
        ]
        buf = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            old_cwd = os.getcwd()
            os.chdir(tmp)
            try:
                with mock.patch.object(crate, "client", return_value=dc), \
                     redirect_stdout(buf):
                    crate.cmd_dupes(SimpleNamespace())
            finally:
                os.chdir(old_cwd)
        self.assertIn("3 copies, 2 pressings", buf.getvalue())


class CmdMatchTests(unittest.TestCase):
    def test_second_match_preserves_existing_review_and_numbers_new(self):
        dc = mock.Mock()
        dc.username = "u"
        dc.collection_index.return_value = (set(), set())
        cands = [
            {**cand("m1", "Weezer - Weezer", master_id=1), "score": 0.5},
            {**cand("m2", "Weezer - Pinkerton", master_id=2), "score": 0.4},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            src = tmp_path / "LIST.txt"
            src.write_text("Weezer - Weezer\n", encoding="utf-8")

            with mock.patch.object(crate, "client", return_value=dc), \
                 mock.patch.object(crate, "find", return_value=cands):
                buf1 = io.StringIO()
                with redirect_stdout(buf1):
                    crate.cmd_match(SimpleNamespace(list=str(src)))

                first_out = tmp_path / "LIST.review.csv"
                self.assertTrue(first_out.exists())
                # Simulate manual pick filled in by hand.
                first_out.write_text(
                    first_out.read_text(encoding="utf-8").replace(",CHECK,,", ",CHECK,2,"),
                    encoding="utf-8",
                )
                first_bytes = first_out.read_bytes()

                buf2 = io.StringIO()
                with redirect_stdout(buf2):
                    crate.cmd_match(SimpleNamespace(list=str(src)))

                second_out = tmp_path / "LIST-2.review.csv"
                self.assertEqual(first_out.read_bytes(), first_bytes)
                self.assertTrue(second_out.exists())
                self.assertTrue(second_out.name.endswith(".review.csv"))
                self.assertIn(f"Wrote {second_out}", buf2.getvalue())
                self.assertIn("python3 crate.py add LIST-2.review.csv", buf2.getvalue())

                buf3 = io.StringIO()
                with redirect_stdout(buf3):
                    crate.cmd_match(SimpleNamespace(list=str(src)))

                third_out = tmp_path / "LIST-3.review.csv"
                self.assertEqual(first_out.read_bytes(), first_bytes)
                self.assertTrue(third_out.exists())
                self.assertIn(f"Wrote {third_out}", buf3.getvalue())


class MatchStatusTests(unittest.TestCase):
    def test_ambiguous_with_top_owned_returns_check(self):
        cands = [
            {**cand("m1", "Weezer - Weezer", master_id=1), "score": 0.90},
            {**cand("m2", "Weezer - Weezer", master_id=2), "score": 0.90},
            {**cand("m3", "Weezer - Weezer", master_id=3), "score": 0.90},
        ]
        picked = set()
        status, pick = crate._match_status(cands, (set(), {1}), picked, "")
        self.assertEqual((status, pick), ("CHECK (#1 already owned)", ""))
        self.assertEqual(picked, set())

    def test_weak_match_with_top_owned_returns_check(self):
        cands = [{**cand("m1", "Miles Davis - Kind Of Blue", master_id=10), "score": 0.70}]
        picked = set()
        status, pick = crate._match_status(cands, (set(), {10}), picked, "")
        self.assertEqual((status, pick), ("CHECK (#1 already owned)", ""))
        self.assertEqual(picked, set())

    def test_unconfident_unowned_returns_check(self):
        cands = [{**cand("m1", "Miles Davis - Kind Of Blue", master_id=10), "score": 0.70}]
        picked = set()
        status, pick = crate._match_status(cands, (set(), set()), picked, "")
        self.assertEqual((status, pick), ("CHECK", ""))
        self.assertEqual(picked, set())

    def test_confident_owned_via_coll_returns_owned(self):
        cands = [
            {**cand("m1", "Weezer - Pinkerton", release_id=101, master_id=2), "score": 0.95},
            {**cand("m2", "Weezer - Weezer", master_id=1), "score": 0.50},
        ]
        self.assertEqual(
            crate._match_status(cands, (set(), {2}), set(), ""),
            ("OWNED", ""),
        )
        self.assertEqual(
            crate._match_status(cands, ({101}, set()), set(), ""),
            ("OWNED", ""),
        )

    def test_confident_owned_via_picked_masters_returns_owned(self):
        cands = [{**cand("m2", "Weezer - Pinkerton", master_id=2), "score": 0.95}]
        picked = {2}
        status, pick = crate._match_status(cands, (set(), set()), picked, "")
        self.assertEqual((status, pick), ("OWNED", ""))

    def test_confident_unowned_returns_ok_and_records_master(self):
        cands = [{**cand("m2", "Weezer - Pinkerton", master_id=2), "score": 0.95}]
        picked = set()
        status, pick = crate._match_status(cands, (set(), set()), picked, "")
        self.assertEqual((status, pick), ("ok", "1"))
        self.assertEqual(picked, {2})

    def test_empty_cands_returns_not_found(self):
        self.assertEqual(crate._match_status([], (set(), set()), set(), ""), ("NOT FOUND", ""))
        self.assertEqual(
            crate._match_status([], (set(), set()), set(), "rate limit"),
            ("NOT FOUND (rate limit)", ""),
        )


class DuplicateAddTests(unittest.TestCase):
    """C1: nothing already in the collection gets a second copy without asking."""

    def setUp(self):
        self.owned = []  # collection items
        self.posts = []
        self.dc = crate.Discogs("dummy-token")
        self.dc._user = "u"
        self.dc.call = self.call
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(tmp.name)

    def call(self, method, path, params=None):
        if method == "POST":
            rid = int(path.rsplit("/", 1)[1])
            self.posts.append(rid)
            self.owned.append(item(rid, "A", "B", master_id=self.masters().get(rid, 0)))
            return {"instance_id": len(self.posts)}
        if path.endswith("/collection/folders/0/releases"):
            return {"releases": list(self.owned), "pagination": {"pages": 1}}
        if path.startswith("/releases/"):
            rid = int(path.rsplit("/", 1)[1])
            return {"formats": [{"name": "Vinyl"}], "master_id": self.masters().get(rid)}
        if path.startswith("/masters/"):
            return {"main_release": int(path.rsplit("/", 1)[1]) * 10}
        raise AssertionError(f"unexpected call {method} {path}")

    @staticmethod
    def masters():
        return {70: 7}

    def add(self, *rows):
        Path("r.csv").write_text("input,status,pick,c1\n" + "".join(r + "\n" for r in rows), encoding="utf-8")
        buf = io.StringIO()
        with mock.patch.object(crate, "client", return_value=self.dc), redirect_stdout(buf):
            crate.cmd_add(SimpleNamespace(review="r.csv", folder=1, yes=True))
        return buf.getvalue()

    def test_adding_same_review_file_twice_posts_once(self):
        rows = ("A - B,ok,1,r40 · A - B", "C - D,ok,1,m7 · C - D")
        self.add(*rows)
        out = self.add(*rows)
        self.assertEqual(self.posts, [40, 70])
        self.assertIn("already owned, skipped: A - B", out)
        self.assertIn("already owned, skipped: C - D", out)
        self.assertEqual(len(list(Path(".").glob("added-*.csv"))), 1)

    def test_duplicates_within_one_file_post_once(self):
        out = self.add("A - B,ok,1,r40 · A - B",
                       "a - b,CHECK,https://www.discogs.com/release/40-x,",
                       "C - D,ok,r70,",
                       "c - d,ok,m7,")
        self.assertEqual(self.posts, [40, 70])
        self.assertIn("already owned, skipped: a - b", out)
        self.assertIn("already owned, skipped: c - d", out)

    def test_owned_status_with_pick_is_still_added_as_second_copy(self):
        self.owned = [item(40, "A", "B")]
        out = self.add("A - B,OWNED,1,r40 · A - B")
        self.assertEqual(self.posts, [40])
        self.assertIn("(second copy)", out)

    def quick_url(self, answer):
        self.owned = [item(40, "A", "B")]
        url = "https://www.discogs.com/release/40-x"
        with mock.patch("builtins.input", return_value=answer) as inp, redirect_stdout(io.StringIO()):
            res = crate._quick_pick(self.dc, url, [], self.dc.collection_index())
        inp.assert_called_once_with("  Already owned. Add a second copy? [y/N] ")
        return res, url

    def test_quick_owned_url_declined(self):
        self.assertIsNone(self.quick_url("")[0])

    def test_quick_owned_url_accepted(self):
        res, url = self.quick_url("y")
        self.assertEqual(res, (40, None, url))

    def test_quick_owned_master_ref_asks(self):
        self.owned = [item(71, "A", "B", master_id=7)]
        with mock.patch("builtins.input", return_value="n"), redirect_stdout(io.StringIO()):
            self.assertIsNone(crate._quick_pick(self.dc, "m7", [], self.dc.collection_index()))

    def test_masterless_title_listed_twice_is_added_once(self):
        Path("list.txt").write_text("A - B\na - b\n", encoding="utf-8")
        cands = [{**cand("r50", "A - B", release_id=50), "score": 1.0}]
        with mock.patch.object(crate, "client", return_value=self.dc), \
             mock.patch.object(crate, "find", return_value=cands), redirect_stdout(io.StringIO()):
            crate.cmd_match(SimpleNamespace(list="list.txt"))
            with open("list.review.csv", newline="", encoding="utf-8") as f:
                statuses = [(r["status"], r["pick"]) for r in csv.DictReader(f)]
            crate.cmd_add(SimpleNamespace(review="list.review.csv", folder=1, yes=True))
        self.assertEqual(statuses, [("ok", "1"), ("OWNED", "")])
        self.assertEqual(self.posts, [50])


def _run_one_shot_socket_server(mode, request_methods):
    """Start a local TCP server that accepts connections and responds according to mode.

    mode: 'close', 'stall', 'cutoff', or 'bad_json'.
    Returns (port, stop_event, thread).
    """
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(8)
    srv.settimeout(0.05)
    port = srv.getsockname()[1]
    stop = threading.Event()
    conns = []
    handlers = []

    def handle(conn):
        try:
            conn.settimeout(1.0)
            try:
                data = conn.recv(4096)
            except OSError:
                data = b""
            first_line = data.split(b"\r\n", 1)[0].decode("ascii", "replace")
            if first_line:
                request_methods.append(first_line.split(" ", 1)[0])
            if mode == "close":
                conn.close()
            elif mode == "stall":
                stop.wait(0.5)
                conn.close()
            elif mode == "cutoff":
                conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 50\r\n\r\n{")
                conn.close()
            elif mode == "bad_json":
                conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 3\r\n\r\nnot")
                conn.close()
        finally:
            try:
                conn.close()
            except OSError:
                pass

    def serve():
        try:
            while not stop.is_set():
                try:
                    conn, _ = srv.accept()
                except socket.timeout:
                    continue
                conns.append(conn)
                ht = threading.Thread(target=handle, args=(conn,), daemon=True)
                handlers.append(ht)
                ht.start()
        finally:
            for ht in handlers:
                ht.join(timeout=2)
            for c in conns:
                try:
                    c.close()
                except OSError:
                    pass
            srv.close()

    t = threading.Thread(target=serve, daemon=True)
    t.start()
    return port, stop, t


class DiscogsCallSocketTests(unittest.TestCase):
    def _call_against_socket(self, mode, method):
        requests = []
        port, stop, t = _run_one_shot_socket_server(mode, requests)
        orig_open = crate._opener.open

        def fast_open(req, timeout=30):
            return orig_open(req, timeout=0.1)

        try:
            dc = crate.Discogs("tok")
            with mock.patch.object(crate, "API", f"http://127.0.0.1:{port}"), \
                 mock.patch.object(crate._opener, "open", side_effect=fast_open), \
                 mock.patch("time.sleep"):
                with self.assertRaises(RuntimeError) as ctx:
                    dc.call(method, "/test")
            return requests, str(ctx.exception)
        finally:
            stop.set()
            t.join(timeout=2)

    def test_mutating_methods_do_not_retry_on_close_stall_cutoff_or_bad_json(self):
        for method in ("POST", "DELETE"):
            for mode in ("close", "stall", "cutoff", "bad_json"):
                with self.subTest(method=method, mode=mode):
                    requests, msg = self._call_against_socket(mode, method)
                    self.assertEqual(requests, [method])
                    self.assertIn("may have been added or removed", msg)

    def test_get_retries_then_raises_runtime_error(self):
        for mode in ("close", "stall", "cutoff", "bad_json"):
            with self.subTest(mode=mode):
                requests, _ = self._call_against_socket(mode, "GET")
                self.assertEqual(requests, ["GET", "GET", "GET"])


class ResilienceAndRateLimitTests(unittest.TestCase):
    def test_cmd_add_timeout_on_row_2_warns_and_adds_row_3(self):
        dc = crate.Discogs("tok")
        dc._user = "u"
        responses = []
        for inst in (101, 103):
            r = mock.MagicMock()
            r.headers = {}
            r.read.return_value = f'{{"instance_id": {inst}}}'.encode()
            r.__enter__.return_value = r
            r.__exit__.return_value = False
            responses.append(r)

        def fake_open(req, timeout=30):
            if "/releases/2" in req.full_url:
                raise TimeoutError("timed out")
            return responses.pop(0)

        with tempfile.TemporaryDirectory() as tmp:
            old_cwd = os.getcwd()
            os.chdir(tmp)
            try:
                review = Path(tmp) / "review.csv"
                review.write_text(
                    "input,status,pick,c1,c2,c3,c4\n"
                    "row1,ok,r1,,,\n"
                    "row2,ok,r2,,,\n"
                    "row3,ok,r3,,,\n",
                    encoding="utf-8",
                )
                buf = io.StringIO()
                with mock.patch.object(crate, "client", return_value=dc), \
                     mock.patch.object(dc, "collection_index", return_value=(set(), set())), \
                     mock.patch.object(crate._opener, "open", side_effect=fake_open), \
                     mock.patch.object(dc, "is_vinyl", return_value=(True, None)), \
                     redirect_stdout(buf):
                    crate.cmd_add(SimpleNamespace(review=str(review), folder=1, yes=True))
                logs = list(Path(tmp).glob("added-*.csv"))
                self.assertEqual(len(logs), 1)
                with logs[0].open(newline="", encoding="utf-8") as f:
                    logged = list(csv.DictReader(f))
            finally:
                os.chdir(old_cwd)

        out = buf.getvalue()
        self.assertIn("may have been added", out)
        self.assertIn("2/3 added.", out)
        self.assertEqual([r["input"] for r in logged], ["row1", "row3"])

    def test_cmd_quick_find_error_prints_error_and_prompts_next(self):
        dc = mock.Mock()
        dc.username = "u"
        dc.collection_index.return_value = (set(), set())
        buf = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            old_cwd = os.getcwd()
            os.chdir(tmp)
            try:
                with mock.patch.object(crate, "client", return_value=dc), \
                     mock.patch.object(crate, "find", side_effect=[RuntimeError("GET /database/search -> HTTP 500:")]), \
                     mock.patch("builtins.input", side_effect=["A - B", ""]) as inp, \
                     redirect_stdout(buf):
                    crate.cmd_quick(SimpleNamespace(folder=1))
            finally:
                os.chdir(old_cwd)
        self.assertEqual(inp.call_count, 2)
        self.assertIn("HTTP 500", buf.getvalue())

    def test_main_turns_runtime_and_os_error_into_one_line_exit(self):
        for exc in (RuntimeError("boom"), OSError("disk full")):
            with self.subTest(exc=type(exc).__name__):
                err_buf = io.StringIO()
                with mock.patch.object(sys, "argv", ["crate.py", "dupes"]), \
                     mock.patch.object(crate, "cmd_dupes", side_effect=exc), \
                     redirect_stderr(err_buf):
                    with self.assertRaises(SystemExit) as ctx:
                        crate.main()
                msg = str(ctx.exception)
                self.assertTrue(msg)
                self.assertNotIn("\n", msg)
                self.assertIn(str(exc), msg)

    def test_ctrl_c_during_rate_limit_pause_keeps_finished_add_in_log(self):
        dc = crate.Discogs("tok")
        dc._user = "u"
        resp1 = mock.MagicMock()
        resp1.headers = {"X-Discogs-Ratelimit-Remaining": "2"}
        resp1.read.return_value = b'{"instance_id": 501}'
        resp1.__enter__.return_value = resp1
        resp1.__exit__.return_value = False

        with tempfile.TemporaryDirectory() as tmp:
            old_cwd = os.getcwd()
            os.chdir(tmp)
            try:
                review = Path(tmp) / "review.csv"
                review.write_text(
                    "input,status,pick,c1,c2,c3,c4\n"
                    "row1,ok,r1,,,\n"
                    "row2,ok,r2,,,\n",
                    encoding="utf-8",
                )
                buf = io.StringIO()
                with mock.patch.object(crate, "client", return_value=dc), \
                     mock.patch.object(dc, "collection_index", return_value=(set(), set())), \
                     mock.patch.object(crate._opener, "open", return_value=resp1), \
                     mock.patch.object(dc, "is_vinyl", return_value=(True, None)), \
                     mock.patch("time.sleep", side_effect=KeyboardInterrupt), \
                     redirect_stdout(buf):
                    with self.assertRaises(KeyboardInterrupt):
                        crate.cmd_add(SimpleNamespace(review=str(review), folder=1, yes=True))
                logs = list(Path(tmp).glob("added-*.csv"))
                self.assertEqual(len(logs), 1)
                with logs[0].open(newline="", encoding="utf-8") as f:
                    logged = list(csv.DictReader(f))
            finally:
                os.chdir(old_cwd)

        self.assertIn("Waiting for Discogs' rate limit...", buf.getvalue())
        self.assertEqual(len(logged), 1)
        self.assertEqual(logged[0]["input"], "row1")
        self.assertEqual(logged[0]["instance_id"], "501")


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
  pending[1].resolve({ ok: true, status: 200, json: async () => [{ ref: 'r2', label: 'r2 · B', owned: false, thumb: '' }] });
  await tick();
  // Resolve A second (stale)
  pending[0].resolve({ ok: true, status: 200, json: async () => [{ ref: 'r1', label: 'r1 · A', owned: false, thumb: '' }] });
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

  pending[2].resolve({ ok: true, status: 200, json: async () => ({ ok: true, id: 77 }) });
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


class SpreadsheetEncodingTests(unittest.TestCase):
    def _mock_dc(self):
        dc = mock.Mock()
        dc.username = "u"
        dc.collection_index.return_value = (set(), set())
        dc.collection_items.return_value = []
        dc.main_release.return_value = 202
        dc._add_with_master.return_value = (901, 2)
        return dc

    def test_outputs_write_utf8_sig_bom(self):
        dc = self._mock_dc()
        with tempfile.TemporaryDirectory() as tmp:
            old_cwd = os.getcwd()
            os.chdir(tmp)
            try:
                src = Path(tmp) / "list.txt"
                src.write_text("Weezer - Weezer\n", encoding="utf-8")
                with mock.patch.object(crate, "client", return_value=dc), \
                     mock.patch.object(crate, "find", return_value=[{**cand("m1", "Weezer - Weezer", master_id=1), "score": 0.95}]), \
                     redirect_stdout(io.StringIO()):
                    crate.cmd_match(SimpleNamespace(list=str(src)))
                    crate.cmd_dupes(SimpleNamespace())
                with redirect_stdout(io.StringIO()), crate.AddLog(1) as log:
                    log.write(10, 901, "Weezer - Weezer")

                self.assertTrue((Path(tmp) / "list.review.csv").read_bytes().startswith(b"\xef\xbb\xbf"))
                dupes = list(Path(tmp).glob("dupes-*.csv"))
                self.assertEqual(len(dupes), 1)
                self.assertTrue(dupes[0].read_bytes().startswith(b"\xef\xbb\xbf"))
                self.assertTrue(log.path.read_bytes().startswith(b"\xef\xbb\xbf"))
            finally:
                os.chdir(old_cwd)

    def test_add_and_undo_work_with_and_without_bom(self):
        for enc in ("utf-8", "utf-8-sig"):
            with self.subTest(encoding=enc):
                dc = self._mock_dc()
                with tempfile.TemporaryDirectory() as tmp:
                    old_cwd = os.getcwd()
                    os.chdir(tmp)
                    try:
                        review = Path(tmp) / "review.csv"
                        review.write_text(
                            "input,status,pick,c1,c2,c3,c4\n"
                            "Weezer - Weezer,CHECK,1,m2 · Weezer - Weezer,,,\n",
                            encoding=enc,
                        )
                        log_path = Path(tmp) / "added.csv"
                        log_path.write_text(
                            "release_id,instance_id,folder,input\n"
                            "202,901,1,Weezer - Weezer\n",
                            encoding=enc,
                        )
                        with mock.patch.object(crate, "client", return_value=dc), \
                             mock.patch("builtins.input", return_value="y"), \
                             redirect_stdout(io.StringIO()):
                            crate.cmd_add(SimpleNamespace(review=str(review), folder=1, yes=True))
                            crate.cmd_undo(SimpleNamespace(log=str(log_path)))
                        dc.main_release.assert_called_once_with(2)
                        dc._add_with_master.assert_called_once_with(202, 1, check_vinyl=False)
                        dc.remove.assert_called_once_with("202", "1", "901")
                    finally:
                        os.chdir(old_cwd)

    def test_add_resolves_mojibake_separator_in_candidate_cell(self):
        dc = self._mock_dc()
        with tempfile.TemporaryDirectory() as tmp:
            old_cwd = os.getcwd()
            os.chdir(tmp)
            try:
                review = Path(tmp) / "review.csv"
                review.write_text(
                    "input,status,pick,c1,c2,c3,c4\n"
                    "Weezer - Weezer,CHECK,1,m2 Â· Weezer - Weezer,,,\n",
                    encoding="utf-8-sig",
                )
                buf = io.StringIO()
                with mock.patch.object(crate, "client", return_value=dc), \
                     redirect_stdout(buf):
                    crate.cmd_add(SimpleNamespace(review=str(review), folder=1, yes=True))
                dc.main_release.assert_called_once_with(2)
                dc._add_with_master.assert_called_once_with(202, 1, check_vinyl=False)
                self.assertIn("1/1 added.", buf.getvalue())
            finally:
                os.chdir(old_cwd)

    def test_cp1252_files_exit_with_csv_utf8_hint(self):
        dc = self._mock_dc()
        bad_bytes = b"input,status,pick,c1\nWeezer,CHECK,1,m2 \xb7 Weezer\n"
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "bad.csv"
            p.write_bytes(bad_bytes)
            with mock.patch.object(crate, "client", return_value=dc):
                for fn, args in (
                    (crate.cmd_match, SimpleNamespace(list=str(p))),
                    (crate.cmd_add, SimpleNamespace(review=str(p), folder=1, yes=True)),
                    (crate.cmd_undo, SimpleNamespace(log=str(p))),
                ):
                    with self.subTest(cmd=fn.__name__):
                        with self.assertRaises(SystemExit) as ctx:
                            fn(args)
                        self.assertIn("save it as CSV UTF-8", str(ctx.exception))

    def test_match_skips_comment_on_bom_prefixed_first_line(self):
        dc = self._mock_dc()
        seen = []

        def fake_find(_dc, line):
            seen.append(line)
            return [{**cand("m1", line, master_id=1), "score": 0.95}]

        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "list.txt"
            src.write_bytes("\ufeff# my crate\nWeezer - Weezer\n".encode("utf-8"))
            with mock.patch.object(crate, "client", return_value=dc), \
                 mock.patch.object(crate, "find", side_effect=fake_find), \
                 redirect_stdout(io.StringIO()):
                crate.cmd_match(SimpleNamespace(list=str(src)))
        self.assertEqual(seen, ["Weezer - Weezer"])


if __name__ == "__main__":
    unittest.main()
