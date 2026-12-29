# Audit 61, area 1: matching, Discogs writes, undo, batch files and dupes

Run by Claude Opus 5.6 (`claude-opus-5-6`) on 2026-12-29, against commit `10eb795` (`crate.py` is the same as at `f2c4faa`). Issue #62, part of #61.

## Verdict

One file with a small Discogs client is the right shape for this tool, and `quick` works well when replies arrive and you pick from the list.
Batch mode is the weak part: running `add` again after an interruption adds the same records twice, and one slow reply from Discogs is enough to interrupt it.
"Clear match" is also judged too generously, so a wrong album can be pre-picked, while rows that need a look can be marked as owned.
Typo-corrected picks and review files saved by some spreadsheets fail when you add them.
Id checks, the vinyl check, collection paging and the undo log format are sound.

## Findings

Severity is by effect: high = the collection ends up wrong, or the owner isn't told, in ordinary use; medium = wrong or lost
results in a plausible state; low = small or rare.

### How these were reproduced

Everything ran offline, with no token or collection file. No request went to Discogs' API or to Apple. What Discogs would really return for a
given title is therefore an assumption, and the findings say where it matters.

**Commands and matching.** Run from the repo root with `python3 repro.py`. It uses the real commands and `Discogs` methods over a scripted `Discogs.call`.

