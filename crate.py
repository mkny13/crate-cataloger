#!/usr/bin/env python3
"""
crate.py - add records to your Discogs collection by typing titles.

No third-party packages: plain Python 3.8+ (macOS, Linux, Android/Termux).

Commands
  setup                 save your Discogs personal access token
  quick                 type a title, press Enter to accept the match, it's added immediately
  match LIST.txt        batch: match every line, write LIST.review.csv for you to check
  add REVIEW.csv        add every row that has something in the "pick" column
  undo LOG.csv          remove everything a previous quick/add/serve run added
  serve                 web UI for quick mode, reachable from a phone on your LAN (key-protected)
  dupes                 list albums you own more than once, write dupes-<timestamp>.csv

Input lines look like "Artist - Title" (any dash works). A bare title also
works, but it's less accurate. Blank lines and lines starting with # are skipped.
"""
import argparse
import csv
import difflib
import getpass
import hmac
import http.client
import json
import os
import secrets
import socket
import threading
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

API = "https://api.discogs.com"
UA = "CrateToDiscogs/1.0 +https://github.com/mkny13/crate-cataloger"
TOKEN_FILE = Path.home() / ".config" / "crate-to-discogs" / "token"
DEFAULT_FOLDER = 1  # 1 = "Uncategorized"; folder 0 ("All") can't be added to
N_CANDIDATES = 4
FIX_BELOW = 0.55    # below this top score (or no results), try typo correction
CONFIDENT = 0.80    # similarity needed for an automatic pick in batch mode
MARGIN = 0.05       # ...and it must beat the runner-up by this much
MAX_BODY = 4096     # largest request body `serve` will read


# ---------------------------------------------------------------- API client

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow redirects: urllib would resend the Authorization header to the new host."""
    def redirect_request(self, *a, **kw):
        return None


_opener = urllib.request.build_opener(_NoRedirect)


def _id(value, name, minimum=1):
    """Ids go into URL paths, so only plain integers (>= minimum) may through."""
    text = str(value).strip()
    # int() would also take "1_0", "+5" and non-ASCII digits, so check the shape first.
    if not (text.isascii() and text.isdigit()):
        raise ValueError(f"{name} must be a whole number, got {value!r}")
    n = int(text)
    if n < minimum:
        raise ValueError(f"{name} must be >= {minimum}, got {n}")
    return n


class Discogs:
    def __init__(self, token):
        self._auth = "Discogs token" "=" + token  # Discogs' Authorization scheme
        self._user = None
        self._wait_until = 0.0

    def _wait_for_pace(self):
        wait = self._wait_until - time.monotonic()
        self._wait_until = 0.0
        if wait > 0:
            print("Waiting for Discogs' rate limit...")
            time.sleep(wait)

    @staticmethod
    def _retry_network_error(method, path, attempt, e):
        detail = e.reason if isinstance(e, urllib.error.URLError) else e
        if method != "GET":
            raise RuntimeError(
                f"Network error during {method} {path}: {detail} "
                "(the record may have been added or removed; check Discogs)"
            )
        if attempt < 2:
            time.sleep(3)
            return
        raise RuntimeError(f"Network error: {detail}")

    def call(self, method, path, params=None):
        self._wait_for_pace()
        url = API + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        for attempt in range(6):
            req = urllib.request.Request(
                url,
                method=method,
                data=b"" if method == "POST" else None,
                headers={"User-Agent": UA,
                         "Authorization": self._auth},
            )
            try:
                with _opener.open(req, timeout=30) as resp:
                    self._pace(resp.headers)
                    body = resp.read()
                    return json.loads(body) if body else {}
            except urllib.error.HTTPError as e:
                if self._retry_http_error(e, method, path, attempt):
                    continue
                return None
            except (OSError, http.client.HTTPException, json.JSONDecodeError) as e:
                self._retry_network_error(method, path, attempt, e)
        raise RuntimeError("Still rate-limited after several retries; try again in a minute.")

    @staticmethod
    def _retry_http_error(e, method, path, attempt):
        """True = rate-limited, waited, retry; False = 404 (caller returns None); else raises.
        Always closes the error response."""
        try:
            if e.code == 429:
                time.sleep(15 * (attempt + 1))
                return True
            if e.code == 404:
                return False
            detail = e.read()[:300].decode("utf-8", "replace")
            if e.code == 401:
                sys.exit("Discogs rejected the token (401). Run: python3 crate.py setup")
            raise RuntimeError(f"{method} {path} -> HTTP {e.code}: {detail}")
        finally:
            e.close()

    def _pace(self, headers):
        # 60 requests/min window. Slow down before the next request, not after this reply,
        # so an interrupt during the pause never loses a finished add from the undo log.
        rem = headers.get("X-Discogs-Ratelimit-Remaining")
        if rem is not None and rem.isdigit() and int(rem) <= 3:
            self._wait_until = time.monotonic() + 20

    @property
    def username(self):
        if not self._user:
            self._user = self.call("GET", "/oauth/identity")["username"]
        return self._user

    def search(self, kind, **params):
        params = {k: v for k, v in params.items() if v}
        res = self.call("GET", "/database/search", {"type": kind, "per_page": 10, **params})
        return (res or {}).get("results", [])

    def is_vinyl(self, release_id):
        """Return (is_vinyl, master_id) for a release; raises if not found."""
        release_id = _id(release_id, "release_id")
        r = self.call("GET", f"/releases/{release_id}")
        if not r:
            raise RuntimeError(f"Release {release_id} not found")
        return any(f.get("name") == "Vinyl" for f in r.get("formats", [])), r.get("master_id")

    def vinyl_version(self, master_id):
        """Most-collected vinyl release of a master."""
        master_id = _id(master_id, "master_id")
        res = self.call("GET", f"/masters/{master_id}/versions", {"format": "Vinyl", "per_page": 100})
        vs = (res or {}).get("versions", [])
        if not vs:
            raise RuntimeError(f"Master {master_id} has no vinyl release")
        return max(
            vs,
            key=lambda v: ((v.get("stats") or {}).get("community") or {}).get("in_collection", 0),
        )["id"]

    def main_release(self, master_id):
        """Main release of a master, swapped for a vinyl version if the main one isn't vinyl."""
        master_id = _id(master_id, "master_id")
        m = self.call("GET", f"/masters/{master_id}")
        if not m or not m.get("main_release"):
            raise RuntimeError(f"Master {master_id} not found or has no main release")
        return m["main_release"] if self.is_vinyl(m["main_release"])[0] else self.vinyl_version(master_id)

    def _collection_releases(self):
        """Yield every collection instance from the user's All folder."""
        page = 1
        while True:
            res = self.call("GET", f"/users/{self.username}/collection/folders/0/releases",
                            {"per_page": 100, "page": page})
            if not res:
                break
            yield from res.get("releases", [])
            pages = res.get("pagination", {}).get("pages", 1)
            if page >= pages:
                break
            page += 1

    def collection_index(self):
        """Sets of release ids and master ids already in the collection."""
        releases, masters = set(), set()
        for item in self._collection_releases():
            bi = item.get("basic_information", {})
            releases.add(item.get("id") or bi.get("id"))
            if bi.get("master_id"):
                masters.add(bi["master_id"])
        return releases, masters

    def collection_items(self):
        """Every collection instance (a release owned twice appears twice)."""
        return list(self._collection_releases())

    def _add_with_master(self, release_id, folder, check_vinyl=True):
        """Add a vinyl release to folder; return (instance_id, master_id)."""
        release_id, folder = _id(release_id, "release_id"), _id(folder, "folder", minimum=1)
        master_id = None
        if check_vinyl:
            vinyl, master_id = self.is_vinyl(release_id)
            if not vinyl:
                raise RuntimeError(
                    f"Release {release_id} isn't vinyl (this collection is vinyl only); "
                    "pick a vinyl pressing or its master (m<id>)"
                )
        res = self.call("POST", f"/users/{self.username}/collection/folders/{folder}/releases/{release_id}")
        instance_id = (res or {}).get("instance_id")
        if not instance_id:
            raise RuntimeError(f"Could not add release {release_id} to folder {folder} (not found or no instance id)")
        return instance_id, master_id

    def add(self, release_id, folder, check_vinyl=True):
        return self._add_with_master(release_id, folder, check_vinyl=check_vinyl)[0]

    def remove(self, release_id, folder, instance_id):
        release_id, instance_id = _id(release_id, "release_id"), _id(instance_id, "instance_id")
        folder = _id(folder, "folder", minimum=0)
        res = self.call("DELETE", f"/users/{self.username}/collection/folders/{folder}"
                                  f"/releases/{release_id}/instances/{instance_id}")
        if res is None:
            raise RuntimeError(f"Copy {instance_id} of release {release_id} wasn't found in folder {folder}")


