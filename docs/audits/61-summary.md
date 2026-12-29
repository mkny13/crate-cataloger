# Audit 61: summary

Yes, the tool is built the right way: one small program is right for this job, and nothing needs a redesign.
What matters most is that it can add records twice, lose track of one it just added, or tell you on the phone that a record was added when it wasn't.
Until those are fixed, don't add the same list a second time after it stops part way, and open the new link on your phone each time you restart the phone page.
Two of the smaller problems are already fixed, and every other problem worth fixing has an issue waiting to be built.
You have three optional choices to make, listed under "Recommendations for the owner".

## Ranked findings

Worst first, by effect on your collection and then by how likely it is. The two problems already fixed and the one not worth
fixing come last. IDs starting with C are explained in [61-collection.md](61-collection.md), and IDs starting with S in
[61-serve-guards.md](61-serve-guards.md).

| Rank | ID | What goes wrong | Severity | Issue |
|---|---|---|---|---|
| 1 | C1 | Running `add` again on the same review file adds every record a second time. Pasting the link of a record you own, or listing a title twice, can also add a second copy without asking. | High | [#77](https://github.com/mkny13/crate-cataloger/issues/77) |
| 2 | C2 | One slow or dropped reply from Discogs stops the whole run. The record being added may be in your collection but missing from the undo log, with nothing to tell you. | High | [#78](https://github.com/mkny13/crate-cataloger/issues/78) |
| 3 | S1 | If `serve` was restarted and your phone still shows the old page, tapping a match says "Added" and Undo says "Removed", but nothing happens. A search says "No match". | High | [#65](https://github.com/mkny13/crate-cataloger/issues/65) |
| 4 | C4 | When the typo fixer guesses the wrong album, the guess is treated as a clear match. In `quick`, pressing Enter adds it. | Medium | [#79](https://github.com/mkny13/crate-cataloger/issues/79) |
| 5 | C6 | Different albums can count as the same: titles in Cyrillic or Japanese, two albums by an artist with a long name, or "Greatest Hits" and "Greatest Hits II". The wrong one can be pre-picked. | Medium | [#80](https://github.com/mkny13/crate-cataloger/issues/80) |
| 6 | C12 | Typing a stray number such as `12` instead of `1` or `2` adds whatever vinyl record has that number on Discogs, without showing its title. | Medium | [#85](https://github.com/mkny13/crate-cataloger/issues/85) |
| 7 | S5 | On the phone page, the "already owned" warning can disappear after an Undo, or after adding a specific pressing. That makes a second copy easy to add by mistake. | Medium | [#69](https://github.com/mkny13/crate-cataloger/issues/69) |
| 8 | S3 | If Discogs answers "not found" to an add or a removal, the tool still reports success. | Medium | [#67](https://github.com/mkny13/crate-cataloger/issues/67) |
| 9 | C7 | `match` marks some unclear rows as `OWNED`, so you aren't told to check them and the record is left out. | Medium | [#81](https://github.com/mkny13/crate-cataloger/issues/81) |
| 10 | S6 | On the phone page, a slow Discogs reply or a rejected token gets no answer at all. After a slow reply, the record may have been added anyway. | Medium | [#70](https://github.com/mkny13/crate-cataloger/issues/70) |
| 11 | S4 | If an Undo on the phone fails once, tapping it again can't work, and the record stays in your collection. | Medium | [#68](https://github.com/mkny13/crate-cataloger/issues/68) |
| 12 | C11 | CDs are offered, and sometimes pre-picked, though the tool refuses to add them. They can push the vinyl version off the list. | Medium | [#84](https://github.com/mkny13/crate-cataloger/issues/84) |
| 13 | C10 | A loosely related album can stop the search before the exact record is tried. Small releases, such as a local band's single, are most at risk. | Medium | [#84](https://github.com/mkny13/crate-cataloger/issues/84) |
| 14 | C5 | In a review file, choosing a typo-corrected match by its number always fails, even when the tool pre-picked it. | Medium | [#79](https://github.com/mkny13/crate-cataloger/issues/79) |
| 15 | C9 | A review file saved by some spreadsheet programs can't be added. | Medium | [#83](https://github.com/mkny13/crate-cataloger/issues/83) |
| 16 | C8 | Running `match` again on the same list wipes the picks you filled in by hand. | Medium | [#82](https://github.com/mkny13/crate-cataloger/issues/82) |
| 17 | S2 | A coding agent that moves into a subfolder of this repo has every edit and command refused. Your collection isn't affected. | Medium | [#66](https://github.com/mkny13/crate-cataloger/issues/66) |
| 18 | S7 | For Mahler's automated runs, the check before opening or merging a pull request never happens, and the "save your work and stop" signal blocks the saving. Your collection isn't affected. | Medium | [#71](https://github.com/mkny13/crate-cataloger/issues/71) |
| 19 | S11 | On the phone page, a slow add wipes the next title you're typing, and a late search can replace a newer one. | Low | [#74](https://github.com/mkny13/crate-cataloger/issues/74), shared with S10 |
| 20 | S10 | Some instructions are wrong: "paste a Discogs URL" doesn't work where it's suggested, the phone link is printed even when a phone can't use it, and the README is wrong about when the log is written. | Low | [#74](https://github.com/mkny13/crate-cataloger/issues/74) |
| 21 | C13 | Small mismatches: Ctrl-D at the pick prompt crashes, `dupes` can count pressings wrongly, and `add` is slower than the README says. | Low | [#86](https://github.com/mkny13/crate-cataloger/issues/86) |
| 22 | S8 | Stopping `serve` in the middle of an add left that record out of the undo log. | Low, **fixed** | [#72](https://github.com/mkny13/crate-cataloger/issues/72), closed |
| 23 | S9 | Instructions for coding agents contradicted each other, and tests didn't run after a merge. | Low, **fixed** | [#73](https://github.com/mkny13/crate-cataloger/issues/73), closed |
| 24 | S12 | The guard that protects your generated files sometimes blocks a harmless command. | Low | None: not worth fixing. The refusal explains itself, and more rules would add new mistakes. |

### How the ranking was checked

On 2026-12-29, both reports' test scripts were run again on the current code (commit `6d6593e`), offline.
Every high and medium finding still holds, so no severity was changed. Three limits on that:

- **S1:** the server's refusal was reproduced again. What the page then shows was confirmed by reading its script, not on a phone.
- **S2 and S7:** the exit codes and the missing check were reproduced. The effect on a live agent session comes from Claude Code's documentation.
- **C4, C6, C10, C11 and S3:** the tool's part is certain. How often Discogs or Apple sends such a reply is unknown, because no live
  request was made.

S2 and S7 rank below the other medium findings because they affect the coding agents, not your records.

S8 and S9 are fixed in the code: an add in progress now finishes before `serve` stops, and tests ran on `main` after the last two merges.

**Build order.** #77 already waits for #69, and #80 and #83 already wait for #79. It would also help to build #78 before #70:
#78 fixes how network failures are reported, and #70 shows them on the phone.

## Duplicates merged

- **C3 merged into C2; [#78](https://github.com/mkny13/crate-cataloger/issues/78) carries the fix.** In both, Discogs has added the
  record but the program stops before writing it to the undo log. In C3 the cause is pressing Ctrl-C during a silent 20-second pause.
  C3 is medium on its own.

The first report also came across the "not found counts as success" problem, but left it to S3
([#67](https://github.com/mkny13/crate-cataloger/issues/67)) without giving it an ID. One fix covers every command.
No issue needs closing as a duplicate.

## Recommendations for the owner

All three are optional. No issue has been filed for them.

1. **Add the exact pressing when you type a detail.** Today `radiohead - ok computer | 180 gram` finds the 180 gram pressing but
   adds the album's main vinyl release. That follows your earlier decision that the exact pressing doesn't matter.
   - *Gain:* for records where you type a detail, your collection matches your shelf, and Discogs' value estimate is closer.
   - *Lose:* the simple rule that every album is added the same way. A vague detail could record the wrong pressing.
2. **Keep the Undo list when the phone page reloads.** Phones often reload a page after you switch apps, and the Undo buttons vanish.
   - *Gain:* one-tap Undo for everything added since you started `serve`. Today the only other way in the tool is the `undo` command,
     which removes everything in that log.
   - *Lose:* a clean start. The page would open with the list already on it.
3. **Check the same agent guards in your other Mahler projects.** Issue #23 says this repo's guards were copied from the set the
   others use, so S2, S7 and S9 may apply there too. This audit couldn't look at those projects.
   - *Gain:* a stop signal and pull request check that work everywhere.
   - *Lose:* the agent time for one more issue, which may find nothing.

## Worth deleting

- The option to pick a record by a bare number ([#85](https://github.com/mkny13/crate-cataloger/issues/85)).
- A repeated vinyl check on each add, and support for a type of request the tool never makes
  ([#86](https://github.com/mkny13/crate-cataloger/issues/86)).
- The README's second description of `dupes`, under "Vinyl only". No issue: remove it when next editing that file.
- A few unused branches in the generated-file guard. No issue: they're harmless, so remove them when next editing it.

A reminder message that never reached the agents, and its tests, went with [#73](https://github.com/mkny13/crate-cataloger/issues/73).

## Checked and found sound

- **Vinyl only.** No command can add a release that isn't vinyl.
- **No double adds from retries.** The tool resends an add only when Discogs never received or refused the first one.
- **Reading your collection.** Every page is read, and second copies are counted.
- **Undo logs.** Each row is saved as it's written, and a new run never overwrites an older log.
- **Edited files.** Ids from a review file or undo log are checked before anything is sent to Discogs.
- **Phone page access.** Requests without the link's key are refused, and a double tap can't add twice.
- **Token.** It's checked before it's saved, and a rejected one isn't saved.
- **Same-name albums.** If you own none of them, they're marked `CHECK`, not guessed.
- **`dupes` file.** The grouping and the rows are right. Only the printed count can be off (C13).
- **Merge protection.** `main` accepts a pull request only after the tests pass.
