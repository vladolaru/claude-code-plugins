"""The shell read detector: which files a shell command reads.

Host-neutral and pure: every function takes a command string (and, for
the read detector, the repository root, the directory the shell started
in and the call's captured output) and touches nothing but the disk,
where a `cd` target is checked to be a directory. No transcript format
is known here; a session source turns its own records into these
arguments. Imports nothing from the review readers, so any of them can
import it.

Entry points:

- `_bash_read_paths(command, repo_root, start_cwd, output)`: every path
  a successful call certainly read. Its docstring is the rule.
- `_certified_bash_reads(command, repo_root, start_cwd, output)`: the
  same reads, each with the line range it covers; and
  `_bash_read_line_ranges(reads)`, which groups them per file for patch
  coverage, so a caller that needs both the paths and the ranges walks
  the command once.
- `_sole_simple_command(command)`: the tokens of the one simple command
  a call runs, or None; the poll-outcome recogniser uses it.
- `_UNRESOLVED_PATH` and `_literal_path_tokens`: what counts as a
  literal path operand.

`start_cwd`/`cwd` is repository-relative: "" is the root, a relative
path a directory under it, None unknown. `output` is the call's
captured output or None; it is only checked for a reader's diagnostic,
never kept or returned.
"""

from __future__ import annotations

import os
import re
import shlex
from pathlib import Path
from typing import Iterable


_UNRESOLVED_PATH = re.compile(r"[$`*?\[\]{}]")


def _literal_path_tokens(tokens: Iterable[str]) -> list[str]:
    paths = list(tokens)
    if not paths or any(
        not token or token.isdigit() or _UNRESOLVED_PATH.search(token)
        for token in paths
    ):
        return []
    return paths


def _file_operands(tokens: list[str], command_name: str) -> list[str]:
    """Parse operands for a narrow allowlist of simple file-reading tools."""
    no_value_options = {
        "cat": {
            "-A",
            "-b",
            "-e",
            "-E",
            "-n",
            "-s",
            "-t",
            "-T",
            "-u",
            "-v",
            "--number",
            "--number-nonblank",
            "--show-all",
            "--show-ends",
            "--show-nonprinting",
            "--show-tabs",
            "--squeeze-blank",
        },
        "head": {"-q", "-v", "-z", "--quiet", "--silent", "--verbose", "--zero-terminated"},
        "tail": {
            "-f",
            "-F",
            "-q",
            "-v",
            "-z",
            "--follow",
            "--quiet",
            "--silent",
            "--verbose",
            "--zero-terminated",
        },
        "wc": {
            "-c",
            "-l",
            "-L",
            "-m",
            "-w",
            "--bytes",
            "--chars",
            "--lines",
            "--max-line-length",
            "--words",
        },
    }
    value_options = {
        "head": {"-c", "-n", "--bytes", "--lines"},
        "tail": {
            "-c",
            "-n",
            "-s",
            "--bytes",
            "--lines",
            "--max-unchanged-stats",
            "--pid",
            "--sleep-interval",
        },
    }

    operands: list[str] = []
    options_done = False
    index = 1
    while index < len(tokens):
        token = tokens[index]
        if options_done:
            operands.append(token)
            index += 1
            continue
        if token == "--":
            options_done = True
            index += 1
            continue
        if token in no_value_options[command_name]:
            index += 1
            continue
        if token in value_options.get(command_name, set()):
            if index + 1 >= len(tokens):
                return []
            index += 2
            continue
        if command_name in {"head", "tail"} and (
            re.fullmatch(r"-\d+", token)
            or re.fullmatch(r"-[cn]\d+", token)
            or re.fullmatch(r"--(?:bytes|lines)=.+", token)
            or (
                command_name == "tail"
                and re.fullmatch(
                    r"--(?:max-unchanged-stats|pid|sleep-interval)=.+", token
                )
            )
        ):
            index += 1
            continue
        if command_name == "wc" and token.startswith("--files0-from"):
            return []
        if token.startswith("-"):
            return []
        options_done = True
        operands.append(token)
        index += 1
    return _literal_path_tokens(operands)


