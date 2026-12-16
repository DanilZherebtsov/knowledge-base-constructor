#!/usr/bin/env python3
"""Environment check — without the model. One script for Claude Code, Codex, Qwen Code and Hermes.

Run by the agent as its first action when the context has no «Program: …» line from hooks/start.py
(`python3 hooks/env_check.py`), and by start.py itself at every session start (`--program <name>`).
It names the program (Codex, Qwen, Hermes, then Claude — Claude's variables are inherited by programs launched from it)
and checks that program's setup: what loads the rules, whether the project's checks are allowed to run,
the rules-file limit, built-in memory, the command the answer check needs.
Output: lines for the agent — «ВСЁ В ПОРЯДКЕ» / "ALL GOOD", or «СКАЖИ ЧЕЛОВЕКУ: …» / "TELL THE HUMAN: …",
one per problem; the language follows line 3 of AGENTS.md. Changes nothing but its own "told once" marks in
tmp/knowledge-check/; exit code 0 always.
"""
import json, os, re, shutil, subprocess, sys, time

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common  # noqa: E402

CODEX_DEFAULT_LIMIT = 32768
ALIVE = 15 * 60          # a hook ran within this many seconds — the checks are on
NAMES = {"claude": "Claude Code", "codex": "Codex", "qwen": "Qwen Code", "hermes": "Hermes"}