```python
import contextlib, io, os, sys, tempfile
from types import SimpleNamespace as NS
from unittest import mock
sys.path.insert(0, os.getcwd()); import crate
os.chdir(tempfile.mkdtemp())
class Stub(crate.Discogs):               # real Discogs methods, scripted call()
    def __init__(self, search=(), coll=(), releases=None, post=None):
        self._user, self.s, self.coll, self.rel, self.post, self.log = "me", search, list(coll), releases or {}, post, []
    def call(self, method, path, params=None):
        self.log.append(method + " " + path)
        if path == "/database/search":
            return {"results": self.s(params) if callable(self.s) else [r for k, r in self.s if k == params["type"]]}
        if path.endswith("/folders/0/releases"): return {"releases": self.coll}
        if method == "POST":
            if self.post: self.post(path)
            rid = int(path.rsplit("/", 1)[1]); self.coll.append({"id": rid, "basic_information": {"id": rid, "master_id": rid // 10}})
            return {"instance_id": 900 + len(self.coll)}
        if path.endswith("/versions"): return {"versions": [{"id": 77}]}
        n = int(path.rsplit("/", 1)[1])
        if path.startswith("/masters/"): return {"main_release": n * 10}
        return {"formats": [{"name": self.rel.get(n, "Vinyl")}], "master_id": n // 10}
def run(fn, dc, answers=(), itunes=None, **args):
    out, it = io.StringIO(), iter(answers)
    def ask(prompt=""):
        a = next(it); print(prompt + str(a))
        if isinstance(a, BaseException): raise a
        return a
    with mock.patch.object(crate, "client", lambda: dc), mock.patch("builtins.input", ask), \
         mock.patch.object(crate, "spell_fix", lambda l: itunes), contextlib.redirect_stdout(out):
        try: fn(NS(folder=1, yes=True, **args))
        except BaseException as e: print("RAISED", type(e).__name__, e)
    return out.getvalue().strip().splitlines()
def lst(text, name="l.txt"): open(name, "w", encoding="utf-8").write(text); return name
def rows(name="l.review.csv"): return [l for l in open(name, encoding="utf-8").read().splitlines()[1:]]
def posts(dc): return [c.rsplit("/", 1)[1] for c in dc.log if c.startswith("POST")]
def show(tag, *x): print(tag, *x, sep="\n   ")
M = lambda i, t: ("master", {"id": i, "title": t})

# C1
dc = Stub([M(4, "A - B")]); run(crate.cmd_match, dc, list=lst("A - B\n"))
for _ in 1, 2: run(crate.cmd_add, dc, review="l.review.csv")
show("C1a same review file added twice, posts:", posts(dc))
dc = Stub([M(4, "A - B")], [{"id": 40, "basic_information": {"id": 40, "master_id": 4}}])
show("C1b", *run(crate.cmd_quick, dc, ["A - B", "https://www.discogs.com/release/40-x", ""])[5:8])
dc = Stub([("release", {"id": 50, "title": "A - B"})]); run(crate.cmd_match, dc, list=lst("A - B\na - b\n"))
show("C1c", *rows()); run(crate.cmd_add, dc, review="l.review.csv"); show("posts:", posts(dc))
# C2
def boom(p):
    if p.endswith("/20"): raise TimeoutError("The read operation timed out")
def fail(e):
    def f(p): raise e
    return f
open("t.review.csv", "w").write("input,status,pick\n" + "".join(f"rec{i},ok,m{i}\n" for i in (1, 2, 3)))
show("C2 add", *run(crate.cmd_add, Stub(post=boom), review="t.review.csv")[3:])
show("C2 match", *run(crate.cmd_match, Stub(fail(TimeoutError("timed out"))), list=lst("A - B\nC - D\n"))[1:])
show("C2 quick", *run(crate.cmd_quick, Stub(fail(RuntimeError("GET /database/search -> HTTP 500: "))), ["A - B"])[4:])
# C4, C5
dc = Stub(lambda p: [{"id": 5, "title": "Taylor Swift - 1989"}] if p.get("artist") == "Taylor Swift" else [])
run(crate.cmd_match, dc, itunes="Taylor Swift - 1989", list=lst("Zzyzx Road Band - Live At Bob's Barn\n"))
show("C4", *rows()); show("C5", *run(crate.cmd_add, dc, review="l.review.csv")[1:])
# C6
print("C6")
for q, t in [("Кино - Группа крови", "Аквариум - Радио Африка"), ("坂本龍一 - 音楽図鑑", "山下達郎 - 僕の中の少年"),
             ("King Gizzard And The Lizard Wizard - K.G.", "King Gizzard And The Lizard Wizard - L.W."),
             ("Creedence Clearwater Revival - Pendulum", "Creedence Clearwater Revival - Green River"), ("Queen - Greatest Hits", "Queen - Greatest Hits II")]:
    c = [{"score": crate.similarity(q, t)}]; print("  ", q, "|", t, "|", round(c[0]["score"], 2), crate.is_confident(c))
# C7
own = [{"id": 10, "basic_information": {"id": 10, "master_id": 1}}]
run(crate.cmd_match, Stub([M(i, "Weezer - Weezer") for i in (1, 2, 3)], own), list=lst("Weezer - Weezer\n")); show("C7", *rows())
run(crate.cmd_match, Stub([M(1, "Miles Davis - Kind Of Blue")], own), list=lst("Miles Davis - Blue Moods\n")); print("  ", *rows())
# C8
dc = Stub([M(1, "Weezer - Weezer"), M(2, "Weezer - Weezer")]); lst("Weezer - Weezer\n"); run(crate.cmd_match, dc, list="l.txt")
raw = open("l.review.csv", "rb").read().replace(b"CHECK,", b"CHECK,2"); open("l.review.csv", "wb").write(raw)
before = rows()[0][:26]; run(crate.cmd_match, dc, list="l.txt"); show("C8", "before " + before, "after  " + rows()[0][:26])
# C9
for name, data in [("byte-order mark", b"\xef\xbb\xbf" + raw), ("read as cp1252, saved as UTF-8", raw.decode("cp1252").encode()), ("saved as cp1252", raw.decode().encode("cp1252"))]:
    open("x.csv", "wb").write(data); show("C9 " + name, run(crate.cmd_add, dc, review="x.csv")[-2:])
open("log.csv", "wb").write(b"\xef\xbb\xbfrelease_id,instance_id,folder,input\n1,2,1,x\n"); show("C9 undo", run(crate.cmd_undo, dc, ["y"], log="log.csv")[-1])
run(crate.cmd_match, dc, list=lst("\ufeff# my crate\nWeezer - Weezer\n")); show("C9 list", repr(rows()[0][:20]))
# C10
def order(p):
    if p["type"] == "master" and "q" in p: return [{"id": 8, "title": "Other Band - Something Else"}]
    if p["type"] == "release" and "artist" in p: return [{"id": 60, "title": "Local Band - First 7 Inch"}]
run(crate.cmd_match, Stub(order), list=lst("Local Band - First 7 Inch\n")); show("C10", *rows())
# C11
R = lambda i, fmt, **k: ("release", {"id": i, "title": "A - B", "format": [fmt], **k})
run(crate.cmd_match, Stub([R(70 + i, "CD") for i in range(4)] + [R(79, "Vinyl")]), list=lst("A - B\n")); show("C11a", *rows())
dc = Stub([R(90, "CD", master_id=9)], releases={90: "CD"}); run(crate.cmd_match, dc, list=lst("A - B\n"))
show("C11b", *rows(), *run(crate.cmd_add, dc, review="l.review.csv")[1:2], "the same master gives vinyl release %s" % crate.resolve(dc, "m9"))
# C12
dc = Stub([M(4, "A - B")]); show("C12", *run(crate.cmd_quick, dc, ["A - B", "12", ""])[5:8], "posts: %s" % posts(dc))
# C13
show("C13 Ctrl-D", *run(crate.cmd_quick, Stub([M(4, "A - B")]), ["A - B", EOFError()])[-1:])
show("C13 dupes", run(crate.cmd_dupes, Stub(coll=[{"id": i, "basic_information": {"id": i, "master_id": 1, "title": "X", "artists": [{"name": "A"}]}} for i in (1, 1, 2)]))[1])
dc = Stub(); dc.add(crate.resolve(dc, "m4"), 1); show("C13 calls", *dc.log)
seen = []; crate._first_hit(Stub(lambda p: seen.append(p.get("q"))), "A – B"); show("C13 dash", seen)
# recommendation 1
dc = Stub([("release", {"id": 55, "master_id": 5, "title": "A - B", "label": ["XL"], "catno": "XL7", "format": ["Vinyl", "180 gram"]})])
show("R1", *run(crate.cmd_quick, dc, ["A - B | 180 gram", "", ""])[5:8], "posts: %s (matched release was 55)" % posts(dc))
```

