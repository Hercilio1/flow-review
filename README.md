# flow-review

Review code by the flows it changes, not file by file.

flow-review is a [Claude Code](https://docs.claude.com/en/docs/claude-code) skill. Claude reads your diff and writes a short `flows.json`: what was built, which requirements it covers, the runtime flows it touches and how to test it by hand. A small Python script turns that and the diff into **one self-contained HTML page** that looks like VS Code.

Click a step in a flow chart and the editor jumps to the exact lines behind it. Leave comments the way you would on a PR. **Submit** copies them as a prompt you paste back to Claude.

![Flows tab: the chart on the right, the code behind the selected step on the left](docs/flows.png)

## What's on the page

| Tab | What you get |
| --- | --- |
| **Overview** | What the change does, in 3–5 bullets. Each AC or request is marked `covered`, `partial`, `missing` or `later`, with a short example. |
| **Flows** | A library of flow charts (entry → decisions → data → output). Click a step: its code is highlighted and the rest dims. The inspector says what changed and what to check. |
| **Tests** | Functional checks for you to run by hand (scenarios in the app, or a command and what to look at), not the unit tests the agent already ran. Real values: setup, steps, expected result. Commands to run show as code blocks with a Copy button. Mark each one pass or fail and add a note. |
| **Review** | Your comments grouped by file, an overall note and **Submit · copy prompt**. |

Around the tabs:

- An **explorer** on the left lists only the changed files. Each file shows how many flow steps touch it, and a ✓ for the selected step's ranges in it.
- **Classes view:** switch the explorer to Classes for a class diagram of the selected step (block), or of the whole flow: what extends, implements and uses what. New and changed members are colored. Untouched classes the change relies on show in gray. Click a class or a method to open it.
- **Tabs:** clicking a step opens all its files as editor tabs.
- The **diff editor** shows VS Code-style additions and removals. Each step gets a CodeLens-style label above its lines, and an overview ruler runs down the right edge.
- **Comments:** click the `+` in the gutter, drag across lines, or select text and click **Comment**. Comments stay on the page until you clear them, even after a reload.
- A **"Not in any flow"** list catches changed lines no flow explains, so nothing slips by.
- **Reviewed marks per range:** each step lists the ranges it covers (`Adapter.php:24–31`), each with its own ✓. Check them one by one (or press `v` in the editor), and the step is reviewed when all are. Marking the step reviewed checks them all.
- **Resizable panel:** drag the right panel's edge. Double-click it to reset.

![Classes view: the flow's classes and modules, with untouched ones in gray](docs/classes.png)

| Overview | Tests | Review |
| --- | --- | --- |
| ![Overview](docs/overview.png) | ![Tests](docs/tests.png) | ![Review](docs/review.png) |

### The Submit prompt

Submit copies something like this (full sample in [`docs/prompt-example.md`](docs/prompt-example.md)):

````md
Please work through my code review of the uncommitted changes in `flow-review-demo` ...

### 1. `app/payments/charge.py` L19
_Flow: Declined card at checkout › charge(): paid or declined?_

```python
   19 +     result = gateway.charge(card, order.total, key=f"{order.id}:charge")
```

**Comment:** Use a key per attempt, or the retry just replays the first decline.

### Manual checks that failed

**F1. The retry can succeed** (AC1)
- Expected: The order is `paid`, with one charge on the card.
- What happened: Order went to failed. The gateway returned the cached decline.

---

When you rebuild the flow-review page for this review (now, or when I ask), keep my progress: ...

```flow-review-state
{"v":1,"round":1,"steps":{"checkout/charge":"1x4f…", ...},"reviewed":{...},"comments":[...]}
```
````

Paste it into Claude. It fixes or replies to each comment by number. The block at the end is your progress for the next round (see below).

### Review rounds

Send the review, let Claude fix things, ask for the page again. **What you already reviewed stays reviewed** unless its code changed.

![Round 2: the steps whose code changed show ↻, the rest keep their ✓](docs/rounds.png)

- **The prompt carries your progress.** Submit ends with a small `flow-review-state` block. Claude passes it to `build.py --prior` when it rebuilds, so a new page in a new browser starts where you left off.
- **A ✓ is tied to the code, not the line numbers.** Each step's mark, and each range's, stores a hash of the code it points at. In a step whose code changed, only the ranges that changed lose their ✓. A step stays reviewed while that code is the same, even if it moved. If the code changed, the step shows ↻ "changed since you reviewed it". Steps new this round show +.
- **Comments come back answered.** Last round's comments show with Claude's reply (fixed, replied or question), inline when the code is still there. Click **follow up** to answer on the same lines.
- **Tests:** a pass stays until the code of its flow changes. A failed check shows your note and Claude's reply, so you know to run it again.
- **The Overview opens with a summary:** "9 steps still reviewed · 3 changed · 1 new · 1/1 comments answered", with links to each changed step.
- **Commits in between are fine.** The rebuild reuses last round's base, so committed code stays in the review.
- **Copy state** (Review tab) does the same without sending comments. Your drafts come back pinned to the same code, even if it moved.

## Install

```bash
git clone https://github.com/Hercilio1/flow-review ~/.claude/skills/flow-review
```

That's it. Claude Code picks up skills in `~/.claude/skills/`. To use it in one project only, clone it into `<project>/.claude/skills/flow-review` instead.

Needs `python3` (3.8+, standard library only) and `git`. The page itself has no dependencies and works offline.

## Use

In Claude Code, inside a git repo with changes:

```text
> flow review my changes
> flow review this branch against main
```

Claude indexes the diff and looks for the story or ACs (the ticket key in the branch name, specs, commits, your tracker). Then it writes `flows.json`, builds the page and gives you the path. It never invents requirements. If it finds none, the Overview says so.

By default it reviews **uncommitted changes**, including new files. Pass a base ref to review a whole branch.

## Try it without Claude

The repo ships a small demo: a checkout app where a soft card decline now queues one retry.

```bash
bash example/make-demo.sh                 # creates /tmp/flow-review-demo with uncommitted changes
python3 build.py build \
  --repo /tmp/flow-review-demo \
  --flows example/flows.example.json \
  --out /tmp/flow-review-demo.html
```

Open `/tmp/flow-review-demo.html` in a browser. The demo has one real bug for you to find. The screenshots above show it.

## Run it by hand

```bash
# 1. list changed files and their changed line ranges
python3 build.py index --repo <repo> [--base <ref>]

# 2. write flows.json (see example/flows.example.json), then build
python3 build.py build --repo <repo> --flows flows.json [--base <ref>] [--out page.html]

# a range of commits, from git only (a PR, without checking it out or touching your working tree)
python3 build.py build --repo <repo> --flows flows.json --base main --head my-branch

# next round: the state block from the review prompt, saved to a file
python3 build.py build --repo <repo> --flows flows.json --prior state.md
```

`build` checks every ref against the diff:

- It prints **BAD REFS** for lines that don't exist.
- It reports **coverage**: how many changed lines sit in at least one flow. Aim for 100%.
- A ref can also point at an unchanged file to show context. It appears greyed out in the explorer.

## flows.json in short

```jsonc
{
  "title": "Checkout: retry soft declines once",
  "summary": "One sentence on the change.",
  "overview": {
    "source": "story SHOP-42",
    "built": ["What the change does, in plain words"],
    "requirements": [
      { "id": "AC1", "title": "Retry a soft decline once", "status": "covered", "flows": ["checkout"] }
    ]
  },
  "flows": [{
    "id": "checkout", "name": "Declined card at checkout", "emoji": "💳",
    "why": "Why this flow matters",
    "steps": [{
      "id": "charge", "label": "charge(): paid or declined?", "kind": "decision", "change": "changed",
      "note": "What changed", "check": "What the reviewer should check",
      "refs": [{ "file": "app/payments/charge.py", "lines": [1, 22] }]
    }],
    "edges": [["entry", "charge"], ["charge", "pending", "declined"]]
  }],
  "tests": [{ "id": "T1", "title": "...", "covers": ["AC1"], "setup": "...", "steps": ["..."], "expect": "..." }]
}
```

- Step `kind` is one of `entry`, `step`, `decision`, `data`, `config`, `output` or `test`.
- Step `change` is one of `new`, `changed` or `same`.
- Line numbers are new-side. Use `"side": "old"` for removed code.

The full schema and the writing guide Claude follows are in [`SKILL.md`](SKILL.md).

## How it works

```text
git diff ──┐
           ├── build.py ──> viewer.html + JSON data ──> one .html file
flows.json ┘
```

`build.py` parses `git diff` and the untracked files, and reads the classes and functions in them for the Classes view (a light parser for PHP, Python and JS/TS). It keeps a few lines of context around each change and folds the rest. Then it injects everything as JSON into `viewer.html`. The viewer is plain HTML, CSS and JS: no build step, no CDN, no network. Comments, test results and reviewed marks are saved in the browser's `localStorage`, and travel to the next build through `--prior`.

The script tag carries `data-cfasync="false"`. Without it, a page downloaded from a site behind Cloudflare Rocket Loader comes out blank, because Cloudflare rewrites the tag to load through its own loader.

## License

[MIT](LICENSE)
