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


HEAD_REF = None     # --head: review base..HEAD_REF from git, without the working tree
_TREE = None


def read_lines(repo, path):
    """A file's lines at --head (or on disk), or None when it isn't there or isn't text."""
    try:
        if HEAD_REF:
            text = subprocess.run(["git", "-C", repo, "show", "%s:%s" % (HEAD_REF, path)], capture_output=True, check=True).stdout.decode("utf-8")
        else:
            with open(os.path.join(repo, path), encoding="utf-8") as fh:
                text = fh.read()
    except (subprocess.CalledProcessError, UnicodeDecodeError, OSError):
        return None
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return lines


def exists(repo, path):
    global _TREE
    if not HEAD_REF:
        return os.path.isfile(os.path.join(repo, path))
    if _TREE is None:
        _TREE = set(git(repo, "ls-tree", "-r", "--name-only", HEAD_REF).splitlines())
    return path in _TREE


def collect(repo, base):
    """Return {path: {status, old, rows:[(t, o, n, text)]}} for the diff vs base plus untracked files
    (or, with --head, the diff between the two commits)."""
    files = {}
    raw = git(repo, "diff", base, *([HEAD_REF] if HEAD_REF else []), "-M", "--no-color", "--no-ext-diff", "-U%d" % MAX_FILE_LINES)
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
    for path in ([] if HEAD_REF else git(repo, "ls-files", "--others", "--exclude-standard").splitlines()):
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

# ---------- outline: classes, functions and how they connect (the Classes view) ----------
# A light, regex-and-brace parser: good enough to draw a class diagram of a diff, not a compiler.
# Each file gives items (a class, interface, trait, enum, a module of plain functions, or a
# config/data file) with their members, line ranges and the names their code refers to.
LANG = {"php": "php", "py": "py", "js": "js", "jsx": "js", "ts": "js", "tsx": "js", "mjs": "js", "cjs": "js"}
DATA_EXT = {"json", "yml", "yaml", "xml", "toml", "ini", "neon", "sql", "csv", "env", "tpl", "tmpl", "twig", "html", "sh"}
MAX_CONTEXT = 40       # untouched classes pulled in so the diagram makes sense
PHP_BUILTINS = set("""Exception Throwable Error TypeError ValueError ArgumentCountError ErrorException RuntimeException LogicException
InvalidArgumentException DomainException LengthException OutOfRangeException OutOfBoundsException RangeException OverflowException
UnderflowException UnexpectedValueException BadFunctionCallException BadMethodCallException JsonException PDOException
DateTime DateTimeImmutable DateTimeInterface DateInterval DatePeriod DateTimeZone Closure Generator stdClass ArrayObject
ArrayIterator ArrayAccess Countable IteratorAggregate Iterator Traversable JsonSerializable Stringable Serializable
PDO PDOStatement SplObjectStorage SplQueue SplStack WeakMap ReflectionClass ReflectionMethod""".split())
TEST_RE = re.compile(r"(^|/)(tests?|__tests__|spec)/|(Test\.php|_test\.py|\.(test|spec)\.[jt]sx?)$|(^|/)test_[^/]*\.py$")


def is_test(path):
    return bool(TEST_RE.search(path))