Output (blank lines removed; R1 belongs to the recommendations):

```
C1a same review file added twice, posts:
   ['40', '40']
C1b
     1. m4 · A - B  [ALREADY OWNED]
     pick [1]: https://www.discogs.com/release/40-x
     added: https://www.discogs.com/release/40-x
C1c
   A - B,ok,1,r50 · A - B,,,
   a - b,ok,1,r50 · A - B,,,
posts:
   ['50', '50']
C2 add
     added  rec1
   Log written to added-20261229-112650-5.csv (use it with 'undo' if needed)
   RAISED TimeoutError The read operation timed out
C2 match
   RAISED TimeoutError timed out
C2 quick
   record> A - B
   RAISED RuntimeError GET /database/search -> HTTP 500:
C4
   Zzyzx Road Band - Live At Bob's Barn,ok,1,✎ m5 · Taylor Swift - 1989,,,
C5
     FAILED Zzyzx Road Band - Live At Bob's Barn: Don't understand pick '✎ m5'
   0/1 added.
C6
   Кино - Группа крови | Аквариум - Радио Африка | 1.0 True
   坂本龍一 - 音楽図鑑 | 山下達郎 - 僕の中の少年 | 1.0 True
   King Gizzard And The Lizard Wizard - K.G. | King Gizzard And The Lizard Wizard - L.W. | 0.94 True
   Creedence Clearwater Revival - Pendulum | Creedence Clearwater Revival - Green River | 0.81 True
   Queen - Greatest Hits | Queen - Greatest Hits II | 0.93 True
C7
   Weezer - Weezer,OWNED,,m1 · Weezer - Weezer,m2 · Weezer - Weezer,m3 · Weezer - Weezer,
   Miles Davis - Blue Moods,OWNED,,m1 · Miles Davis - Kind Of Blue,,,
C8
   before Weezer - Weezer,CHECK,2,m1
   after  Weezer - Weezer,CHECK,,m1 
C9 byte-order mark
   ["RAISED KeyError 'input'"]
C9 read as cp1252, saved as UTF-8
   ["  FAILED Weezer - Weezer: Don't understand pick 'm2 Â· Weezer - Weezer'", '0/1 added.']
C9 saved as cp1252
   ["RAISED UnicodeDecodeError 'utf-8' codec can't decode byte 0xb7 in position 58: invalid start byte"]
C9 undo
   RAISED KeyError 'release_id'
C9 list
   '\ufeff# my crate,CHECK,,m'
C10
   Local Band - First 7 Inch,CHECK,,m8 · Other Band - Something Else,,,
C11a
   A - B,CHECK,,r70 · A - B,r71 · A - B,r72 · A - B,r73 · A - B
C11b
   A - B,ok,1,r90 · A - B,,,
     FAILED A - B: Release 90 isn't vinyl (this collection is vinyl only); pick a vinyl pressing or its master (m<id>)
   the same master gives vinyl release 77
C12
     1. m4 · A - B
     pick [1]: 12
     added: 12
   posts: ['12']
C13 Ctrl-D
   RAISED EOFError
C13 dupes
     A - X  (3 different pressings)
C13 calls
   GET /masters/4
   GET /releases/40
   GET /releases/40
   POST /users/me/collection/folders/1/releases/40
C13 dash
   [None, 'A – B', None, 'A – B']
R1
     1. m5 · A - B [XL / XL7 / Vinyl, 180 gram]
     pick [1]: 
     added: m5 · A - B [XL / XL7 / Vinyl, 180 gram]
   posts: ['50'] (matched release was 55)
```

**Network.** Run from the repo root with `python3 net.py`. It uses the real `Discogs.call` against a local socket.