M = {
    "hermes_off": ("проверки проекта в Hermes не подключены. Один раз на компьютере: в файле настроек Hermes `%s` в "
                   "раздел `plugins:` → `enabled:` добавить строку `- konstruktor-hooks` (раздела нет — дописать в конец файла "
                   "три строки: `plugins:`, `  enabled:`, `    - konstruktor-hooks`); запускать Hermes в папке проекта командой "
                   "`HERMES_ENABLE_PROJECT_PLUGINS=1 hermes`; перезапустить Hermes. Подробнее — methodology/среда/hermes.md.",
                   "the project's checks are not connected in Hermes. Once per computer: in Hermes's settings file `%s`, under "
                   "`plugins:` → `enabled:`, add the line `- konstruktor-hooks` (no such section — append three lines at the end "
                   "of the file: `plugins:`, `  enabled:`, `    - konstruktor-hooks`); start Hermes in the project folder with "
                   "`HERMES_ENABLE_PROJECT_PLUGINS=1 hermes`; restart Hermes. More — methodology/environment/hermes.md."),
    "hermes_limit": ("правила проекта доходят до меня не целиком: Hermes читает из файла правил не больше %d знаков, а в нём "
                     "%d. Не берусь за задачу, пока не исправлено. Исправить один раз: в файле настроек Hermes `%s` строку "
                     "`context_file_max_chars: …` заменить на `context_file_max_chars: 100000` (в начале строки, без отступа), "
                     "перезапустить Hermes и проверить командой `/context` — у `AGENTS.md` должно стоять `loaded`.",
                     "the project's rules reach me only in part: Hermes reads at most %d characters of the rules file, and it "
                     "has %d. I won't take on a task until this is fixed. One-time fix: in Hermes's settings file `%s`, replace "
                     "the line `context_file_max_chars: …` with `context_file_max_chars: 100000` (at the start of the line, no "
                     "indent), restart Hermes and check with the `/context` command — `AGENTS.md` should show `loaded`."),
    "hermes_limit_unset": ("Hermes может читать правила проекта не целиком: в его настройках не задан лимит длины файла правил, "
                           "а без него лимит зависит от модели. Проверь командой `/context`: у `AGENTS.md` должно стоять "
                           "`loaded`. Стоит `truncated` — впиши в файл настроек Hermes `%s` строку `context_file_max_chars: "
                           "100000` (в начале строки, без отступа, не внутри другого раздела; такая строка уже есть — замени "
                           "её) и перезапусти Hermes.",
                           "Hermes may read the project's rules only in part: its settings set no limit for the rules file, and "
                           "without one the limit depends on the model. Check with the `/context` command: `AGENTS.md` should "
                           "show `loaded`. If it shows `truncated`, put the line `context_file_max_chars: 100000` into Hermes's "
                           "settings file `%s` (at the start of the line, no indent, not inside another section; if such a line "
                           "is already there, replace it) and restart Hermes."),
    "hermes_shadow": ("в папке проекта лежит `%s` — Hermes читает его вместо правил проекта `AGENTS.md`. Если это не нарочно — "
                      "переименуй или удали его.",
                      "`%s` sits in the project folder — Hermes reads it instead of the project's rules `AGENTS.md`. If that is "
                      "not on purpose, rename or remove it."),
    "no_program": ("не смог определить программу, в которой открыт проект: правила проекта действуют, но его автоматические "
                   "проверки здесь не работают. Проект рассчитан на Claude Code, Codex, Qwen Code и Hermes.",
                   "could not tell which program the project is open in: the project's rules apply, but its automatic checks "
                   "do not work here. The project is made for Claude Code, Codex, Qwen Code and Hermes."),
    "claude_md": ("правила проекта в Claude Code подключает файл `CLAUDE.md` из одной строки `@AGENTS.md`; его нет или он "
                  "изменён — без него Claude может не загрузить правила. Верни файл с этой строкой; сами правила — в `AGENTS.md`.",
                  "in Claude Code the project's rules are connected by `CLAUDE.md`, a single line `@AGENTS.md`; it is missing or "
                  "changed — without it Claude may not load the rules. Put the file back with that line; the rules live in `AGENTS.md`."),
    "claude_desktop": ("проект открыт в Claude Desktop: там автоматические проверки проекта не работают — правила держатся текстом. "
                       "Особенности — в файле среды Claude Code, раздел о Claude Desktop.",
                       "the project is open in Claude Desktop: the project's automatic checks do not run there — the rules hold as "
                       "text. See the Claude Code environment file, the Claude Desktop section."),
    "claude_hooks": ("автоматические проверки проекта не запускаются в Claude Code. Обычно их выключила настройка "
                     "`disableAllHooks` в настройках Claude Code или не найден Python 3 (ни `python3`, ни `python`, ни `py`). Без них я могу не заметить устаревший план и "
                     "забыть предложить сохранить важное.",
                     "the project's automatic checks are not running in Claude Code. Usually the `disableAllHooks` setting turned "
                     "them off, or Python 3 is not found (neither `python3`, nor `python`, nor `py`). Without them I may miss an outdated plan and forget to offer saving."),
    "codex_limit": ("правила проекта доходят до меня не полностью: Codex читает только первые %d байт из %d. Работать по ним "
                    "сейчас нельзя — не берись за задачу, пока не исправлено. Исправляется один раз: доверить папку (тогда лимит "
                    "поднимает настройка самого проекта) или строкой `project_doc_max_bytes = 262144` в начале файла настроек "
                    "Codex `%s` (до первой строки в квадратных скобках) и перезапуском Codex.",
                    "the project's rules reach me only in part: Codex reads only the first %d of %d bytes. Do not take on a task "
                    "until this is fixed. One-time fix: trust the folder (then the project's own setting raises the limit) or put "
                    "`project_doc_max_bytes = 262144` at the top of Codex's settings file `%s` (before the first line in square "
                    "brackets) and restart Codex."),
    "codex_override": ("рядом с `AGENTS.md` лежит `AGENTS.override.md` — Codex читает его вместо правил проекта. Если это не "
                       "нарочно — переименуй или удали его.",
                       "`AGENTS.override.md` sits next to `AGENTS.md` — Codex reads it instead of the project's rules. If that "
                       "is not on purpose, rename or remove it."),
    "codex_hooks": ("в Codex для этого проекта ещё не включены напоминания мне (об устаревшем плане, о "
                   "профилактике, о том, чтобы спрашивать тебя перед записью), подсказка, если я забыл "
                   "предложить записать важное, и защита исходных документов в папке `raw/` от моих правок. "
                   "Чтобы включить: %s. После некоторых обновлений проекта это нужно повторить. Подсказка "
                   "иногда коротко запускает Codex — это тратит лимит или деньги; жалко — скажи «выключи "
                   "проверку памяти», остальное останется. Не хочешь ничего из этого — скажи, и я больше не "
                   "буду напоминать ни здесь, ни в других программах.",
                   "Codex has not yet turned on, for this project, reminders to me (of an outdated plan, of "
                   "maintenance, to ask you before saving), a prompt when I forget to offer saving something "
                   "important, and protection of the source documents in `raw/` from my edits. To turn them "
                   "on: %s. After some project updates this has to be repeated. The prompt sometimes briefly "
                   "runs Codex — this uses your limit or money; if you mind, say 'turn the memory check off' "
                   "and the rest stays. If you want none of this, say so and I will stop reminding — here and"
                   " in other programs."),
    "codex_how_trusted": ("в терминале набери `/hooks`, в приложении Codex или расширении для редактора открой настройки, "
                         "раздел «Хуки» / «Hooks», — одобри то, что относится к этому проекту, и перезапусти Codex",
                         "in the terminal type `/hooks`, in the Codex app or the editor extension open the settings, the "
                         "\"Hooks\" section — approve what belongs to this project and restart Codex"),
    "codex_how_untrusted": ("сначала доверь эту папку (Codex спрашивает при открытии — выбери «Trust and "
                           "continue», не «Open restricted»), затем в терминале набери `/hooks`, в приложении Codex или "
                           "расширении для редактора открой настройки, раздел «Хуки» / «Hooks», — одобри то, что относится"
                           " к этому проекту, и перезапусти Codex",
                           "first trust this folder (Codex asks when it opens — choose \"Trust and continue\", "
                           "not \"Open restricted\"), then in the terminal type `/hooks`, in the Codex app or the editor "
                           "extension open the settings, the \"Hooks\" section — approve what belongs to this project "
                           "and restart Codex"),
    "codex_restart": ("если настройки Codex меняли недавно — перезапусти Codex: до перезапуска он читает старые настройки.",
                      "if Codex's settings were changed recently, restart Codex: until then it reads the old settings."),
    "codex_memory": ("встроенная память Codex включена: то, что она запоминает, идёт мимо памяти проекта (папки `wiki/`) и в других "
                     "программах не видно. Важное прошу записывать в память проекта — скажи «запомни это».",
                     "Codex's built-in memory is on: what it remembers bypasses the project's memory (the `wiki/` folder) and is "
                     "not seen in other programs. Ask me to save what matters to project memory — say 'remember this'."),
    "qwen_rejected": ("в Qwen Code для этого проекта отклонены напоминания мне (об устаревшем плане, о "
                     "профилактике, о том, чтобы спрашивать тебя перед записью), подсказка, если я забыл "
                     "предложить записать важное, и защита исходных документов в папке `raw/` от моих правок. "
                     "Включить: закрой Qwen Code и запусти его снова в терминале командой `qwen` в папке проекта; "
                     "появится окно на английском «Untrusted hooks…» — выбери «Approve these hooks». Не появится "
                     "— скажи, и я уберу у Qwen Code запись о твоём отказе (в его файле `%s`; Qwen Code попросит "
                     "разрешить мне эту запись — разреши), потом запусти его снова. Не хочешь ничего из этого — "
                     "скажи, и я больше не буду напоминать.",
                     "in Qwen Code, for this project, these were declined: reminders to me (of an outdated "
                     "plan, of maintenance, to ask you before saving), a prompt when I forget to offer saving"
                     " something important, and protection of the source documents in `raw/` from my edits. "
                     "To turn them on: close Qwen Code and start it again in a terminal with the `qwen` command "
                     "in the project folder; if the \"Untrusted hooks…\" window appears, choose \"Approve these "
                     "hooks\". If it doesn't — tell me, and I will remove Qwen Code's record of your refusal (in "
                     "its file `%s`; Qwen Code will ask you to allow me that write — allow it), then start it "
                     "again. If you want none of this, say so and I will stop reminding."),
    "qwen_pending": ("в Qwen Code для этого проекта ещё не включены напоминания мне (об устаревшем плане, о "
                    "профилактике, о том, чтобы спрашивать тебя перед записью), подсказка, если я забыл "
                    "предложить записать важное, и защита исходных документов в папке `raw/` от моих правок. "
                    "Чтобы включить: закрой Qwen Code и запусти его снова в терминале командой `qwen` в папке "
                    "проекта (не из редактора). Спросит, доверять ли папке, — доверь, этого достаточно; покажет "
                    "окно на английском «Untrusted hooks…» — выбери «Approve these hooks». После некоторых обновлений "
                    "проекта он спросит снова — снова одобри. Подсказка иногда коротко запускает Qwen"
                    " Code — это тратит лимит или деньги; жалко — скажи «выключи проверку памяти», остальное "
                    "останется. Не хочешь ничего из этого — скажи, и я больше не буду напоминать ни здесь, ни"
                    " в других программах.",
                    "Qwen Code has not yet turned on, for this project, reminders to me (of an outdated plan,"
                    " of maintenance, to ask you before saving), a prompt when I forget to offer saving "
                    "something important, and protection of the source documents in `raw/` from my edits. To "
                    "turn them on: close Qwen Code and start it again in a terminal with the `qwen` command in "
                    "the project folder (not from the editor). If it asks whether to trust the folder, trust it — "
                    "that is enough; if it shows the \"Untrusted hooks…\" window, choose \"Approve these hooks\". After some "
                    "project updates it asks again — approve again. The prompt sometimes briefly runs Qwen Code"
                    " — this uses your limit or money; if you mind, say 'turn the memory check off' and the "
                    "rest stays. If you want none of this, say so and I will stop reminding — here and in "
                    "other programs."),
    "qwen_context": ("в личных настройках Qwen Code задан свой список файлов правил без `AGENTS.md` — правила проекта не "
                     "загружаются. Добавь `AGENTS.md` в настройку `context.fileName`.",
                     "Qwen Code's personal settings name their own rules files without `AGENTS.md` — the project's rules are not "
                     "loaded. Add `AGENTS.md` to the `context.fileName` setting."),
    "qwen_memory": ("встроенная авто-память Qwen Code включена: после каждого моего ответа она делает отдельный запрос к модели "
                    "и может записать заметку мимо памяти проекта (папки `wiki/`). Выключить — `\"memory\": {\"enableManagedAutoMemory\": "
                    "false}` в настройках Qwen Code; важное прошу записывать в память проекта — скажи «запомни это». Больше об этом "
                    "не напомню.",
                    "Qwen Code's built-in auto-memory is on: after each reply of mine it makes a separate request to the model and may "
                    "write a note that bypasses the project memory (the `wiki/` folder). To turn it off — `\"memory\": "
                    "{\"enableManagedAutoMemory\": false}` in Qwen Code's settings; please ask me to save what matters to project "
                    "memory — say 'remember this'. I won't mention this again."),
    "guard": ("защита исходных документов в папке `raw/` от моих правок не работает — похоже, она не включена."
             " Эти документы я не правлю и без неё.",
             "the protection of the source documents in `raw/` from my edits is not working — it seems to be "
             "off. I do not edit those documents without it either."),
    "judge_cmd": ("проверка моих ответов не сможет работать: нет команды `%s` там, где её ищут проверки проекта. Поставить её "
                  "или выключить проверку словами «выключи проверку памяти».",
                  "the answer check cannot work: the `%s` command is not where the project's checks look for it. Install it "
                  "or switch the check off by saying 'turn the memory check off'."),
    "judge_dead": ("подсказка, если я забыл предложить записать важное, похоже, не работает: остальное "
                  "срабатывает, а она — нет. Обычно так бывает после обновления проекта. Включить заново: %s.",
                  "the prompt when I forget to offer saving something important seems not to work: the rest "
                  "runs, it does not. Usually this happens after a project update. To turn it on again: %s."),
    "judge_dead_qwen": ("подсказка, если я забыл предложить записать важное, похоже, не работает: остальное "
                        "срабатывает, а она — нет. Одобрять заново не нужно — Qwen Code одобряет всё разом. Могу "
                        "посмотреть её служебный журнал (`tmp/knowledge-check/qwen/`) и сказать, почему так; не "
                        "нужна — скажи «выключи проверку памяти».",
                        "the prompt when I forget to offer saving something important seems not to work: the rest "
                        "runs, it does not. No need to approve again — Qwen Code approves everything at once. I can "
                        "look at its service log (`tmp/knowledge-check/qwen/`) and tell you why; if you don't need "
                        "it, say 'turn the memory check off'."),
    "judge_missing": ("подсказка, если я забыл предложить записать важное, не работает: в настройках %s для этого "
                     "проекта её нет, одобрять нечего. Верну её на ближайшей профилактике (скажи «сделай профилактику»), "
                     "после этого её нужно будет включить. Не нужна — скажи «выключи проверку памяти».",
                     "the prompt when I forget to offer saving something important does not work: %s's settings for "
                     "this project do not have it, there is nothing to approve. I will put it back at the next maintenance "
                     "(say 'run maintenance'); after that it has to be turned on. Don't need it — say 'turn the memory "
                     "check off'."),
    "hooks_missing": ("в настройках %s для этого проекта нет напоминаний мне (об устаревшем плане, о профилактике, о "
                     "том, чтобы спрашивать тебя перед записью), подсказки, если я забыл предложить записать важное, и "
                     "защиты исходных документов в папке `raw/` от моих правок — одобрять нечего. Верну их на ближайшей "
                     "профилактике (скажи «сделай профилактику»), после этого их нужно будет включить. Не хочешь ничего "
                     "из этого — скажи, и я больше не буду напоминать.",
                     "%s's settings for this project have no reminders to me (of an outdated plan, of maintenance, to "
                     "ask you before saving), no prompt when I forget to offer saving something important and no "
                     "protection of the source documents in `raw/` from my edits — there is nothing to approve. I will "
                     "put them back at the next maintenance (say 'run maintenance'); after that they have to be turned "
                     "on. If you want none of this, say so and I will stop reminding."),
    "rules_broken": ("файл с текстами моих напоминаний (`rules.json` рядом со скриптами напоминаний) не найден или повреждён: "
                     "напоминания мне (спрашивать тебя перед записью, помечать источники, возвращаться к файлам после сжатия "
                     "разговора) и подсказка, если я забыл предложить записать важное, сейчас не работают. Верну файл на "
                     "ближайшей профилактике (скажи «сделай профилактику»).",
                     "the file with the texts of my reminders (`rules.json` next to the reminder scripts) is missing or broken: "
                     "the reminders to me (to ask you before saving, to mark sources, to go back to the files after the "
                     "conversation is compacted) and the prompt when I forget to offer saving something important do not work "
                     "now. I will put the file back at the next maintenance (say 'run maintenance')."),
    "migration": ("переход проекта на версию 3.0.0 не закончен — продолжи профилактику (скажи «сделай профилактику»).",
                  "the project's move to 3.0.0 is not finished — continue the maintenance (say 'run maintenance')."),
}


