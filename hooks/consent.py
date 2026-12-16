#!/usr/bin/env python3
"""UserPromptSubmit hook: service lines before every agent turn, at the end of the context, where they are
actually followed (consent and the reminder limit leak when they live only in AGENTS.md): consent, one answer — one
question, and [sources] (mark the source of a fact, one's own inference, advice and general knowledge). One more line
only when the human's whole message is «проще» / "simpler": rewrite the last reply simpler. The texts and patterns live
in hooks/rules.json; without it the check says so in one line and adds nothing else.

Also keeps, for the answer check (judge.py), the human's last message and their answer to a pending offer to
save (yes / no) — one small file per program in tmp/knowledge-check/<program>/, overwritten every turn.
Prompts of subagents (an event with agent_id) are not the human's and are skipped, and so are a program's own
continuations: Qwen Code sends this event after every tool result with an empty prompt, and after a Stop-hook block
with the block's reason as the prompt (judge.py keeps that reason as `echo` in turn.json).

Saving mode (methodology/ingest.md, «Режим пополнения» / «Saving mode»): only this hook turns automatic saving on — when the
human's whole message is the phrase — and keeps it per program in tmp/knowledge-check/<program>/saving-mode.json; an
objection turns it off. The agent never writes "auto" there; it may write "off"."""
import datetime, json, os, re, sys, time, unicodedata

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common  # noqa: E402

NO = OFF = None
LINES = ""
ON_PHRASES = SIMPLER = ()
MODE_WORDS = {}
C = {}


def load():
    """The texts and patterns of this check from hooks/rules.json (common.rules)."""
    global NO, OFF, LINES, ON_PHRASES, SIMPLER, MODE_WORDS, C
    C = common.rules()["consent"]
    NO, OFF = common.rx(C["no"]), common.rx(C["mode_off"])
    LINES = C["lines"]["consent"] + "\n" + C["lines"]["one_answer"]
    ON_PHRASES, SIMPLER, MODE_WORDS = tuple(C["mode_on_phrases"]), tuple(C["simpler_words"]), C["mode_words"]


def bare(text):
    """The message without signs and spaces at its ends, lower case, inner spaces collapsed."""
    i, j = 0, len(text)
    while i < j and unicodedata.category(text[i])[0] not in "LN":
        i += 1
    while j > i and unicodedata.category(text[j - 1])[0] not in "LN":
        j -= 1
    return re.sub(r"\s+", " ", text[i:j]).casefold()


def mode_path(prog):
    return os.path.join(common.state_dir(prog), "saving-mode.json")


def read_mode(prog):
    """The saving mode of this program: the dict when automatic, None otherwise (no file, unreadable, "off")."""
    try:
        m = json.load(open(mode_path(prog), encoding="utf-8"))
    except Exception:
        return None
    return m if isinstance(m, dict) and m.get("mode") == "auto" else None


def write_mode(prog, mode):
    with open(mode_path(prog), "w", encoding="utf-8") as f:
        json.dump(mode, f, ensure_ascii=False)


def switch_mode(prog, human):
    """Turn the mode on or off by the human's own message; returns the extra service line for this turn, if any."""
    w = MODE_WORDS[common.locale()]
    today = datetime.date.today().isoformat()
    if OFF.search(human):
        if read_mode(prog) is None:
            return ""
        try:
            write_mode(prog, {"mode": "off", "since": today})
        except Exception as ex:
            common.log_error(prog, "consent.mode-off: %r" % ex)
        if read_mode(prog) is not None:  # not written: no note — the automatic line stays and tells the agent to write it
            return ""
        return C["mode_off_note"] % {"today": today, "off_line": w["off_line"]}
    if human.startswith("/") or bare(human) not in ON_PHRASES:
        return ""
    try:
        write_mode(prog, {"mode": "auto", "since": today, "words": human[:200]})
        ok = read_mode(prog) is not None
    except Exception as ex:
        common.log_error(prog, "consent.mode-on: %r" % ex)
        ok = False
    if not ok:
        return C["mode_on_failed"]
    return C["mode_on_note"] % {"off": w["off"], "today": today, "on_line": w["on_line"]}


def auto_line(mode):
    w = MODE_WORDS[common.locale()]
    return (C["auto"] % {"words": str(mode.get("words", ""))[:200], "since": mode.get("since", "?"), "section": w["section"]}
            + "\n" + LINES.split("\n", 1)[1])