# ---------------------------------------------------------------- matching

def _clean_base(s):
    s = "".join(ch for ch in unicodedata.normalize("NFKD", s) if not unicodedata.combining(ch))
    s = s.lower()
    s = re.sub(r"\(\d+\)", "", s)          # Discogs artist disambiguators: "Nirvana (2)"
    return re.sub(r"\s+", " ", s).strip()


def norm(s):
    s = _clean_base(s)
    s = s.replace("*", "").replace("&", " and ")
    s = re.sub("['\u2018\u2019]", "", s)    # "I'm" -> "im", not "i m" (a stray Roman numeral)
    s = re.sub(r"[\W_]+", " ", s)
    s = re.sub(r"\bthe\b", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def split_line(line):
    parts = re.split(r"\s+[-–—]\s+", line.strip(), maxsplit=1)
    return (parts[0], parts[1]) if len(parts) == 2 else (None, line.strip())


def _strip_dash(line):
    return re.sub(r"\s+[-–—]\s+", " ", line)


_ROMAN_RE = re.compile(r"^(?:x{1,3}(?:ix|iv|v?i{0,3})|x{1,3}|ix|iv|vi{0,3}|i{1,3})$")


def similarity(query, result_title):
    a, b = norm(query), norm(result_title)
    if not a and not b:
        # Both sides stripped to empty (e.g. "The The" or symbol-only "÷"):
        # compare the base-cleaned strings unless either is genuinely empty.
        a, b = _clean_base(query), _clean_base(result_title)
    if not a or not b:
        return 0.0
    return difflib.SequenceMatcher(None, a, b).ratio()


def _title_numerals(title):
    tokens = norm(title).split()
    nums = re.findall(r"\d+", " ".join(tokens))
    romans = [t for t in tokens if _ROMAN_RE.match(t)]
    return nums, romans


def _split_confident(query, result_title):
    q_artist, q_title = split_line(query)
    c_artist, c_title = split_line(result_title)
    if not q_artist or not c_artist:
        return True
    if min(similarity(q_artist, c_artist), similarity(q_title, c_title)) < CONFIDENT:
        return False
    return _title_numerals(q_title) == _title_numerals(c_title)


def _cand(ref, title, year, score, sort, master_id, release_id, thumb, title_ok=True):
    return {"ref": ref, "title": title, "year": year or "", "score": score, "sort": sort,
            "master_id": master_id, "release_id": release_id, "thumb": thumb or "", "title_ok": title_ok}


def _release_detail(r):
    parts = [", ".join(r.get("label", [])[:1]), r.get("catno", ""), ", ".join(r.get("format", [])[:3])]
    return " / ".join(x for x in parts if x)


def _release_cand(line, r, rank, *, with_detail=False, with_have=False):
    """Build a candidate from a Discogs release hit, or None if non-vinyl without a master."""
    master = r.get("master_id") or None
    fmt = r.get("format")
    if not master and fmt and "Vinyl" not in fmt:
        return None
    raw_title = r.get("title", "")
    score = similarity(line, raw_title)
    tiebreak = -0.01 * rank
    if with_have:
        tiebreak += min(r.get("community", {}).get("have", 0), 5000) / 1_000_000
    title = r.get("title", "?")
    if with_detail:
        detail = _release_detail(r)
        if detail:
            title += f" [{detail}]"
    ref = ("m" + str(master)) if master else "r" + str(r["id"])
    return _cand(ref, title, r.get("year"), score, score + tiebreak,
                 master, None if master else r["id"], r.get("thumb"),
                 title_ok=_split_confident(line, raw_title))


def find_hinted(dc, base, hints):
    """Search releases matching the hints (label, catalog number, '180 gram', year...),
    then resolve each hit to its master. Returns [] if nothing matches."""
    artist, title = split_line(base)
    params = {"q": " ".join(hints), "format": "Vinyl"}
    if artist:
        params.update(artist=artist, release_title=title)
    else:
        params["q"] = base + " " + params["q"]
    cands = []
    for rank, r in enumerate(dc.search("release", **params)):
        c = _release_cand(base, r, rank, with_detail=True)
        if c is not None:
            cands.append(c)
    cands.sort(key=lambda c: c["sort"], reverse=True)
    return _dedupe(cands)[:N_CANDIDATES]


def _dedupe(cands):
    """Keep the first candidate for each master or release reference."""
    seen, out = set(), []
    for c in cands:
        key = c["master_id"] or c["ref"]
        if key not in seen:
            seen.add(key)
            out.append(c)
    return out


def _url_title(r):
    artists = [a["name"] for a in r.get("artists", []) if a.get("name")]
    base = r.get("title", "?")
    return f"{', '.join(artists)} - {base}" if artists else base


def _find_url(dc, line):
    """If line contains a Discogs master or release URL, look up that item directly."""
    m = re.search(r"discogs\.com/(?:[^/]+/)?(master|release)/(\d+)", line.strip(), re.I)
    if not m:
        return None
    is_master = m.group(1).lower() == "master"
    num = int(m.group(2))
    r = dc.call("GET", f"/{'masters' if is_master else 'releases'}/{num}")
    if not r:
        return []
    prefix = "m" if is_master else "r"
    master_id = num if is_master else (r.get("master_id") or None)
    release_id = None if is_master else num
    return [_cand(f"{prefix}{num}", _url_title(r), r.get("year"), 1.0, 1.0,
                  master_id, release_id, r.get("thumb", ""))]


def _spell_fix_cands(dc, base, cands):
    fixed = spell_fix(base)
    if not fixed or norm(fixed) == norm(base):
        return cands
    fcands = _search(dc, fixed, typed=base)
    for c in fcands:
        c["fixed"] = fixed
    return _dedupe(fcands + cands)


def find(dc, line):
    """Return up to N_CANDIDATES candidates, best first.
    Each candidate: {"ref": "m123"|"r456", "title", "year", "score", "master_id", "release_id"}
    'Artist - Title | hint | hint' narrows by label / catalog no. / format / year."""
    by_url = _find_url(dc, line)
    if by_url is not None:
        return by_url
    base, *rest = line.split("|")
    base = base.strip()
    hints = [h.strip() for h in rest if h.strip()]
    if hints:
        cands = find_hinted(dc, base, hints)
        if cands:
            return cands
    cands = _search(dc, base)
    if cands and cands[0]["score"] >= FIX_BELOW:
        return cands
    return _spell_fix_cands(dc, base, cands)[:N_CANDIDATES]


def spell_fix(line):
    """Typo correction: Discogs search is exact-ish, so ask iTunes' typo-tolerant search for the
    closest album and return it as 'Artist - Title'. None if unavailable or no hit."""
    url = "https://itunes.apple.com/search?" + urllib.parse.urlencode(
        {"term": _strip_dash(line), "entity": "album", "limit": 1})
    try:
        with urllib.request.urlopen(url, timeout=8) as resp:
            hit = json.loads(resp.read())["results"][0]
        title = re.sub(r"\s+-\s+(Single|EP)$", "", hit["collectionName"])
        return f"{hit['artistName']} - {title}"
    except (OSError, ValueError, KeyError, IndexError):
        return None


def _score_results(kind, line, results, typed=None):
    cands = []
    for rank, r in enumerate(results):
        raw_title = r.get("title", "")
        if kind == "master":
            score = similarity(line, raw_title)
            c = _cand("m" + str(r["id"]), r.get("title", "?"), r.get("year"),
                      score, score - 0.01 * rank, r["id"], None, r.get("thumb"),
                      title_ok=_split_confident(typed or line, raw_title))
        else:
            c = _release_cand(line, r, rank, with_have=True)
        if c is not None:
            if typed:
                c["score"] = similarity(typed, raw_title)
                c["title_ok"] = _split_confident(typed, raw_title)
            cands.append(c)
    cands.sort(key=lambda c: c["sort"], reverse=True)
    return _dedupe(cands)[:N_CANDIDATES]


def _first_hit(dc, line, typed=None):
    """Try structured artist+title searches then free-text ones; stop on a strong match."""
    artist, title = split_line(line)
    q = _strip_dash(line)
    attempts = []
    if artist:
        attempts.append(("master", {"artist": artist, "release_title": title}))
        attempts.append(("release", {"artist": artist, "release_title": title, "format": "Vinyl"}))
    attempts.append(("master", {"q": q}))
    attempts.append(("release", {"q": q, "format": "Vinyl"}))

    best = []
    k = "sort" if typed else "score"
    for kind, params in attempts:
        results = dc.search(kind, **params)
        if not results:
            continue
        cands = _score_results(kind, line, results, typed=typed)
        if not cands:
            continue
        if cands[0][k] >= FIX_BELOW:
            return cands
        if not best or cands[0][k] > best[0][k]:
            best = cands
    return best


def _search(dc, line, typed=None):
    return _first_hit(dc, line, typed=typed)


def is_confident(cands):
    if not cands or cands[0]["score"] < CONFIDENT or not cands[0].get("title_ok", True):
        return False
    return len(cands) == 1 or cands[0]["score"] - cands[1]["score"] >= MARGIN


def csv_safe(v):
    """Stop spreadsheets from running Discogs-supplied text as a formula."""
    v = str(v)
    return "'" + v if v[:1] in ("=", "+", "-", "@", "\t", "\r") else v


def label(c):
    yr = f" ({c['year']})" if c["year"] else ""
    fix = "✎ " if c.get("fixed") else ""
    return f"{fix}{c['ref']} · {c['title']}{yr}"


def _cell_ref(cell):
    """Extract the leading m<id>/r<id> reference from a candidate cell."""
    m = re.search(r"(?:^|\s)([mr]\d+)", cell)
    return m.group(1) if m else cell.split(" · ")[0]


def owned(c, coll):
    rels, masters = coll
    return (c["master_id"] and c["master_id"] in masters) or (c["release_id"] and c["release_id"] in rels)


def resolve(dc, ref):
    """'m123' / 'r456' / a Discogs URL -> release id."""
    ref = ref.strip()
    m = re.search(r"/(master|release)/(\d+)", ref)
    if m:
        ref = ("m" if m.group(1) == "master" else "r") + m.group(2)
    if ref.lower().startswith("m") and ref[1:].isdigit():
        return dc.main_release(int(ref[1:]))
    if ref.lower().startswith("r") and ref[1:].isdigit():
        return int(ref[1:])
    raise ValueError(f"Don't understand pick '{ref}'")


# ---------------------------------------------------------------- logging (for undo)

class AddLog:
    def __init__(self, folder):
        stamp = f"{datetime.now():%Y%m%d-%H%M%S}"
        self.path, n = Path(f"added-{stamp}.csv"), 1
        while self.path.exists():
            n += 1
            self.path = Path(f"added-{stamp}-{n}.csv")
        self.folder = folder
        self._f = None
        self._wrote_header = False

    def write(self, release_id, instance_id, text):
        if self._f is None:
            mode = "a" if self._wrote_header else "w"
            self._f = open(self.path, mode, newline="", encoding="utf-8-sig")
            self._w = csv.writer(self._f)
            if not self._wrote_header:
                self._w.writerow(["release_id", "instance_id", "folder", "input"])
                self._wrote_header = True
        self._w.writerow([release_id, instance_id, self.folder, csv_safe(text)])
        self._f.flush()

    def close(self):
        if self._f:
            f, self._f = self._f, None
            f.close()
            print(f"\nLog written to {self.path} (use it with 'undo' if needed)")

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


# ---------------------------------------------------------------- commands

def cmd_setup(_args):
    print("Create a token at https://www.discogs.com/settings/developers ('Generate new token').")
    tok = getpass.getpass("Paste token (input hidden): ").strip()
    if not tok:
        sys.exit("No token entered.")
    user = Discogs(tok).username
    TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(TOKEN_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(tok)
    TOKEN_FILE.chmod(0o600)  # also tightens a file left over from an older version
    print(f"OK - authenticated as {user}. Token saved to {TOKEN_FILE}")


def client():
    tok = os.environ.get("DISCOGS_TOKEN") or (TOKEN_FILE.read_text().strip() if TOKEN_FILE.exists() else "")
    if not tok:
        sys.exit("No token yet. Run: python3 crate.py setup")
    return Discogs(tok)


def _quick_pick(dc, choice, cands, coll):
    """Turn a typed pick into (release_id, master_id, shown), or None to skip.

    Prints the skip messages and asks the second-copy question itself.
    May raise RuntimeError/ValueError from resolve()/main_release().
    """
    if choice == "s":
        print("  skipped\n")
        return None
    if choice in ("", "1", "2", "3", "4"):
        idx = int(choice or 1) - 1
        if idx >= len(cands):
            print("  no such option, skipped\n")
            return None
        chosen = cands[idx]
        if owned(chosen, coll) and input("  Already owned. Add a second copy? [y/N] ").strip().lower() != "y":
            print("  skipped\n")
            return None
        rid = chosen["release_id"] or dc.main_release(chosen["master_id"])
        return rid, chosen["master_id"], label(chosen)
    rid, master_id = resolve(dc, choice), _master_ref(choice)
    if (_in_collection(coll, rid, master_id)
            and input("  Already owned. Add a second copy? [y/N] ").strip().lower() != "y"):
        print("  skipped\n")
        return None
    return rid, master_id, choice


def _need_vinyl_check(choice, cands):
    if choice in ("", "1", "2", "3", "4"):
        return bool(cands[int(choice or 1) - 1]["release_id"])
    return _master_ref(choice) is None


def _pick_and_add(dc, log, coll, folder, line, cands):
    """Prompt for a pick and add it; return False on Ctrl-D to quit, True otherwise."""
    try:
        choice = input("  pick [1]: ").strip().lower()
        picked = _quick_pick(dc, choice, cands, coll)
        if picked is None:
            return True
        rid, master_id, shown = picked
        inst = dc.add(rid, folder, check_vinyl=_need_vinyl_check(choice, cands))
        log.write(rid, inst, line)
        coll[0].add(rid)
        if master_id:
            coll[1].add(master_id)
        print(f"  added: {shown}\n")
    except EOFError:
        return False
    except (RuntimeError, ValueError) as e:
        print(f"  error: {e}\n")
    return True


def cmd_quick(args):
    dc = client()
    print(f"Discogs user: {dc.username}. Loading your collection for duplicate checks...")
    coll = dc.collection_index()
    print(f"{len(coll[0])} releases in collection. Adding to folder {args.folder}.")
    print("Type 'Artist - Title'. At the prompt: Enter = #1, 2-4 = that one, "
          "s = skip, or paste a Discogs URL. Blank line or Ctrl-D to quit.\n")
    with AddLog(args.folder) as log:
        while True:
            try:
                line = input("record> ").strip()
            except EOFError:
                break
            if not line:
                break
            try:
                cands = find(dc, line)
            except (RuntimeError, ValueError) as e:
                print(f"  error: {e}\n")
                continue
            if not cands:
                print("  no match. Try different spelling, or paste a Discogs URL as the line.\n")
                continue
            for i, c in enumerate(cands, 1):
                flag = "  [ALREADY OWNED]" if owned(c, coll) else ""
                print(f"  {i}. {label(c)}{flag}")
            if not _pick_and_add(dc, log, coll, args.folder, line, cands):
                break


PAGE = """<!doctype html><html><head><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1">
<title>Crate</title><style>
body{font:18px system-ui;margin:0;padding:12px;background:#111;color:#eee}
input,button{font:inherit;padding:14px;border-radius:10px;border:0;width:100%;box-sizing:border-box}
input{background:#222;color:#fff;margin-bottom:8px}
button{background:#2a6;color:#fff;margin:4px 0;text-align:left}
button.own{background:#a52}button.skip{background:#444}
#log div{padding:6px 0;border-bottom:1px solid #333;font-size:15px;display:flex;gap:8px;align-items:center}
#log span{flex:1}#log button{width:auto;margin:0;padding:6px 12px;background:#a52}
button.cand{display:flex;align-items:center;gap:12px}
button.cand img{width:64px;height:64px;object-fit:cover;border-radius:6px;background:#333;flex:none}
label.t{display:block;margin:0 0 8px;font-size:15px;color:#aaa}label.t input{width:auto;margin:0 6px 0 0}
</style></head><body>
<label class=t><input type=checkbox id=cov>Show covers (slower)</label>
<form id=f><input id=q placeholder="Artist - Title" autocomplete=off autofocus></form>
<div id=c></div><div id=log></div>
<script>
const q=document.getElementById('q'),c=document.getElementById('c'),log=document.getElementById('log');
let seq=0;
const H={'X-Crate-Key':new URLSearchParams(location.hash.slice(1)).get('k')||''};
const cov=document.getElementById('cov');
try{cov.checked=localStorage.covers==='1'}catch(e){}
cov.onchange=()=>{try{localStorage.covers=cov.checked?'1':'0'}catch(e){}};
async function api(url,opts,mayHaveActed){
  let r;
  try{r=await fetch(url,{headers:H,...opts})}
  catch(e){return{error:mayHaveActed?'Connection lost; the record may have been added. Search again to check.':'Connection lost. Check that serve is still running and try again.'}}
  if(r.status===403)return{error:'This page is from an earlier run. Open the new link from the computer.'};
  let j;
  try{j=await r.json()}
  catch(e){return r.ok?{error:'Invalid server response'}:{error:'Request failed ('+r.status+')'}}
  if(!r.ok)return{error:(j&&j.error)||('Request failed ('+r.status+')')};
  if(!j||typeof j!=='object')return{error:'Invalid server response'};
  return j;
}
function note(t,id){const d=document.createElement('div'),s=document.createElement('span');s.textContent=t;d.appendChild(s);
  if(id){const u=document.createElement('button');u.textContent='Undo';
    u.onclick=async()=>{u.disabled=true;const j=await api('/api/undo',{method:'POST',body:JSON.stringify({id})});
      if(j.error){u.disabled=false;s.textContent='ERROR: '+j.error}
      else{s.textContent='Removed: '+t.replace('Added: ','');u.remove()}}
    d.appendChild(u)}
  log.prepend(d)}
document.getElementById('f').onsubmit=async e=>{
  e.preventDefault();const qline=q.value.trim();if(!qline)return;const id=++seq;c.textContent='Searching...';
  const j=await api('/api/find?q='+encodeURIComponent(qline)+(cov.checked?'&thumbs=1':''));
  if(id!==seq)return;
  c.textContent='';
  if(j.error){c.textContent=j.error;return}
  if(!j.length)c.textContent='No match. Try different spelling or paste a Discogs URL.';
  j.forEach(x=>{const b=document.createElement('button');
    b.className='cand'+(x.owned?' own':'');
    if(x.thumb){const i=document.createElement('img');i.loading='lazy';i.src=x.thumb;b.appendChild(i)}
    const t=document.createElement('span');t.textContent=(x.owned?'⚠ ALREADY OWNED · ':'')+x.label;b.appendChild(t);
    b.onclick=()=>{if(x.owned&&!confirm('You already own this. Add a second copy?'))return;add(x.ref,x.label,qline)};c.appendChild(b)});
  const s=document.createElement('button');s.className='skip';s.textContent='Skip';
  s.onclick=()=>{c.textContent='';q.value='';q.focus()};c.appendChild(s);
};
async function add(ref,shown,searchLine){
  const id=++seq;c.textContent='Adding...';q.value='';q.focus();
  const j=await api('/api/add',{method:'POST',body:JSON.stringify({line:searchLine,ref})},true);
  note(j.error?('ERROR: '+j.error):('Added: '+shown),j.error?null:j.id);
  if(id===seq)c.textContent='';
}
</script></body></html>"""


def lan_ip():
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))
            return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"


