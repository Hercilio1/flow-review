---
name: flow-review
description: Build an IDE-like code review page for a git repo's changes (uncommitted by default, or a whole branch). The page has an Overview (what was built, which requirements are covered), flow charts that highlight the exact code they touch, a Tests tab of manual checks, and PR-style comments that Submit copies as a prompt. Use when the user asks to "review my changes visually", for a "flow review", or to see the flows a diff touches; also when they ask to update or rebuild the review page, or paste a prompt with a `flow-review-state` block (a next review round: keep what they already reviewed).
---

# Flow review

You read the diff and write one `flows.json`. Then `build.py` turns the diff and that file into a single self-contained HTML page (`viewer.html` is the template). The files sit next to this SKILL.md, and `example/flows.example.json` shows the shape.

## Steps

1. **Index the diff:** `python3 <skill-dir>/build.py index --repo <repo> [--base <ref>]` prints each changed file with its changed new-side line ranges. Read the diff itself (`git diff <base>`) and the new files.
2. **Find what the change was meant to do.** Look for a story, ACs, a spec, a PR description, or the user's request: the ticket key in the branch name, specs and plans in the repo, commit messages, and a tracker (Jira, etc.) when one is connected. If you find none, say so in the overview and don't invent requirements.
3. **Write `flows.json`** to `$ORCA_CHAT_SCRATCH_DIR`, or `/tmp/flow-review/` when that isn't set (never inside the repo).
   - **flows:** 4–8. A flow is a runtime path someone would trace, from entry through decisions and data to output. It is not a list of files. Give each flow 4–8 steps, and put its tests in the last step (kind `test`).
   - **overview.built:** 3–5 bullets saying what the change does for the product.
   - **overview.requirements:** one entry per AC or request, with a `status`:
     - `covered`: the diff does it.
     - `partial`: some of it is done; say what's missing in `note`.
     - `missing`: it was asked for in this change and isn't there.
     - `later`: it isn't meant for this change.
     
     Link each one to the flows that implement it.
   - **tests:** 3–8 functional checks for a person to run by hand, the ones you did not run yourself: a scenario in the app (open this, enter that, see this), or a command to run followed by what to look at (a log line, a query result, a page). Leave out unit tests, lint, builds and reading a file to check its content: you run those yourself, and their results go in your summary, not here. Each check has the setup data, short steps and the result to expect, with real values (`24-CI-00077`). Write each command, query or text to paste in full, in a fenced block inside `setup`, a step or `expect` (`"Run it:\n```bash\nphp cron/sync.php --id 42\n```"`), one block per thing to paste; the page shows it with a Copy button. Run read-only commands once yourself to be sure they work as written. If nothing in the change can be checked by hand, leave `tests` empty.
4. **Build:** `python3 <skill-dir>/build.py build --repo <repo> --flows <json> [--base <ref>] [--out page.html]`. Fix every `BAD REFS` line. Aim for 100% of changed lines in some flow; anything left over shows on a "Not in any flow" card.
5. **Show it.** In an Orca chat, put `::orca-visual{file="<file name>"}` on its own line. Past 500 KB (the script warns you), give the path to open in a browser instead.
6. **Reply in a few lines:** the coverage, the requirements that are partial or missing, and the 2–4 `check` items that matter most. The review lives in the page.

## Next rounds: rebuilding after a review

A review prompt from the page (Submit) or a Copy state paste ends with a fenced ```` ```flow-review-state ```` block. It holds what the reviewer did: reviewed steps, test results, and the comments they sent (or drafts). When you rebuild the page for that review, carry it over:

1. **Address the review first** if it has comments, as the prompt asks.
2. **Save the block** to a file next to `flows.json`, outside the repo. The whole pasted prompt works too.
3. **Update `flows.json`** for the new code:
   - Fix the line ranges that moved.
   - Keep the flow and step `id`s of steps that are still the same. A mark follows the step's id; a renamed step keeps its mark only if its code is identical.
   - Add `replies`, one per comment and failed check from the prompt: `{"n": 1, "status": "fixed", "text": "Key is now per attempt."}`. `n` is the comment number, or `"F1"` for a failed check. `status` is `fixed`, `replied` or `question`. Keep `text` to one line.
4. **Build with `--prior <file>`.** Leave `--base` off: the build reuses last round's base, so commits made in between don't drop code from the review. The build prints the round, what it carried over, and any comment that has no reply yet.

On the page:
- A step, and each of its ranges, stays ✓ reviewed while its code is the same, even if that code moved. In a step whose code changed, only the changed ranges lose their ✓.
- A step whose code changed shows ↻ and "changed since you reviewed it". A step new this round shows +.
- A passed test resets when its flow's code changes. A failed test shows its note from last round and your reply.
- The Overview starts with what changed since last round, with links to each step.

## Writing the text

Someone will scan every word in this page, so keep it short and plain:
- One idea per sentence, about 20 words at most. `note` takes 1–2 sentences, `check` is one question, and `why` is one sentence.
- Use plain words. A code name is fine when the reader will see it in the code (`case_number_conflict`); otherwise name the behavior.
- When a rule is hard to follow, add an `example`: real input → result. For instance: "`24-CI-77` vs `24CI00077` → same case, links."
- Put backticks around code, values and commands. They render as code. `**bold**` works too.

## flows.json

```json
{"title": "...", "summary": "one line",
 "overview": {"source": "where the requirements came from",
   "built": ["short bullet", "..."],
   "requirements": [{"id": "AC1", "title": "short", "status": "covered|partial|missing|later",
                     "text": "what it asks, in one line", "note": "gap or caveat", "example": "input → result",
                     "flows": ["flow-id"]}]},
 "flows": [{"id": "x", "name": "...", "emoji": "🔀", "why": "what this path does and what changed",
   "steps": [{"id": "a", "label": "≤ 40 chars", "kind": "entry|step|decision|data|config|output|test",
              "change": "new|changed|same", "note": "...", "check": "...", "example": "...",
              "refs": [{"file": "path/from/repo/root", "lines": [10, 42]}]}],
   "edges": [["a", "b"], ["b", "c", "optional label"]]}],
 "tests": [{"id": "t1", "title": "what it proves", "covers": ["AC1"], "flow": "x",
            "setup": "data to have first", "steps": ["do this", "then this"], "expect": "what you should see",
            "example": "optional"}],
 "replies": [{"n": 1, "status": "fixed|replied|question", "text": "one line"}]}