def t(key, loc, *args):
    s = M[key][1 if loc == "en" else 0]
    return s % args if args else s


def read(path):
    try:
        return open(path, encoding="utf-8-sig").read()  # a Windows editor may put a BOM in front
    except Exception:
        return ""


def detect():
    """Codex, Qwen, Hermes, then Claude: Claude's variables are inherited by programs launched from a Claude session.
    HERMES_HOME is not a sign — it may sit in the shell profile for good; HERMES_SESSION_KEY is set per session."""
    e = os.environ
    if e.get("CODEX_THREAD_ID") or e.get("CODEX_SESSION_ID"):
        return "codex"
    if e.get("QWEN_CODE") or e.get("QWEN_CODE_SESSION_ID"):
        return "qwen"
    if e.get("HERMES_SESSION_KEY"):
        return "hermes"
    if e.get("CLAUDECODE") or e.get("AI_AGENT", "").startswith("claude-code"):
        return "claude"
    return None


def alive(prog, name, within=ALIVE):
    p = os.path.join(common.ROOT, "tmp", "knowledge-check", prog, name + "-alive")
    return os.path.isfile(p) and time.time() - os.path.getmtime(p) < within


def log_has(*needles):
    log = read(os.path.join(common.ROOT, "wiki", "log.md"))
    return any(n in log for n in needles)