def host_ok(host, ip, port):
    # Reject DNS-rebinding: only accept the Host header values we told the user to open.
    name = (host or "").rsplit(":", 1)[0].strip("[]")
    return name in ("localhost", "127.0.0.1", ip) and (host or "").rsplit(":", 1)[-1] == str(port)


class _Handler(BaseHTTPRequestHandler):
    st = None  # set per run by _make_handler
    def _send(self, code, body, ctype="application/json"):
        data = body.encode() if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
                         "img-src https://*.discogs.com; connect-src 'self'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(data)

    def _authed(self):
        return host_ok(self.headers.get("Host"), self.st.ip, self.st.port) and hmac.compare_digest(
            self.headers.get("X-Crate-Key", ""), self.st.key)

    def _fail(self, path, err):
        """Answer the page and leave one line in the terminal, whatever the call raised."""
        if path == "/api/add" and isinstance(err, TimeoutError):
            msg = "Discogs timed out; the record may have been added. Search again to check."
        else:
            msg = " ".join(str(err).split()) or type(err).__name__
        print(f"serve {path}: {msg}")
        self._send(200, json.dumps({"error": msg}))

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        if u.path == "/":
            if not host_ok(self.headers.get("Host"), self.st.ip, self.st.port):
                return self._send(403, "{}")
            return self._send(200, PAGE, "text/html")
        if u.path == "/api/find":
            if not self._authed():
                return self._send(403, "{}")
            qs = urllib.parse.parse_qs(u.query)
            line = qs.get("q", [""])[0].strip()
            thumbs = qs.get("thumbs") == ["1"]
            try:
                with self.st.lock:
                    cands = find(self.st.dc, line)
                out = [{"ref": c["ref"], "label": label(c), "owned": bool(owned(c, self.st.coll)),
                        "thumb": c["thumb"] if thumbs else ""} for c in cands]
            except (Exception, SystemExit) as e:  # SystemExit: rejected token
                return self._fail(u.path, e)
            return self._send(200, json.dumps(out))
        self._send(404, "{}")

    def do_POST(self):
        if self.path not in ("/api/add", "/api/undo"):
            return self._send(404, "{}")
        if not self._authed():
            return self._send(403, "{}")
        try:
            n = int(self.headers.get("Content-Length", 0))
            if not 0 < n <= MAX_BODY:
                return self._send(413, "{}")
            body = json.loads(self.rfile.read(n))
            if self.path == "/api/undo":
                with self.st.lock:
                    entry = self.st.added.get(body["id"])
                    if entry is None:
                        raise ValueError("That record isn't in this run's list.")
                    rid, master = entry
                    self.st.dc.remove(rid, self.st.folder, body["id"])
                    del self.st.added[body["id"]]
                    _dec_count(self.st.coll[0], rid)
                    _dec_count(self.st.coll[1], master)
                return self._send(200, json.dumps({"ok": True}))
            with self.st.lock:
                rid = resolve(self.st.dc, body["ref"])
                inst, master_from_release = self.st.dc._add_with_master(
                    rid, self.st.folder, check_vinyl=_master_ref(body["ref"]) is None)
                self.st.log.write(rid, inst, body.get("line", ""))
                master = master_from_release or _master_ref(body["ref"])
                self.st.coll[0][rid] = self.st.coll[0].get(rid, 0) + 1
                if master:
                    self.st.coll[1][master] = self.st.coll[1].get(master, 0) + 1
                self.st.added[inst] = (rid, master)
            self._send(200, json.dumps({"ok": True, "id": inst}))
        except (Exception, SystemExit) as e:
            self._fail(self.path, e)

    def log_message(self, *a):
        pass


