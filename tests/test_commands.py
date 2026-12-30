import csv
import io
import os
import sys
import tempfile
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


if __name__ == "__main__":
    unittest.main()
