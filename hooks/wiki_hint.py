#!/usr/bin/env python3
"""Wiki hint — before a call changes, overwrites, moves or deletes an existing project file the wiki writes about,
the agent is shown those wiki lines first. Once per file per conversation the call is refused with the excerpts
(and so are calls to the same file in the next SAME_STEP seconds: they came in the same step, before the agent saw
the hint); repeating the call afterwards lets it through. It never forbids for good; any failure lets the call through.

Called from hooks/raw_guard.py main() (the same events in Claude Code, Codex and Qwen Code — no settings entry of its
own): the guard's parse runs with Recorder, a Policy that also notes every path the call would write, delete, move or
copy onto; the guard refused — its answer stands; otherwise hint() decides. Searched: pages wiki/**/*.md except
index.md, log.md, pages with status superseded, frontmatter, lines with the word superseded and struck-through lines;
a match is the file's path from the project root with boundaries (../../output/x.csv matches output/x.csv), never the
bare file name. State: tmp/knowledge-check/<program>/wiki-hint-<key>.json (that folder ignores itself).

Outside executor (the local-llm device calls it from its own Hermes plugin) — a contract, the path stays:
  python3 hooks/wiki_hint.py --program hermes --root ROOT [--mount /project] < {"tool_name": write_file|patch|
  terminal|execute_code, "tool_input": {...}, "session_id": "...", "cwd": "..."}
  answer: {"decision": "deny", "reason": "..."} or nothing (let it through); exit code 0. No file — let it through.
Identical in the RU and EN editions."""
import hashlib, json, os, re, sys, time, unicodedata

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)  # the device runs it with -I: the script's folder is not on the import path

SKIP_TOP = {"wiki", "raw", "tmp", "archive", "input", "methodology", "hooks", "roles", ".git", ".claude", ".codex",
            ".qwen", ".hermes"}
SKIP_ROOT_FILES = {"AGENTS.md", "CLAUDE.md", "STATE.md", "BACKLOG.md", "HELP.md", "BRAND.md"}
SKIP_ANY = {"node_modules", ".venv", "venv", ".git", "dist", "build", "__pycache__", ".hermes"}
SKIP_PAGES = {"wiki/index.md", "wiki/log.md"}
MAX_PLACES, CTX, CUT, MAX_FILES, MAX_NAMED = 6, 2, 300, 200, 20
SAME_STEP = 2.0   # seconds: calls of one step arrive within a fraction of a second, a repeat after reading — later
BUDGET = 3.0      # seconds for the search; over it — no hint (the guard's limit in Codex and Qwen is 20 s)
KEEP = 86400      # seconds a shown file is remembered
CODE_WRITE = re.compile(r"""open\s*\([^)]*['"][wax+]|\.write(?:_text|_bytes)?\s*\(|\.to_(?:csv|excel|json|parquet)\s*\(|"""
                        r"""\b(?:os\.(?:remove|unlink|rename|replace|truncate)|shutil\.\w+|\.unlink\s*\(|\.rename\s*\(|"""
                        r"""subprocess|os\.system)""")


def nfc(s):
    return unicodedata.normalize("NFC", s)


def recorder_class(base):
    """A subclass of the guard's Policy that also notes what the call would change. The guard passes its own class:
    run as a script it is __main__, and a second import of raw_guard would bring a second Denied that the guard's
    main() does not catch. The guard's own decision always comes first; noting never raises."""

    class Recorder(base):
        def __init__(self, root):
            base.__init__(self, root)
            self.changed = []

        def note(self, *paths):
            for p in paths:
                try:
                    self.changed.append(self.p(p))
                except Exception:
                    pass

        def write(self, path, new=None, append_only=False):
            base.write(self, path, new=new, append_only=append_only)
            self.note(path)

        def delete(self, path):
            base.delete(self, path)
            self.note(path)

        def move(self, src, dst):
            base.move(self, src, dst)  # notes the target through write()
            self.note(src)

        def copy_into(self, src, dst, contents=False):
            base.copy_into(self, src, dst, contents=contents)
            try:
                s, d = self.p(src), self.p(dst)
                if os.path.isdir(d) and not contents:
                    d = os.path.join(d, os.path.basename(s.rstrip(os.sep)))
                self.note(d)
            except Exception:
                pass

    return Recorder