def scrub(text, lang):
    """Blank out comments and string contents (newlines kept), so braces and names can be read safely."""
    out, i, n = [], 0, len(text)
    while i < n:
        c = text[i]
        two = text[i:i + 2]
        if lang == "py" and text[i:i + 3] in ('"""', "'''"):
            q = text[i:i + 3]; j = text.find(q, i + 3)
            if j < 0:
                out.append(re.sub(r"[^\n]", " ", text[i:])); break
            out.append(q + re.sub(r"[^\n]", " ", text[i + 3:j]) + q); i = j + 3; continue
        if (lang == "py" and c == "#") or (lang != "py" and (two == "//" or (lang == "php" and c == "#"))):
            j = text.find("\n", i); j = n if j < 0 else j
            out.append(" " * (j - i)); i = j; continue
        if lang != "py" and two == "/*":
            j = text.find("*/", i + 2); j = n if j < 0 else j + 2
            out.append(re.sub(r"[^\n]", " ", text[i:j])); i = j; continue
        if lang == "php" and text.startswith("<<<", i):
            m = re.match(r"<<<\s*['\"]?(\w+)['\"]?", text[i:])
            if m:
                end = re.compile(r"^\s*" + m.group(1) + r"\b", re.M).search(text, i + m.end())
                j = end.end() if end else n
                out.append(re.sub(r"[^\n]", " ", text[i:j])); i = j; continue
        if c in "'\"" or (lang == "js" and c == "`"):
            j = i + 1
            while j < n and text[j] != c:
                if text[j] == "\\":
                    j += 1
                elif text[j] == "\n" and lang == "py":
                    break
                j += 1
            out.append(c + re.sub(r"[^\n]", " ", text[i + 1:j]) + (c if j < n else "")); i = j + 1; continue
        out.append(c); i += 1
    return "".join(out)


class Src:
    """A file's lines (with their real line numbers), scrubbed, with brace matching."""
    def __init__(self, numbered, lang):
        self.nums = [ln for ln, _ in numbered]
        raw = "\n".join(t for _, t in numbered)
        self.clean = scrub(raw, lang)
        self.lines = self.clean.split("\n")
        self.starts, pos = [], 0
        for l in self.lines:
            self.starts.append(pos); pos += len(l) + 1
        self.match, self.depth, stack, d = {}, [], [], 0
        li = 0
        for k, ch in enumerate(self.clean):
            while li < len(self.starts) and self.starts[li] == k:
                self.depth.append(d); li += 1
            if ch == "{":
                stack.append(k); d += 1
            elif ch == "}" and stack:
                self.match[stack.pop()] = k; d -= 1
        while len(self.depth) < len(self.lines):
            self.depth.append(d)

    def line_of(self, off):
        lo, hi = 0, len(self.starts) - 1
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if self.starts[mid] <= off:
                lo = mid
            else:
                hi = mid - 1
        return lo

    def block_end(self, i, stop_at_semicolon=False):
        """Index of the line that closes the block opened at/after line i (i itself when none opens)."""
        off = self.starts[i]
        b = self.clean.find("{", off)
        if stop_at_semicolon:
            s = self.clean.find(";", off)
            if s >= 0 and (b < 0 or s < b):
                return self.line_of(s)
        if b < 0 or b not in self.match:
            return i
        return self.line_of(self.match[b])

    def body(self, i, j):
        return "\n".join(self.lines[i:j + 1])


def vis_of(mods, name, lang):
    if lang == "py":
        return "-" if name.startswith("__") and not name.endswith("__") else "#" if name.startswith("_") else "+"
    return "-" if "private" in mods else "#" if "protected" in mods else "+"