# Simple commands whose operands are read, beyond the original allowlist,
# because they are the read idioms the harness itself hands agents ("read
# files with cat, head, or sed -n, search with grep") — run 4's reconciliator
# read every source file through `sed -n` and `grep -n` inside `cd <repo>
# && …` compounds and measured zero repository reads.
_SED_VALUE_OPTIONS = {"-e", "-f", "-l", "--expression", "--file", "--line-length"}
_SED_WRITE_OPTIONS = {"-i", "--in-place"}
_GREP_COMMANDS = {"grep", "egrep", "fgrep"}
_GREP_VALUE_OPTIONS = {
    "-e", "-f", "-A", "-B", "-C", "-m", "-d", "-D",
    "--regexp", "--file", "--after-context", "--before-context", "--context",
    "--max-count", "--include", "--exclude", "--exclude-dir", "--color",
    "--colour", "--directories", "--devices", "--label",
}
# ripgrep is recursive by default and has no recursion flag: its `-r` is
# `--replace REPLACEMENT`, so it must not be read as grep's `-r`.
_RG_VALUE_OPTIONS = {
    "-e", "-f", "-A", "-B", "-C", "-m", "-d", "-E", "-g", "-j", "-M", "-r",
    "-t", "-T",
    "--regexp", "--file", "--after-context", "--before-context", "--context",
    "--max-count", "--max-depth", "--encoding", "--glob", "--iglob",
    "--threads", "--max-columns", "--replace", "--type", "--type-not",
    "--type-add", "--color", "--colour", "--pre", "--pre-glob", "--sort",
    "--sortr", "--ignore-file", "--max-filesize", "--path-separator",
    "--context-separator", "--engine",
}
_GREP_RECURSIVE_OPTIONS = {"-r", "-R", "--recursive", "--dereference-recursive"}
_NL_VALUE_OPTIONS = {
    "-b", "-d", "-f", "-h", "-i", "-l", "-n", "-s", "-v", "-w",
    "--body-numbering", "--section-delimiter", "--footer-numbering",
    "--header-numbering", "--line-increment", "--join-blank-lines",
    "--number-format", "--number-separator", "--starting-line-number",
    "--number-width",
}
_REDIRECT_OPERATORS = {"<", ">", ">>", "<<", "<<-", "<<<", ">&", "<&", "&>", "&>>", ">|"}
_HEREDOC_OPERATORS = {"<<", "<<-"}
_AND_OR_OPERATORS = {"&&", "||"}
_LIST_TERMINATORS = {";", "&"}
# Options that carry the pattern/script themselves, so every operand after
# them is a file (`grep -f patterns.txt target.php`, `sed -e p foo.php`).
_PATTERN_SUPPLYING_OPTIONS = {"-e", "-f", "--regexp", "--expression", "--file"}


def _pattern_then_files(
    tokens: list[str], value_options: set[str], pattern_given: bool = False,
) -> list[str]:
    """Operands of a pattern-taking reader: options first, the pattern once,
    then files. `-e PATTERN` supplies the pattern, so every operand is a file."""
    operands: list[str] = []
    options_done = False
    index = 1
    while index < len(tokens):
        token = tokens[index]
        if options_done:
            # `--` ends the options, not the pattern: `grep -- pat file`
            # still names its pattern first.
            if pattern_given:
                operands.append(token)
            pattern_given = True
            index += 1
            continue
        if token == "--":
            options_done = True
            index += 1
            continue
        if token.startswith("--") and "=" in token:
            if token.split("=", 1)[0] in _PATTERN_SUPPLYING_OPTIONS:
                pattern_given = True
            index += 1
            continue
        if token in value_options:
            if token in _PATTERN_SUPPLYING_OPTIONS:
                pattern_given = True
            index += 2
            continue
        if token.startswith("-") and len(token) > 1:
            # A clustered short option ending in a value-taking flag, such as
            # `-A3` or `-ne`, carries its value inline; `-e` inside a
            # cluster (`-ne`) marks the pattern as given.
            if token[1] != "-" and any(f"-{ch}" in value_options for ch in token[1:]):
                for ch in token[1:]:
                    if f"-{ch}" in value_options:
                        if f"-{ch}" in _PATTERN_SUPPLYING_OPTIONS:
                            pattern_given = True
                        if token.endswith(ch):
                            index += 1  # value is the next token
                        break
            index += 1
            continue
        if not pattern_given:
            pattern_given = True
            index += 1
            continue
        operands.append(token)
        index += 1
    return operands