def hooks_declined():
    """The latest word on the whole set is 'not adding' (a later 'adding' — e.g. after asking what was declined — wins)."""
    log = read(os.path.join(common.ROOT, "wiki", "log.md"))
    no = max(log.rfind("настройка | хуки: не ставим"), log.rfind("setup | hooks: not adding"))
    return no >= 0 and no > max(log.rfind("настройка | хуки: ставим"), log.rfind("setup | hooks: adding"))


def log_recent(days, *needles):
    """A dated wiki/log.md heading with one of the needles, not older than `days`."""
    now = time.time()
    for m in re.finditer(r"(?m)^## \[(\d{4}-\d{2}-\d{2})\][^\n]*$", read(os.path.join(common.ROOT, "wiki", "log.md"))):
        if any(n in m.group(0) for n in needles):
            try:
                if now - time.mktime(time.strptime(m.group(1), "%Y-%m-%d")) < days * 86400:
                    return True
            except ValueError:
                pass
    return False


def hooks_blocked_recently():
    return log_recent(30, "настройка | хуки: не пропустила среда", "setup | hooks: blocked by the environment")


def save_prompt_declined():
    """The human declined only the saving prompt (judge.py) — or the whole set, or the environment refused lately."""
    return hooks_declined() or log_has("настройка | подсказка о записи: не ставим", "setup | saving prompt: not adding") \
        or hooks_blocked_recently() or log_recent(30, "настройка | подсказка о записи: не пропустила среда",
                                                  "setup | saving prompt: blocked by the environment")