def _master_ref(ref):
    """Extract master id from 'm<id>' or a Discogs /master/<id> URL, else None."""
    ref = ref.strip()
    m = re.search(r"/master/(\d+)", ref)
    if m:
        return int(m.group(1))
    if ref.lower().startswith("m") and ref[1:].isdigit():
        return int(ref[1:])
    return None


def _release_ref(ref):
    """Release id from 'r<id>' or a Discogs /release/<id> URL, else None."""
    ref = ref.strip()
    m = re.search(r"/release/(\d+)", ref)
    if m:
        return int(m.group(1))
    if ref.lower().startswith("r") and ref[1:].isdigit():
        return int(ref[1:])
    return None


def _in_collection(coll, release_id, master_id):
    """True if either id is already in the collection index; None ids never match."""
    return release_id in coll[0] or master_id in coll[1]


def _dec_count(counts, key):
    """Decrement a count dict entry by 1, deleting the key when it reaches 0."""
    if not key:
        return
    left = counts.get(key, 0) - 1
    if left > 0:
        counts[key] = left
    else:
        counts.pop(key, None)


def _make_handler(dc, coll, log, added, lock, key, ip, port, folder):
    """Build the request-handler class for `serve`, bound to this run's state."""
    counts = tuple(dict(x) if isinstance(x, dict) else dict.fromkeys(x, 1) for x in coll)
    st = SimpleNamespace(dc=dc, coll=counts, log=log, added=added, lock=lock, key=key,
                         ip=ip, port=port, folder=folder)
    return type("H", (_Handler,), {"st": st})


