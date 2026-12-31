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
            if path == "/users/u/collection/folders/0/releases":
                return {"releases": [], "pagination": {"pages": 1}}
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
                ("GET", "/users/u/collection/folders/0/releases"),  # one duplicate check per run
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


class SearchOrderAndVinylFilter(unittest.TestCase):
    def test_c10_structured_release_beats_loose_freetext_master(self):
        calls = []

        def search(kind, **params):
            calls.append((kind, params))
            if kind == "master" and "q" in params:
                return [{"id": 8, "title": "Other Band - Something Else"}]
            if kind == "release" and "artist" in params:
                return [{"id": 60, "title": "Local Band - First 7 Inch"}]
            return []

        dc = mock.Mock()
        dc.search.side_effect = search
        cands = crate._search(dc, "Local Band - First 7 Inch")
        self.assertEqual([c["ref"] for c in cands], ["r60"])
        self.assertEqual(
            calls,
            [
                ("master", {"artist": "Local Band", "release_title": "First 7 Inch"}),
                ("release", {"artist": "Local Band", "release_title": "First 7 Inch", "format": "Vinyl"}),
            ],
        )

    def test_c10_strong_first_search_makes_one_request(self):
        dc = mock.Mock()
        dc.search.return_value = [{"id": 1, "title": "Artist - Album"}]
        cands = crate.find(dc, "Artist - Album")
        self.assertEqual([c["ref"] for c in cands], ["m1"])
        dc.search.assert_called_once_with("master", artist="Artist", release_title="Album")

    def test_c10_weak_first_match_continues_and_keeps_best_if_all_weak(self):
        def search_all_weak(kind, **params):
            if kind == "master" and "artist" in params:
                return [{"id": 1, "title": "Zzzzz - Qqqqq"}]
            if kind == "release" and "artist" in params:
                return [{"id": 2, "title": "Xxxxx - Yyyyy"}]
            if kind == "master" and "q" in params:
                return [{"id": 3, "title": "Artist - Zzzzzzzzzz"}]
            if kind == "release" and "q" in params:
                return [{"id": 4, "title": "Wwwww - Vvvvv"}]
            return []

        dc = mock.Mock()
        dc.search.side_effect = search_all_weak
        cands = crate._search(dc, "Artist - Album")
        self.assertEqual([c["ref"] for c in cands], ["m3"])
        self.assertEqual(dc.search.call_count, 4)

    def test_c11a_drops_non_vinyl_without_master_and_offers_vinyl_only(self):
        def search(kind, **params):
            if kind == "release":
                return [
                    {"id": 70 + i, "title": "A - B", "format": ["CD"]} for i in range(4)
                ] + [{"id": 79, "title": "A - B", "format": ["Vinyl"]}]
            return []

        dc = mock.Mock()
        dc.search.side_effect = search
        cands = crate._search(dc, "A - B")
        self.assertEqual([c["ref"] for c in cands], ["r79"])

    def test_c11b_release_with_master_resolves_to_master_even_if_cd(self):
        def search(kind, **params):
            if kind == "release":
                return [{"id": 90, "title": "A - B", "format": ["CD"], "master_id": 9}]
            return []

        dc = mock.Mock()
        dc.search.side_effect = search
        cands = crate._search(dc, "A - B")
        self.assertEqual(len(cands), 1)
        self.assertEqual(cands[0]["ref"], "m9")
        self.assertEqual(cands[0]["master_id"], 9)
        self.assertIsNone(cands[0]["release_id"])

    def test_c11_keeps_release_without_format_list(self):
        def search(kind, **params):
            if kind == "release":
                return [
                    {"id": 81, "title": "A - B"},
                    {"id": 82, "title": "A - B", "format": []},
                ]
            return []

        dc = mock.Mock()
        dc.search.side_effect = search
        cands = crate._search(dc, "A - B")
        self.assertEqual([c["ref"] for c in cands], ["r81", "r82"])

    def test_c11_release_searches_send_format_vinyl(self):
        dc = mock.Mock()
        dc.search.return_value = []
        crate._search(dc, "A - B")
        release_calls = [c for c in dc.search.call_args_list if c.args[0] == "release"]
        self.assertEqual(len(release_calls), 2)
        for c in release_calls:
            self.assertEqual(c.kwargs.get("format"), "Vinyl")

        dc.search.reset_mock()
        crate.find_hinted(dc, "A - B", ["XL"])
        dc.search.assert_called_once()
        self.assertEqual(dc.search.call_args.args[0], "release")
        self.assertEqual(dc.search.call_args.kwargs.get("format"), "Vinyl")

    def test_c11_find_hinted_filters_non_vinyl_without_master(self):
        dc = mock.Mock()
        dc.search.return_value = [
            {"id": 10, "title": "A - B", "format": ["CD"]},
            {"id": 11, "title": "A - B", "format": ["CD"], "master_id": 5},
            {"id": 12, "title": "A - B"},
        ]
        cands = crate.find_hinted(dc, "A - B", ["XL"])
        self.assertEqual([c["ref"] for c in cands], ["m5", "r12"])


