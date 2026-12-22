#!/usr/bin/env python3
"""Flow review: turn a repo's uncommitted diff + a flows.json into one IDE-like HTML page.

  build.py index --repo PATH                       compact list of changed line ranges (for writing flows.json)
  build.py build --repo PATH --flows F [--out O]   write the page; prints coverage and bad refs
  build.py build ... --prior STATE                 carry a review round over: STATE is the flow-review-state
                                                   block the page's Submit (or Copy state) put in the prompt

--out defaults to $ORCA_CHAT_SCRATCH_DIR (when set) or /tmp/flow-review/, named after the repo and branch.
"""
import argparse, json, os, re, subprocess, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
KEEP = 4            # context lines kept around a change or a ref
MAX_FILE_LINES = 6000


def git(repo, *args):
    return subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True,
                          errors="replace", check=True).stdout


def collect(repo, base):
    """Return {path: {status, old, rows:[(t, o, n, text)]}} for the diff vs base plus untracked files."""
    files = {}
    raw = git(repo, "diff", base, "-M", "--no-color", "--no-ext-diff", "-U%d" % MAX_FILE_LINES)
    cur = None
    o = n = 0
    for line in raw.split("\n"):
        if line.startswith("diff --git "):
            m = re.match(r"diff --git a/(.*) b/(.*)", line)
            cur = {"status": "M", "old": m.group(1), "rows": []}
            files[m.group(2)] = cur
            continue
        if cur is None:
            continue
        if line.startswith("new file mode"):
            cur["status"] = "A"
        elif line.startswith("deleted file mode"):
            cur["status"] = "D"
        elif line.startswith("rename from"):
            cur["status"] = "R"
        elif line.startswith("Binary files"):
            cur["binary"] = True
        elif line.startswith("@@"):
            m = re.match(r"@@ -(\d+)(?:,\d+)? \+(\d+)", line)
            o, n = int(m.group(1)), int(m.group(2))
        elif line.startswith(("--- ", "+++ ", "index ", "similarity", "rename to", "old mode", "new mode")):
            pass
        elif line.startswith("+"):
            cur["rows"].append(("+", None, n, line[1:])); n += 1
        elif line.startswith("-"):
            cur["rows"].append(("-", o, None, line[1:])); o += 1
        elif line.startswith(" "):
            cur["rows"].append((" ", o, n, line[1:])); o += 1; n += 1
    # deleted-file paths come through as a/X b/X; fine. Fix paths for deletes keyed by b/.
    for path in git(repo, "ls-files", "--others", "--exclude-standard").splitlines():
        full = os.path.join(repo, path)
        try:
            with open(full, encoding="utf-8") as fh:
                text = fh.read()
        except (UnicodeDecodeError, OSError):
            files[path] = {"status": "A", "old": path, "rows": [], "binary": True}
            continue
        lines = text.split("\n")
        if lines and lines[-1] == "":
            lines.pop()
        files[path] = {"status": "A", "old": path,
                       "rows": [("+", None, i + 1, l) for i, l in enumerate(lines[:MAX_FILE_LINES])]}
    return {p: f for p, f in files.items() if f["rows"] or f.get("binary")}


def prev_new(rows):
    """For each row, the last new-side line number seen before it (anchor for deleted rows)."""
    out, last = [], 0
    for t, o, n, _ in rows:
        out.append(last)
        if n is not None:
            last = n
    return out


def ref_hits(rows, anchors, ref):
    a, b = ref["lines"]
    old = ref.get("side") == "old"
    hits = set()
    for i, (t, o, n, _) in enumerate(rows):
        if old:
            if o is not None and a <= o <= b:
                hits.add(i)
        elif n is not None:
            if a <= n <= b:
                hits.add(i)
        elif a - 1 <= anchors[i] <= b:
            hits.add(i)
    return hits


def blocks(idxs):
    """Group sorted indexes into contiguous (start, end) blocks."""
    out = []
    for i in sorted(idxs):
        if out and i == out[-1][1] + 1:
            out[-1][1] = i
        else:
            out.append([i, i])
    return out


def describe(rows, s, e):
    ns = [r[2] for r in rows[s:e + 1] if r[2] is not None]
    if ns:
        return "+%d-%d" % (min(ns), max(ns)) if min(ns) != max(ns) else "+%d" % ns[0]
    anchor = prev_new(rows)[s]
    return "-del after %d (old %d-%d)" % (anchor, rows[s][1], rows[e][1])


def load_prior(path):
    """The flow-review-state JSON, from a file holding just the JSON or the whole pasted prompt."""
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    m = re.search(r"```flow-review-state[ \t]*\n(.*?)\n```", text, re.S)
    try:
        prior = json.loads(m.group(1) if m else text)
    except ValueError as e:
        sys.exit("--prior %s: no flow-review-state JSON found (%s)" % (path, e))
    if not isinstance(prior, dict) or prior.get("v") != 1:
        sys.exit("--prior %s: not a flow-review-state (v1) block" % path)
    return prior