def cmd_serve(args):
    dc = client()
    print(f"Discogs user: {dc.username}. Loading collection for duplicate checks...")
    coll = dc.collection_index()
    added = {}  # instance_id -> (release_id, master_id), for the phone's Undo button
    lock = threading.Lock()  # one Discogs call sequence at a time keeps rate-limit pacing sane
    key = secrets.token_urlsafe(16)  # per-run secret; the URL fragment carries it, so it never hits logs

    if args.host == "0.0.0.0":
        ip, prompt = lan_ip(), "Open on your phone (same Wi-Fi): "
    elif args.host in ("127.0.0.1", "localhost"):
        ip, prompt = args.host, "Open: "
    else:
        ip, prompt = args.host, "Open on your phone: "
    with AddLog(args.folder) as log:
        handler = _make_handler(dc, coll, log, added, lock, key, ip, args.port, args.folder)
        print(f"{prompt}http://{ip}:{args.port}/#k={key}   (Ctrl-C to stop)")
        print("The link contains a one-time key; anyone without it is refused.")
        try:
            with ThreadingHTTPServer((args.host, args.port), handler) as srv:
                srv.serve_forever()
        except KeyboardInterrupt:
            pass
        with lock:
            pass


def _match_status(cands, coll, picked_masters, err):
    """Decide one line's (status, pick); records a confident pick in picked_masters
    (its master id, or ("r", release_id) when it has no master)."""
    if not cands:
        return "NOT FOUND" + (f" ({err[:60]})" if err else ""), ""
    top = cands[0]
    key = top["master_id"] or ("r", top["release_id"])
    is_owned = owned(top, coll) or key in picked_masters
    if not is_confident(cands):
        return ("CHECK (#1 already owned)" if is_owned else "CHECK"), ""
    if is_owned:
        return "OWNED", ""
    picked_masters.add(key)
    return "ok", "1"