SETTINGS = {"codex": [".codex/hooks.json", ".codex/config.toml"], "qwen": [".qwen/settings.json"]}


def personal_settings(prog):
    if prog == "codex":
        home = os.environ.get("CODEX_HOME") or os.path.expanduser("~/.codex")
        return [os.path.join(home, "hooks.json"), os.path.join(home, "config.toml")]
    return [os.path.join(qwen_home(), "settings.json")]


def entry_state(prog, event, script):
    """Is `script` of THIS project declared for `event` in the program's project or personal settings?
    'yes' / 'no' / 'unknown' (a file is there but can't be read as settings). Never raises."""
    root = os.path.normcase(os.path.realpath(common.ROOT)).replace("\\", "/")
    def ours(cmd, personal):
        c = os.path.normcase(cmd).replace("\\", "/")
        return script in c and (root in c if personal else "hooks/" + script in c)
    def walk(data, personal):
        hooks = data.get("hooks") if isinstance(data, dict) else None
        groups = hooks.get(event) if isinstance(hooks, dict) else None
        for g in groups if isinstance(groups, list) else []:
            for h in (g.get("hooks") if isinstance(g, dict) and isinstance(g.get("hooks"), list) else []):
                if isinstance(h, dict) and any(isinstance(h.get(k), str) and ours(h[k], personal)
                                               for k in ("command", "commandWindows")):
                    return True
        return False
    state = "no"
    files = [(os.path.join(common.ROOT, f), False) for f in SETTINGS.get(prog, [])] + \
            [(f, True) for f in personal_settings(prog)]
    for path, personal in files:
        if not os.path.isfile(path):
            continue
        text = read(path)
        if path.endswith(".toml"):  # where Codex keeps hooks inside config.toml is not settled — a mention is enough
            if ours(text, personal):
                return "yes"
            continue
        try:
            data = json.loads(text)
        except Exception:
            state = "unknown"
            continue
        if walk(data, personal):
            return "yes"
    return state


def guard_declined():
    return log_has("настройка | страж raw/: не ставим", "setup | raw/ guard: not adding")


def migration_unfinished():
    claude_md = read(os.path.join(common.ROOT, "CLAUDE.md"))
    return "**Версия:**" in claude_md[:400] or "**Version:**" in claude_md[:400] or \
        os.path.isfile(os.path.join(common.ROOT, "tmp", "0007", "hod.md"))


def top_level_int(toml, key):
    try:
        import tomllib
        v = tomllib.loads(toml).get(key)
        return int(v) if isinstance(v, int) else None
    except ImportError:
        head = re.split(r"(?m)^\s*\[", toml, maxsplit=1)[0]
        m = re.search(r"(?m)^\s*%s\s*=\s*(\d+)" % re.escape(key), head)
        return int(m.group(1)) if m else None
    except Exception:
        return None


def git_top(path):
    try:
        git = common.which("git")
        if not git:
            return None
        top = subprocess.run([git, "-C", path, "rev-parse", "--show-toplevel"], capture_output=True, text=True,
                             timeout=10).stdout.strip()
        return os.path.realpath(top) if top else None
    except Exception:
        return None