def sources_line(human):
    """[sources] with the marks in the human's language (Cyrillic in their message — ru) and the paragraph's name in the edition's."""
    marks = dict(C["sources"]["marks"]["ru" if re.search(r"[А-Яа-яЁё]", human) else "en"])
    marks["para"] = C["sources"]["para"][common.locale()]
    return C["sources"]["text"] % marks


def plain_line(selected):
    return C["plain"]["with_selection" if selected else "plain"]


def is_simpler(text):
    if text.startswith("/"):
        return False
    i, j = 0, len(text)
    while i < j and unicodedata.category(text[i])[0] not in "LN":
        i += 1
    while j > i and unicodedata.category(text[j - 1])[0] not in "LN":
        j -= 1
    return text[i:j].casefold() in SIMPLER


def is_echo(prog, human):
    """The prompt is judge.py's own block reason fed back by the program (Qwen Code)."""
    try:
        turn = json.load(open(os.path.join(common.state_dir(prog), "turn.json"), encoding="utf-8"))
    except Exception:
        return False
    return bool(turn.get("echo")) and human == turn["echo"].strip()


def remember(prog, event, human):
    """Last human message and the answer to a pending offer, for judge.py."""
    d = common.state_dir(prog)
    path = os.path.join(d, "turn.json")
    try:
        prev = json.load(open(path, encoding="utf-8"))
    except Exception:
        prev = {}
    sid = str(event.get("session_id", ""))
    same = prev.get("session") == sid
    offered = same and prev.get("offered", False)
    declined = same and prev.get("declined", False)
    if offered and NO is not None and NO.search(human):
        declined = True
    offered = False  # an offer is answered or left unanswered by the next message; either way it no longer silences
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"session": sid, "human": human[-2000:], "offered": offered, "declined": declined, "echo": ""}, f, ensure_ascii=False)


def broken(prog, event, human):
    """hooks/rules.json is missing or broken. Automatic saving goes off (an objection could not be heard); the human's
    message is kept for judge.py; the one line about it goes out only on the session's first turn."""
    try:
        if read_mode(prog) is not None:
            write_mode(prog, {"mode": "off", "since": datetime.date.today().isoformat()})
    except Exception as ex:
        common.log_error(prog, "consent.mode-off: %r" % ex)
    try:
        prev = json.load(open(os.path.join(common.state_dir(prog), "turn.json"), encoding="utf-8")).get("session")
    except Exception:
        prev = None
    try:
        remember(prog, event, human)
    except Exception as ex:
        common.log_error(prog, "consent.remember: %r" % ex)
    if prev != str(event.get("session_id", "")):
        common.context("UserPromptSubmit", common.RULES_BROKEN)


def main():
    prog = common.program()
    event = common.read_event()
    common.mark_alive(prog, "consent")
    if common.mark_time(prog, "consent-first") is None:
        common.mark_alive(prog, "consent-first")  # env_check: Stop never ran since the first turn → the answer check is off
    if event.get("agent_id"):
        return  # a subagent's prompt, not the human's
    raw = event.get("prompt") if isinstance(event.get("prompt"), str) else ""
    human = common.human_text(event)
    if not human or is_echo(prog, human):
        return  # the program continues on its own (after a tool result or our Stop-hook block): not the human
    try:
        load()
    except Exception as ex:  # no texts: keep what judge.py needs, say so on the session's first turn, change nothing else
        common.log_error(prog, "consent.rules: %r" % ex)
        return broken(prog, event, human)
    try:
        extra = switch_mode(prog, human)
        mode = read_mode(prog)
    except Exception as ex:
        common.log_error(prog, "consent.mode: %r" % ex)
        extra, mode = "", None
    text = (auto_line(mode) if mode else LINES) + "\n" + sources_line(human)
    if extra:
        text += "\n" + extra
    if is_simpler(human):
        text += "\n" + plain_line("<ide_selection" in raw)
    if prog == "qwen":  # Qwen Code drops a block byte-identical to one already delivered in the session: vary it
        text += "\n(delivery tag %x%x, repeats every turn on purpose; ignore it)" % (time.time_ns(), os.getpid())
    try:
        remember(prog, event, human)
    except Exception as ex:
        common.log_error(prog, "consent.remember: %r" % ex)
    common.context("UserPromptSubmit", text)


if __name__ == "__main__":
    common.run(main)