def outline_php(src):
    ns, uses, items, funcs = "", {}, [], []
    lines = src.lines
    base_depth = 1 if re.search(r"namespace\s+[\w\\]+\s*\{", src.clean) else 0
    for i, l in enumerate(lines):
        m = re.match(r"\s*namespace\s+([\w\\]+)\s*[;{]", l)
        if m and not ns:
            ns = m.group(1)
        m = re.match(r"\s*use\s+(function\s+|const\s+)?([\w\\]+)\s*(?:as\s+(\w+))?\s*;", l)
        if m and src.depth[i] == base_depth:
            uses[m.group(3) or m.group(2).split("\\")[-1]] = m.group(2).lstrip("\\")
        m = re.match(r"\s*use\s+([\w\\]+)\\\{([^}]*)\}\s*;", l)
        if m:
            for part in m.group(2).split(","):
                pm = re.match(r"\s*([\w\\]+)(?:\s+as\s+(\w+))?", part)
                if pm:
                    uses[pm.group(2) or pm.group(1).split("\\")[-1]] = m.group(1).lstrip("\\") + "\\" + pm.group(1)
    i = 0
    while i < len(lines):
        l = lines[i]
        m = re.match(r"\s*((?:(?:abstract|final|readonly)\s+)*)(class|interface|trait|enum)\s+(\w+)", l)
        if m and src.depth[i] == base_depth:
            decl = src.body(i, min(i + 4, len(lines) - 1)).split("{")[0]
            ext = re.search(r"\bextends\s+([\w\\,\s]+?)(?:\bimplements\b|$)", decl)
            imp = re.search(r"\bimplements\s+([\w\\,\s]+)", decl)
            kind = m.group(2)
            if kind == "class" and "abstract" in m.group(1):
                kind = "abstract"
            end = src.block_end(i)
            it = {"name": m.group(3), "kind": kind, "i": i, "j": end, "members": [],
                  "ext": [x.strip() for x in ext.group(1).split(",") if x.strip()] if ext else [],
                  "impl": [x.strip() for x in imp.group(1).split(",") if x.strip()] if imp else []}
            if kind == "interface":   # an interface's "extends" are interfaces too
                it["impl"], it["ext"] = it["ext"] + it["impl"], []
            d = src.depth[i] + 1
            k = i + 1
            while k < end:
                ml = lines[k]
                if src.depth[k] != d:
                    k += 1; continue
                fm = re.match(r"\s*((?:(?:public|protected|private|static|abstract|final)\s+)*)function\s+&?\s*(\w+)\s*\(", ml)
                if fm:
                    e = src.block_end(k, stop_at_semicolon=True)
                    it["members"].append({"name": fm.group(2), "kind": "method", "vis": vis_of(fm.group(1), fm.group(2), "php"),
                                          "static": "static" in fm.group(1), "i": k, "j": e})
                    k = e + 1; continue
                pm = re.match(r"\s*((?:(?:public|protected|private|var|static|readonly)\s+)+)(?:\??[\w\\|]+\s+)?\$(\w+)", ml)
                if pm:
                    it["members"].append({"name": "$" + pm.group(2), "kind": "prop", "vis": vis_of(pm.group(1), "", "php"), "i": k, "j": k})
                cm = re.match(r"\s*((?:(?:public|protected|private|final)\s+)*)const\s+(\w+)", ml)
                if cm:
                    it["members"].append({"name": cm.group(2), "kind": "const", "vis": vis_of(cm.group(1), "", "php"), "i": k, "j": k})
                um = re.match(r"\s*use\s+([\w\\,\s]+);", ml)
                if um:
                    it["impl"] += [x.strip() for x in um.group(1).split(",") if x.strip()]
                if kind == "enum":
                    em = re.match(r"\s*case\s+(\w+)", ml)
                    if em:
                        it["members"].append({"name": em.group(1), "kind": "const", "vis": "+", "i": k, "j": k})
                k += 1
            items.append(it)
            i = end + 1; continue
        fm = re.match(r"\s*function\s+&?\s*(\w+)\s*\(", l)
        if fm and src.depth[i] == base_depth:
            e = src.block_end(i)
            funcs.append({"name": fm.group(1), "kind": "function", "vis": "+", "i": i, "j": e})
            i = e + 1; continue
        i += 1
    return ns, uses, items, funcs


