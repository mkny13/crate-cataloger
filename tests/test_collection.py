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


def release(release_id, master_id=None):
    basic = {"id": release_id}
    if master_id:
        basic["master_id"] = master_id
    return {"id": release_id, "basic_information": basic}


class CollectionReleases(unittest.TestCase):
    def discogs(self, responses):
        dc = crate.Discogs("token")
        dc._user = "u"
        calls = []

        def call(method, path, params):
            calls.append((method, path, params))
            return responses[params["page"] - 1]

        dc.call = call
        return dc, calls

    def test_items_and_index_consume_all_pages(self):
        responses = [
            {"releases": [release(1, 10)], "pagination": {"pages": 3}},
            {"releases": [release(2), release(3, 30)], "pagination": {"pages": 3}},
            {"releases": [release(4, 10)], "pagination": {"pages": 3}},
        ]
        dc, calls = self.discogs(responses)
        self.assertEqual([item["id"] for item in dc.collection_items()], [1, 2, 3, 4])
        self.assertEqual(len(calls), 3)

        dc, calls = self.discogs(responses)
        self.assertEqual(dc.collection_index(), ({1, 2, 3, 4}, {10, 30}))
        self.assertEqual(len(calls), 3)

    def test_empty_first_response_returns_empty_collections(self):
        dc, calls = self.discogs([None])
        self.assertEqual(dc.collection_items(), [])
        self.assertEqual(len(calls), 1)

        dc, calls = self.discogs([None])
        self.assertEqual(dc.collection_index(), (set(), set()))
        self.assertEqual(len(calls), 1)


class Dedupe(unittest.TestCase):
    def test_keeps_first_master_and_distinct_release_references(self):
        cands = [
            {"ref": "r1", "master_id": 7},
            {"ref": "r2", "master_id": 7},
            {"ref": "r3", "master_id": None},
            {"ref": "r4", "master_id": None},
        ]
        self.assertEqual([c["ref"] for c in crate._dedupe(cands)], ["r1", "r3", "r4"])

    def test_find_prefers_fixed_candidates_and_limits_results(self):
        initial = [
            {"ref": "m1", "master_id": 1, "score": 0.2},
            {"ref": "r3", "master_id": None, "score": 0.1},
            {"ref": "r4", "master_id": None, "score": 0.1},
            {"ref": "r5", "master_id": None, "score": 0.1},
            {"ref": "r6", "master_id": None, "score": 0.1},
        ]
        fixed = [
            {"ref": "m2", "master_id": 2, "score": 0.9},
            {"ref": "r1", "master_id": 1, "score": 0.8},
        ]
        with mock.patch.object(crate, "_search", side_effect=[initial, fixed]), \
             mock.patch.object(crate, "spell_fix", return_value="corrected"):
            cands = crate.find(mock.Mock(), "misspelled")

        self.assertEqual([c["ref"] for c in cands], ["m2", "r1", "r3", "r4"])
        self.assertEqual(cands[0]["fixed"], "corrected")
        self.assertLessEqual(len(cands), crate.N_CANDIDATES)


