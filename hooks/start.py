#!/usr/bin/env python3
"""SessionStart hook — one block of context at the start of every session and right after a context compaction.

1. «Program: X. Its specifics: methodology/…/<x>.md» — so the agent knows its program without running anything.
2. The environment check (env_check.report): problems the human must hear, each as TELL THE HUMAN (not repeated after a compaction).
3. Maintenance past threshold: last full `lint` run, STATE.md freshness.
4. After a compaction (`source == "compact"`): re-ground in the project's files, not in the summary.

Model-facing English; the agent speaks to the human in their language. Identical in the RU and EN editions.
Texts, patterns and the threshold of items 3–4 live in hooks/rules.json; without it items 3–4 give way to one line saying so.
Always one JSON object (additionalContext) — the program line is always there."""
import os, sys
from datetime import date, datetime

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common  # noqa: E402
import env_check  # noqa: E402


def compaction_note():
    return "\n".join(common.rules()["start"]["compaction_note"])


def parse_date(token):
    for fmt in ("%Y-%m-%d", "%d.%m.%Y"):
        try:
            return datetime.strptime(token.strip(), fmt).date()
        except ValueError:
            continue
    return None


def log_dates(only_lint):
    """Dates of wiki/log.md entries — `## [YYYY-MM-DD] lint | …` exactly (not `lint-fix`), or any dated entry."""
    path = os.path.join(common.ROOT, "wiki", "log.md")
    if not os.path.isfile(path):
        return []
    pat = common.rx(common.rules()["start"]["log_lint" if only_lint else "log_dated"])
    out = []
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            m = pat.match(line)
            if m and parse_date(m.group(1)):
                out.append(parse_date(m.group(1)))
    return out


def state_updated():
    """The `_Обновлено:` / `_Updated:` marker, anchored at the line start (index lines carry `_Updated:` too)."""
    path = os.path.join(common.ROOT, "STATE.md")
    if not os.path.isfile(path):
        return None
    pat = common.rx(common.rules()["start"]["state_updated"])
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            m = pat.search(line)
            if m:
                return parse_date(m.group(1))
    return None


def freshness():
    r = common.rules()["start"]
    today, out, days = date.today(), [], r["threshold_days"]
    lint = log_dates(True)
    if lint:
        age = (today - max(lint)).days
        if age > days:
            out.append(r["lint_stale"] % {"age": age, "threshold": days})
    else:
        first = log_dates(False)
        if first and (today - first[0]).days > days:
            out.append(r["lint_never"] % {"age": (today - first[0]).days, "threshold": days})
    sd = state_updated()
    if sd and (today - sd).days > days:
        out.append(r["state_stale"] % {"age": (today - sd).days, "threshold": days})
    return out


def main():
    prog = common.program()
    event = common.read_event()
    common.mark_alive(prog, "start")
    loc = common.locale()
    blocks = ["[environment] Program: %s. Its specifics (setup, checks, updates, subagents, deletion): %s — read the "
              "relevant section when a task touches them. The project's rules are in AGENTS.md."
              % (env_check.NAMES[prog], common.program_file(prog, loc))]
    try:  # after a compaction the chat already heard these at its start — do not repeat them mid-task
        problems = [] if event.get("source") == "compact" else env_check.report(prog, loc, from_hook=True)
    except Exception as ex:
        common.log_error(prog, "start: env_check: %r" % ex)
        problems = []
    if problems:
        blocks.append("[environment check] Tell the human each item below at the top of your FIRST reply, in their language, "
                      "with what to do, then carry on with their request as usual. Hold off on the task only where an item "
                      "itself says not to take one on:\n"
                      + "\n".join("- " + p for p in problems))
    try:  # everything read from hooks/rules.json; the program line and the environment check above stay without it
        r = common.rules()["start"]
        more = [compaction_note()] if event.get("source") == "compact" else []
    except Exception as ex:  # at a session start the environment check says it; after a compaction — this line
        common.log_error(prog, "start: rules: %r" % ex)
        more, r = ([common.RULES_BROKEN] if event.get("source") == "compact" else []), None
    blocks += more
    try:
        stale = freshness() if r else []
    except Exception as ex:  # a broken STATE.md or log must not take the environment line with it
        common.log_error(prog, "start: freshness: %s" % type(ex).__name__)
        stale = []
    if stale:
        blocks.append(r["freshness_header"] + "\n" + "\n".join(stale))
    common.context("SessionStart", "\n\n".join(blocks))


if __name__ == "__main__":
    common.run(main)