def _simple_command_read_paths(tokens: list[str]) -> list[str]:
    """Paths one simple command (no operators) reads, or []."""
    if not tokens or _UNRESOLVED_PATH.search(tokens[0]):
        return []
    command_name = tokens[0]
    if command_name == "sed":
        if any(
            token in _SED_WRITE_OPTIONS or token.startswith("-i")
            for token in tokens[1:]
        ):
            return []
        return _literal_path_tokens(_pattern_then_files(tokens, _SED_VALUE_OPTIONS))
    if command_name == "rg":
        # Recursive by default; a directory operand is dropped where the
        # path is normalised, since a directory is never a file read.
        return _literal_path_tokens(_pattern_then_files(tokens, _RG_VALUE_OPTIONS))
    if command_name in _GREP_COMMANDS:
        # `-r` may sit inside a cluster (`-rn`); a recursive search names
        # directories, which are not file reads.
        if any(
            token in _GREP_RECURSIVE_OPTIONS
            or (token.startswith("-") and not token.startswith("--") and set("rR") & set(token[1:]))
            for token in tokens[1:]
        ):
            return []
        return _literal_path_tokens(_pattern_then_files(tokens, _GREP_VALUE_OPTIONS))
    if command_name == "nl":
        # No pattern: every operand after the options is a file.
        return _literal_path_tokens(_pattern_then_files(tokens, _NL_VALUE_OPTIONS, pattern_given=True))
    return _simple_bash_read_paths(tokens)


# A word that unquotes to something operator-shaped (`'&&'`, `";"`) is an
# argument, not a separator; it is replaced by a token that is never a
# path (`$` fails the literal-path check) and never a command name.
_QUOTED_OPERATOR = "$quoted-operator"
_OPERATOR_CHARS = frozenset(";&|<>")


def _quoted_words(text: str) -> list[str] | None:
    """The text's words with their quotes kept, operators as their own
    words; None when a quote is left open."""
    try:
        lexer = shlex.shlex(text, posix=False, punctuation_chars=";&|<>")
        lexer.whitespace_split = True
        lexer.commenters = "#"
        return list(lexer)
    except ValueError:
        return None


def _quote_aware_tokens(raw_tokens: list[str]) -> list[str] | None:
    """The tokens of one lexed line with operators told apart from quoted
    text.

    Lexed with quotes kept, so an unquoted `&&` and a quoted `'&&'` are
    different words; each word is then unquoted on its own. None when a
    word does not unquote to one word.
    """
    tokens: list[str] = []
    for token in raw_tokens:
        if token and set(token) <= _OPERATOR_CHARS:
            tokens.append(token)
            continue
        try:
            words = shlex.split(token, posix=True)
        except ValueError:
            return None
        if len(words) != 1:
            return None
        word = words[0]
        tokens.append(_QUOTED_OPERATOR if word and set(word) <= _OPERATOR_CHARS else word)
    return tokens