def outline_py(src, modname):
    uses, items, funcs = {}, [], []
    lines = src.lines
    ind = lambda s: len(s) - len(s.lstrip())
    pkg = modname.rsplit(".", 1)[0] if "." in modname else ""

    def block_end(i):
        base, last = ind(lines[i]), i
        for k in range(i + 1, len(lines)):
            if not lines[k].strip():
                continue
            if ind(lines[k]) <= base and not lines[k].lstrip().startswith((")", "]", "}")):
                break
            last = k
        return last
    i = 0
    while i < len(lines):
        l = lines[i]
        m = re.match(r"from\s+(\.*)([\w.]*)\s+import\s+(.*)", l)
        if m:
            names, k = m.group(3), i
            if "(" in names:
                while ")" not in names and k + 1 < len(lines):
                    k += 1; names += " " + lines[k]
            mod = m.group(2)
            if m.group(1):
                up = pkg.split(".") if pkg else []
                up = up[:len(up) - (len(m.group(1)) - 1)] if len(m.group(1)) > 1 else up
                mod = ".".join([p for p in up if p] + ([mod] if mod else []))
            for part in names.strip("() ").split(","):
                pm = re.match(r"\s*(\w+)(?:\s+as\s+(\w+))?", part)
                if pm:
                    uses[pm.group(2) or pm.group(1)] = mod + "." + pm.group(1)
        m = re.match(r"class\s+(\w+)\s*(?:\(([^)]*)\))?\s*:", l)
        if m:
            end = block_end(i)
            bases = [b.strip().split(".")[-1] for b in (m.group(2) or "").split(",") if b.strip() and "=" not in b]
            it = {"name": m.group(1), "kind": "class", "i": i, "j": end, "members": [], "impl": [],
                  "ext": [b for b in bases if b not in ("object", "ABC", "Protocol", "Enum", "Exception")] }
            if any(b in ("ABC", "Protocol") for b in bases):
                it["kind"] = "abstract" if "ABC" in bases else "interface"
            if "Enum" in bases:
                it["kind"] = "enum"
            body_ind = None
            for k in range(i + 1, end + 1):
                if lines[k].strip():
                    body_ind = ind(lines[k]); break
            k = i + 1
            while k <= end:
                fm = re.match(r"\s*(?:async\s+)?def\s+(\w+)", lines[k])
                if fm and ind(lines[k]) == body_ind:
                    e = block_end(k)
                    it["members"].append({"name": fm.group(1), "kind": "method", "vis": vis_of("", fm.group(1), "py"), "i": k, "j": e})
                    k = e + 1; continue
                k += 1
            items.append(it)
            i = end + 1; continue
        fm = re.match(r"(?:async\s+)?def\s+(\w+)", l)
        if fm:
            e = block_end(i)
            funcs.append({"name": fm.group(1), "kind": "function", "vis": vis_of("", fm.group(1), "py"), "i": i, "j": e})
            i = e + 1; continue
        i += 1
    return modname, uses, items, funcs


def outline_js(src):
    uses, items, funcs = {}, [], []
    lines = src.lines
    i = 0
    while i < len(lines):
        l = lines[i]
        m = re.match(r"\s*(?:export\s+)?(?:default\s+)?(?:abstract\s+)?(class|interface)\s+(\w+)(?:\s+extends\s+([\w.]+(?:\s*,\s*[\w.]+)*))?(?:\s+implements\s+([\w.,\s]+?))?\s*\{?\s*$", l)
        if m and src.depth[i] == 0:
            end = src.block_end(i)
            it = {"name": m.group(2), "kind": m.group(1), "i": i, "j": end, "members": [],
                  "ext": [x.strip() for x in (m.group(3) or "").split(",") if x.strip()],
                  "impl": [x.strip() for x in (m.group(4) or "").split(",") if x.strip()]}
            if it["kind"] == "interface":
                it["impl"], it["ext"] = it["ext"], []
            k = i + 1
            while k < end:
                mm = re.match(r"\s*((?:(?:public|private|protected|static|async|readonly|get|set|override)\s+)*)#?(\w+)\s*\(", lines[k])
                if mm and src.depth[k] == src.depth[i] + 1 and mm.group(2) not in ("if", "for", "while", "switch", "catch", "return", "function"):
                    e = src.block_end(k)
                    it["members"].append({"name": mm.group(2), "kind": "method", "vis": "-" if "private" in mm.group(1) or "#" in lines[k].split("(")[0] else "#" if "protected" in mm.group(1) else "+", "i": k, "j": e})
                    k = e + 1; continue
                k += 1
            items.append(it)
            i = end + 1; continue
        fm = re.match(r"\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s*\*?\s*(\w+)", l) or \
            re.match(r"\s*(?:export\s+)?const\s+(\w+)\s*=\s*(?:async\s+)?(?:\([^)]*\)|\w+)\s*(?::\s*[\w<>\[\]]+\s*)?=>", l)
        if fm and src.depth[i] == 0:
            e = src.block_end(i)
            funcs.append({"name": fm.group(1), "kind": "function", "vis": "+", "i": i, "j": e})
            i = e + 1; continue
        i += 1
    return "", uses, items, funcs