def resolve_base(args):
    """--base wins; else the base the prior round used (so commits in between don't shrink the diff); else HEAD."""
    args.prior_state = load_prior(args.prior) if getattr(args, "prior", None) else None
    if args.base is None:
        sha = (args.prior_state or {}).get("base_sha")
        if sha:
            try:
                git(args.repo, "rev-parse", "--verify", "-q", sha + "^{commit}")
                args.base = sha
                print("base: %s (from --prior, the same range as last round)" % sha[:12])
            except subprocess.CalledProcessError:
                print("note: last round's base %s is not in this repo; using HEAD" % sha[:12])
    if args.base is None:
        args.base = "HEAD"


def cmd_index(args):
    resolve_base(args)
    files = collect(args.repo, args.base)
    for path in sorted(files):
        f = files[path]
        if f.get("binary"):
            print("%s [%s binary]" % (path, f["status"])); continue
        changed = [i for i, r in enumerate(f["rows"]) if r[0] != " "]
        add = sum(1 for r in f["rows"] if r[0] == "+"); rem = sum(1 for r in f["rows"] if r[0] == "-")
        # merge blocks separated by <= 3 context lines
        merged = []
        for s, e in blocks(changed):
            if merged and s - merged[-1][1] <= 4:
                merged[-1][1] = e
            else:
                merged.append([s, e])
        print("%s [%s +%d -%d] %s" % (path, f["status"], add, rem,
                                      ", ".join(describe(f["rows"], s, e) for s, e in merged)))