def _and_or_lists(command: str) -> list[tuple[list[list[str]], list[str], bool]]:
    """The command's and-or lists in order, as the shell would run them.

    Each list is `(commands, operators, backgrounded)`: its simple commands
    (token lists), the `&&`/`||` operator before each command after the
    first, and whether `&` sent it to the background. Lines, `;` and `&`
    end a list; a line ending in `&&` or `||` continues on the next one. A
    heredoc body is opaque up to its own terminator word, and a quoted
    word spans lines until its closing quote — a quote the command never
    closes leaves everything from it on unknown, and nothing there counts.
    """
    lists: list[tuple[list[list[str]], list[str], bool]] = []
    commands: list[list[str]] = []
    operators: list[str] = []
    simple: list[str] = []
    terminator: str | None = None
    open_quote = ""  # the lines an unclosed quote has joined so far

    def close(backgrounded: bool) -> None:
        nonlocal commands, operators, simple
        commands.append(simple)
        if any(commands):
            lists.append((commands, operators, backgrounded))
        commands, operators, simple = [], [], []

    for line in command.replace("\r", "\n").split("\n"):
        if terminator is not None:
            # A body line naming a reader is text, not a command.
            if line.strip() == terminator:
                terminator = None
            continue
        if open_quote:
            line = open_quote + "\n" + line
        words = _quoted_words(line)
        if words is None:
            open_quote = line
            continue
        open_quote = ""
        tokens = _quote_aware_tokens(words)
        if tokens is None:
            continue
        for index, token in enumerate(tokens):
            if token in _HEREDOC_OPERATORS and index + 1 < len(tokens):
                terminator = tokens[index + 1].lstrip("-")
                break
        for token in tokens:
            if token in _AND_OR_OPERATORS:
                commands.append(simple)
                operators.append(token)
                simple = []
            elif token in _LIST_TERMINATORS:
                close(token == "&")
            else:
                simple.append(token)
        # A line ending in `&&`/`||` continues its list on the next line.
        if not (tokens and tokens[-1] in _AND_OR_OPERATORS):
            close(False)
    close(False)
    return lists


def _pipeline_reader(simple: list[str]) -> tuple[list[str], list[str], bool]:
    """The reading stage of one simple command, its `<` input, and whether
    it is piped into a further stage.

    The reader is the first pipeline stage; a redirect ends the operands and
    a bare fd number before it (`2>&1`) is not one. An input redirect's
    target (`sed -n 1p < foo.php`) is read. A piped reader's exit status
    is masked by the last stage's (no pipefail), so the caller treats it as
    uncertain, except for the short pipe `_short_pipe_read` certifies when
    it is the call's only command: the status is masked, but the reader's
    diagnostic would then begin the call's output.
    """
    cut = len(simple)
    redirected_input: list[str] = []
    piped = False
    for index, token in enumerate(simple):
        if token.startswith("|") or token in _REDIRECT_OPERATORS:
            if cut == len(simple):
                cut = index
                if cut and simple[cut - 1].isdigit():
                    cut -= 1
            if token == "<" and index + 1 < len(simple):
                redirected_input = _literal_path_tokens([simple[index + 1]])
            if token.startswith("|"):
                piped = True
                break
    return simple[:cut], redirected_input, piped


_SED_LINE_RANGE = re.compile(r"([1-9]\d*)(?:,([1-9]\d*|\$))?p")
_LINE_COUNT = re.compile(r"[1-9]\d*")
# How every diagnostic `cat` or `nl` prints begins, whatever the message or
# locale: the program name, a colon, a space. Matched only at the start of
# a lone pipe's output (`_short_pipe_read`), where nothing can come before
# it.
_READER_DIAGNOSTIC = re.compile(r"(cat|nl): ")
_SHORT_PIPE_READERS = frozenset({"cat", "nl"})
# Characters that keep a raw command string from being a lone short pipe,
# checked before any parsing because the tokenizer drops or hides some of
# what they do. A file whose name holds one goes uncounted through a pipe.
_LONE_PIPE_EXCLUDED_CHARS = frozenset(
    ";&"      # a second command, or a backgrounded one
    "`(){}"   # a substitution, subshell or group, which can print or run more
    "<>"      # a redirect, which can hide the diagnostic or read another file
    "#\\"     # a comment or line continuation the tokenizer hides
)