def _read_utf8(path, as_csv=False):
    """Read a text or CSV file as utf-8-sig; exit with a hint on encoding errors."""
    try:
        with open(path, newline="", encoding="utf-8-sig") as f:
            return list(csv.DictReader(f)) if as_csv else f.read().splitlines()
    except UnicodeDecodeError:
        sys.exit(f"Can't read {path} as UTF-8 — please save it as CSV UTF-8.")


def cmd_match(args):
    dc = client()
    src = Path(args.list)
    lines = [l.strip() for l in _read_utf8(src)]
    lines = [l for l in lines if l and not l.startswith("#")]
    print(f"Discogs user: {dc.username}. Loading collection for duplicate checks...")
    coll = dc.collection_index()
    out, n = src.with_suffix(".review.csv"), 1
    while out.exists():
        n += 1
        out = src.with_name(f"{src.stem}-{n}.review.csv")
    counts = {"ok": 0, "CHECK": 0, "NOT FOUND": 0, "OWNED": 0}
    picked_masters = set()
    with open(out, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["input", "status", "pick", "c1", "c2", "c3", "c4"])
        for n, line in enumerate(lines, 1):
            try:
                cands = find(dc, line)
            except RuntimeError as e:
                cands, err = [], str(e)
            else:
                err = ""
            status, pick = _match_status(cands, coll, picked_masters, err)
            counts[status.split(" (")[0]] += 1
            row = [csv_safe(line), status, pick] + [csv_safe(label(c)) for c in cands]
            w.writerow(row + [""] * (7 - len(row)))
            top = label(cands[0]) if cands else "-"
            print(f"[{n}/{len(lines)}] {status:9} {line}  ->  {top}")
    print(f"\n{counts}\nWrote {out}")
    print("Open it, fill the 'pick' column (1-4, an m/r id, or a Discogs URL; blank = skip),")
    print(f"then run:  python3 crate.py add {out.name}")