```python
import io, os, socket, sys, threading, contextlib, tempfile
from types import SimpleNamespace as NS
from unittest import mock
sys.path.insert(0, os.getcwd()); import crate
os.chdir(tempfile.mkdtemp())
def server(reply):
    s = socket.create_server(("127.0.0.1", 0)); got = []
    def loop():
        while True:
            c, _ = s.accept(); got.append(c.recv(9999).split(b" ")[0].decode())
            reply(c); c.close()
    threading.Thread(target=loop, daemon=True).start()
    return "http://127.0.0.1:%d" % s.getsockname()[1], got
def attempt(api):
    with mock.patch.object(crate, "API", api), mock.patch.object(crate.time, "sleep", lambda s: None):
        try: return crate.Discogs("t").call("POST", "/x")
        except BaseException as e: return type(e).__name__ + ": " + str(e)
api, got = server(lambda c: None); print("closed without reply:", attempt(api), "| requests:", got)
api, got = server(lambda c: c.sendall(b"HTTP/1.1 201 Created\r\nContent-Length: 50\r\n\r\n{")); print("cut-off body:", attempt(api), "| requests:", got)
hang = threading.Event(); api, got = server(lambda c: hang.wait(5)); real = crate._opener.open
with mock.patch.object(crate._opener, "open", lambda r, timeout: real(r, timeout=.3)): print("no reply:", attempt(api), "| requests:", got)
s = socket.create_server(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close()
opens = []
with mock.patch.object(crate._opener, "open", lambda r, timeout: (opens.append(1), real(r, timeout=timeout))[1]): print("refused:", attempt("http://127.0.0.1:%d" % p), "| attempts:", len(opens))
# Ctrl-C while pacing after a successful POST
class R(io.BytesIO):
    headers = {"X-Discogs-Ratelimit-Remaining": "2"}
def open_(req, timeout): return R(b'{"instance_id": 901}') if req.method == "POST" else type("G", (io.BytesIO,), {"headers": {}})(b'{"formats":[{"name":"Vinyl"}]}')
naps = []
def nap(s): naps.append(s); raise KeyboardInterrupt
dc = crate.Discogs("t"); dc._user = "me"
open("r.csv", "w").write("input,pick\nrec1,r1\n")
with mock.patch.object(crate, "client", lambda: dc), mock.patch.object(crate._opener, "open", open_), mock.patch.object(crate.time, "sleep", nap):
    try: crate.cmd_add(NS(review="r.csv", yes=True, folder=1))
    except KeyboardInterrupt: print("Ctrl-C in the", naps, "s pause after POST; log files:", [f for f in os.listdir() if f.startswith("added")])
```

Output:

```
closed without reply: RemoteDisconnected: Remote end closed connection without response | requests: ['POST']
cut-off body: IncompleteRead: IncompleteRead(1 bytes read, 49 more expected) | requests: ['POST']
no reply: TimeoutError: timed out | requests: ['POST']
refused: RuntimeError: Network error: [Errno 61] Connection refused | attempts: 3
  rec1                                      ->  r1
Ctrl-C in the [20] s pause after POST; log files: []
```

### C1 (high): adding the same review file twice adds every record twice

- **Where:** `crate.py:745-767` (`cmd_add`), `crate.py:470` (`_quick_pick`), `crate.py:689-694` (`_match_status`).
- **Failure:** Three ways to get a second copy without being asked:
  1. `add` never looks at the collection. After a run that stopped part way (see C2), running the same command again is the natural next step, and it adds the finished rows a second time.
  2. In `quick`, pasting a URL or id skips the "Already owned. Add a second copy?" question that picks 1 to 4 get.
  3. `match` spots a title listed twice only when the candidate has a master. Without one, both rows are pre-picked and `add` adds both.
- **Evidence:** C1a (`posts` lists the release ids sent to Discogs), C1b and C1c.
- **Fix:** In `cmd_add`, load `collection_index()` once and update it after each add. Skip a row whose release or master is already owned, printing "already owned, skipped", unless its `status` is `OWNED`: there the owner filled in the pick on purpose, so show it as a second copy in the plan. In `_quick_pick`, ask the same question after resolving a URL or id. In `_match_status`, remember the release id when there is no master. Cost: one collection read per `add` run. #69 makes `Discogs.add` expose the master, which this can use, so build that first if possible.
- **Acceptance check:** With a scripted `Discogs.call`: running `cmd_add` twice on one review file sends each POST once; a row with status `OWNED` and a pick is still added; `quick` asks before adding an owned release given by URL; a list with one masterless title twice gives one `ok` row.
- **Disposition:** draft `C1`.

### C2 (high): a slow or dropped Discogs reply crashes the run and can hide an add

