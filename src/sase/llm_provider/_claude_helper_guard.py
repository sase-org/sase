"""PreToolUse guard denying root-only operations to Claude native helpers.

This script is intentionally **stdlib-only** with no ``sase`` imports so the
Claude hook can run it as ``<sys.executable> -I <path>`` quickly on every
``Bash``/``Skill`` call.

It reads one PreToolUse JSON payload on stdin and denies only when the
payload carries a non-empty ``agent_id`` (which Claude sets only for calls
made inside a native subagent) *and* the call is a root-only operation:

- a ``Bash`` command invoking a root-only CLI form (see decision
  ``helpers-return-roots-declare``: ``sase final context|defer|prepare|submit``
  plus the turn-ending CLI forms the root-only skills run), or
- a ``Skill`` call naming a root-only skill (the ``skill`` input field).

A ``Bash`` command is read with shell quoting in mind. The guard looks past
common wrappers (``timeout``, ``env``, ``nice``, ``nohup``, ``stdbuf``,
``command``, ``exec``, ``time``), into command substitutions, and into the
string or stdin text given to ``eval`` or a nested ``bash``, ``sh``, or
``zsh``. Quoted text, comments, and heredocs that only mention a root-only
command stay allowed.

This is a guardrail against a helper acting as the root by mistake, **not** a
shell sandbox. It does not expand variables or aliases, read script files, or
know every program that can start another one, so a helper set on running a
root-only command can still hide it.

A deny prints the hook JSON block with a ``SASE helper guard:`` reason and
exits 0. Every other input — a missing ``agent_id`` (the root's own calls),
other tools, or malformed stdin — exits 0 silently.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import sys

GUARD_DENY_REASON_PREFIX = "SASE helper guard:"

# Root-only skills (epic plan decision 6). A helper invoking one of these
# through the Skill tool would act for the turn it does not own.
ROOT_ONLY_SKILLS = frozenset(
    {
        "sase_escalate",
        "sase_final",
        "sase_gate",
        "sase_git_commit",
        "sase_handoff",
        "sase_monitor",
        "sase_plan",
        "sase_questions",
        "sase_run",
        "sase_sudo",
    }
)

# Root-only ``sase final`` subcommands. Read-only forms (list, show, status,
# doctor) stay allowed so helpers can inspect turn state.
ROOT_ONLY_FINAL_SUBCOMMANDS = frozenset({"context", "defer", "prepare", "submit"})

# Turn-ending CLI forms the root-only skills run, derived from the skill
# sources in ``src/sase/macros/skills/``. Each entry maps a ``sase <sub>``
# command to the denied sub-subcommands, or ``None`` when any use is denied:
# - sase_escalate -> sase agent escalate
# - sase_final -> sase final context|defer|prepare|submit
# - sase_gate -> sase gate create / sase gate wait
# - sase_git_commit -> sase stitch create
# - sase_handoff -> sase pipe
# - sase_monitor -> sase monitor start
# - sase_plan -> sase plan propose
# - sase_questions -> sase questions
# - the host's capacity notice -> sase role request
# - sase_run -> sase run / sase launch request
# - sase_sudo -> sase sudo request
ROOT_ONLY_ARGV_RULES: tuple[tuple[str, frozenset[str] | None], ...] = (
    ("agent", frozenset({"escalate"})),
    ("final", ROOT_ONLY_FINAL_SUBCOMMANDS),
    ("gate", frozenset({"create", "wait"})),
    ("launch", frozenset({"request"})),
    ("monitor", frozenset({"start"})),
    ("pipe", None),
    ("plan", frozenset({"propose"})),
    ("questions", None),
    ("role", frozenset({"request"})),
    ("run", None),
    ("stitch", frozenset({"create"})),
    ("sudo", frozenset({"request"})),
)

# Commands that run the command named in their arguments: the short option
# letters and long option names that take a separate value, then how many
# positional arguments come before that command.
_WRAPPERS: dict[str, tuple[str, frozenset[str], int]] = {
    "command": ("", frozenset(), 0),
    "env": ("CPSau", frozenset({"argv0", "chdir", "split-string", "unset"}), 0),
    "exec": ("a", frozenset(), 0),
    "nice": ("n", frozenset({"adjustment"}), 0),
    "nohup": ("", frozenset(), 0),
    "stdbuf": ("eio", frozenset({"error", "input", "output"}), 0),
    "time": ("fo", frozenset({"format", "output"}), 0),
    "timeout": ("ks", frozenset({"kill-after", "signal"}), 1),
}

_SHELLS = frozenset({"bash", "sh", "zsh"})
_SHELL_LONG_VALUE_OPTIONS = frozenset({"--emulate", "--init-file", "--rcfile"})
_MAX_SHELL_NESTING = 5

_BLANKS_RE = re.compile(r"(?:[ \t\r]|\\\n)+")
_PLAIN_TEXT_RE = re.compile(r"[^\s;|&()<>\\'\"`$]+")
_REDIRECT_RE = re.compile(r"\d*(<<<|<<-?|[<>]\(|&>>?|[<>]&|>>|>\||<>|[<>])")
_WORD_END = frozenset(" \t\r\n;|&()<>")
_ANSI_C_ESCAPES = {"n": "\n", "r": "\r", "t": "\t"}

# Separators for text the reader below cannot parse. Quotes are ignored.
_UNPARSED_SEPARATOR_RE = re.compile(r"[;|&\n()`]")


class _ShellReader:
    """Collect every simple command in a shell string, respecting quotes.

    Each command is a list of unquoted words without its redirections.
    Commands inside ``$(...)``, backticks, ``<(...)``, and ``(...)`` are
    collected too. Raises ``ValueError`` when the text does not parse.
    """

    def __init__(self, text: str) -> None:
        self.commands: list[list[str]] = []
        # Heredoc and here-string text: data, unless a shell reads it.
        self.stdin_texts: list[str] = []
        self._text = text
        self._pos = 0
        self._pending_heredocs: list[tuple[str, bool, bool]] = []

    def read_commands(self, closer: str = "") -> None:
        """Read commands up to *closer*, or to the end of the text."""
        text = self._text
        words: list[str] = []
        self.commands.append(words)
        while self._pos < len(text):
            char = text[self._pos]
            blanks = _BLANKS_RE.match(text, self._pos)
            redirect = _REDIRECT_RE.match(text, self._pos)
            if blanks is not None:
                self._pos = blanks.end()
            elif char == "#":
                line_end = text.find("\n", self._pos)
                self._pos = len(text) if line_end < 0 else line_end
            elif redirect is not None:
                self._pos = redirect.end()
                self._read_redirect_target(redirect.group(1))
            elif char in ";|&()\n":
                self._pos += 1
                if char == ")" and closer:
                    return
                if char == "(":
                    self.read_commands(")")
                elif char == "\n":
                    self._read_heredoc_bodies()
                words = []
                self.commands.append(words)
            else:
                words.append(self._read_word()[0])
        if closer:
            raise ValueError(f"missing {closer}")

    def _read_redirect_target(self, operator: str) -> None:
        if operator.endswith("("):
            self.read_commands(")")
            return
        blanks = _BLANKS_RE.match(self._text, self._pos)
        if blanks is not None:
            self._pos = blanks.end()
        word, quoted = self._read_word()
        if operator == "<<<":
            self.stdin_texts.append(word)
        elif operator.startswith("<<"):
            self._pending_heredocs.append((word, quoted, operator == "<<-"))

    def _read_heredoc_bodies(self) -> None:
        pending, self._pending_heredocs = self._pending_heredocs, []
        for delimiter, quoted, strip_tabs in pending:
            indent = r"\t*" if strip_tabs else ""
            end = re.compile(rf"(?m)^{indent}{re.escape(delimiter)}$").search(
                self._text, self._pos
            )
            if end is None:
                raise ValueError(f"missing heredoc end {delimiter}")
            body = self._text[self._pos : end.start()]
            self._pos = end.end() + 1
            self.stdin_texts.append(body)
            if not quoted:
                # The shell still runs substitutions in an unquoted heredoc.
                nested = self._nested_reader(body)
                nested._read_expanded_text("")

    def _read_word(self) -> tuple[str, bool]:
        """Return the unquoted word at the cursor and whether it was quoted."""
        text = self._text
        parts: list[str] = []
        quoted = False
        while self._pos < len(text) and text[self._pos] not in _WORD_END:
            char = text[self._pos]
            plain = _PLAIN_TEXT_RE.match(text, self._pos)
            if plain is not None:
                parts.append(plain.group())
                self._pos = plain.end()
            elif char == "\\":
                escaped = text[self._pos + 1 : self._pos + 2]
                self._pos += 2
                if escaped != "\n":
                    parts.append(escaped)
                    quoted = True
            elif char == "'":
                end = text.index("'", self._pos + 1)
                parts.append(text[self._pos + 1 : end])
                self._pos = end + 1
                quoted = True
            elif text.startswith("$'", self._pos):
                self._pos += 2
                parts.append(self._read_ansi_c_text())
                quoted = True
            elif char == '"' or text.startswith('$"', self._pos):
                self._pos += 1 if char == '"' else 2
                parts.append(self._read_expanded_text('"'))
                quoted = True
            elif not self._read_substitution():
                parts.append(char)
                self._pos += 1
        return "".join(parts), quoted

    def _read_ansi_c_text(self) -> str:
        """Read the rest of a ``$'...'`` string."""
        parts: list[str] = []
        while (char := self._text[self._pos : self._pos + 1]) != "'":
            if not char:
                raise ValueError("missing '")
            self._pos += 1
            if char == "\\":
                char = self._text[self._pos : self._pos + 1]
                char = _ANSI_C_ESCAPES.get(char, char)
                self._pos += 1
            parts.append(char)
        self._pos += 1
        return "".join(parts)

    def _read_expanded_text(self, closer: str) -> str:
        """Read text where only substitutions and backslashes are special."""
        text = self._text
        parts: list[str] = []
        while self._pos < len(text):
            char = text[self._pos]
            if char == closer:
                self._pos += 1
                return "".join(parts)
            if char == "\\":
                escaped = text[self._pos + 1 : self._pos + 2]
                self._pos += 2
                if escaped != "\n":
                    parts.append(escaped if escaped in '$`"\\' else char + escaped)
            elif not self._read_substitution():
                parts.append(char)
                self._pos += 1
        if closer:
            raise ValueError(f"missing {closer}")
        return "".join(parts)

    def _read_substitution(self) -> bool:
        """Read a command substitution at the cursor, if there is one."""
        if self._text.startswith("$(", self._pos):
            self._pos += 2
            self.read_commands(")")
            return True
        if self._text[self._pos] != "`":
            return False
        body = re.compile(r"`((?:[^`\\]|\\.)*)`", re.DOTALL).match(
            self._text, self._pos
        )
        if body is None:
            raise ValueError("missing `")
        self._pos = body.end()
        self._nested_reader(re.sub(r"\\([`$\\])", r"\1", body.group(1))).read_commands()
        return True

    def _nested_reader(self, text: str) -> _ShellReader:
        """Return a reader for *text* that adds to this reader's results."""
        nested = _ShellReader(text)
        nested.commands = self.commands
        nested.stdin_texts = self.stdin_texts
        return nested