def codex_trusted(toml, root):
    """Codex trusts by the exact project path (the git root when the folder is in one). On Windows the key is often a
    literal string — [projects.'C:\\…'] — and the case of the path does not matter."""
    target = os.path.normcase(git_top(root) or os.path.realpath(root))
    items = []
    try:
        import tomllib  # Python 3.11+
        items = [(k, v.get("trust_level")) for k, v in tomllib.loads(toml).get("projects", {}).items() if isinstance(v, dict)]
    except Exception:
        for m in re.finditer(r"""(?ms)^\s*\[projects\.(?:"((?:[^"\\]|\\.)*)"|'([^']*)')\]\s*$(.*?)(?=^\s*\[|\Z)""", toml):
            key = m.group(2) if m.group(2) is not None else re.sub(r"\\(.)", r"\1", m.group(1))
            level = re.search(r'trust_level\s*=\s*"([^"]*)"', m.group(3))
            items.append((key, level.group(1) if level else None))
    return any(level == "trusted" and os.path.normcase(os.path.realpath(k)) == target for k, level in items)


def proc_info(pid):
    """(start epoch, name, parent pid). Mac — sysctl (Codex's sandbox forbids `ps`); elsewhere — `ps`."""
    try:
        if sys.platform == "darwin":
            import ctypes, ctypes.util, struct
            libc = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)
            mib = (ctypes.c_int * 4)(1, 14, 1, pid)  # CTL_KERN, KERN_PROC, KERN_PROC_PID
            size = ctypes.c_size_t(0)
            if libc.sysctl(mib, 4, None, ctypes.byref(size), None, 0) or not size.value:
                return None
            buf = ctypes.create_string_buffer(size.value)
            if libc.sysctl(mib, 4, buf, ctypes.byref(size), None, 0) or size.value < 564:
                return None
            sec, usec = struct.unpack_from("qi", buf.raw, 0)  # kinfo_proc: p_starttime at 0, p_comm at 243, e_ppid at 560
            return sec + usec / 1e6, buf.raw[243:260].split(b"\0")[0].decode(errors="replace"), struct.unpack_from("i", buf.raw, 560)[0]
        out = subprocess.run(["ps", "-o", "ppid=,etime=,comm=", "-p", str(pid)], capture_output=True, text=True, timeout=5).stdout.strip()
        if not out:
            return None
        ppid, etime, comm = out.split(None, 2)
        secs = sum(u * v for u, v in zip((1, 60, 3600, 86400), reversed([int(x) for x in re.split(r"[-:]", etime)])))
        return time.time() - secs, comm, int(ppid)
    except Exception:
        return None


def started_before(name, mtime):
    """The program process (by name) started before mtime? None if unknown."""
    pid = os.getppid()
    for _ in range(8):
        info = proc_info(pid)
        if not info:
            return None
        start, comm, pid = info
        if name in os.path.basename(comm).lower():
            return start < mtime
    return None


def check_claude(loc, from_hook):
    out = []
    lines = [l.strip() for l in read(os.path.join(common.ROOT, "CLAUDE.md")).splitlines() if l.strip()]
    if "@AGENTS.md" not in lines and not migration_unfinished():  # the import line; the human's own lines next to it are fine
        out.append(t("claude_md", loc))
    if os.environ.get("CLAUDE_CODE_ENTRYPOINT", "").startswith("claude-desktop") and not from_hook:  # a hook ran: checks work here
        if not told("claude", "desktop-told"):  # once per project, not in every chat
            out.append(t("claude_desktop", loc))
            common.mark_alive("claude", "desktop-told")
    elif not alive("claude", "start", 24 * 3600) and not alive("claude", "consent") and not hooks_declined():
        out.append(t("claude_hooks", loc))
    else:
        out += check_judge("claude", loc, True)
    return out


def check_codex(loc, from_hook):
    out = []
    root = common.ROOT
    home = os.environ.get("CODEX_HOME") or os.path.expanduser("~/.codex")
    user_cfg = read(os.path.join(home, "config.toml"))
    proj_cfg = read(os.path.join(root, ".codex", "config.toml"))
    trusted = codex_trusted(user_cfg, root)
    limit = top_level_int(user_cfg, "project_doc_max_bytes") or CODEX_DEFAULT_LIMIT
    if trusted and top_level_int(proj_cfg, "project_doc_max_bytes"):
        limit = top_level_int(proj_cfg, "project_doc_max_bytes")
    top = git_top(root) or os.path.realpath(root)
    need, d = 0, os.path.realpath(root)
    while True:  # the budget: every AGENTS.md from the git root down to the project
        if os.path.isfile(os.path.join(d, "AGENTS.override.md")):
            need += os.path.getsize(os.path.join(d, "AGENTS.override.md"))
        elif os.path.isfile(os.path.join(d, "AGENTS.md")):
            need += os.path.getsize(os.path.join(d, "AGENTS.md"))
        if d == top or os.path.dirname(d) == d:
            break
        d = os.path.dirname(d)
    if need > limit:
        out.append(t("codex_limit", loc, limit, need, os.path.join(home, "config.toml")))
    if os.path.isfile(os.path.join(root, "AGENTS.override.md")):
        out.append(t("codex_override", loc))
    hooks_on = from_hook or any(alive("codex", n) for n in ("consent", "start", "guard", "stop"))
    if not hooks_on and not hooks_declined() and not hooks_blocked_recently():
        if os.path.isdir(os.path.join(root, ".codex")) and entry_state("codex", "SessionStart", "start.py") == "no":
            out.append(t("hooks_missing", loc, "Codex"))
        else:
            out.append(t("codex_hooks", loc, t("codex_how_trusted" if trusted else "codex_how_untrusted", loc)))
    feat = re.split(r"(?m)^\s*\[features\]\s*$", user_cfg, maxsplit=1)
    if len(feat) == 2 and re.search(r"(?m)^\s*memories\s*=\s*true", re.split(r"(?m)^\s*\[", feat[1], maxsplit=1)[0]):
        out.append(t("codex_memory", loc))
    try:  # the approval advice above already says to restart
        cfg_mtime = os.path.getmtime(os.path.join(home, "config.toml"))
        if (hooks_on or hooks_declined()) and time.time() - cfg_mtime < 86400 and started_before("codex", cfg_mtime):
            out.append(t("codex_restart", loc))
    except OSError:
        pass
    out += check_judge("codex", loc, hooks_on)
    return out