def outline_file(path, numbered):
    """{lang, ns, uses, items[]} for one file's text; items carry real line numbers (line, end)."""
    ext = path.rsplit(".", 1)[-1].lower() if "." in path else ""
    lang = LANG.get(ext)
    name = path.split("/")[-1]
    if not numbered:
        return None
    if not lang and ext not in DATA_EXT:
        return None
    src = Src(numbered, lang) if lang else None
    if not lang:
        ns, uses, funcs = "", {}, []
        items = [{"name": name, "kind": "config", "i": 0, "j": len(numbered) - 1, "members": [], "ext": [], "impl": []}]
    elif lang == "php":
        ns, uses, items, funcs = outline_php(src)
    elif lang == "py":
        ns, uses, items, funcs = outline_py(src, re.sub(r"(/__init__)?\.py$", "", path).replace("/", "."))
    else:
        ns, uses, items, funcs = outline_js(src)
    if funcs:
        items.append({"name": name, "kind": "module", "i": funcs[0]["i"], "j": funcs[-1]["j"], "members": funcs, "ext": [], "impl": [], "module": True})
    if not items:   # a script: no class, no function (e.g. a PHP file that returns an array)
        items.append({"name": name, "kind": "config" if lang == "php" else "module", "i": 0, "j": len(numbered) - 1, "members": [], "ext": [], "impl": []})
    for it in items:
        if src:
            body = src.body(it["i"], it["j"])
            decl_names = {it["name"]}
            it["names"] = {t for t in re.findall(r"(?<![\w$>:])\\?(?:[A-Za-z_]\w*\\)*[A-Z]\w*", body)
                           if re.search(r"[a-z]", t.split("\\")[-1])} - decl_names
            it["calls"] = set(m for m in re.findall(r"(?<![\w$>:.])([a-z_]\w*)\s*\(", body))
            # an imported function or module used without a direct call: retry.apply_async(...), service.fail(...)
            it["calls"] |= {u for u in uses if u[:1].islower() and re.search(r"(?<![\w$>:.])" + re.escape(u) + r"\b", body)}
        else:
            it["names"], it["calls"] = set(), set()
        it["line"], it["end"] = src.nums[it["i"]] if src else numbered[0][0], src.nums[it["j"]] if src else numbered[-1][0]
        for mb in it["members"]:
            mb["line"], mb["end"] = src.nums[mb["i"]], src.nums[mb["j"]]
    return {"lang": lang or ext, "ns": ns, "uses": uses, "items": items, "src": src}


def composer_psr4(repo):
    """[(namespace prefix, directory)] from the repo's own composer.json files (vendor left out)."""
    out, listed = [], ["composer.json"]
    try:
        listed += [e.name + "/composer.json" for e in os.scandir(repo) if e.is_dir() and e.name not in ("vendor", "node_modules", ".git")]
    except OSError:
        pass
    for cj in listed:
        if not exists(repo, cj):
            continue
        try:
            data = json.loads("\n".join(read_lines(repo, cj) or []))
        except ValueError:
            continue
        root = os.path.dirname(cj)
        for sect in ("autoload", "autoload-dev"):
            for prefix, dirs in ((data.get(sect) or {}).get("psr-4") or {}).items():
                for d in (dirs if isinstance(dirs, list) else [dirs]):
                    out.append((prefix.rstrip("\\"), os.path.normpath(os.path.join(root, d))))
    return sorted(out, key=lambda x: -len(x[0]))


