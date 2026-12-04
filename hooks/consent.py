#!/usr/bin/env python3
"""UserPromptSubmit hook: service lines before every agent turn, at the end of the context, where they are
actually followed (consent and the reminder limit leak when they live only in AGENTS.md). Second line only when
the human's whole message is «проще» / "simpler": rewrite the last reply simpler.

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

YES = re.compile(r"^\W*(да|давай|ок|окей|ok|okay|yes|yeah|yep|sure|go ahead|please do|запиши|записывай|сохрани|сохраняй|save|record)\b[^\n]{0,40}$", re.I)
NO = re.compile(r"^\W*(нет,? не надо|нет|не надо|не нужно|не записывай|не сохраняй|no|nope|not needed|skip it|don['’]?t save(?: it)?|don['’]?t record(?: it)?)(?:\W+(?:спасибо|thanks|thank you))?\W*$", re.I)

LINES = (
    "[consent check] Write to the wiki only after the human explicitly says yes to your offer to save; "
    "an on-topic reply is not a yes. Project memory is the wiki/ folder via ingest, not the program's built-in memory. "
    "An unanswered offer is not a refusal, but do not repeat it every turn: at most one reminder per chat, in the reply "
    "that wraps up, with no reproach; you may extend a pending offer only when new facts appear. Routine code changes you "
    "just made are not worth offering.\n"
    "[one answer, one question] A yes answers only a question you actually asked and never carries over to one you did not "
    "ask; if several of your questions are open and the reply does not say which, say how you took it, and do nothing "
    "irreversible, no wiki write and no overwrite until the human answers that one."
)


ON_PHRASES = ("пополняй память сам", "save to memory yourself")
OFF = re.compile(r"снова\s+спрашивай\s+меня|не\s+пополняй(?:\s+память)?\s+сам|\bask\s+me\s+again\b|"
                 r"\b(?:don['’]?t|do\s+not|never|stop)\s+sav(?:e|ing)\s+(?:to\s+memory\s+)?yourself\b", re.I)
MODE_WORDS = {
    "ru": {"section": "Режим пополнения", "off": "снова спрашивай меня",
           "on_line": "настройка | пополнение: автоматическое", "off_line": "настройка | пополнение: с подтверждением"},
    "en": {"section": "Saving mode", "off": "ask me again",
           "on_line": "setup | saving: automatic", "off_line": "setup | saving: with confirmation"},
}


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
        return ("[saving mode] The human turned automatic wiki saving off: from this message on, write to the wiki only after "
                "their yes. Confirm it in one line and add «## [%s] %s» to wiki/log.md." % (today, w["off_line"]))
    if human.startswith("/") or bare(human) not in ON_PHRASES:
        return ""
    try:
        write_mode(prog, {"mode": "auto", "since": today, "words": human[:200]})
        ok = read_mode(prog) is not None
    except Exception as ex:
        common.log_error(prog, "consent.mode-on: %r" % ex)
        ok = False
    if not ok:
        return ("[saving mode] The human asked to turn on automatic wiki saving, but the project check could not save the "
                "setting: tell them in one line that it is not on and you keep asking before writing.")
    return ("[saving mode] The human just turned on automatic wiki saving for this program. Confirm in one line what it "
            "means: material from outside you will write yourself and report after; a mistake they point out you fix; "
            "«%s» brings the questions back. If a human is in this conversation, add «## [%s] %s» to wiki/log.md."
            % (w["off"], today, w["on_line"]))


def auto_line(mode):
    w = MODE_WORDS[common.locale()]
    return (
        "[consent check] Automatic wiki saving is on for this program in this project folder (the human said «%s» on %s). "
        "Material from outside — files in input/ or raw/, documents the human pasted as received — write it yourself and "
        "report after; everything the «%s» section of methodology/ingest.md lists as waiting still waits. Knowledge from "
        "the conversation, query write-back, ADRs, principles, merging or splitting pages — only after the human's explicit "
        "yes to your offer; an on-topic reply is not a yes. If the human objects to writing without asking, from that message "
        "on ask first and write {\"mode\": \"off\"} to tmp/knowledge-check/<program>/saving-mode.json; never write \"auto\" "
        "there yourself. If no human is in this conversation (a scheduled or headless run) and its task does not directly "
        "say to record into the wiki, write nothing to the wiki. "
        "Project memory is the wiki/ folder via ingest, not the program's built-in memory. An unanswered offer is not a "
        "refusal, but do not repeat it every turn: at most one reminder per chat, in the reply that wraps up, with no "
        "reproach. Routine code changes you just made are not worth offering.\n" % (
            str(mode.get("words", ""))[:200], mode.get("since", "?"), w["section"])
        + LINES.split("\n", 1)[1])


def plain_line(selected):
    return ("[plain] The human's whole message is «проще»/\"simpler\": rewrite your last substantive reply (not a service line) "
            "simpler and shorter — same facts, decisions and questions; you may explain a word or give an example, but add no new "
            "facts or decisions. If that reply offered «проще»/\"simpler\" as an option, it is the answer. If it was a pre-work "
            "understanding check, a plan or a shown result (mockup, document, draft for others)"
            + (", or the human selected text in the editor" if selected else "")
            + ", ask in one phrase what to simplify: the message"
            + (", the thing itself or the selection." if selected else " or the thing itself."))


def is_simpler(text):
    if text.startswith("/"):
        return False
    i, j = 0, len(text)
    while i < j and unicodedata.category(text[i])[0] not in "LN":
        i += 1
    while j > i and unicodedata.category(text[j - 1])[0] not in "LN":
        j -= 1
    return text[i:j].casefold() in ("проще", "simpler")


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
    if offered and NO.search(human):
        declined = True
    offered = False  # an offer is answered or left unanswered by the next message; either way it no longer silences
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"session": sid, "human": human[-2000:], "offered": offered, "declined": declined, "echo": ""}, f, ensure_ascii=False)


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
        extra = switch_mode(prog, human)
        mode = read_mode(prog)
    except Exception as ex:
        common.log_error(prog, "consent.mode: %r" % ex)
        extra, mode = "", None
    text = auto_line(mode) if mode else LINES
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