def qwen_home():
    return os.environ.get("QWEN_HOME") or os.path.join(os.path.expanduser("~"), ".qwen")


def approval_status(approvals):
    """Qwen keys its decisions by path.resolve(project root) — lower-cased on Windows: compare in that form."""
    want = {os.path.normcase(os.path.abspath(common.ROOT)), os.path.normcase(os.path.realpath(common.ROOT))}
    for key, val in (approvals.items() if isinstance(approvals, dict) else []):
        if isinstance(key, str) and isinstance(val, dict) and \
                {os.path.normcase(os.path.abspath(key)), os.path.normcase(os.path.realpath(key))} & want:
            return val.get("status")
    return None


def check_qwen(loc, from_hook):
    out = []
    home = qwen_home()
    try:
        user = json.loads(read(os.path.join(home, "settings.json")) or "{}")
    except Exception:
        user = {}
    names = ((user.get("context") or {}).get("fileName")) if isinstance(user.get("context"), dict) else user.get("contextFileName")
    if names and "AGENTS.md" not in (names if isinstance(names, list) else [names]):
        out.append(t("qwen_context", loc))
    try:
        proj = json.loads(read(os.path.join(common.ROOT, ".qwen", "settings.json")) or "{}")
    except Exception:
        proj = {}
    mem = [((s.get("memory") or {}) if isinstance(s.get("memory"), dict) else {}).get("enableManagedAutoMemory") for s in (proj, user)]
    memory_on = next((m for m in mem if isinstance(m, bool)), True)  # project over personal; Qwen's default is on
    if memory_on and not told("qwen", "memory-told"):
        out.append(t("qwen_memory", loc))
        common.mark_alive("qwen", "memory-told")  # told once per project
    hooks_on = from_hook or any(alive("qwen", n) for n in ("consent", "start", "guard", "stop"))
    if not hooks_on and not hooks_declined() and not hooks_blocked_recently() and \
            os.path.isdir(os.path.join(common.ROOT, ".qwen")) and entry_state("qwen", "SessionStart", "start.py") == "no":
        out.append(t("hooks_missing", loc, "Qwen Code"))
    elif not hooks_on and not hooks_declined() and not hooks_blocked_recently():
        approvals_path = os.environ.get("QWEN_CODE_HOOK_APPROVALS_PATH") or os.path.join(home, "hookApprovals.json")
        try:
            status = approval_status(json.loads(read(approvals_path) or "{}"))
        except Exception:
            status = None
        if status == "rejected":
            shown = approvals_path
            home_dir = os.path.expanduser("~")
            if os.name != "nt" and shown.startswith(home_dir + os.sep):
                shown = "~" + shown[len(home_dir):]
            out.append(t("qwen_rejected", loc, shown))
        else:
            out.append(t("qwen_pending", loc))
    out += check_judge("qwen", loc, hooks_on)
    return out


HERMES_LIMIT = re.compile(r"""(?m)^context_file_max_chars[ \t]*:[ \t]*["']?([0-9_]+)["']?[ \t]*(?:#.*)?$""")


def hermes_settings():
    """Hermes's own settings file (the one the human edits): $HERMES_HOME/config.yaml, else ~/.hermes/config.yaml."""
    return os.path.join(os.environ.get("HERMES_HOME") or os.path.join(os.path.expanduser("~"), ".hermes"), "config.yaml")


def hermes_limit():
    """The rules-file limit Hermes is set to, or None. The managed layer wins over the personal file; in a file the
    last top-level key wins (as in YAML). Read without a YAML library: the checks run with -I -S."""
    managed = os.path.join(os.environ.get("HERMES_MANAGED_DIR") or "/etc/hermes", "config.yaml")
    for path in (managed, hermes_settings()):
        found = HERMES_LIMIT.findall(read(path))
        if found:
            try:
                return int(found[-1].replace("_", ""))
            except ValueError:
                return None
    return None