```

- `refs` use new-side line numbers. Code that was only deleted takes `"side": "old"`. A ref to unchanged code shows those lines too. Prefer tight ranges.
- `change: same` steps keep the path readable and are drawn dimmed.
- `replies` only exists in a later round, with `--prior` (see Next rounds).
- A test's `flow` also decides when a passed result resets: when any step of that flow changes. With no `flow`, any change resets it.

## The page

- **Tabs on the right:** Overview, Flows, Tests and Review. Drag the panel's left edge to resize it; double-click the edge to reset it.
- **Flows:** clicking a block highlights its lines in the diff and opens all its files as editor tabs. Clicking a highlighted line selects its block.
- **Classes** (the Explorer's Files | Classes switch, or `c`): a class diagram of the selected block (what its lines touch, plus what that links to), of the flow's files, or of all of them. `build.py` reads it from the code (PHP, Python, JS/TS); there is nothing to write for it.
  - A box is a class, interface, abstract class, trait or enum, with its new (green) and changed (yellow) members. A file of plain functions is a «module» box; a config or data file is a «config» box.
  - Lines show extends (solid ▷), implements (dashed ▷), uses (dashed) and tests (dotted).
  - Gray boxes are code the change did not touch: classes a changed class extends, implements or shares with other changed classes, pulled in so the diagram makes sense. Their files open from the diagram but stay out of the file tree.
  - A dashed box is changed code from another flow. Selecting a step lights up the classes and members it touches. Clicking a box or a member opens the file at that line.
- **A ✓ per range:** each block lists its ranges, one per run of lines in one file (`Adapter.php:24–31`), each with a ✓. The ✓ also sits in the editor where the range starts, and `v` checks the range in view and moves to the next one. A block is reviewed when all its ranges are; marking the block checks them all. The ✓ in the file tree and on diagram boxes checks the selected block's ranges in that file. A range's ✓ is tied to its code, is shared by blocks that point at the same change, and carries over to the next round.
- **Tests:** commands and text to paste show as code blocks with a Copy button. Mark each check ✓ Pass or ✗ Fail. A failed check asks "what happened?", and Copy as checklist gives you markdown.
- **Comments, as on a PR:** drag the `+` next to the line numbers (shift-click extends), or select code and click 💬 Comment.
- **Submit** (Review tab) copies one prompt: every comment with its file, lines, code and flow, plus the failed checks with their notes. The prompt asks the agent to address or reply to each comment by number. When that prompt comes back to you, work through it item by item.
- **Saved in the browser:** reviewed marks, comments and test results stay in localStorage, keyed by repo and title. To move them to a rebuilt page, use `--prior` (see Next rounds). The page also merges the browser's own copy.
- **Copy state** (Review tab) copies the progress without sending comments, for a rebuild the reviewer asks for without a Submit. Its draft comments come back as drafts, pinned to the same code even if it moved; a draft whose code is gone is marked OUTDATED.
- **Keys:** `←/→` step, `r` mark the step reviewed, `v` check the range in view, `c` Classes view, `1–9` switch flow, `[ ]` jump between blocks, `f` toggle focus dimming.
- **Resizing:** drag the Explorer's right edge or the right panel's left edge; double-click to reset.
- `--base HEAD` (the default without `--prior`) covers staged, unstaged and untracked changes. `--base <ref>` covers everything since that ref. `--base <ref> --head <ref>` reviews a range of commits from git alone (a PR, or work that was committed after the page was asked for), without the working tree: use it when the working tree has other edits in progress. Unchanged code is folded to 4 lines around changes.
- To change the look, edit `viewer.html`. The build replaces `/*__DATA__*/null` in it with the page data.
- **Every `<script>` tag must carry `data-cfasync="false"`.** Sites behind Cloudflare with Rocket Loader on rewrite script tags when a file is downloaded, and the saved page then renders empty. `build.py` adds the attribute to any tag missing it; keep it if you edit `viewer.html` or hand-patch a built page.