def cmd_build(args):
    resolve_base(args)
    prior = args.prior_state
    files = collect(args.repo, args.base)
    with open(args.flows) as fh:
        spec = json.load(fh)
    # a ref to a file the diff doesn't touch: show that file as unchanged context ("·")
    for fl in spec.get("flows", []):
        for st in fl.get("steps", []):
            for ref in st.get("refs", []):
                path = ref.get("file", "")
                full = os.path.join(args.repo, path)
                if path not in files and os.path.isfile(full):
                    try:
                        with open(full, encoding="utf-8") as fh:
                            lines = fh.read().split("\n")
                    except (UnicodeDecodeError, OSError):
                        continue
                    if lines and lines[-1] == "":
                        lines.pop()
                    files[path] = {"status": "·", "old": path,
                                   "rows": [(" ", i + 1, i + 1, l) for i, l in enumerate(lines[:MAX_FILE_LINES])]}
    problems, covered = [], {p: set() for p in files}
    wanted = {p: set() for p in files}
    for fl in spec.get("flows", []):
        ids = {s["id"] for s in fl.get("steps", [])}
        for e in fl.get("edges", []):
            if e[0] not in ids or e[1] not in ids:
                problems.append("flow %s: edge %s references an unknown step" % (fl["id"], e))
        for st in fl.get("steps", []):
            for ref in st.get("refs", []):
                f = files.get(ref["file"])
                if f is None:
                    problems.append("%s/%s: %s is not in the diff" % (fl["id"], st["id"], ref["file"])); continue
                rows = f["rows"]; anchors = prev_new(rows)
                hits = ref_hits(rows, anchors, ref)
                if not hits:
                    problems.append("%s/%s: %s %s matches no line" % (fl["id"], st["id"], ref["file"], ref["lines"]))
                changed_hits = {i for i in hits if rows[i][0] != " "}
                covered[ref["file"]] |= changed_hits
                if not changed_hits:          # a ref to unchanged code: keep those lines visible
                    wanted[ref["file"]] |= hits

    flow_ids = {fl["id"] for fl in spec.get("flows", [])}
    for r in (spec.get("overview") or {}).get("requirements", []):
        if r.get("status") not in ("covered", "partial", "missing", "later"):
            problems.append("requirement %s: status must be covered, partial, missing or later" % r.get("id"))
        for fid in r.get("flows", []):
            if fid not in flow_ids:
                problems.append("requirement %s: unknown flow %s" % (r.get("id"), fid))
    for t in spec.get("tests", []):
        if t.get("flow") and t["flow"] not in flow_ids:
            problems.append("test %s: unknown flow %s" % (t.get("id"), t["flow"]))
    replies, notes = spec.get("replies", []), []
    asked = {}
    if prior:
        asked = {str(c.get("n")): c for c in prior.get("comments", [])}
        asked.update({"F%s" % x.get("f"): x for x in prior.get("failed", [])})
    elif replies:
        problems.append("replies: there is no --prior round to reply to")
    for r in replies:
        if r.get("status") not in ("fixed", "replied", "question"):
            problems.append("reply %s: status must be fixed, replied or question" % r.get("n"))
        if prior and str(r.get("n")) not in asked:
            problems.append("reply %s: last round has no comment or failed check with that number" % r.get("n"))
    if prior:
        answered = {str(r.get("n")) for r in replies}
        n = lambda k, w: "%d %s%s" % (len(prior.get(k, [])), w, "" if len(prior.get(k, [])) == 1 else "s")
        notes.append("round %d (after round %d): carried over %s, %s, %s, %s"
                     % ((prior.get("round") or 1) + 1, prior.get("round") or 1, n("reviewed", "reviewed step"),
                        n("comments", "sent comment"), n("failed", "failed check"), n("drafts", "draft comment")))
        notes += ["no reply for %s" % (k if k.startswith("F") else "comment " + k) for k in asked if k not in answered]

    data_files, total, unmapped = [], 0, []
    for path in sorted(files):
        f = files[path]
        rows = f["rows"]
        changed = [i for i, r in enumerate(rows) if r[0] != " "]
        total += len(changed)
        miss = [i for i in changed if i not in covered[path]]
        for s, e in blocks(miss):
            unmapped.append("%s %s" % (path, describe(rows, s, e)))
        keep = set()
        for i in changed + sorted(wanted[path]):
            keep.update(range(max(0, i - KEEP), min(len(rows), i + KEEP + 1)))
        segs = []
        for s, e in blocks(keep):
            first = rows[s]
            o0 = first[1] if first[1] is not None else next((r[1] for r in rows[s:] if r[1] is not None), 1)
            n0 = first[2] if first[2] is not None else next((r[2] for r in rows[s:] if r[2] is not None), prev_new(rows)[s] + 1)
            segs.append({"o": o0, "n": n0, "l": [r[0] + r[3] for r in rows[s:e + 1]]})
        data_files.append({"path": path, "status": f["status"], "old": f["old"], "binary": bool(f.get("binary")),
                           "add": sum(1 for r in rows if r[0] == "+"), "del": sum(1 for r in rows if r[0] == "-"),
                           "segs": segs})

    branch = git(args.repo, "rev-parse", "--abbrev-ref", "HEAD").strip()
    data = {"title": spec.get("title") or branch, "summary": spec.get("summary", ""),
            "repo": os.path.basename(os.path.realpath(args.repo)), "branch": branch, "base": args.base,
            "base_sha": git(args.repo, "rev-parse", "--verify", "-q", args.base + "^{commit}").strip(),
            "prior": prior, "replies": replies,
            "flows": spec.get("flows", []), "files": data_files,
            "overview": spec.get("overview") or {}, "tests": spec.get("tests", [])}
    with open(os.path.join(HERE, "viewer.html")) as fh:
        html = fh.read()
    # Cloudflare's Rocket Loader rewrites <script> tags in pages served through it (e.g. a file
    # attachment downloaded from a Cloudflare-fronted site). The rewritten copy loads a loader from
    # that site, so the saved file never runs its script and renders empty. data-cfasync="false"
    # opts a tag out. Done here, on the template only, so an edited viewer.html can't lose it.
    html = re.sub(r"<script(?![^>]*data-cfasync)", '<script data-cfasync="false"', html)
    payload = json.dumps(data, separators=(",", ":")).replace("</", "<\\/")
    html = html.replace("/*__DATA__*/null", payload)
    if not args.out:
        slug = re.sub(r"[^A-Za-z0-9_-]+", "-", "%s-%s" % (data["repo"], branch)).strip("-")[:60]
        folder = os.environ.get("ORCA_CHAT_SCRATCH_DIR") or "/tmp/flow-review"
        args.out = os.path.join(folder, "flow-review-%s-%s.html" % (slug, format(int(time.time()) % 0xFFFFF, "x")))
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, "w") as fh:
        fh.write(html)

    n_cov = sum(len(c) for c in covered.values())
    kb = len(html.encode()) // 1024
    print("wrote %s (%d KB)" % (args.out, kb))
    if kb >= 500:
        print("note: over Orca's 512 KB inline limit; open it in a browser instead")
    print("changed lines in a flow: %d/%d" % (n_cov, total))
    for n in notes:
        print(n)
    if problems:
        print("\nBAD REFS:"); print("\n".join("  " + p for p in problems))
    if unmapped:
        print("\nNOT IN ANY FLOW (%d blocks):" % len(unmapped)); print("\n".join("  " + u for u in unmapped))
    return 1 if problems else 0


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("index", "build"):
        p = sub.add_parser(name)
        p.add_argument("--repo", default=".")
        p.add_argument("--base", help="diff base (default: last round's base with --prior, else HEAD = uncommitted changes)")
        p.add_argument("--prior", help="the flow-review-state block from the review prompt (a file)")
        if name == "build":
            p.add_argument("--flows", required=True)
            p.add_argument("--out", help="output .html (default: see module doc)")
    args = ap.parse_args()
    sys.exit(cmd_index(args) if args.cmd == "index" else cmd_build(args))


if __name__ == "__main__":
    main()