class TypoCorrectedMatchAndAdd(unittest.TestCase):
    def test_c4_unrelated_spell_fix_is_not_prepicked(self):
        def search(kind, **params):
            if kind == "master" and params.get("artist") == "Taylor Swift":
                return [{"id": 5, "title": "Taylor Swift - 1989", "year": "2014"}]
            return []

        dc = mock.Mock()
        dc.search.side_effect = search
        with mock.patch.object(crate, "spell_fix", return_value="Taylor Swift - 1989"):
            cands = crate.find(dc, "Zzyzx Road Band - Live At Bob's Barn")

        self.assertEqual([c["ref"] for c in cands], ["m5"])
        self.assertFalse(crate.is_confident(cands))
        status, pick = crate._match_status(cands, (set(), set()), set(), "")
        self.assertEqual((status, pick), ("CHECK", ""))

    def test_c4_close_spell_fix_can_still_be_ok_and_keeps_discogs_order(self):
        def search(kind, **params):
            if kind == "master" and params.get("artist") == "Chuck Mangione":
                return [
                    {"id": 10, "title": "Chuck Mangione - Feels So Good", "year": "1977"},
                    {"id": 11, "title": "Chuck Mangione - Feels So Good (Live)", "year": "1978"},
                ]
            return []

        dc = mock.Mock()
        dc.search.side_effect = search
        with mock.patch.object(crate, "spell_fix", return_value="Chuck Mangione - Feels So Good"):
            cands = crate.find(dc, "chuck magione - feels so good")

        self.assertEqual([c["ref"] for c in cands], ["m10", "m11"])
        self.assertTrue(crate.is_confident(cands))
        status, pick = crate._match_status(cands, (set(), set()), set(), "")
        self.assertEqual((status, pick), ("ok", "1"))

    def test_c5_cell_ref_all_label_forms_and_damaged_separator(self):
        for ref, mid, rid in (("m5", 5, None), ("r42", None, 42)):
            for fixed in (None, "Corrected - Title"):
                for year in ("", "1977"):
                    c = crate._cand(ref, "Artist - Title", year, 0.9, 0.9, mid, rid, "")
                    if fixed:
                        c["fixed"] = fixed
                    cell = crate.label(c)
                    self.assertEqual(crate._cell_ref(cell), ref, f"failed for {cell!r}")

        self.assertEqual(crate._cell_ref("✎ m5 - Taylor Swift - 1989"), "m5")
        self.assertEqual(crate._cell_ref("✎ r42  Artist - Title"), "r42")

    def test_c5_match_pick_1_and_add_corrected_candidate(self):
        dc = crate.Discogs("token")
        dc._user = "u"
        added_calls = []

        def search(kind, **params):
            if kind == "master" and params.get("artist") == "Chuck Mangione":
                return [{"id": 10, "title": "Chuck Mangione - Feels So Good", "year": "1977"}]
            return []

        def call(method, path, params=None):
            added_calls.append((method, path))
            if path == "/masters/10":
                return {"main_release": 100}
            if path == "/releases/100":
                return {"formats": [{"name": "Vinyl"}], "master_id": 10}
            if path == "/users/u/collection/folders/1/releases/100":
                return {"instance_id": 777}
            raise AssertionError(f"unexpected call {method} {path}")

        dc.search = search
        dc.collection_index = lambda: (set(), set())
        dc.call = call

        with tempfile.TemporaryDirectory() as tmp:
            lst = Path(tmp) / "want.txt"
            lst.write_text("chuck magione - feels so good\n", encoding="utf-8")
            old_cwd = os.getcwd()
            os.chdir(tmp)
            try:
                with mock.patch.object(crate, "client", return_value=dc), \
                     mock.patch.object(crate, "spell_fix", return_value="Chuck Mangione - Feels So Good"), \
                     redirect_stdout(io.StringIO()):
                    crate.cmd_match(SimpleNamespace(list=str(lst)))
                    review = lst.with_suffix(".review.csv")
                    with open(review, newline="", encoding="utf-8") as f:
                        rows = list(csv.DictReader(f))
                    self.assertEqual(rows[0]["status"], "ok")
                    self.assertEqual(rows[0]["pick"], "1")
                    self.assertTrue(rows[0]["c1"].startswith("✎ m10 · "))
                    crate.cmd_add(SimpleNamespace(review=str(review), folder=1, yes=True))
            finally:
                os.chdir(old_cwd)

        self.assertEqual(
            added_calls,
            [
                ("GET", "/masters/10"),
                ("GET", "/releases/100"),
                ("POST", "/users/u/collection/folders/1/releases/100"),
            ],
        )