def _split_words(text: str) -> list[str]:
    """Split *text* into words, ignoring quotes when they do not balance."""
    try:
        return shlex.split(text, posix=True)
    except ValueError:
        return text.split()


def _read_shell(command: str) -> tuple[list[list[str]], list[str]]:
    """Return the simple commands in *command* and any stdin text it inlines.

    Text that does not parse is split on every separator, quoted or not, so
    one malformed piece cannot hide a denial.
    """
    reader = _ShellReader(command)
    try:
        reader.read_commands()
    except (RecursionError, ValueError):
        segments = _UNPARSED_SEPARATOR_RE.split(command)
        return [_split_words(segment) for segment in segments], []
    return reader.commands, reader.stdin_texts


def _strip_env_assignments(tokens: list[str]) -> list[str]:
    """Drop leading ``VAR=value`` assignments from a token list."""
    index = 0
    while index < len(tokens):
        token = tokens[index]
        name, separator, _ = token.partition("=")
        if separator and name.isidentifier():
            index += 1
            continue
        break
    return tokens[index:]


def _split_options(
    argv: list[str], value_letters: str, value_names: frozenset[str]
) -> tuple[dict[str, str], list[str]]:
    """Split a wrapper's arguments into its own options and the rest."""
    options: dict[str, str] = {}
    index = 0
    while index < len(argv) and argv[index].startswith("-"):
        token = argv[index]
        index += 1
        if token == "--":
            break
        if token.startswith("--"):
            name, has_value, value = token[2:].partition("=")
            takes_next = not has_value and name in value_names
        else:
            # A short cluster such as ``-vk5``: a letter that takes a value
            # uses the rest of the cluster, or else the next argument.
            name = value = ""
            takes_next = False
            for offset, name in enumerate(token[1:], start=2):
                if name in value_letters:
                    value = token[offset:]
                    takes_next = not value
                    break
                options[name] = ""
        if takes_next and index < len(argv):
            value = argv[index]
            index += 1
        options[name] = value
    return options, argv[index:]