def _plan_from_rows(rows, coll):
    """Review-CSV rows with a pick -> [(input, ref, shown, second_ok)]; prints a skip for empty
    candidates and for owned records, unless the row's status is OWNED (picked on purpose)."""
    plan = []
    for r in rows:
        p = r["pick"].strip()
        if p in ("1", "2", "3", "4"):
            cell = r.get(f"c{p}", "")
            if not cell:
                print(f"  skip (no candidate {p}): {r['input']}")
                continue
            ref, shown = _cell_ref(cell), cell
        else:
            ref = shown = p
        second_ok = (r.get("status") or "").strip().upper() == "OWNED"
        if _in_collection(coll, _release_ref(ref), _master_ref(ref)):
            if not second_ok:
                print(f"  already owned, skipped: {r['input']}")
                continue
            shown += "  (second copy)"
        plan.append((r["input"], ref, shown, second_ok))
    return plan


def _add_row(dc, log, coll, folder, inp, ref, second_ok):
    """Add one planned row and record it in coll; False if it turned out to be owned already."""
    rid, ref_master = resolve(dc, ref), _master_ref(ref)
    # Checked again here: an earlier row, or an m<id>'s resolved release, may match.
    if not second_ok and _in_collection(coll, rid, ref_master):
        print(f"  already owned, skipped: {inp}")
        return False
    inst, master_id = dc._add_with_master(rid, folder, check_vinyl=ref_master is None)
    log.write(rid, inst, inp)
    coll[0].add(rid)
    coll[1].update(m for m in (master_id, ref_master) if m)
    print(f"  added  {inp}")
    return True