- **Where:** `crate.py:101-105` (`Discogs.call`), `crate.py:488` (`cmd_quick`), `crate.py:713-714` (`cmd_match`), `crate.py:765` (`cmd_add`), `crate.py:851-856` (`main`).
- **Failure:** `urllib` turns connection errors into `URLError`, but not errors while waiting for or reading the reply. Those escape as `TimeoutError`, `RemoteDisconnected` or `IncompleteRead`, which no command catches. One reply that takes over 30 seconds ends `add`, `match`, `quick` or `undo` with a traceback and leaves the remaining rows undone. If it was the reply to an add, Discogs may have the record while the undo log has no row and nothing tells the owner. Running `add` again then causes C1. Separately, `quick` calls `find` outside its `try`, so even an ordinary HTTP 500 on a search ends the session.
- **Evidence:** C2 add, C2 match and C2 quick, and the first three lines of the network output: one POST was sent each time, then a raw exception.
- **Fix:** In `Discogs.call`, also catch `OSError`, `http.client.HTTPException` and malformed JSON. Retry a GET as now, then raise `RuntimeError`. Don't resend a POST or DELETE after such an error: raise `RuntimeError` saying the record may have been added or removed and to check Discogs. Move `find` inside the `try` in `cmd_quick`. In `main`, turn `RuntimeError` and `OSError` into a one-line message and a non-zero exit. #70 covers what the `serve` page does with these errors; this is the shared cause, so build this first.
- **Acceptance check:** Against a local socket that closes, stalls or cuts off its reply, `call("POST", ...)` raises `RuntimeError` after exactly one request. In `cmd_add`, a timeout on row 2 of 3 prints "may have been added" for it and still adds row 3. A failed search in `quick` prints an error and asks for the next record.
- **Disposition:** draft `C2`.

### C3 (medium): Ctrl-C during the rate-limit pause loses a finished add from the undo log

- **Where:** `crate.py:94` and `crate.py:126-130` (`_pace`), `crate.py:761-762`.
- **Failure:** When few requests are left, `call` sleeps for 20 seconds after the reply arrives and before returning it. If that reply was to an add, the record is on Discogs but the log row waits for the sleep to end. The program looks frozen, so Ctrl-C is likely right then, and `undo` never learns about the record.
- **Evidence:** last line of the network output: the POST succeeded, the pause was interrupted, and no log file exists.
- **Fix:** Pause before the next request instead of after the last reply: have `_pace` store the time to wait until, and wait for it at the top of `call`. The log row is then written as soon as the reply is read. Print "Waiting for Discogs' rate limit..." so the pause doesn't look like a hang.
- **Acceptance check:** With a POST reply carrying `X-Discogs-Ratelimit-Remaining: 2` and `time.sleep` raising `KeyboardInterrupt`, the log holds the row.
- **Disposition:** grouped under draft `C2`.

### C4 (medium): a typo correction that guessed the wrong album is pre-picked as a clear match

- **Where:** `crate.py:294-300` (`find`), `crate.py:341` (score), `crate.py:356-359` (`is_confident`).
- **Failure:** When Discogs has no good match, the script takes Apple's single best guess and searches for that. The results are scored against Apple's guess rather than what was typed, so any album Apple returns scores close to 1.0. `match` marks it `ok` and pre-picks it. The README promises a pre-pick "only when the match is clear". Today C5 stops these rows from being added; fixing C5 alone would start adding wrong records. In `quick` the guess is offered as #1, so pressing Enter adds it.
- **Evidence:** C4: a band Discogs doesn't know is pre-picked as Taylor Swift. The guess was scripted; no request went to Apple.
- **Fix:** After the corrected search, score each candidate against the typed text (for example `_search(dc, fixed, typed=base)`), so `is_confident` judges what the owner wrote. Keep the order Discogs gave for the corrected title.
- **Acceptance check:** The C4 example gives `CHECK` with an empty pick, and a corrected title close to the typed one can still be `ok`.
- **Disposition:** draft `C4`.

### C5 (medium): picking a corrected match by number always fails

- **Where:** `crate.py:370` (`label`), `crate.py:739` (`_plan_from_rows`), `crate.py:385-391` (`resolve`).
- **Failure:** `label` writes corrected candidates as `✎ m5 · Title`. `add` takes everything before ` · ` as the reference and gets `✎ m5`, which `resolve` rejects. Every corrected row fails in batch mode, including the ones the script pre-picked.
- **Evidence:** C5.
- **Fix:** Read the reference from the cell with one small helper beside `label`: the first `m<digits>` or `r<digits>` at the start or after a space. This also covers the damaged separator in C9. Ship it together with C4, never before.
- **Acceptance check:** For a corrected candidate, `match`, then pick `1`, then `add` adds that record. A test sends every form `label` can produce through the helper and gets the same reference back.
- **Disposition:** grouped under draft `C4`.

### C6 (medium): the match score treats different albums as the same

