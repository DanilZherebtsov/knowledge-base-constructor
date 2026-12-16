#!/usr/bin/env python3
"""Stop hook — reviewer of the finished reply (the «Request resolved» rule in AGENTS.md).
A separate model of the same program looks at the human's last message and the reply just sent and decides whether
the reply should be followed by a one-line offer to save knowledge to the project wiki. Cheap filters run first; the
model is called only when needed. The human's message and their answer to a pending offer come from consent.py
(tmp/knowledge-check/<program>/turn.json) — no program's session log is parsed. Every call leaves a dated line in
tmp/knowledge-check/<program>/log.txt. A failure is told to the human once per chat; three failures in a row switch the
check off for this program only (tmp/knowledge-check/<program>/off). The human's «выключи проверку памяти» is the
.knowledge-check.off file in the project root — for every program. The question, the notes to the agent, the patterns
and the thresholds live in hooks/rules.json; without it the check stays silent (start.py and consent.py say so)."""
import datetime, json, os, re, shutil, signal, subprocess, sys, tempfile

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common  # noqa: E402

MEM = VERDICT = SEPARATOR = STRIP = None
CAP = FAILS_OFF = 0
J = {}
NO_REPLY = ("", "[no response text]")


def load():
    """Texts, patterns and thresholds of this check from hooks/rules.json (common.rules)."""
    global MEM, VERDICT, SEPARATOR, STRIP, CAP, FAILS_OFF, J
    J = common.rules()["judge"]
    MEM, VERDICT, SEPARATOR, STRIP = (common.rx(J[k]) for k in ("mem", "verdict", "separator", "offer_strip"))
    CAP, FAILS_OFF = J["cap"], J["fails_off"]


def asks_human(reply):
    """The top part of a two-part reply (above the separator line; the whole reply if there is none) asks the human
    something: any "?" outside code blocks and quoted lines."""
    m = SEPARATOR.search(reply)
    top = reply[:m.start()] if m else reply
    top = re.sub(r"```.*?```|`[^`\n]*`", "", top, flags=re.S)
    return any("?" in line for line in top.splitlines() if not line.lstrip().startswith(">"))


def is_offer(text):
    """An offer is a question near a mention of project memory / the wiki; sources after facts ([Name](wiki/…) — its
    target, [raw/…]) are not a mention."""
    text = STRIP.sub("", text or "")
    return any("?" in text[m.start():m.start() + 300] for m in MEM.finditer(text))


SESSION_VARS = ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_SSE_PORT", "CLAUDE_CODE_SESSION_ID", "CLAUDE_PROJECT_DIR",
                "AI_AGENT", "CODEX_THREAD_ID", "CODEX_SESSION_ID", "CODEX_SANDBOX", "CODEX_SANDBOX_NETWORK_DISABLED",
                "CODEX_TOOL_CALL_ID", "CODEX_CI", "QWEN_CODE", "QWEN_CODE_SESSION_ID", "QWEN_CODE_PROJECT_DIR",
                "QWEN_PROJECT_DIR")


def clean_env():
    """The nested run must not look like part of this session; how the program signs in and which provider it uses
    (CLAUDE_CODE_USE_BEDROCK, CLAUDE_CODE_OAUTH_TOKEN, CODEX_HOME, QWEN_HOME, …) stays as it is."""
    return {k: v for k, v in os.environ.items() if k not in SESSION_VARS}


def kill_tree(p):
    """Stop the model run with every process it started (wrappers start the model request in a child process)."""
    try:
        if os.name == "nt":
            tk = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "taskkill.exe")
            subprocess.run([tk, "/T", "/F", "/PID", str(p.pid)], capture_output=True, timeout=15)
        else:
            os.killpg(p.pid, signal.SIGKILL)
    except (OSError, subprocess.SubprocessError):
        pass


def ask_model(prog, q):
    """(verdict line, error). Each program asks its own model, isolated: own temp folder, no project hooks."""
    wd = tempfile.mkdtemp(prefix="%s-knowledge-check-" % prog)  # private, empty, one per call: nothing to inherit or reuse
    try:
        return ask_in(prog, q, wd)
    finally:
        shutil.rmtree(wd, ignore_errors=True)