def cmd_add(args):
    dc = client()
    rows = [r for r in _read_utf8(args.review, as_csv=True) if (r.get("pick") or "").strip()]
    if not rows:
        sys.exit("Nothing has a pick - nothing to add.")
    coll = dc.collection_index()
    plan = _plan_from_rows(rows, coll)
    if not plan:
        print("Nothing left to add.")
        return
    for inp, _, shown, _ in plan:
        print(f"  {inp:40.40}  ->  {shown}")
    if not args.yes and input(f"\nAdd these {len(plan)} to folder {args.folder}? [y/N] ").strip().lower() != "y":
        sys.exit("Cancelled.")
    ok = 0
    with AddLog(args.folder) as log:
        for inp, ref, _, second_ok in plan:
            try:
                ok += _add_row(dc, log, coll, args.folder, inp, ref, second_ok)
            except (RuntimeError, ValueError) as e:
                print(f"  FAILED {inp}: {e}")
    print(f"{ok}/{len(plan)} added.")


def cmd_undo(args):
    dc = client()
    rows = _read_utf8(args.log, as_csv=True)
    if input(f"Remove {len(rows)} items listed in {args.log} from your collection? [y/N] ").strip().lower() != "y":
        sys.exit("Cancelled.")
    for r in rows:
        if not r["instance_id"]:
            print(f"  no instance id, skip: {r['input']}")
            continue
        try:
            dc.remove(r["release_id"], r["folder"], r["instance_id"])
            print(f"  removed {r['input']}")
        except (RuntimeError, ValueError) as e:
            print(f"  FAILED {r['input']}: {e}")


def _dupe_groups(items):
    """Group collection items by master (else release id); keep groups with >1, sorted by artist, title."""
    groups = {}
    for it in items:
        bi = it.get("basic_information", {})
        key = ("m", bi["master_id"]) if bi.get("master_id") else ("r", it.get("id") or bi.get("id"))
        groups.setdefault(key, []).append(it)
    dupes = [g for g in groups.values() if len(g) > 1]
    dupes.sort(key=lambda g: (g[0]["basic_information"]["artists"][0]["name"].lower(),
                              g[0]["basic_information"]["title"].lower()))
    return dupes


def _dupe_row(it, group):
    """The 11-column dupes CSV row for one item of a duplicate group."""
    rids = {x["id"] for x in group}
    bi = it["basic_information"]
    print_artist = ", ".join(a["name"] for a in bi["artists"])
    fmt = " ".join(filter(None, [bi["formats"][0]["name"] if bi.get("formats") else "",
                                 ", ".join(bi["formats"][0].get("descriptions", [])) if bi.get("formats") else ""]))
    return [csv_safe(print_artist), csv_safe(bi["title"]), len(group),
            "yes" if len(rids) == 1 else "no", it["id"], it.get("instance_id"), it.get("folder_id"), bi.get("year"),
            csv_safe("; ".join(l["name"] for l in bi.get("labels", []))), csv_safe(fmt),
            f"https://www.discogs.com/release/{it['id']}"]


def cmd_dupes(_args):
    dc = client()
    print(f"Discogs user: {dc.username}. Loading collection...")
    items = dc.collection_items()
    dupes = _dupe_groups(items)
    out = Path(f"dupes-{datetime.now():%Y%m%d-%H%M%S}.csv")
    with out.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["artist", "title", "copies", "same_release", "release_id", "instance_id",
                    "folder_id", "year", "label", "format", "url"])
        for g in dupes:
            rids = {it["id"] for it in g}
            for it in g:
                w.writerow(_dupe_row(it, g))
            first = g[0]["basic_information"]
            kind = "same release x%d" % len(g) if len(rids) == 1 else f"{len(g)} copies, {len(rids)} pressings"
            print(f"  {', '.join(a['name'] for a in first['artists'])} - {first['title']}  ({kind})")
    print(f"\n{len(items)} items, {len(dupes)} duplicated albums. Details: {out}")


def build_parser():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("setup").set_defaults(fn=cmd_setup)
    q = sub.add_parser("quick"); q.add_argument("--folder", type=int, default=DEFAULT_FOLDER); q.set_defaults(fn=cmd_quick)
    m = sub.add_parser("match"); m.add_argument("list"); m.set_defaults(fn=cmd_match)
    a = sub.add_parser("add"); a.add_argument("review"); a.add_argument("--folder", type=int, default=DEFAULT_FOLDER)
    a.add_argument("-y", "--yes", action="store_true"); a.set_defaults(fn=cmd_add)
    sv = sub.add_parser("serve")
    sv.add_argument("--port", type=int, default=8765)
    sv.add_argument("--host", default="0.0.0.0", help="bind address (127.0.0.1 = this computer only)")
    sv.add_argument("--folder", type=int, default=DEFAULT_FOLDER)
    sv.set_defaults(fn=cmd_serve)
    sub.add_parser("dupes").set_defaults(fn=cmd_dupes)
    u = sub.add_parser("undo"); u.add_argument("log"); u.set_defaults(fn=cmd_undo)
    return ap


def main():
    args = build_parser().parse_args()
    try:
        args.fn(args)
    except KeyboardInterrupt:
        print("\nStopped.")
    except (RuntimeError, OSError) as e:
        sys.exit(f"Error: {e}")


if __name__ == "__main__":
    main()