def _peel_wrappers(tokens: list[str]) -> list[str]:
    """Return the command *tokens* finally runs, without known wrappers."""
    argv = _strip_env_assignments(tokens)
    while argv and os.path.basename(argv[0]) in _WRAPPERS:
        wrapper = os.path.basename(argv[0])
        value_letters, value_names, positionals = _WRAPPERS[wrapper]
        options, rest = _split_options(argv[1:], value_letters, value_names)
        if wrapper == "command" and ("v" in options or "V" in options):
            return []  # Only looks the command up.
        if wrapper == "env":
            split = options.get("S") or options.get("split-string")
            if split:
                # ``env -S`` re-reads the string as its own arguments.
                argv = [wrapper, *_split_words(split), *rest]
                continue
        argv = _strip_env_assignments(rest[positionals:])
    return argv


def _nested_shell_string(argv: list[str]) -> str | None:
    """Return the shell string *argv* runs (``sh -c``, ``eval``), if any."""
    if argv[0] == "eval":
        return " ".join(argv[1:])
    if os.path.basename(argv[0]) not in _SHELLS:
        return None
    runs_string = False
    index = 1
    while index < len(argv) and argv[index].startswith(("-", "+")):
        option = argv[index]
        index += 1
        if option in ("-", "--"):
            break
        if option.startswith("--"):
            index += option in _SHELL_LONG_VALUE_OPTIONS
            continue
        # ``-o name`` and ``-O name`` take the next argument in any cluster.
        index += option.count("o") + option.count("O")
        runs_string = runs_string or (option[0] == "-" and "c" in option)
    return argv[index] if runs_string and index < len(argv) else None


