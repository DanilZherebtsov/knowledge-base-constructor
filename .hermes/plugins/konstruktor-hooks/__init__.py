"""konstruktor-hooks — the project's checks (hooks/) in Hermes.

Claude Code, Codex and Qwen Code call the project's hooks/*.py from their own settings files. Hermes has plugins
instead: this plugin is Hermes's "settings file". It turns Hermes events into the events the same scripts understand
and hands their answer back to Hermes. Rules and texts live only in the project's hooks/ (hooks/rules.json); here —
translation and nothing more.

- A message from the human (pre_llm_call, once per message) → hooks/consent.py (UserPromptSubmit): the consent lines,
  "one answer — one question", [sources], "simpler", the saving mode. The answer is appended to the message for the
  model and kept in the conversation — later requests repeat it byte for byte (the cache holds).
- The first message of a conversation → hooks/start.py first (SessionStart, source startup): the program line, the
  environment check, overdue maintenance. Hermes has no separate "conversation start" carrying text for the model
  (on_session_start only observes), so the note goes into the first message.
- Compaction (post_compaction) → hooks/start.py with source compact on the human's next message. Mid-turn the note
  can't be delivered this way: Hermes adds plugin text only to the human's message. Where another executor already
  places the note at once (the local-llm device — its proxy, with the text from hooks/rules.json), the plugin setting
  compact_note: false (plugins.entries.konstruktor-hooks.settings) keeps it from coming twice.
- Subagents (delegate_task), Hermes's service forks, scheduled runs and Hermes's own service messages sent in the
  user's name get nothing: no human is there. A message sent during a turn does not trigger pre_llm_call.

The scripts run as a separate process (code from the project folder is not loaded into Hermes's process): Hermes's
interpreter with -I -S -B, folder "/", a short environment. A failure, the time limit (TIMEOUT) or a missing script —
the message goes without the lines, the reason goes to Hermes's log.

Project root: the plugin lies in <project>/.hermes/plugins/<name>/ — that project; otherwise /project (the local-llm
device), and only if hooks/ there belongs to root and Hermes cannot write to it (else the agent could plant its own
checks). The agent's session folder is never taken as the root: the agent may move to a folder with its own
hooks/consent.py.

Switching on, once per computer: the environment variable HERMES_ENABLE_PROJECT_PLUGINS=1 and the name
konstruktor-hooks in plugins.enabled of Hermes's settings — see methodology/environment/hermes.md
(RU: methodology/среда/hermes.md). Identical in the RU and EN editions.
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

PROGRAM = "hermes"
TIMEOUT = 10            # per script; two scripts stay under Hermes's handler limit (plugins.hook_callback_timeout, 30 s)
HERE = Path(__file__).resolve().parent
DEVICE_ROOT = "/project"
# Messages "from the user" that Hermes writes itself (like the device proxy's service_marks), and the hidden turns of the
# device window (they start with the device's own service marker below)
SERVICE = ("[IMPORTANT: You are running as a scheduled cron job", "[ASYNC DELEGATION", "[Context from the interrupted",
           "[IMPORTANT:", "⟦служба")
ENV = {"PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8", "GIT_CONFIG_NOSYSTEM": "1",
       "GIT_CONFIG_COUNT": "2", "GIT_CONFIG_KEY_0": "core.fsmonitor", "GIT_CONFIG_VALUE_0": "false",
       "GIT_CONFIG_KEY_1": "core.hooksPath", "GIT_CONFIG_VALUE_1": "/dev/null"}
_ctx = None
_compacted: set = set()
_lock = threading.Lock()


def _root() -> Optional[str]:
    """The project folder with hooks/consent.py, or None."""
    if HERE.parent.name == "plugins" and HERE.parent.parent.name == ".hermes":
        own = str(HERE.parent.parent.parent)
        return own if os.path.isfile(os.path.join(own, "hooks", "consent.py")) else None
    hooks = os.path.join(DEVICE_ROOT, "hooks")
    if not os.path.isfile(os.path.join(hooks, "consent.py")) or not _trusted(hooks):
        return None
    return DEVICE_ROOT


def _trusted(hooks: str) -> bool:
    """hooks/ belongs to root and Hermes (the agent's account) cannot write to it."""
    try:
        return os.stat(hooks).st_uid == 0 and not os.access(hooks, os.W_OK)
    except OSError:
        return False


def _text(content: Any) -> str:
    """The text of the human's message (a string, or message parts with pictures)."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        out = []
        for p in content:
            if isinstance(p, str):
                out.append(p)
            elif isinstance(p, dict) and isinstance(p.get("text"), str):
                out.append(p["text"])
        return "\n".join(out)
    return ""


def _env() -> dict:
    """The short environment for the scripts: where Hermes keeps its settings (the rules-limit check reads them) and, on
    Windows, what Python needs to start (not checked there)."""
    env = {**ENV, "HOME": os.environ.get("HOME", "/")}
    for k in ("HERMES_HOME", "HERMES_MANAGED_DIR"):
        if os.environ.get(k):
            env[k] = os.environ[k]
    if os.name == "nt":
        for k in ("SYSTEMROOT", "COMSPEC", "PATH", "USERPROFILE", "TEMP", "TMP"):
            if os.environ.get(k):
                env[k] = os.environ[k]
    return env


def run(root: str, script: str, event: dict) -> str:
    """hooks/<script> --program hermes with the event on stdin; its additionalContext or ""."""
    path = os.path.join(root, "hooks", script)
    if not os.path.isfile(path):
        return ""
    try:
        r = subprocess.run([sys.executable, "-I", "-S", "-B", path, "--program", PROGRAM], input=json.dumps(event),
                           capture_output=True, text=True, timeout=TIMEOUT, cwd="/", env=_env())
        out = json.loads((r.stdout or "").strip() or "{}")
    except (OSError, ValueError, subprocess.TimeoutExpired) as e:
        logger.warning("konstruktor-hooks: %s: %s", script, type(e).__name__)
        return ""
    ctx = (out.get("hookSpecificOutput") or {}).get("additionalContext") if isinstance(out, dict) else None
    return ctx if isinstance(ctx, str) else ""


def _child(ctx) -> bool:
    """A subagent or a Hermes service fork."""
    if ctx is None:
        return False
    try:
        return bool(ctx.in_delegated_child()) or bool(ctx.fork_origin())
    except Exception:
        return False


def _pop_compacted(session_id: str) -> bool:
    with _lock:
        if session_id and session_id in _compacted:
            _compacted.discard(session_id)
            return True
    return False


def _compact_note() -> bool:
    try:
        return _ctx is None or _ctx.get_config("compact_note", True) is not False
    except Exception:
        return True


def on_pre_llm_call(session_id: str = "", user_message: Any = None, is_first_turn: bool = False,
                    parent_session_id: str = "", platform: str = "", **_: Any) -> Optional[dict]:
    if parent_session_id or _child(_ctx) or platform == "cron":
        return None
    text = _text(user_message)
    if text.lstrip().startswith(SERVICE):
        return None
    root = _root()
    if root is None:
        return None
    sid = str(session_id or "")
    parts = []
    compacted = _pop_compacted(sid)
    source = "startup" if is_first_turn else ("compact" if compacted and _compact_note() else None)
    if source:
        parts.append(run(root, "start.py", {"hook_event_name": "SessionStart", "source": source, "session_id": sid,
                                            "cwd": root}))
    parts.append(run(root, "consent.py", {"hook_event_name": "UserPromptSubmit", "prompt": text,
                                          "session_id": sid, "cwd": root}))
    text = "\n\n".join(p for p in parts if p.strip())
    return {"context": text} if text else None


def on_post_compaction(session_id: str = "", old_session_id: str = "", **_: Any) -> None:
    with _lock:
        for s in (session_id, old_session_id):
            if s:
                _compacted.add(str(s))
        if len(_compacted) > 1000:          # conversations that never went on
            _compacted.clear()


def register(ctx) -> None:
    global _ctx
    _ctx = ctx
    ctx.register_hook("pre_llm_call", on_pre_llm_call)
    ctx.register_hook("post_compaction", on_post_compaction)