class MatchConfidenceAndScripts(unittest.TestCase):
    C6_PAIRS = [
        ("Кино - Группа крови", "Аквариум - Радио Африка"),
        ("坂本龍一 - 音楽図鑑", "山下達郎 - 僕の中の少年"),
        ("King Gizzard And The Lizard Wizard - K.G.", "King Gizzard And The Lizard Wizard - L.W."),
        ("Creedence Clearwater Revival - Pendulum", "Creedence Clearwater Revival - Green River"),
        ("Queen - Greatest Hits", "Queen - Greatest Hits II"),
    ]

    def test_norm_preserves_non_latin_and_strips_accents(self):
        self.assertEqual(crate.norm("Кино - Группа крови"), "кино группа крови")
        self.assertEqual(crate.norm("坂本龍一 - 音楽図鑑"), "坂本龍一 音楽図鑑")
        self.assertEqual(crate.norm("Café del Mar (2)"), "cafe del mar")

    def test_similarity_empty_side_scores_zero(self):
        self.assertEqual(crate.similarity("", ""), 0.0)
        self.assertEqual(crate.similarity("Artist - Title", ""), 0.0)
        self.assertEqual(crate.similarity("", "Artist - Title"), 0.0)
        self.assertEqual(crate.similarity("...", "???"), 0.0)

    def test_c6_wrong_pairs_are_not_confident(self):
        for typed, discogs_title in self.C6_PAIRS:
            with self.subTest(typed=typed, discogs_title=discogs_title):
                dc = mock.Mock()
                dc.search.return_value = [{"id": 1, "title": discogs_title}]
                cands = crate._search(dc, typed)
                self.assertEqual(len(cands), 1)
                self.assertFalse(crate.is_confident(cands))
                self.assertEqual(
                    crate._match_status(cands, (set(), set()), set(), ""),
                    ("CHECK", ""),
                )

    def test_c6_self_matches_are_confident(self):
        for typed, _ in self.C6_PAIRS:
            with self.subTest(typed=typed):
                dc = mock.Mock()
                dc.search.return_value = [{"id": 1, "title": typed}]
                cands = crate._search(dc, typed)
                self.assertEqual(len(cands), 1)
                self.assertTrue(crate.is_confident(cands))
                self.assertEqual(
                    crate._match_status(cands, (set(), set()), set(), ""),
                    ("ok", "1"),
                )

    def test_numbers_and_roman_numerals_must_match_in_title(self):
        for typed, discogs_title in [
            ("Led Zeppelin - Led Zeppelin II", "Led Zeppelin - Led Zeppelin III"),
            ("Artist - Part 2", "Artist - Part 3"),
            ("Artist - Greatest Hits", "Artist - Greatest Hits 2"),
        ]:
            with self.subTest(typed=typed, discogs_title=discogs_title):
                dc = mock.Mock()
                dc.search.return_value = [{"id": 1, "title": discogs_title}]
                cands = crate._search(dc, typed)
                self.assertFalse(crate.is_confident(cands))

        for typed in ("Artist - Part II", "Artist - 1989"):
            with self.subTest(typed=typed):
                dc = mock.Mock()
                dc.search.return_value = [{"id": 1, "title": typed}]
                cands = crate._search(dc, typed)
                self.assertTrue(crate.is_confident(cands))

    def test_find_hinted_detail_numbers_do_not_break_confidence(self):
        dc = mock.Mock()
        dc.search.return_value = [
            {"id": 10, "title": "Artist - Album", "label": ["XL"], "catno": "XL123", "format": ["Vinyl", "LP"]}
        ]
        cands = crate.find_hinted(dc, "Artist - Album", ["XL123"])
        self.assertTrue(crate.is_confident(cands))

    def test_norm_strips_apostrophes_without_splitting_words(self):
        for apostrophe in ("'", "\u2019", "\u2018"):
            with self.subTest(apostrophe=apostrophe):
                self.assertEqual(crate.norm(f"I{apostrophe}m Your Man"), "im your man")
                self.assertEqual(crate.norm(f"Don{apostrophe}t"), "dont")

    def test_apostrophe_omitted_title_is_confident(self):
        typed = "Leonard Cohen - Im Your Man"
        for apostrophe in ("'", "\u2019", "\u2018"):
            discogs_title = f"Leonard Cohen - I{apostrophe}m Your Man"
            with self.subTest(discogs_title=discogs_title):
                dc = mock.Mock()
                dc.search.return_value = [{"id": 1, "title": discogs_title}]
                cands = crate._search(dc, typed)
                self.assertTrue(crate._split_confident(typed, discogs_title))
                self.assertTrue(crate.is_confident(cands))
                self.assertEqual(
                    crate._match_status(cands, (set(), set()), set(), ""),
                    ("ok", "1"),
                )

    def test_norm_empty_fallback_similarity(self):
        self.assertEqual(crate.similarity("The The", "The The"), 1.0)
        self.assertEqual(crate.similarity("The The", "The The (2)"), 1.0)
        self.assertEqual(crate.similarity("÷", "÷"), 1.0)
        self.assertEqual(crate.similarity("The The", "The Doors"), 0.0)
        self.assertEqual(crate.similarity("÷", "×"), 0.0)
        self.assertEqual(crate.similarity("...", "???"), 0.0)
        self.assertEqual(crate.similarity("", ""), 0.0)
        self.assertEqual(crate.similarity("Artist - Title", ""), 0.0)
        self.assertEqual(crate.similarity("", "Artist - Title"), 0.0)

    def test_norm_empty_side_exact_matches_are_confident(self):
        for typed, discogs_title in [
            ("The The - Soul Mining", "The The - Soul Mining"),
            ("The The - Soul Mining", "The The (2) - Soul Mining"),
            ("Ed Sheeran - ÷", "Ed Sheeran - ÷"),
        ]:
            with self.subTest(typed=typed, discogs_title=discogs_title):
                dc = mock.Mock()
                dc.search.return_value = [{"id": 1, "title": discogs_title}]
                cands = crate._search(dc, typed)
                self.assertTrue(crate._split_confident(typed, discogs_title))
                self.assertTrue(crate.is_confident(cands))
                self.assertEqual(
                    crate._match_status(cands, (set(), set()), set(), ""),
                    ("ok", "1"),
                )

    def test_norm_empty_side_mismatches_are_not_confident(self):
        for typed, discogs_title in [
            ("The The - Soul Mining", "The Doors - Soul Mining"),
            ("The The - Soul Mining", "The - Soul Mining"),
            ("Ed Sheeran - ÷", "Ed Sheeran - ×"),
        ]:
            with self.subTest(typed=typed, discogs_title=discogs_title):
                dc = mock.Mock()
                dc.search.return_value = [{"id": 1, "title": discogs_title}]
                cands = crate._search(dc, typed)
                self.assertFalse(crate._split_confident(typed, discogs_title))
                self.assertFalse(crate.is_confident(cands))
                self.assertEqual(
                    crate._match_status(cands, (set(), set()), set(), ""),
                    ("CHECK", ""),
                )


if __name__ == "__main__":
    unittest.main()