- **Where:** `crate.py:218-225` (`norm`), `crate.py:233-234` (`similarity`), `crate.py:356-359` (`is_confident`).
- **Failure:** Two causes. `norm` throws away every non-Latin letter, so two titles in Cyrillic or Japanese both become empty and score 1.0. And artist and title are compared as one string, so a long artist name hides a wrong title. If Discogs returns only the wrong album, or the runner-up is far enough behind, `match` pre-picks it.
- **Evidence:** C6 (typed text, Discogs title, score, confident or not). How often Discogs returns the wrong album alone isn't known, because no live search was made.
- **Fix:** Keep letters of every script in `norm` (strip accents, lower-case, keep `\w`), and score an empty side as 0. For confidence, when both texts split into artist and title, use the lower of the two similarities, and require the same numbers and Roman numerals in both titles. Rows may move from `ok` to `CHECK`; none should move the other way. Do this after C4, which changes the same rule.
- **Acceptance check:** None of the five C6 pairs is confident; each typed title is still confident against itself, including the Cyrillic and Japanese ones.
- **Disposition:** draft `C6`.

### C7 (medium): OWNED hides rows that need checking

- **Where:** `crate.py:688-690` (`_match_status`).
- **Failure:** The owned test runs before the confidence test and looks only at the first candidate. If you own one of several albums with the same name, or the best match is a weak one you happen to own, the row says `OWNED` with no pick. The README tells you to look at rows marked `CHECK` and `NOT FOUND`, so the record in your hand is left out.
- **Evidence:** C7: a third self-titled Weezer album, and a Miles Davis title whose best match (score 0.70) is a different album.
- **Fix:** Test confidence first. Confident and owned gives `OWNED`; not confident gives `CHECK`, written as `CHECK (#1 already owned)` when that applies. `cmd_match` already counts by the text before ` (`.
- **Acceptance check:** Both C7 examples give a `CHECK` status, and a clear match that is owned still gives `OWNED`.
- **Disposition:** draft `C7`.

### C8 (medium): running match again wipes the picks you filled in

- **Where:** `crate.py:705-708` (`cmd_match`).
- **Failure:** `match` opens `LIST.review.csv` for writing straight away. Running it again, for instance after adding a line to the list, replaces every pick made by hand. If the run then stops early, the old file is gone and the new one is partial.
- **Evidence:** C8: the pick `2` is gone after the second run.
- **Fix:** If the review file exists, write `LIST-2.review.csv`, then `-3`, as `AddLog` already does for its logs, and print the name. Keep the `.review.csv` ending, because `.gitignore` relies on it.
- **Acceptance check:** A second `cmd_match` leaves the first file unchanged byte for byte, and the new name matches `*.review.csv`.
- **Disposition:** draft `C8`.

### C9 (medium): a review file saved by a spreadsheet can't be added

- **Where:** `crate.py:708`, `crate.py:747`, `crate.py:772`, `crate.py:819`, `crate.py:701` (encodings), `crate.py:739` (separator).
- **Failure:** The README says to open the review file and edit it, which for most people means a spreadsheet. Files are written and read as plain UTF-8. A byte-order mark added on save changes the first column's name, and `add` and `undo` crash. If the program guesses the wrong encoding on opening, ` · ` is damaged and every numbered pick fails. A file saved in the older Windows encoding crashes on reading. A typed list with the mark loses its first `#` comment, which is searched as a title.
- **Evidence:** C9, five lines. The bytes were made by hand; which spreadsheet versions save this way wasn't tested.
- **Fix:** Write the review, `added-` and `dupes-` files as `utf-8-sig`, so spreadsheets recognise the encoding, and read lists, review files and logs as `utf-8-sig`, which accepts both forms. Read the reference with the helper from C5. For a file that isn't UTF-8, print "save it as CSV UTF-8" instead of a traceback.
- **Acceptance check:** `add` and `undo` work on files with and without the mark; `m2 Â· Title` still resolves to `m2`; a cp1252 file gives the one-line message; a `#` first line with the mark is skipped.
- **Disposition:** draft `C9`.

### C10 (medium): a loose master match stops the search before the right release is tried

- **Where:** `crate.py:317-330` (`_first_hit`).
- **Failure:** The four searches run in a fixed order and the first one with any result wins. The free-text master search comes before the artist-and-title release search. For a record with no master, such as a local band's single, any loosely related master stops the search and the exact release is never offered.
- **Evidence:** C10: the stub holds an exact release, but only an unrelated master is shown. How loose Discogs' free-text search is wasn't checked live.
- **Fix:** Run both artist-and-title searches before the free-text ones. Stop at the first whose best score reaches `FIX_BELOW`; otherwise keep the best seen. Extra requests happen only when the match is weak.
- **Acceptance check:** The C10 example offers `r60` first, and a good first search still makes exactly one request.
- **Disposition:** draft `C10`.