class VinylOnly(unittest.TestCase):
    def discogs(self, responder):
        dc = crate.Discogs("token")
        dc._user = "u"
        calls = []

        def call(method, path, params=None):
            calls.append((method, path, params))
            return responder(method, path, params)

        dc.call = call
        return dc, calls

    def test_is_vinyl(self):
        def responder(method, path, params):
            if path == "/releases/10":
                return {"formats": [{"name": "Vinyl"}], "master_id": 5}
            if path == "/releases/11":
                return {"formats": [{"name": "CD"}], "master_id": 5}
            return None

        dc, calls = self.discogs(responder)
        self.assertEqual(dc.is_vinyl(10), (True, 5))
        self.assertEqual(dc.is_vinyl(11), (False, 5))
        with self.assertRaisesRegex(RuntimeError, "Release 12 not found"):
            dc.is_vinyl(12)
        with self.assertRaises(ValueError):
            dc.is_vinyl("bad")
        self.assertEqual(len(calls), 3)

    def test_main_release_vinyl(self):
        def responder(method, path, params):
            if path == "/masters/50":
                return {"main_release": 100}
            if path == "/releases/100":
                return {"formats": [{"name": "Vinyl"}], "master_id": 50}
            raise AssertionError(f"unexpected call {method} {path}")

        dc, calls = self.discogs(responder)
        self.assertEqual(dc.main_release(50), 100)
        self.assertEqual([c[1] for c in calls], ["/masters/50", "/releases/100"])

    def test_main_release_non_vinyl_swaps_for_most_collected_vinyl(self):
        def responder(method, path, params):
            if path == "/masters/50":
                return {"main_release": 100}
            if path == "/releases/100":
                return {"formats": [{"name": "CD"}], "master_id": 50}
            if path == "/masters/50/versions":
                self.assertEqual(params, {"format": "Vinyl", "per_page": 100})
                return {
                    "versions": [
                        {"id": 201},
                        {"id": 202, "stats": {"community": {"in_collection": 42}}},
                        {"id": 203, "stats": {"community": {"in_collection": 7}}},
                    ]
                }
            raise AssertionError(f"unexpected call {method} {path}")

        dc, calls = self.discogs(responder)
        self.assertEqual(dc.main_release(50), 202)
        self.assertEqual(
            [c[1] for c in calls],
            ["/masters/50", "/releases/100", "/masters/50/versions"],
        )

    def test_main_release_no_vinyl_version_raises(self):
        def responder(method, path, params):
            if path == "/masters/50":
                return {"main_release": 100}
            if path == "/releases/100":
                return {"formats": [{"name": "File"}], "master_id": 50}
            if path == "/masters/50/versions":
                return {"versions": []}
            raise AssertionError(f"unexpected call {method} {path}")

        dc, _ = self.discogs(responder)
        with self.assertRaisesRegex(RuntimeError, "Master 50 has no vinyl release"):
            dc.main_release(50)

    def test_add_refuses_non_vinyl(self):
        def responder(method, path, params):
            if path == "/releases/100":
                return {"formats": [{"name": "CD"}], "master_id": 50}
            raise AssertionError(f"unexpected call {method} {path}")

        dc, calls = self.discogs(responder)
        with self.assertRaisesRegex(
            RuntimeError,
            r"Release 100 isn't vinyl \(this collection is vinyl only\); pick a vinyl pressing or its master \(m<id>\)",
        ):
            dc.add(100, 1)
        self.assertEqual(calls, [("GET", "/releases/100", None)])

    def test_add_accepts_vinyl(self):
        def responder(method, path, params):
            if path == "/releases/100":
                return {"formats": [{"name": "Vinyl"}], "master_id": 50}
            if path == "/users/u/collection/folders/1/releases/100":
                return {"instance_id": 999}
            raise AssertionError(f"unexpected call {method} {path}")

        dc, calls = self.discogs(responder)
        self.assertEqual(dc.add(100, 1), 999)
        self.assertEqual(
            [c[:2] for c in calls],
            [("GET", "/releases/100"), ("POST", "/users/u/collection/folders/1/releases/100")],
        )

    def test_add_by_master_makes_three_requests(self):
        def responder(method, path, params):
            if path == "/masters/50":
                return {"main_release": 100}
            if path == "/releases/100":
                return {"formats": [{"name": "Vinyl"}], "master_id": 50}
            if path == "/users/u/collection/folders/1/releases/100":
                return {"instance_id": 999}
            raise AssertionError(f"unexpected call {method} {path}")

        dc, calls = self.discogs(responder)
        with tempfile.TemporaryDirectory() as tmp:
            review = Path(tmp) / "list.review.csv"
            with open(review, "w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerow(["input", "status", "pick", "c1", "c2", "c3", "c4"])
                w.writerow(["Artist - Album", "ok", "1", "m50 · Artist - Album", "", "", ""])
            old_cwd = os.getcwd()
            os.chdir(tmp)
            try:
                with mock.patch.object(crate, "client", return_value=dc), \
                     redirect_stdout(io.StringIO()):
                    crate.cmd_add(SimpleNamespace(review=str(review), folder=1, yes=True))
            finally:
                os.chdir(old_cwd)
        self.assertEqual(
            [c[:2] for c in calls],
            [
                ("GET", "/masters/50"),
                ("GET", "/releases/100"),
                ("POST", "/users/u/collection/folders/1/releases/100"),
            ],
        )


class DashSearch(unittest.TestCase):
    def test_spell_fix_strips_spaced_long_dashes(self):
        seen_urls = []

        class _Resp:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self):
                return b'{"results": [{"artistName": "A", "collectionName": "B"}]}'

        def fake_urlopen(url, timeout=8):
            seen_urls.append(url)
            return _Resp()

        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            crate.spell_fix("A \u2013 B")
            crate.spell_fix("A \u2014 B")

        self.assertEqual(len(seen_urls), 2)
        for url in seen_urls:
            self.assertIn("term=A+B", url)

    def test_first_hit_strips_spaced_long_dashes(self):
        for dash in ("\u2013", "\u2014"):
            dc = mock.Mock()
            dc.search.return_value = []
            crate._first_hit(dc, f"A {dash} B")
            q_calls = [c.kwargs["q"] for c in dc.search.call_args_list if "q" in c.kwargs]
            self.assertEqual(q_calls, ["A B", "A B"])


if __name__ == "__main__":
    unittest.main()
