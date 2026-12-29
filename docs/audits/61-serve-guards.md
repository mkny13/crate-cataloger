# Audit 61, area 2: the `serve` page and the repo guards

Run by Claude Opus 5.6 (`claude-opus-5-6`) on 2026-12-29, against commit `f2c4faa`. Issue #63, part of #61.

## Verdict

The phone page is built sensibly for its job, but it can tell you a record was added or removed when nothing happened.
The commonest way there is to restart `serve` and tap a match on the page your phone still has open.
Undo and the "already owned" warning also go wrong in ordinary use, and several failures leave the page stuck without a message.
Of the guards, the check before opening or merging a pull request has never run, and the stop signal for automated runs blocks the very commit it asks for.
Branch protection, the CI job and the page's access key are sound.

## Findings

Severity is by effect: high = the owner is told something false in normal use; medium = wrong or lost behaviour in a plausible
state; low = small or rare.

### How these were reproduced

Everything ran offline. No request went to Discogs or iTunes.

**Handler.** Run this from the repo root with `python3 - < file`. It drives the real handler on `127.0.0.1` over a scripted `Discogs.call`.

```python
import http.client, json, os, sys, tempfile, threading
from http.server import ThreadingHTTPServer
sys.path.insert(0, os.getcwd()); import crate
os.chdir(tempfile.mkdtemp())
class Stub(crate.Discogs):              # real Discogs methods, scripted call()
    _user, fail = "me", {}
    def __init__(self): pass
    def call(self, method, path, params=None):
        if method in self.fail:
            r = self.fail[method]
            if isinstance(r, BaseException): raise r
            return r
        if method == "POST": return {"instance_id": 904}
        if path.startswith("/releases/"): return {"formats": [{"name": "Vinyl"}]}
        if path.startswith("/masters/"): return {"main_release": 100}
        return {"results": [{"id": 10, "title": "A - B"}]} if (params or {}).get("type") == "master" else {}
def serve(coll=(), fail={}):
    dc = Stub(); dc.fail = dict(fail); coll = coll or (set(), set())
    srv = ThreadingHTTPServer(("127.0.0.1", 0), None); port = srv.server_address[1]
    srv.RequestHandlerClass = crate._make_handler(dc, coll, crate.AddLog(1), {}, threading.Lock(), "KEY", "127.0.0.1", port, 1)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    def req(method, path, body=None, key="KEY"):
        c = http.client.HTTPConnection("127.0.0.1", port)
        try: c.request(method, path, body and json.dumps(body), {"X-Crate-Key": key}); r = c.getresponse(); return r.status, r.read().decode()
        except http.client.RemoteDisconnected: return "no reply"
    return dc, req
add = ("POST", "/api/add", {"ref": "m10", "line": "x"}); undo = ("POST", "/api/undo", {"id": 904}); find = ("GET", "/api/find?q=A+-+B")
_, r = serve(); print("S1", r(*add, key="OLD"))
_, r = serve(fail={"POST": None}); print("S3 add", r(*add))
dc, r = serve(); r(*add); dc.fail["DELETE"] = None; print("S3 undo", r(*undo))
dc, r = serve(); r(*add); dc.fail["DELETE"] = RuntimeError("HTTP 502"); print("S4", r(*undo), end=" "); dc.fail.clear(); print(r(*undo))
_, r = serve(({100}, {10})); print("S5a", r(*find), end=" "); r(*add); r(*undo); print(r(*find))
_, r = serve(); r("POST", "/api/add", {"ref": "r100"}); print("S5b", r(*find))
for e in (SystemExit("401"), TimeoutError()): _, r = serve(fail={"GET": e}); print("S6", type(e).__name__, r(*find), r(*add))
```

Output (candidate rows shortened to the field that matters):

```
S1 (403, '{}')
S3 add (200, '{"ok": true, "id": null}')
S3 undo (200, '{"ok": true}')
S4 (200, '{"error": "HTTP 502"}') (200, '{"error": "904"}')
S5a ... "owned": true ...   ... "owned": false ...
S5b ... "owned": false ...
S6 SystemExit no reply no reply
S6 TimeoutError no reply no reply
```

**Page script.** The `<script>` text from `crate.PAGE` was run unmodified in Node 25 with a small stand-in for the page
elements and a scripted `fetch`. That shows what the script writes to the page. It was not run in a phone browser.