def _lone_pipe_text(command: str) -> bool:
    """Whether the raw command string can be one lone short pipe and
    nothing else: a single line with exactly one `|`, none of
    `_LONE_PIPE_EXCLUDED_CHARS`, and no `$` before the `|`, where a
    parameter expansion or `$(...)` in the reader could print. A `$` after
    it is left to the range parser (`sed -n '10,$p'`)."""
    text = command.strip()
    if "\n" in text or "\r" in text or text.count("|") != 1:
        return False
    if any(char in _LONE_PIPE_EXCLUDED_CHARS for char in text):
        return False
    return "$" not in text.split("|", 1)[0]


def _line_range(tokens: list[str]) -> tuple[int, int | None] | None:
    """The 1-based inclusive lines a range command prints, or None.

    `tokens` are the command without its file operand, and only these exact
    forms are recognised: `sed -n 'Ap'`, `sed -n 'A,Bp'`, `sed -n 'A,$p'`,
    `head -n N`, `head -N` and `tail -n +A`. An end of None runs to the
    end of the file; `sed -n 'A,Bp'` with B before A prints line A alone.
    """
    if len(tokens) == 3 and tokens[:2] == ["sed", "-n"]:
        match = _SED_LINE_RANGE.fullmatch(tokens[2])
        if match is None:
            return None
        start, end = int(match.group(1)), match.group(2)
        if end is None:
            return start, start
        return (start, None) if end == "$" else (start, max(start, int(end)))
    if len(tokens) == 3 and tokens[:2] == ["head", "-n"] and _LINE_COUNT.fullmatch(tokens[2]):
        return 1, int(tokens[2])
    if len(tokens) == 2 and tokens[0] == "head" and tokens[1].startswith("-") and _LINE_COUNT.fullmatch(tokens[1][1:]):
        return 1, int(tokens[1][1:])
    if len(tokens) == 3 and tokens[:2] == ["tail", "-n"] and tokens[2].startswith("+") and _LINE_COUNT.fullmatch(tokens[2][1:]):
        return int(tokens[2][1:]), None
    return None


def _short_pipe_read(
    command: str,
    lists: list[tuple[list[list[str]], list[str], bool]],
    output: str | None,
) -> tuple[str, tuple[int, int | None]] | None:
    """The one file a call's short piped read reads and the line range its
    second stage keeps, or None when the call is not one.

    `command` is the call's raw command string and `lists` its
    `_and_or_lists` parse. A pipeline reports its last stage's exit status,
    so a reader that could not open its file is hidden by it:
    `nl -ba missing | sed -n 1,25p` exits 0. What the failed reader cannot
    hide is its diagnostic, and the call's output shows it only when
    nothing else shares that output. So the pipe must be the call's only
    command, nothing before or after it. Another command could print
    before the diagnostic (`printf x; nl ...` prints `xnl: ...`) or print
    so much that the harness keeps only a preview and the diagnostic,
    written last, falls outside it (`seq 200000; cat missing | head -5`).

    What makes "only command" certain is the raw-string gate
    (`_lone_pipe_text`), checked before the parse and independent of the
    tokenizer, which drops a line it cannot parse, ends a word at a `#`,
    and skips a reader option's value unchecked (`nl -s "$(seq 3)" ...`
    prints ahead of the diagnostic). Only a string that passes it reaches
    the parse checks: one foreground list holding one pipeline.

    With one reader of one file, a reader that failed prints only its
    one-line diagnostic, and that line then begins the output; a reader
    that succeeded prints the file's shown lines, which an open-ended range
    (`tail -n +1`, `sed -n '1,$p'`) can make long. The pipe is a read when
    the output is available and, after leading whitespace, does not begin
    with `cat: ` or `nl: ` (`_READER_DIAGNOSTIC`), whatever the message or
    locale. The accepted costs, the safe direction for a measure that is a
    lower bound: a file whose first shown line itself begins that way, or
    whose name holds a character the gate excludes, goes uncounted through
    a pipe, and a short pipe that shares its call stays uncertified, since
    neither host records each command's own output.

    The shape is exactly two stages joined by one `|`: `cat` or `nl`, with
    the options the detector accepts for them and one literal file
    operand, then one `_line_range` form. Any redirect, `|&` or further
    stage could hide or swallow the diagnostic, so it leaves the pipe
    uncertified. So does `cat -s`: it squeezes runs of blank lines, so the
    lines the stage keeps are no longer the file's lines of those
    numbers. The output is only checked, never kept.
    """
    if output is None or _READER_DIAGNOSTIC.match(output.lstrip()):
        return None
    if not _lone_pipe_text(command) or len(lists) != 1:
        return None
    commands, _, backgrounded = lists[0]
    if backgrounded or len(commands) != 1:
        return None
    simple = commands[0]
    operators = [token for token in simple if token and set(token) <= _OPERATOR_CHARS]
    if operators != ["|"]:
        return None
    pipe = simple.index("|")
    reader, stage = simple[:pipe], simple[pipe + 1:]
    if not reader or reader[0] not in _SHORT_PIPE_READERS:
        return None
    if reader[0] == "cat" and ("-s" in reader or "--squeeze-blank" in reader):
        return None
    operands = _simple_command_read_paths(reader)
    line_range = _line_range(stage)
    if len(operands) != 1 or line_range is None:
        return None
    return operands[0], line_range