### C11 (medium): CDs are offered and pre-picked in a vinyl-only tool

- **Where:** `crate.py:339-353` (`_search`), compare `crate.py:253-265` (`find_hinted`).
- **Failure:** Since #55, `add` refuses anything that isn't vinyl, but the search doesn't know that. CD releases can fill all four places and push the vinyl one out, and a lone CD is pre-picked as `ok` and then refused. The two searches also disagree: `find_hinted` points a release at its master, which resolves to vinyl, while `_search` keeps the CD release even when it knows the master.
- **Evidence:** C11a (the vinyl release 79 isn't offered) and C11b (refused, though its master has a vinyl version).
- **Fix:** In both searches, give a release that has a master the reference `m<master>`. For one without a master, drop it when its `format` list is present and lacks `Vinyl`. If Discogs' documentation confirms that release search accepts a `format` filter, send `format=Vinyl` too, so CDs don't use up the ten results. The documentation refused this audit's request (HTTP 403), so that part is unverified.
- **Acceptance check:** C11a offers `r79` only; C11b offers `m9`; a result without a `format` list is kept.
- **Disposition:** grouped under draft `C10`.

### C12 (medium): a mistyped number adds an unrelated record

- **Where:** `crate.py:389-390` (`resolve`), `crate.py:459` (`_quick_pick`).
- **Failure:** Any bare number that isn't 1 to 4 is taken as a Discogs release id. Typing `5`, `12` or a year at the `quick` prompt adds that release if it's vinyl, without showing its title. A `5` in the `pick` column does the same in `add`. The README lists `1`-`4`, `m...`, `r...` and URLs, not bare numbers.
- **Evidence:** C12: typing `12` posts release 12.
- **Fix:** Remove the bare-number case, so it gives the existing "Don't understand pick" message. `tests/test_security.py:42` lists `"123"` as valid, so that entry moves to the rejected list; this test change is part of the issue.
- **Acceptance check:** `resolve(dc, "12")` raises `ValueError`, nothing is posted, and `r12`, `m12` and URLs still work.
- **Disposition:** draft `C12`.

### C13 (low): small mismatches between what the commands say and do

- **Where:** `crate.py:495`, `crate.py:828`, `crate.py:169` with `crate.py:201`, `README.md:73`, `crate.py:12`, `crate.py:307` and `crate.py:324`, `crate.py:88`.
- **Failure:** 
  1. `quick` says Ctrl-D quits, but at the `pick` prompt it ends in a traceback.
  2. `dupes` prints "3 different pressings" for two copies of one release plus one of another.
  3. Adding by master looks up the same release twice (`main_release`, then `add`): four requests instead of three. At 60 a minute that is 15 records a minute for `add` alone, where the README says 20 to 30.
  4. The help text says `undo` reverses a `quick` or `add` run and leaves out `serve`.
  5. `Artist – Title` with a long dash is accepted, but the dash is sent to Discogs and Apple in the free-text search; a plain hyphen is removed.
  6. `call` has a branch for `PUT`, which nothing uses.
- **Evidence:** C13, four entries, for items 1, 2, 3 and 5. Items 4 and 6 are reasoned from reading.
- **Fix:** Catch `EOFError` at the pick prompt; count distinct releases in the `dupes` message ("3 copies, 2 pressings"); let `add` skip the vinyl check when `main_release` has just made it, and correct the README rate; add `serve` to the help text; replace any spaced dash in both free-text searches; drop `PUT`.
- **Acceptance check:** Tests: Ctrl-D at the pick prompt exits cleanly; a 2+1 group prints "3 copies, 2 pressings"; adding by master makes three requests; both free-text searches drop a long dash. The README rate matches the request count.
- **Disposition:** draft `C13`.

## Leads settled

| Lead | Result | Evidence |
|---|---|---|
| 1. Corrected matches can't be picked by number | **Confirmed** | C5. It currently masks C4, so the two must be fixed together. |
| 2. Non-Latin titles score 1.0 | **Confirmed**, and wider | C6. Long artist names cause the same fault in Latin script. |
| 3. `Discogs.add` reports success on a 404 | **Already covered** | #67 (`S3` in `61-serve-guards.md`). Its fix is in `Discogs.add`, so it also corrects `quick` and `add`. |
| 4. `Discogs.remove` ignores a 404 | **Already covered** | #67, same fix. `cmd_undo` already prints `FAILED` for the `RuntimeError` it will raise. |
| 5. `match` replaces hand-filled picks | **Confirmed** | C8. |
| 6a. The POST retry could add a second copy | **Rejected** | `urllib` raises `URLError` only while connecting or sending. In the network output, every POST that reached the server was sent once; only the refused connection was retried. |
| 6b. A timeout while reading crashes the run | **Confirmed**, and wider | C2. Dropped and cut-off replies do the same. |
| 7. An interruption between the add and the log row | **Confirmed** | C3. The gap is not an instant: it includes a 20-second pause. |
| 8. A byte-order mark breaks the CSVs | **Confirmed**, and wider | C9. `undo` and the typed list are affected too, and so is the separator. |

## Design

**API client.** No split or library is needed, but failures have too many shapes.

- `call` can return data, return `{}`, return `None`, raise `RuntimeError`, let a raw network error through, or end the program (401). Each caller handles a different part of that, which is how C2, #67 and #70 arose. Simpler: a read may return `None` for "not found"; everything else that fails raises one error type, and only `main` ends the program. Cost: about 15 lines in `call` and `_retry_http_error`, plus the 401 test. C2, #67 and #70 get most of the way there, so there is no separate draft.
- Vinyl is checked in `main_release` and again in `add`. The check in `add` is the one that matters; C13 removes the repeat.

**Matching.** One score does three jobs: ordering results, deciding whether to try a typo fix, and deciding whether to pre-pick.

- The first two can be loose. The third decides what gets added with little review, so it needs a stricter rule. C4 and C6 give it one without touching the ordering. Cost: one extra function.
- `_search` and `find_hinted` build candidates by different rules (C11). One helper that turns a release result into a candidate would hold the rule once and save about 10 lines.

**Commands and files.**

- The review file's candidate cells are display text that `add` reads back as data. That is behind C5 and part of C9. Extra columns for the ids would be cleaner, but would make the file harder to read on a phone. Keep the format, and put the writer (`label`) and one reader side by side with a test that they agree. Cost: about five lines.
- `quick`, `add` and `serve` each have their own "resolve, check owned, add, log" sequence, and only `quick` picks 1 to 4 check ownership. The area 2 report proposes one shared helper with #69. C1 is a further reason to do it: the owned question belongs there.
- `status` mixes two questions, "is this the right album?" and "do you have it?" (C7). Answering the first before the second is enough; a new column isn't needed.

## What to delete

- **API client:** the `PUT` branch (`crate.py:88`) and the second vinyl lookup, both in C13.
- **Matching:** the bare-number case in `resolve` (C12). Nothing in `crate.py`, the README or the web page needs it. No other unused code was found. `is_vinyl` returns a master id that no caller uses yet, but #69 needs it, so keep it.
- **Commands and files:** in the README, the second description of `dupes` in "Vinyl only" (`README.md:85-86`) repeats line 46. Remove it when next editing the file; no draft. Every command, option and log column is used.

## Checked and found sound

- **Ids in URLs.** Every id passes `_id()` before a write, including those from an edited undo log.
- **Vinyl rule on writes.** `add` can't post a release that isn't vinyl, whichever command calls it, and a master without vinyl gives a clear error. `vinyl_version` looks only at the first 100 vinyl versions, which could miss the most collected one. That isn't worth fixing: the result is still a vinyl copy of the right album, and exact pressing doesn't matter.
- **Connection retries.** Only failures before Discogs has the request are retried, so they can't add twice (lead 6a). Being told to slow down (429) means the request was refused, so repeating it is safe too.
- **Collection paging.** Every page is read, and a release owned twice is listed twice.
- **Wrong file given to `undo`.** A `dupes-*.csv` or review file has no `folder` column, so `undo` stops with a traceback before removing anything.
- **Undo log.** It's flushed after every row, a new run never overwrites an old one, and it closes properly after an error.
- **Ambiguous names.** Several albums with the same name and none owned give `CHECK`, as the README says.
- **`dupes` grouping.** Copies are grouped by master, otherwise by release, and the CSV rows are right. Only the printed summary is off (C13).
- **`setup`.** The token is checked before it's saved, and a rejected token is not saved.
- **`_dedupe`, `split_line` and `csv_safe`.** No wrong result found. An unspaced dash isn't treated as a separator, which names like Jay-Z need.

## Recommendations for the owner

1. **Add the pressing you described when you use a hint.** Typing `radiohead - ok computer | 180 gram` finds and shows the 180 gram release, then adds the album's main vinyl release instead (R1 in the output: it matched release 55 and added release 50). That follows the decision that exact pressing doesn't matter, so it isn't listed as a fault. If hinted records were added as the pressing shown, you'd gain a collection that matches the shelf, and Discogs' value estimate would be closer, for records where you bothered to type a detail. You'd lose the simple rule that every album resolves the same way, and a loose hint could record a wrong pressing.