def file_numbered(f):
    side = 1 if f["status"] == "D" else 2
    return [(r[side], r[3]) for r in f["rows"] if r[side] is not None]


def build_graph(repo, files):
    """Outline every changed file, resolve what each item refers to, and pull in the untouched classes a
    changed one extends, implements or uses (shown gray). Adds those files to `files` as unchanged ("·").
    Returns (graph for the page, {path: set of row indexes to keep exactly})."""
    outlines, exact = {}, {}
    for path, f in files.items():
        if f.get("binary"):
            continue
        o = outline_file(path, file_numbered(f))
        if o:
            outlines[path] = o
    by_fqn, by_short = {}, {}

    def fqn_of(path, o, it):
        if it.get("module") or it["kind"] == "config":
            return "file:" + path
        sep = "." if o["lang"] == "py" else "\\"
        return (o["ns"] + sep if o["ns"] else "") + it["name"]

    def fn_key(o, name):
        if o["lang"] == "py":
            return "fn:" + o["ns"] + "." + name
        return "fn:" + ((o["ns"] + "\\") if o["ns"] and o["lang"] == "php" else "") + name

    def index(path, o):
        for it in o["items"]:
            it["path"], it["fqn"] = path, fqn_of(path, o, it)
            by_fqn[it["fqn"]] = it
            by_short.setdefault(it["name"], []).append(it)
            for fn in (it["members"] if it.get("module") else []):
                by_fqn.setdefault(fn_key(o, fn["name"]), it)
            if it.get("module") and o["lang"] == "py":
                by_fqn.setdefault("mod:" + o["ns"], it)
                by_short.setdefault(fn["name"] + "()", []).append(it)
    for path, o in outlines.items():
        index(path, o)

    def resolve(o, tok):
        if o["lang"] == "php":
            if tok.lower() in ("self", "static", "parent"):
                return None
            if tok.startswith("\\"):
                return tok[1:]
            head, _, rest = tok.partition("\\")
            if head in o["uses"]:
                return o["uses"][head] + ("\\" + rest if rest else "")
            return (o["ns"] + "\\" + tok) if o["ns"] else tok
        if o["lang"] == "py":
            return o["uses"].get(tok) or (o["ns"] + "." + tok)
        return tok

    psr4, located, grep_budget = None, {}, [10]
    # search for legacy (non-autoloaded) classes only in the top-level folders the diff touches
    tops = sorted({(p.split("/")[0] + "/") if "/" in p else "" for p in files if files[p]["status"] != "·"})

    def locate(fqn, lang):
        """Find the repo file that declares an untouched class; parse it. None when not found."""
        if fqn in located:
            return located[fqn]
        located[fqn] = None
        nonlocal psr4
        cands = []
        if lang == "php":
            if psr4 is None:
                psr4 = composer_psr4(repo)
            for prefix, d in psr4:
                if fqn.startswith(prefix + "\\"):
                    cands.append(os.path.join(d, fqn[len(prefix) + 1:].replace("\\", "/") + ".php"))
            # grep only for global (non-namespaced) legacy classes; a namespaced one is autoloaded or vendor code
            cands = [c for c in cands if exists(repo, c)]
            if not cands and "\\" not in fqn and fqn not in PHP_BUILTINS and grep_budget[0] > 0:
                grep_budget[0] -= 1
                short = fqn.split("\\")[-1]
                try:
                    hits = git(repo, "grep", "-l", "-E", r"^\s*((abstract|final|readonly)\s+)*(class|interface|trait|enum)\s+%s\b" % short,
                               "--", *[":(glob)%s**/*.php" % d if d else ":(glob)*.php" for d in tops], ":!vendor/**", ":!**/vendor/**").split()
                except subprocess.CalledProcessError:
                    hits = []
                cands += hits[:20]
        elif lang == "py":
            mod = fqn.rsplit(".", 1)[0].replace(".", "/")
            cands = [mod + ".py", mod + "/__init__.py", "src/" + mod + ".py"]
        for c in cands:
            c = c.split(":", 1)[1] if HEAD_REF and c.startswith(HEAD_REF + ":") else c
            if c in files or "/vendor/" in "/" + c or not exists(repo, c):
                continue
            text = read_lines(repo, c)
            if text is None:
                continue
            o = outline_file(c, list(enumerate(text[:MAX_FILE_LINES], 1)))
            if not o:
                continue
            for it in o["items"]:
                it["path"], it["fqn"] = c, fqn_of(c, o, it)
                if it["fqn"] == fqn:
                    located[fqn] = (c, o, it, text)
                    return located[fqn]
        return None

    # what each changed item refers to: ext/impl first (always worth showing), then uses
    want = {}
    for path, o in outlines.items():
        for it in o["items"]:
            for rel in ("ext", "impl"):
                for tok in it[rel]:
                    want.setdefault(resolve(o, tok), [0, 0])[0] += 1
            for tok in it["names"]:
                fq = resolve(o, tok)
                if fq and fq not in by_fqn:
                    want.setdefault(fq, [0, 0])[1] += 1
    order = sorted((k for k in want if k and k not in by_fqn), key=lambda k: (-want[k][0], -want[k][1]))
    added = 0
    for fq in order:
        if added >= MAX_CONTEXT:
            break
        lang = "py" if "." in fq and "\\" not in fq else "php"
        if want[fq][0] == 0 and want[fq][1] < 2:   # a class used by one changed item only: leave it out
            continue
        got = locate(fq, lang)
        if not got:
            continue
        c, o, it, text = got
        if c not in files:
            files[c] = {"status": "·", "old": c, "rows": [(" ", i + 1, i + 1, l) for i, l in enumerate(text[:MAX_FILE_LINES])]}
            outlines[c] = {"lang": o["lang"], "ns": o["ns"], "uses": o["uses"], "items": [], "src": o["src"]}
        outlines[c]["items"].append(it)
        it["ctx"] = True
        by_fqn[it["fqn"]] = it
        by_short.setdefault(it["name"], []).append(it)
        exact.setdefault(c, set()).update([it["i"]] + [m["i"] for m in it["members"]])
        added += 1

    # the page's items, with how much of each changed, and the edges between them
    nodes, ids = [], {}
    for path in sorted(outlines):
        o, f = outlines[path], files[path]
        rows = f["rows"]
        side = 1 if f["status"] == "D" else 2
        anchors = prev_new(rows)
        line_rows = {}
        for k, r in enumerate(rows):
            if r[side] is not None:
                line_rows[r[side]] = k

        def change(a, b):
            if f["status"] == "A":
                return "new"
            if f["status"] in ("·",):
                return "same"
            if f["status"] == "D":
                return "removed"
            ks = [k for k, r in enumerate(rows) if (r[2] is not None and a <= r[2] <= b) or (r[2] is None and a - 1 <= anchors[k] <= b)]
            ts = {rows[k][0] for k in ks}
            return "new" if ts == {"+"} else "changed" if ts - {" "} else "same"
        for it in o["items"]:
            ids[id(it)] = len(nodes)
            if f["status"] != "·" and o["src"]:
                exact.setdefault(path, set()).add(line_rows.get(it["line"], 0))
            nodes.append({"file": path, "name": it["name"], "kind": it["kind"], "line": it["line"], "end": it["end"],
                          "change": change(it["line"], it["end"]), "ctx": bool(it.get("ctx")), "test": is_test(path),
                          "members": [[m["name"], m["kind"], m["vis"], m["line"], m["end"], change(m["line"], m["end"])] for m in it["members"]]})
    edges = {}
    for path, o in outlines.items():
        for it in o["items"]:
            if it.get("ctx"):
                continue
            src_i = ids[id(it)]
            test = is_test(path)

            def link(target, kind):
                if target is None or id(target) not in ids or target is it:
                    return
                key = (src_i, ids[id(target)])
                rank = {"ext": 3, "impl": 2, "tests": 1, "uses": 0}
                if key not in edges or rank[kind] > rank[edges[key]]:
                    edges[key] = kind
            for rel in ("ext", "impl"):
                for tok in it[rel]:
                    link(by_fqn.get(resolve(o, tok)), rel)
            for tok in it["names"]:
                t = by_fqn.get(resolve(o, tok))
                if t is None and (not o["ns"] or o["lang"] == "js"):
                    same = by_short.get(tok.split("\\")[-1], [])
                    t = same[0] if len(same) == 1 else None
                link(t, "tests" if test else "uses")
            for call in it["calls"]:
                imp = o["uses"].get(call)
                t = (by_fqn.get("fn:" + imp) or by_fqn.get("mod:" + imp)) if imp else by_fqn.get(fn_key(o, call))
                if t is None:
                    same = by_short.get(call + "()", [])
                    t = same[0] if len(same) == 1 and (o["lang"] != "php" or not o["ns"]) else None
                link(t, "tests" if test else "uses")
    return {"nodes": nodes, "edges": [[a, b, k] for (a, b), k in edges.items()]}, exact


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
    global HEAD_REF
    HEAD_REF = getattr(args, "head", None)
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
                lines = read_lines(args.repo, path) if path not in files else None
                if lines is not None:
                    files[path] = {"status": "·", "old": path,
                                   "rows": [(" ", i + 1, i + 1, l) for i, l in enumerate(lines[:MAX_FILE_LINES])]}
    try:
        graph, exact = build_graph(args.repo, files)
    except Exception as e:   # the diagram is a bonus: never let it break the page
        print("note: no class diagram (%s: %s)" % (type(e).__name__, e))
        graph, exact = {"nodes": [], "edges": []}, {}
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
        keep.update(exact.get(path, ()))     # class and member lines the diagram links to
        segs = []
        for s, e in blocks(keep):
            first = rows[s]
            o0 = first[1] if first[1] is not None else next((r[1] for r in rows[s:] if r[1] is not None), 1)
            n0 = first[2] if first[2] is not None else next((r[2] for r in rows[s:] if r[2] is not None), prev_new(rows)[s] + 1)
            segs.append({"o": o0, "n": n0, "l": [r[0] + r[3] for r in rows[s:e + 1]]})
        data_files.append({"path": path, "status": f["status"], "old": f["old"], "binary": bool(f.get("binary")),
                           "add": sum(1 for r in rows if r[0] == "+"), "del": sum(1 for r in rows if r[0] == "-"),
                           "segs": segs})

    branch = git(args.repo, "rev-parse", "--abbrev-ref", args.head or "HEAD").strip()
    data = {"title": spec.get("title") or branch, "summary": spec.get("summary", ""),
            "repo": os.path.basename(os.path.realpath(args.repo)), "branch": branch, "base": args.base, "head": args.head,
            "base_sha": git(args.repo, "rev-parse", "--verify", "-q", args.base + "^{commit}").strip(),
            "prior": prior, "replies": replies, "graph": graph,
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
        p.add_argument("--head", help="review --base..HEAD (commits) instead of the working tree, e.g. a PR without checking it out")
        if name == "build":
            p.add_argument("--flows", required=True)
            p.add_argument("--out", help="output .html (default: see module doc)")
    args = ap.parse_args()
    sys.exit(cmd_index(args) if args.cmd == "index" else cmd_build(args))


if __name__ == "__main__":
    main()