def _may_end_shell_successfully(simple: list[str]) -> bool:
    """Whether one simple command can end the shell with status 0 before
    anything after it runs: `exec`, or an `exit`/`return` whose status is
    absent (the last command's) or a literal zero. `exit 1` ends the shell
    too, but a call that did so did not succeed, and the caller only asks
    about calls that did."""
    if not simple:
        return False
    if simple[0] == "exec":
        return True
    if simple[0] in ("exit", "return"):
        status = simple[1] if len(simple) > 1 else "0"
        return not (status.isdigit() and int(status) != 0)
    return False


def _sole_simple_command(command: object) -> list[str] | None:
    """The tokens of the one simple command a Bash call runs, or None.

    Only such a command has an exit status that is unambiguously its own
    program's. In anything longer the status may come from a later list, a
    failed `&&` member, or — in the harness's zsh — an expansion error that
    aborted the whole line, all of which were observed in the field runs.
    A redirection is dropped (it cannot change the status); a pipe ends the
    recognition, since a pipeline reports its LAST stage's status.
    """
    if not isinstance(command, str):
        return None
    lists = _and_or_lists(command)
    if len(lists) != 1:
        return None
    commands, operators, backgrounded = lists[0]
    if backgrounded or operators or len(commands) != 1:
        return None
    tokens, _, piped = _pipeline_reader(commands[0])
    return None if piped or not tokens else tokens