def check_hermes(loc, from_hook):
    """Hermes runs start.py and consent.py through the project's plugin .hermes/plugins/konstruktor-hooks (switched on once
    per computer); the raw/ guard and the answer check are not wired. Checked here: which file Hermes reads as the rules
    and how much of it."""
    out, root = [], common.ROOT
    for name in (".hermes.md", "HERMES.md", "AGENTS.override.md"):  # Hermes reads the first non-empty one instead of AGENTS.md
        path = os.path.join(root, name)
        if os.path.isfile(path) and os.path.getsize(path) > 0:  # an empty one Hermes skips (a device may plant them read-only)
            out.append(t("hermes_shadow", loc, name))
            break
    need = len(read(os.path.join(root, "AGENTS.md")))
    limit = hermes_limit()
    if limit is not None and limit < need:
        out.append(t("hermes_limit", loc, limit, need, hermes_settings()))
    elif limit is None and not told("hermes", "limit-told"):
        out.append(t("hermes_limit_unset", loc, hermes_settings()))
        common.mark_alive("hermes", "limit-told")  # once per project: Hermes itself warns «TRUNCATED» in its chat
    if not (from_hook or alive("hermes", "consent") or alive("hermes", "start", 24 * 3600) or hooks_declined()):
        out.append(t("hermes_off", loc, hermes_settings()))
    return out


def check_judge(prog, loc, hooks_on):
    if os.path.exists(os.path.join(common.ROOT, ".knowledge-check.off")) or \
            os.path.exists(os.path.join(common.ROOT, "tmp", "knowledge-check", prog, "off")) or \
            log_has("настройка | подсказка о записи: не ставим", "setup | saving prompt: not adding"):
        return []
    out = []
    cmd = {"claude": "claude", "codex": "codex", "qwen": "qwen"}[prog]
    if prog != "claude" and not common.which(cmd):
        out.append(t("judge_cmd", loc, cmd))
    consent, stop, first = common.mark_time(prog, "consent"), common.mark_time(prog, "stop"), common.mark_time(prog, "consent-first")
    since = stop if stop is not None else first  # the last finished reply, or the first turn if none has finished
    if prog != "claude" and hooks_on and consent and since is not None and consent - since > 86400:  # approvals: Codex, Qwen
        # turns go on for a day, the after-reply check has not run: is it declared at all, or just not approved?
        if entry_state(prog, "Stop", "judge.py") == "no":
            if not save_prompt_declined() and not told(prog, "judge-missing-told"):  # restored at maintenance
                out.append(t("judge_missing", loc, NAMES[prog]))
                common.mark_alive(prog, "judge-missing-told")
        else:
            out.append(t("judge_dead", loc, t("codex_how_trusted", loc)) if prog == "codex" else t("judge_dead_qwen", loc))
    return out


def check_guard(prog, loc, from_hook):
    """Run by the agent, this check is itself a shell call: an approved raw/ guard has just left its mark."""
    if from_hook or not os.path.isdir(os.path.join(common.ROOT, "raw")) or guard_declined():
        return []
    if not (alive(prog, "consent") or alive(prog, "start")):
        return []  # the checks are off altogether — said elsewhere
    return [] if alive(prog, "guard", 120) else [t("guard", loc)]


AGAIN = []  # --again (maintenance): repeat the notices that are otherwise told once per project


def told(prog, mark):
    return not AGAIN and common.mark_time(prog, mark) is not None


def report(prog, loc, from_hook=False):
    """Problems for the human, as lines without the prefix."""
    return report_all(prog, loc, from_hook)


def report_all(prog, loc, from_hook=False):
    out = []
    try:
        common.rules()
    except Exception:
        out.append(t("rules_broken", loc))
    if migration_unfinished() and os.path.isfile(os.path.join(common.ROOT, "hooks", "start.py")):
        out.append(t("migration", loc))
    if prog == "claude":
        out += check_claude(loc, from_hook)
    elif prog == "codex":
        out += check_codex(loc, from_hook)
    elif prog == "qwen":
        out += check_qwen(loc, from_hook)
    elif prog == "hermes":
        out += check_hermes(loc, from_hook)
    if prog in common.PROGRAMS and prog != "hermes":  # Hermes: the raw/ guard is not wired (methodology/…/hermes.md)
        out += check_guard(prog, loc, from_hook)
    return out


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # a Windows console's code page can't print Cyrillic
    loc = common.locale()
    args = sys.argv[1:]
    if "--again" in args:
        AGAIN.append(1)
    prog = args[args.index("--program") + 1] if "--program" in args and args.index("--program") + 1 < len(args) else detect()
    tell = "TELL THE HUMAN: " if loc == "en" else "СКАЖИ ЧЕЛОВЕКУ: "
    if prog not in common.PROGRAMS:
        print(tell + t("no_program", loc))
        return
    print(("Program: %s. Its specifics: %s" if loc == "en" else "Программа: %s. Особенности — %s")
          % (NAMES[prog], common.program_file(prog, loc)))
    problems = report(prog, loc)
    if not problems:
        print("ALL GOOD" if loc == "en" else "ВСЁ В ПОРЯДКЕ")
    for p in problems:
        print(tell + p)


if __name__ == "__main__":
    try:
        main()
    except Exception as ex:
        print(("TELL THE HUMAN: could not check the environment (%s)." if common.locale() == "en"
               else "СКАЖИ ЧЕЛОВЕКУ: не смог проверить настройку среды (%s).") % type(ex).__name__)
    sys.exit(0)