def ask_in(prog, q, wd):
    if prog == "claude":
        exe = os.environ.get("CLAUDE_CODE_EXECPATH")
        exe = exe if exe and os.path.isfile(exe) else common.which("claude")
        if not exe:
            return "", "no-claude"
        cmd = [exe, "-p", "--model", "haiku", "--no-session-persistence", "--setting-sources", "project",
               "--strict-mcp-config", "--tools", ""]
        out_file, timeout = None, 60
    elif prog == "codex":
        exe = common.which("codex")
        if not exe:
            return "", "no-codex"
        out_file = os.path.join(wd, "last.txt")
        cmd = [exe, "exec", "--ephemeral", "--ignore-user-config", "--skip-git-repo-check", "-s", "read-only",
               "-c", "model_reasoning_effort=\"low\"", "-o", out_file, "-"]
        timeout = 60
    else:
        exe = common.which("qwen")
        if not exe:
            return "", "no-qwen"
        cmd = [exe, "--safe-mode", "-p", "Answer as asked above.", "--output-format", "text", "--chat-recording", "false", "--max-session-turns", "1"]
        out_file, timeout = None, 80
    # The question goes on stdin, never as an argument: on Windows npm wrappers (.cmd) run through cmd.exe, where text
    # from the reply could turn into commands, lose its line breaks or outgrow the command line.
    p = subprocess.Popen(cmd, cwd=wd, env=clean_env(), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         text=True, encoding="utf-8", errors="replace", start_new_session=(os.name != "nt"))
    try:
        out, _ = p.communicate(input=q, timeout=timeout)
    except subprocess.TimeoutExpired:
        kill_tree(p)
        p.communicate()
        raise
    r = subprocess.CompletedProcess(cmd, p.returncode, out, "")
    text = r.stdout or ""
    if out_file and os.path.exists(out_file):
        text = open(out_file, encoding="utf-8", errors="replace").read()
    if r.returncode != 0:
        return "", "code %s" % r.returncode
    lines = [re.sub(r"[*`_]", "", l).strip() for l in text.splitlines()]
    first = next((l for l in lines if VERDICT.match(l)), "")
    if not first:
        return "", "bad-verdict"  # an answer we cannot read is a failure, not an OK
    word = VERDICT.match(first)
    return (first[word.start(1):] if word.group(1).upper() == "BLOCK" else "OK"), ""


def main():
    prog = common.program()
    if prog == "hermes":  # not wired in Hermes: it has no command to ask its model with
        return
    d = common.read_event()
    common.mark_alive(prog, "stop")
    if d.get("stop_hook_active"):
        return
    try:
        load()
    except Exception as ex:  # no texts: nothing to ask with; start.py and consent.py tell the human
        return common.log_error(prog, "judge.rules: %r" % ex)
    if os.path.exists(os.path.join(common.ROOT, ".knowledge-check.off")):
        return
    kdir = common.state_dir(prog)
    if os.path.exists(os.path.join(kdir, "off")):
        return

    def log(v):
        try:
            with open(os.path.join(kdir, "log.txt"), "a", encoding="utf-8") as f:
                f.write(datetime.datetime.now().strftime("%Y-%m-%d %H:%M ") + v + "\n")
        except Exception:
            pass

    turn_path = os.path.join(kdir, "turn.json")
    try:
        turn = json.load(open(turn_path, encoding="utf-8"))
    except Exception:
        turn = {}
    sid = str(d.get("session_id", ""))
    if turn.get("session") != sid:
        turn = {"session": sid, "human": "", "offered": False, "declined": False}

    def save_turn():
        try:
            json.dump(turn, open(turn_path, "w", encoding="utf-8"), ensure_ascii=False)
        except Exception:
            pass

    def block(reason):
        """Return the agent to the reply; the reason may come back as a prompt (Qwen) — consent.py skips it by `echo`."""
        turn["echo"] = reason
        save_turn()
        common.block(reason)

    human = turn.get("human", "")
    reply = d.get("last_assistant_message")
    reply = reply.strip() if isinstance(reply, str) else ""
    if reply in NO_REPLY:
        return log("ERR no-reply")
    if turn.get("declined"):
        return log("SKIP declined")
    if turn.get("offered") or is_offer(reply):
        turn["offered"] = True
        save_turn()
        return log("SKIP offer")
    if asks_human(reply):
        return log("SKIP question")
    if not human.startswith("/") and re.sub(r"^\W+|\W+$", "", human).casefold() in common.rules()["consent"]["simpler_words"]:
        return log("SKIP simpler")
    state_path = os.path.join(kdir, "state.json")
    try:
        state = json.load(open(state_path, encoding="utf-8"))
    except Exception:
        state = {}
    chats = state.setdefault("chats", {})
    chat = chats.setdefault(sid, {"blocks": 0, "told": False})
    if chat["blocks"] >= CAP:
        return log("SKIP cap")

    def save():
        try:
            for k in list(chats)[:-50]:
                chats.pop(k, None)
            json.dump(state, open(state_path, "w", encoding="utf-8"))
        except Exception:
            pass

    ru = bool(re.search(r"[А-Яа-яЁё]", human + reply))
    q = J["question"] % {"lang": J["question_lang"]["ru" if ru else "other"], "human": human[-2000:],
                         "reply": reply if len(reply) <= 4000 else reply[:2000] + "\n…\n" + reply[-2000:]}
    notes = J["notes"]["ru" if ru else "en"]
    try:
        verdict, err = ask_model(prog, q)
    except Exception as ex:
        verdict, err = "", type(ex).__name__
    if err:
        log("ERR " + err)
        state["fails"] = state.get("fails", 0) + 1
        if state["fails"] >= FAILS_OFF:
            try:
                open(os.path.join(kdir, "off"), "w").close()
            except Exception:
                pass
            save()
            return block(notes["off"])
        if not chat["told"]:
            chat["told"] = True
            save()
            return block(notes["failed"])
        return save()
    state["fails"] = 0
    if verdict.upper().startswith("BLOCK"):
        what = verdict.split(":", 1)[1].strip() if ":" in verdict else ""
        chat["blocks"] += 1
        save()
        turn["offered"] = True
        save_turn()
        log("BLOCK")
        return block(notes["found"] % {"what": what})
    save()
    log(verdict)


if __name__ == "__main__":
    common.run(main)