def _bash_read_paths(
    command: object,
    repo_root: Path,
    start_cwd: str | None = "",
    output: str | None = None,
) -> list[str]:
    """Every repository-relative or absolute path a Bash command reads.

    Relative operands resolve against `start_cwd`, the directory the shell
    was in when the call was issued, until the command's own `cd` moves it.
    `output` is the call's captured output, or None when it is not
    available; it is only checked for a short pipe's reader diagnostic,
    never kept or returned.

    Compounds are walked as the shell would run them: lines and `;`, `&&`,
    `||`, `&` separate simple commands; the first segment of a pipeline is
    the reader, but a piped reader is not counted, because a pipeline's
    exit status is its last stage's and a reader that failed before
    opening its file (`sed -n '[' a.php | head` exits 0) is masked; a
    redirection ends the operand list (an output target is
    written, an input target `< file` is read); `cd <dir>` moves the working
    directory for the relative operands that follow it, and a `cd` to an
    unresolvable directory (a variable, `~`, `-`) or to one that is not a
    directory under `repo_root` (the shell would have stayed put, and a
    fabricated location would count reads that never happened) leaves them
    uncounted until the next literal `cd`. A heredoc body is opaque up to its own
    terminator word; a `<<<` here-string has no body. Every operand still has to
    be a literal path.

    The one piped read that counts is the short pipe `_short_pipe_read`
    recognises: `cat` or `nl` on one file into one line-range stage, run as
    the call's only command. Its reader's exit status is masked, but the
    call's output is then the pipe's alone, so an available output that
    does not begin with the reader's diagnostic certifies it like a single
    command. A short pipe that shares its call with any other command is
    not counted.

    The caller counts reads only from calls that succeeded, and a success
    certifies exactly one thing: the last foreground and-or list ended in
    success, so every `&&`-joined command in it ran and succeeded — unless
    an `exit`, `exec` or `return` in an earlier list may have ended the
    shell before it, when the success is that command's and certifies
    nothing. A read is counted only there. Everywhere else — an earlier list, a
    backgrounded one, or any list with `||` — a reader may not have run,
    or ran and failed before opening its file (`sed -n '[' a.php; true`
    exits 0), so nothing is counted. The first command of an earlier
    foreground list is still known to have run, which is enough for a `cd`
    there to move the detector (its own success is checked against the
    disk); a `cd` after it leaves the working directory unknown, and a
    backgrounded list is a subshell whose `cd` moves nothing. Not exhaustive by
    construction: a read through any other tool is invisible, which is why
    the measurement is reported as "no read observed", never "read nothing".
    """
    return [operand for operand, _ in _certified_bash_reads(command, repo_root, start_cwd, output)]


def _bash_read_line_ranges(
    reads: list[tuple[str, tuple[int, int | None] | None]],
) -> dict[str, list[tuple[int, int | None]] | None]:
    """The lines of each file a Bash command reads, for patch coverage,
    from the command's `_certified_bash_reads`, so a caller that also
    needs the read paths walks the command once.

    The keys are the operands `_bash_read_paths` returns for the same
    command, and only those: certification is its rule, unchanged. A
    value is a list of 1-based inclusive `(start, end)` ranges (an `end`
    of None runs to the end of the file), or None when the whole file was
    read. A read covers a range only when its command names one of the
    `_line_range` forms (`sed -n 'Ap'`, `sed -n 'A,Bp'`, `sed -n 'A,$p'`,
    `head -n N`, `head -N`, `tail -n +A`) on exactly one file operand, or
    on the one file a `cat` or `nl` feeds through a short pipe (`nl -ba`
    numbers lines, it drops none; `cat -s` squeezes blank lines, so there
    the range is a lower bound). Anything else is the whole file:
    a certified read with no range, several operands, several `-e`
    expressions, an input redirect, or a script not fully recognised. The
    same file read several times gathers every range, and one whole read
    of it makes the value None.
    """
    ranges: dict[str, list[tuple[int, int | None]] | None] = {}
    for operand, line_range in reads:
        if line_range is None:
            ranges[operand] = None
        elif operand not in ranges:
            ranges[operand] = [line_range]
        elif ranges[operand] is not None:
            ranges[operand].append(line_range)
    return ranges