def _match_denied_argv(argv: list[str]) -> str | None:
    """Return a describe-what-was-blocked string, or ``None`` if allowed."""
    if os.path.basename(argv[0]) != "sase":
        return None
    if len(argv) < 2:
        return None
    sub = argv[1]
    rest = argv[2:]
    for denied_sub, denied_rest in ROOT_ONLY_ARGV_RULES:
        if sub != denied_sub:
            continue
        if denied_rest is None:
            return f"sase {sub}"
        if rest and rest[0] in denied_rest:
            return f"sase {sub} {rest[0]}"
        return None
    return None


def _denied_bash_command(command: object, nesting: int = 0) -> str | None:
    """Return a blocked-command description, or ``None`` when allowed."""
    if not isinstance(command, str) or nesting > _MAX_SHELL_NESTING:
        return None
    commands, stdin_texts = _read_shell(command)
    scripts: list[str] = []
    starts_shell = False
    for tokens in commands:
        argv = _peel_wrappers(tokens)
        if not argv:
            continue
        blocked = _match_denied_argv(argv)
        if blocked is not None:
            return blocked
        starts_shell = starts_shell or os.path.basename(argv[0]) in _SHELLS
        script = _nested_shell_string(argv)
        if script is not None:
            scripts.append(script)
    if starts_shell:
        # Heredoc text is data, unless a shell here could be reading it.
        scripts.extend(stdin_texts)
    for script in scripts:
        blocked = _denied_bash_command(script, nesting + 1)
        if blocked is not None:
            return blocked
    return None


def _denied_skill_name(tool_input: object) -> str | None:
    """Return a blocked-skill description, or ``None`` when allowed."""
    if not isinstance(tool_input, dict):
        return None
    skill = tool_input.get("skill")
    if not isinstance(skill, str):
        return None
    if skill.strip() in ROOT_ONLY_SKILLS:
        return f"Skill '{skill.strip()}'"
    return None


def _deny(reason: str) -> int:
    """Print the hook deny block and return the process exit code."""
    payload = {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": (
                f"{GUARD_DENY_REASON_PREFIX} {reason}; "
                "return your result to the parent instead"
            ),
        }
    }
    sys.stdout.write(json.dumps(payload))
    return 0


def main() -> int:
    """Read the PreToolUse payload on stdin and allow or deny it."""
    try:
        raw = sys.stdin.read()
    except OSError:
        return 0
    try:
        payload = json.loads(raw)
    except ValueError:
        return 0
    if not isinstance(payload, dict):
        return 0
    agent_id = payload.get("agent_id")
    if not isinstance(agent_id, str) or not agent_id.strip():
        return 0
    tool_name = payload.get("tool_name")
    if tool_name == "Bash":
        tool_input = payload.get("tool_input")
        command = tool_input.get("command") if isinstance(tool_input, dict) else None
        blocked = _denied_bash_command(command)
        if blocked is not None:
            return _deny(
                f"blocked '{blocked}' - only the root SASE agent runs "
                "turn-ending operations"
            )
        return 0
    if tool_name == "Skill":
        blocked = _denied_skill_name(payload.get("tool_input"))
        if blocked is not None:
            return _deny(
                f"blocked {blocked} - only the root SASE agent runs root-only skills"
            )
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