**Hooks.** The real hook files were run as subprocesses with Claude Code's payload shape on stdin and a stub `mahler` first on
`PATH`. Statements about what Claude Code does with a hook's output come from its
[hooks reference](https://code.claude.com/docs/en/hooks), read on 2026-12-29.

### S1 (high): the page reports "Added" or "Removed" when the server refused the request

- **Where:** `crate.py:537-539` (undo), `crate.py:544-549` (find), `crate.py:558-559` (add).
- **Failure:** the script never looks at the HTTP status. It treats any reply without an `error` field as success, and the
  server's refusals (`403`, `413`) have the body `{}`. The key changes on every run, so after `serve` is restarted, a phone page
  still open from the last run has an old key. Tapping a match shows "Added: ..." and nothing is added. Undo shows "Removed: ...".
  A search shows "No match", which sends the owner off to fix their spelling.
- **Evidence:** the handler answers an old key with `(403, '{}')` (S1 above). Given that reply, the page script shows:

  ```
  403 on find     results area: "No match. Try different spelling or paste a Discogs URL."   (then TypeError: j.forEach is not a function)
  403/413 on add  log: "Added: A - B"
  403 on undo     log: "Removed: A - B"
  ```
  With the connection dropped, `fetch` rejects and nothing catches it: the page stays on "Searching..." or "Adding...", and
  Undo stays greyed out.
- **Fix:** send all three calls through one small `api()` helper in the page. It catches a failed `fetch`, treats a non-2xx
  status as an error, and always returns either data or `{error}`. For 403 say "This page is from an earlier run. Open the new
  link from the computer." For a lost connection on add, say that the record may have been added and to search again to check. Re-enable Undo on failure.
- **Acceptance check:** a test runs or inspects the page script and shows that a 403, a 413 and a rejected `fetch` never produce
  "Added", "Removed" or "No match", and never leave "Searching..." or "Adding..." on screen.
- **Disposition:** draft `S1`.

### S2 (medium): changing into a subfolder makes every guarded tool call fail

- **Where:** `.claude/settings.json:7,10,11,14,17`.
- **Failure:** the hook commands use relative paths (`python3 .claude/hooks/...`), and Claude Code runs hooks in the session's
  current directory, which moves when the agent runs `cd tests`. Python then can't find the file and exits 2, the code that means
  "block this call". Every Edit, Write and Bash call is refused, including the `cd ..` that would fix it. The same exit code from
  the `UserPromptSubmit` hook would block the owner's next message. Issue #23 required that "a hook failure must not wedge a session".
- **Evidence:** `cd tests && echo '{"tool_input":{"command":"cd .."}}' | python3 .claude/hooks/pre_tool_use.py; echo $?` prints
  `can't open file '.../tests/.claude/hooks/pre_tool_use.py': [Errno 2] No such file or directory` and `2`. The CSV guard and
  heartbeat hooks do the same. The exit code is reproduced; the resulting lock-up in a live session is reasoned from the
  hooks reference ("Handlers run in the current directory") and wasn't triggered on purpose.
- **Fix:** use `python3 "$CLAUDE_PROJECT_DIR/.claude/hooks/<name>.py"` in all five commands. Checked from `tests/`: exit 0.
- **Acceptance check:** a test reads each command from `settings.json`, runs it through `sh -c` from `tests/` with
  `CLAUDE_PROJECT_DIR` set and a stub `mahler`, and gets exit 0 for a harmless payload.
- **Disposition:** draft `S2`.

### S3 (medium): a "not found" answer from Discogs counts as a successful add or removal

- **Where:** `crate.py:206-207` (`Discogs.add`), `crate.py:212-213` (`Discogs.remove`), reported by `crate.py:638` and `crate.py:649`.
- **Failure:** `Discogs.call` turns a 404 into `None`. `add` then returns an empty instance id and `remove` returns normally, so
  the page says "Added" (with no Undo button) or "Removed". States that would lead there: `serve --folder 999` with no such folder,
  or undoing a record that was moved to another folder on Discogs. The failed add is also logged and marked as owned.
- **Evidence:** S3 above, both lines. The log then holds the row `100,,999,x` with no instance id. That Discogs answers 404 in
  those two states is an assumption: this audit made no live requests.
- **Fix:** in `add`, raise `RuntimeError` when the reply has no `instance_id`. In `remove`, raise when the reply is `None`, saying
  the copy wasn't found in that folder. Callers already show `RuntimeError`.
- **Acceptance check:** with `call` returning `None` for the write, `/api/add` and `/api/undo` return an `error`, and no log row,
  owned entry or undo entry is created.
- **Disposition:** draft `S3`. The code is shared with area 1 (#62), so #64 should merge this with any matching `C` finding.

### S4 (medium): one failed Undo can't be retried

- **Where:** `crate.py:634-635`.
- **Failure:** the entry is taken out of `added` before Discogs is called. If the call fails, the button comes back, but a second
  tap never reaches Discogs and shows a bare number as the error. The record stays in the collection until it's removed another way.
- **Evidence:** S4 above: first `HTTP 502`, then `{"error": "904"}`. One DELETE was sent for two taps.
- **Fix:** read the entry with `added.get(...)`, call `remove`, and delete the entry only after that succeeds. For an unknown id
  answer "That record isn't in this run's list."
- **Acceptance check:** a handler test in which the first DELETE fails and the second succeeds sends two DELETEs and ends in `{"ok": true}`.
- **Disposition:** draft `S4`.

### S5 (medium): the "already owned" warning goes missing after an undo, or after adding a specific release

- **Where:** `crate.py:636-637` (undo), `crate.py:644-647` (add).
- **Failure:**
  1. The owner has a record, adds a second copy by mistake and taps Undo. The release and master are dropped from the owned sets
     even though the first copy is still there. The next search shows it as not owned.
  2. Adding a candidate whose reference is a release (`r...`) never records its master, though the candidate carried one. A later
     search that finds the master shows it as not owned. `quick` gets this right for picks 1 to 4 (`crate.py:503-505`).
- **Evidence:** S5a: `owned` goes from `true` to `false` with the original copy still held. S5b: adding `r100`, whose master is 10,
  then finding `m10` gives `owned: false`. The stub here returned no `master_id`; a second run where `/releases/100` did return
  `master_id: 10` gave the same result, because `add` throws that value away.
- **Fix:** hold owned releases and masters as counts, so undo subtracts one copy. Take the master from the `is_vinyl` lookup that
  `Discogs.add` already makes, which costs no extra request.
- **Acceptance check:** handler tests for both cases above expect `owned: true`, and undoing the only copy gives `owned: false`.
- **Disposition:** draft `S5`.

### S6 (medium): a rejected token or a slow Discogs reply gets no answer and no message anywhere

- **Where:** `crate.py:617` and `crate.py:650` (what the handler catches), `crate.py:120` (`sys.exit` on 401), `crate.py:101`
  (only `URLError` becomes `RuntimeError`).
- **Failure:** the handler catches `RuntimeError` for a search, and four exception types for add and undo. A 401 raises
  `SystemExit`, and a reply that times out raises `TimeoutError`. Either one ends the request with no response. The terminal
  stays silent too: threads ignore `SystemExit`, and the timeout message goes to `log_message`, which is switched off. A search
  also fails this way on malformed JSON, which is a `ValueError`. After a timeout on an add, Discogs may have added the record without the log or
  Undo knowing.
- **Evidence:** S6 above. `Discogs.call` against a local socket that never answers raised `TimeoutError`, not `RuntimeError`.
- **Fix:** in the handler, catch `Exception` and `SystemExit` for all three calls, return `{"error": ...}` and print one line to
  the terminal. For a timeout on add, say it may have been added.
- **Acceptance check:** handler tests with `SystemExit`, `TimeoutError`, `http.client.RemoteDisconnected` and `JSONDecodeError`
  raised from `call` each get a 200 reply with a readable `error`, on find and on add.
- **Disposition:** draft `S6`.

### S7 (medium): the pull request check never runs, and the stop signal blocks the commit it asks for

- **Where:** `.claude/hooks/pre_tool_use.py:28` (payload), `:17` and `:33` (stdout), `:16-18` (blocks everything), `:31` (missing `mahler`).
- **Failure:**
  1. Claude Code puts the command at `tool_input.command`. The hook reads a top-level `command`, always gets an empty string, and
     never runs `mahler lease-check`. A run that has lost its lease isn't stopped by this hook from opening or merging a pull request.
  2. The yield and lease messages go to stdout. For exit code 2, Claude Code gives the agent stderr, so the agent is blocked with no reason.
  3. While the yield file exists, every Edit, Write and Bash call is refused, `git commit` included. The message says to commit and
     push. Nothing in the hook clears the file or lets those commands through. Whether Mahler removes the file itself wasn't checked.
- **Evidence:**

  ```
  $ echo '{"tool_name":"Bash","tool_input":{"command":"gh pr create --fill"}}' | MAHLER_RUN_ID=r1 python3 .claude/hooks/pre_tool_use.py
  exit=0  stdout=''  mahler calls: []
  $ echo '{"command":"gh pr create --fill"}' | MAHLER_RUN_ID=r1 python3 .claude/hooks/pre_tool_use.py
  exit=2  stdout='lease lost: epoch 3 superseded'  stderr=''  mahler calls: ['lease-check']
  yield file present, "git commit -am wip", twice:
  exit=2  stdout='yield delivered: commit your work, push the branch, ...'  stderr=''   (both times)
  ```
  With `mahler` missing, the check crashes with exit 1, which Claude Code treats as non-blocking, so it lets the command through.
  `tests/test_pre_tool_use.py` has no lease test at all, and its two yield tests assert on stdout, so they hold the fault in place.
- **Fix:** read `tool_input.command`; print both messages to stderr; block when `lease-check` can't start; during a yield, let
  `git add`, `git commit`, `git push` and `git status` through.
- **Acceptance check:** tests with the real payload shape: lost lease exits 2 with the reason on stderr; good lease exits 0;
  missing `mahler` exits 2; with a yield file, `git commit` exits 0 and `ls` exits 2 with the message on stderr.
- **Disposition:** draft `S7`.

### S8 (low): stopping `serve` during an add leaves the record out of the undo log

- **Where:** `crate.py:673-681`, `crate.py:408`.
- **Failure:** `ThreadingHTTPServer` doesn't wait for its request threads. If Ctrl-C lands while an add is waiting on Discogs, the
  record is added, but the program ends before writing the log row. `AddLog` also has a trap: `write` after `close` reopens the
  file with mode `"w"` and wipes the earlier rows. No normal path was seen to reach it, but this same race is the way in.
- **Evidence:** `cmd_serve` in a subprocess, with SIGINT sent during the second add: the stub recorded instances 901 and 902, and
  the log held only `1,901,1,rec1`. Separately, `write(1, 901, "one"); close(); write(2, 902, "two")` leaves only the second row.
- **Fix:** take `lock` before the `with AddLog` block closes, so an add in flight finishes first. Make `write` after `close` append, without a second header.
- **Acceptance check:** the SIGINT test above logs both rows, and write, close, write keeps both rows under one header.
- **Disposition:** draft `S8`.

### S9 (low): hook messages and rules that contradict each other or reach nobody

- **Where and what:**
  1. `.claude/hooks/session_start.py:28-30` tells automated runs to `mahler claim` and `mahler ship`. This audit's own run received
     that text, while its run rules said never to claim. It also listed the run's own item as held by somebody else. The other two
     Mahler hooks check `MAHLER_RUN_ID`; this one doesn't. `AGENTS.md:16-23` has the same gap: only its last bullet mentions automated runs.
  2. `.claude/hooks/pre_tool_use.py:36-58` prints a "claim this item" nudge to stdout with exit 0. Claude Code doesn't show that to
     the agent for `PreToolUse`, and `session_start.py` already says it.
  3. `AGENTS.md:32` says protection can be "applied or checked" with `scripts/apply-branch-protection.sh`. There is no check mode:
     `--dry-run` prints the intended settings and exits without reading the live ones (`scripts/apply-branch-protection.sh:29-38`).
  4. `.github/workflows/ci.yml:3-4` runs on pull requests only, and protection has `strict: false`. Two pull requests that pass
     separately can break `main` together, and nothing reports it until the next one.
- **Evidence:** (1) `MAHLER_RUN_ID=r1 python3 .claude/hooks/session_start.py` prints the claim and ship lines. (2) The nudge appears
  on stdout with exit 0; that it reaches nobody is from the hooks reference. (3) Output of `--dry-run`. (4) `gh run list -b main`
  shows only Dependabot's own update jobs, no `CI` run.
- **Fix:** return early from `session_start.py` when `MAHLER_RUN_ID` is set; say in `AGENTS.md` which bullets are for interactive
  sessions; delete the nudge and its tests; change "applied or checked" to "applied or previewed"; add `push: branches: [main]` to the CI triggers.
- **Acceptance check:** `session_start.py` prints nothing with `MAHLER_RUN_ID` set; `grep -ri nudge .claude tests` finds nothing;
  `AGENTS.md` no longer claims a check mode; a `CI` run appears for the merge commit on `main`.
- **Disposition:** draft `S9`.

### S10 (low): the page and its printed instructions say things that aren't so

- **Where and what:**
  1. `crate.py:547` advises pasting a Discogs URL when there's no match. `/api/find` (`crate.py:614`) searches for the URL as if it
     were a title, and sends it to Apple as a typo. `quick` gives the same advice at `crate.py:490`, with the same result.
  2. `crate.py:675` always prints the Wi-Fi address with "Open on your phone", even with `--host 127.0.0.1`, where that link can't
     connect. With `--host` set to any other address, `host_ok` refuses that address.
  3. `README.md:44` says the `serve` log is written when you stop with Ctrl-C. It's written from the first add, so it survives a crash.
- **Evidence:** (1) pasting `https://www.discogs.com/release/123-A-B` gave `[]`, after two text searches for the URL and one iTunes
  lookup of it. (2) `cmd_serve` with `--host 127.0.0.1` printed `Open on your phone (same Wi-Fi): http://192.168.1.5:...`;
  `host_ok("100.64.0.9:8765", "192.168.1.5", 8765)` is `False`. (3) The log had its row while the server was still running.
- **Fix:** when the text is a Discogs release or master URL, return one candidate for it, in both `serve` and `quick`. Print and accept the address given with
  `--host`, and drop the phone wording for `127.0.0.1`. Correct the README line.
- **Acceptance check:** a handler test shows a pasted release URL gives one candidate `r123` with no iTunes call; `--host 127.0.0.1` prints a
  `127.0.0.1` link; the README describes the log as written from the first add.
- **Disposition:** draft `S10`.

### S11 (low): a slow add wipes the next title, and a late search can replace a newer one

- **Where:** `crate.py:543-548`, `crate.py:560`.
- **Failure:** adding takes several Discogs calls. If the owner types the next title meanwhile, it's cleared when the add finishes.
  If two searches overlap, whichever answers last wins, so the box can say one record while the matches are for another. A tap
  then logs the wrong typed text for that record.
- **Evidence:** in the Node run, `Next Artist - Next` typed during an add became `""`. Searching A then B, with A answering last,
  left "B" in the box and "result A" on screen.
- **Fix:** clear the box when the add starts rather than when it ends, and ignore replies to anything but the latest search.
- **Acceptance check:** both sequences above keep the typed text and show the results for B.
- **Disposition:** grouped under draft `S10`.

### S12 (low): the CSV guard blocks some harmless commands

- **Where:** `.claude/hooks/block_generated_csvs.py:21-54`.
- **Failure:** the guard looks for words such as `touch`, `tee` and `awk` anywhere near a matching file name. It refuses
  `grep tee added-1.csv`, a commit message containing "touch up added-1.csv", and note files that mention such names. It also misses a
  quoted path with a space in it.
- **Evidence:** exit 2 for the first three and exit 0 for `echo x > "my dir/added-1.csv"`. It also blocked one of this audit's own test scripts.
- **Disposition:** not worth fixing. `SECURITY.md` item 9 accepts it as best effort, the refusal explains itself, and the agent can
  reword. More patterns would add new mistakes.

## Leads settled

| Lead | Result | Evidence |
|---|---|---|
| 1. `pre_tool_use.py` reads the wrong payload level | **Confirmed** | S7. The tests don't feed it a wrong shape; they never test the lease check. |
| 2. Blocking messages go to stdout | **Confirmed** | S7. |
| 3. `/api/undo` forgets the entry before calling Discogs | **Confirmed** | S4. |
| 4. Undo clears "owned" while another copy remains | **Confirmed** | S5, which adds a second cause. |
| 5. A 401 ends the request with no reply | **Confirmed**, and wider | S6. Timeouts do the same, and the terminal is silent too. |
| 6. The page has no failure handling | **Confirmed**, and worse | S1. Refused requests are shown as successes. |
| 7. README is wrong about when the log is written | **Confirmed** | S10. The #41 drift audit said this wording was corrected; it's still wrong. |

None was rejected or already covered by an earlier issue.

## Design

**Web page.** A single file, a standard-library server and one inline page suit a one-person tool. No framework or split is needed.

- **The add sequence exists three times.** `quick` (`crate.py:500-505`), `add` (`crate.py:760-762`) and `serve` (`crate.py:640-648`)
  each resolve, add and log, and two of them also update the owned sets. The `serve` copy has drifted, which is half of S5. Simpler:
  one helper that does all of it and returns the instance. Cost: about 20 lines moved, best done with S5.
- **Nothing tests the request handler or the page script.** No file in `tests/` mentions `_make_handler`, `_Handler`, `/api/` or
  `PAGE`. That's why S1 and S3 to S6 went unseen through four audits. The harness above is a starting point for a `tests/test_serve.py`. The first of the drafts to be built should add it.
- **Refusals have no message.** `{}` with a 403 or 413 leaves the page nothing to show. S1's helper covers this; giving the
  refusals an `error` text as well would cost three one-line edits.
- The nine-argument `_make_handler` with its `SimpleNamespace` is more ceremony than a small class would be, but changing it alone would gain nothing.

**Guards.**

- **Three hooks repeat the same work.** `pre_tool_use.py`, `heartbeat.py` and `session_start.py` each hardcode the project, run
  `mahler status` and match the session's claims. With no session id they fall back to three different values (process id, `you`,
  empty). Deleting the nudge (S9) removes one copy. A shared module for the other two isn't worth it.
- **Two status calls per tool call.** A session that holds a claim runs `mahler status` before and after every Edit, Write or Bash,
  because the marker is only written when no claim is held. One real call took 0.39 s here. Deleting the nudge halves it.
- **The pull request check may be redundant.** Automated runs no longer hold a GitHub write token, so `gh pr create` fails for them
  anyway. S7 fixes the check rather than deleting it: it's a small change, and the rule is Mahler's rather than this repo's.

## What to delete

- The nudge in `pre_tool_use.py:36-58`, `MAHLER_NUDGE_DIR` and the eight tests of it (S9). Issues #26 and #28 hardened a message
  that nobody receives.
- In `block_generated_csvs.py`: the `paths` and `edits[].file_path` branches (lines 70-78) and the top-level `command` fallback
  (line 89). The documented payload puts one file path or `command` in `tool_input`. This is harmless, so remove it only when next editing the file. No draft.
- In the web page: nothing. Every function, element and style rule is used.
- In `ci.yml` and `apply-branch-protection.sh`: nothing.

## Checked and found sound

- **Access key and Host check.** A wrong or missing key gets 403 on find, add and undo. The Host check covers the page too. A key with
  non-ASCII characters drops the connection instead of answering 403; it's still refused, and the page never sends one, so it isn't worth fixing.
- **Page content.** Titles from Discogs are only written with `textContent`, and the content policy matches what the page loads.
- **The lock.** One request at a time talks to Discogs and changes the shared state. A new run never overwrites an earlier run's log.
- **Double taps.** The match buttons vanish as soon as one is tapped, so a double tap can't add twice.
- **Branch protection is live.** GitHub reports `main` as protected, requiring `test` from GitHub Actions, for non-admins, which matches
  the script's payload and `AGENTS.md`. `gh api .../branches/main` was read only; the detailed settings need a permission this run lacks.
- **CI.** The job name matches the required check, both commands match `AGENTS.md`, and the token is read-only. The suite also passes
  on Python 3.9.6, the version macOS supplies here.
- **CSV guard on files.** Its messages go to stderr with exit 2, and errors inside it let the call through as documented.
- **Heartbeat.** It renews only the session's own claim and does nothing in automated runs.

## Recommendations for the owner

1. **Keep the Undo list when the page reloads.** Phones often reload a tab after you switch apps, and the list of added records and
   its Undo buttons is lost, though the server still has it. You'd gain one-tap Undo for the whole session. You'd lose nothing, but
   the page would open with that list on it. Today the fallback is `crate.py undo`, which removes everything in the log.
2. **Check the same hooks in your other Mahler repos.** Issue #23 says these were copied from the set the others use. If so, S2, S7 and
   S9 apply there too. You'd gain a stop signal and pull request check that work everywhere; it costs one issue in the Mahler repo.
   This run couldn't look at other checkouts.