def rel_of(root, p):
    try:
        r = os.path.relpath(p, root)
    except ValueError:  # another drive on Windows
        return None
    r = r.replace(os.sep, "/")
    return None if r == "." or r.startswith("../") or r == ".." else nfc(r)


def watched(rel):
    if not rel or rel in SKIP_ROOT_FILES or rel.split("/", 1)[0] in SKIP_TOP:
        return False
    return not (set(rel.split("/")[:-1]) & SKIP_ANY)


def files_of(root, paths):
    """Existing project files behind the noted paths: the file, or the files under a folder (at most MAX_FILES)."""
    root, out, seen = os.path.realpath(root), [], set()
    for p in paths:
        r = rel_of(root, p)
        if not r or not watched(r):
            continue
        if os.path.isfile(p):
            cand = [r]
        elif os.path.isdir(p):
            cand = []
            for d, dirs, fs in os.walk(p):
                dirs[:] = [x for x in dirs if x not in SKIP_ANY]
                cand += [rel_of(root, os.path.join(d, f)) for f in fs]
                if len(cand) >= MAX_FILES:
                    break
        else:
            continue
        for c in cand:
            if c and watched(c) and c not in seen:
                seen.add(c)
                out.append(c)
            if len(out) >= MAX_FILES:
                return out
    return out


def pages(root, deadline):
    wiki = os.path.join(root, "wiki")
    for d, dirs, fs in os.walk(wiki):
        dirs.sort()
        for f in sorted(fs):
            if time.time() > deadline:
                raise TimeoutError
            if not f.endswith(".md"):
                continue
            p = os.path.join(d, f)
            rel = rel_of(root, p)
            if rel in SKIP_PAGES:
                continue
            try:
                with open(p, encoding="utf-8") as fh:
                    lines = [nfc(x.rstrip("\n")).replace("\\", "/") for x in fh]
            except Exception:
                continue
            start = 0
            if lines and lines[0].strip() == "---":
                end = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), 0)
                if re.search(r"^status:\s*superseded", "\n".join(lines[1:end]), re.M):
                    continue
                start = end + 1
            yield rel, lines, start


def lookup(wiki_pages, rel):
    rx = re.compile(r"(?<![\w.\-])" + re.escape(rel) + r"(?![\w\-/])")
    hits = []
    for page, lines, start in wiki_pages:
        for i in range(start, len(lines)):
            line = lines[i]
            if "superseded" in line.lower() or "~~" in line:
                continue
            if rx.search(line):
                hits.append((page, lines, i, start))
    return hits


def places_text(hits):
    out = []
    for page, lines, i, start in hits:
        a, b = max(start, i - CTX), min(len(lines), i + CTX + 1)
        out.append("- %s, lines %d-%d:" % (page, a + 1, b))
        out += ["    %d: %s" % (k + 1, lines[k][:CUT]) for k in range(a, b) if lines[k].strip()]
    return "\n".join(out)


def state_path(root, prog, key):
    base = os.path.join(root, "tmp", "knowledge-check")
    gi = os.path.join(base, ".gitignore")
    os.makedirs(os.path.join(base, prog), exist_ok=True)
    if not os.path.isfile(gi):
        with open(gi, "w", encoding="utf-8") as f:
            f.write("# Working state of the project's checks (includes the human's last message). Never commit.\n*\n")
    return os.path.join(base, prog, "wiki-hint-%s.json" % hashlib.sha1(key.encode("utf-8")).hexdigest()[:16])