def _certified_bash_reads(
    command: object,
    repo_root: Path,
    start_cwd: str | None,
    output: str | None,
) -> list[tuple[str, tuple[int, int | None] | None]]:
    """The walk `_bash_read_paths` documents: each certified read's operand
    with the line range it covers, None for the whole file (the forms are
    `_bash_read_line_ranges`'s)."""
    if not isinstance(command, str) or not command.strip() or "\x00" in command:
        return []
    reads: list[tuple[str, tuple[int, int | None] | None]] = []
    # Where the shell was when the call was issued: "" is the repository
    # root, a relative path is a directory under it, None is unknown. The
    # caller seeds it from the entry's own `cwd` field, because subagents
    # inherit the orchestrator's live directory and a Bash tool's cwd
    # persists between calls; starting every command at the root joined
    # relative reads to a directory the shell was not in.
    cwd: str | None = start_cwd
    lists = _and_or_lists(command)
    # An `exit`, `exec` or `return` may have ended the shell with status 0
    # before anything after it ran (`test -f x || exit 0; cat y`, or
    # `true && exit 0 && cat y`, exit 0 with y unread), so nothing after
    # one is certified, in the same list or a later one.
    may_have_exited = False
    for position, (commands, operators, backgrounded) in enumerate(lists):
        # `&` runs the list in a subshell: its `cd` moves nothing in the
        # foreground and its `exit` ends nothing here, so the list is
        # opaque (`cd src & cat a.py` reads a.py from where the shell
        # started, unmoved by the backgrounded `cd`).
        if backgrounded:
            continue
        every_command_ran = position == len(lists) - 1 and "||" not in operators
        for index, simple in enumerate(commands):
            ran = index == 0 or every_command_ran
            if may_have_exited:
                continue
            if _may_end_shell_successfully(simple):
                may_have_exited = True
                continue
            reader, redirected_input, piped = _pipeline_reader(simple)
            # A pipeline runs its stages in subshells: a piped `cd` moves
            # nothing, and a piped reader's success is unknown unless the
            # pipe is the call's only command and its output shows it
            # (`_short_pipe_read`).
            if piped:
                short_pipe = _short_pipe_read(command, lists, output)
                if short_pipe is not None:
                    operand, line_range = short_pipe
                    reads.extend((joined, line_range) for joined in _cwd_operands([operand], cwd))
                continue
            simple = reader
            if not simple:
                continue
            if simple[0] == "cd":
                target = simple[1] if len(simple) > 1 else None
                if (
                    not ran or target is None or target == "-"
                    or _UNRESOLVED_PATH.search(target) or target.startswith("~")
                ):
                    cwd = None
                    continue
                if os.path.isabs(target):
                    moved = target
                elif cwd is None:
                    continue
                else:
                    moved = os.path.normpath(os.path.join(cwd, target)) if cwd else target
                # A `cd` to something that is not a directory fails and the
                # shell stays where it was; rather than guess which, the
                # location is unknown until the next `cd` that resolves.
                on_disk = moved if os.path.isabs(moved) else os.path.join(str(repo_root), moved)
                cwd = moved if os.path.isdir(on_disk) else None
                continue
            # Ran is not succeeded: only the certified list counts reads.
            if not every_command_ran:
                continue
            operands = _simple_command_read_paths(simple)
            line_range = (
                _line_range(simple[:-1])
                if len(operands) == 1 and not redirected_input and simple[-1] == operands[0]
                else None
            )
            reads.extend(
                (operand, line_range)
                for operand in _cwd_operands(operands + redirected_input, cwd)
            )
    return reads


def _cwd_operands(operands: list[str], cwd: str | None) -> list[str]:
    """The operands as `_bash_read_paths` returns them: absolute and `~`
    ones unchanged, a relative one joined to the shell's repo-relative
    `cwd`, and none of the relative ones when that directory is unknown."""
    joined: list[str] = []
    for operand in operands:
        if os.path.isabs(operand) or operand.startswith("~"):
            joined.append(operand)
        elif cwd is not None:
            joined.append(os.path.join(cwd, operand) if cwd else operand)
    return joined


def _simple_bash_read_paths(tokens: list[str]) -> list[str]:
    """Paths the simple commands the detector knew first read: `git diff --`,
    `git show <rev>:<path>`, and the cat/head/tail/wc family."""
    if not tokens:
        return []

    if len(tokens) >= 2 and tokens[:2] == ["git", "diff"]:
        if "--" not in tokens:
            return []
        separator = tokens.index("--")
        return _literal_path_tokens(tokens[separator + 1 :])

    if len(tokens) >= 3 and tokens[:2] == ["git", "show"]:
        for token in tokens[2:]:
            if token.startswith("-") or ":" not in token:
                continue
            _, path = token.split(":", 1)
            return _literal_path_tokens([path])
        return []

    command_name = tokens[0]
    if command_name in {"cat", "head", "tail", "wc"}:
        return _file_operands(tokens, command_name)
    return []