def hint(prog, data, changed, root):
    """Text of the refusal, or None. changed: absolute paths the call would change."""
    sid = data.get("session_id")
    if not isinstance(sid, str) or not sid:
        return None  # no conversation key: remembering would be impossible, refusing every time — a loop
    key = sid + "|" + str(data.get("agent_id") or "")
    root = os.path.realpath(root)
    targets = files_of(root, changed)
    if not targets:
        return None
    state = state_path(root, prog, key)
    now = time.time()
    shown = {}
    try:
        with open(state, encoding="utf-8") as f:
            shown = {k: v for k, v in json.load(f).items() if isinstance(v, (int, float)) and now - v < KEEP}
    except Exception:
        shown = {}
    todo = [r for r in targets if r not in shown or now - shown[r] < SAME_STEP]
    if not todo:
        return None
    deadline = now + BUDGET
    try:
        wiki_pages = list(pages(root, deadline))
        found = []
        for r in todo:
            if time.time() > deadline:
                raise TimeoutError
            h = lookup(wiki_pages, r)
            if h:
                found.append((r, h))
    except TimeoutError:
        return None
    if not found:
        return None
    show, named, room = [], [], MAX_PLACES
    for r, h in found:
        if room > 0:
            show.append((r, h[:room]))
            room -= len(h[:room])
        else:
            named.append(r)
    for r, _ in show:
        shown.setdefault(r, now)
    tmp = "%s.%d.%d.tmp" % (state, os.getpid(), int(now * 1000))
    with open(tmp, "w", encoding="utf-8") as f:  # not written — an exception: no hint (else every repeat is refused)
        json.dump(shown, f)
    os.replace(tmp, state)
    body = "\n\n".join("%s\n%s" % (r, places_text(h)) for r, h in show)
    more = ("\n\nThe wiki also writes about: %s — you will see it when you repeat the call." %
            ", ".join(named[:MAX_NAMED]) + (" (and %d more)" % (len(named) - MAX_NAMED) if len(named) > MAX_NAMED else "")
            ) if named else ""
    return ("[wiki hint] Before changing or deleting " + ", ".join(r for r, _ in show) + ", check what the project's "
            "wiki says about it. Read these pages in full:\n\n" + body + more + "\n\n"
            "If the action does not contradict what is written, repeat the same call: for the files above it will go "
            "through. If it contradicts or it is unclear, do not do it: tell the human what is written and what you "
            "were about to do, and ask. No human in the conversation (a long pass without the human's messages): note "
            "it in the pass log and leave this file alone.")


def hermes_changed(root, mount, data):
    """Hermes tool calls -> paths they would change, through the guard's parse where it applies."""
    name, ti = data.get("tool_name"), data.get("tool_input") or {}
    if not isinstance(ti, dict):
        return []
    swap = (lambda s: s.replace(mount + "/", root + "/") if mount and mount != root else s)
    cwd = swap((data.get("cwd") or root).rstrip("/") + "/").rstrip("/") or root
    if not cwd.startswith("/") or not os.path.isdir(cwd):
        cwd = root
    import raw_guard  # here this file is the script, raw_guard is imported once
    rec = recorder_class(raw_guard.Policy)(root)
    if name in ("write_file", "patch"):
        p = ti.get("path") or ti.get("file_path")
        if isinstance(p, str):
            p = swap(p.strip())
            try:
                rec.write(os.path.join(cwd, os.path.expanduser(p)))
            except raw_guard.Denied:
                pass
    elif name == "terminal":
        cmd = ti.get("command")
        if isinstance(ti.get("workdir"), str) and ti["workdir"].strip():
            cwd = os.path.join(cwd, swap(ti["workdir"].strip()))
        if isinstance(cmd, str):
            try:
                raw_guard.check_shell(rec, swap(cmd), os.path.realpath(cwd))
            except raw_guard.Denied:
                pass
    elif name == "execute_code":
        code = ti.get("code")
        if isinstance(code, str) and CODE_WRITE.search(code):
            for t in re.findall(r"""['"]([^'"\n]+)['"]""", code):
                rec.note(os.path.join(cwd, swap(t.strip())))
    return rec.changed


def main():
    a = sys.argv[1:]
    opt = (lambda k, d=None: a[a.index(k) + 1] if k in a and a.index(k) + 1 < len(a) else d)
    if opt("--program") != "hermes":
        return  # Claude Code, Codex and Qwen Code reach the hint through hooks/raw_guard.py
    root = os.path.realpath(opt("--root") or os.path.dirname(HERE))
    raw = sys.stdin.buffer.read().decode("utf-8-sig", "replace")
    data = json.loads(raw) if raw.strip() else {}
    if not isinstance(data, dict):
        return
    text = hint("hermes", data, hermes_changed(root, (opt("--mount", "/project") or "").rstrip("/"), data), root)
    if text:
        sys.stdout.write(json.dumps({"decision": "deny", "reason": text}) + "\n")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass  # any failure lets the call through
    sys.exit(0)
