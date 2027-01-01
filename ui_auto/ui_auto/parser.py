"""
Parses the tiny DSL into Action objects. Grammar (informal):

    line       := clause ("and" clause)*
    clause     :=
        "click" "win"
      | "click" "enter"
      | "click" ["on"] "text" STRING
      | "click" ["on"] "image" STRING
      | "move" ["to"] NUMBER NUMBER
      | "scroll" ("up"|"down") [NUMBER]
      | "type" STRING
      | "wait" DURATION
      | "wait" "until" ("image"|"text") STRING "visible" ["timeout" DURATION]
      | "at" KEY "exit"
      | "tag" NAME
      | "goto" NAME
      | "if" ["not"] COND "goto" NAME
      | "on" "error" "goto" NAME
      | "on" "error" "continue"
      | "on" "error" "stop"
      | "open" "app" NAME
      | "close" "app" NAME
      | "focus" "app" NAME
      | "list" "apps"
      | "press" KEY
      | "print"
      | "screenshot" STRING
      | "copy" IDENT "to" "clipboard"
      | IDENT "=" "clipboard"
      | IDENT "=" "apps"
      | "execute" IDENT "with" "start" MARKER "end" MARKER ["timeout" DURATION]
      | "run" IDENT "with" "start" MARKER "end" MARKER ["timeout" DURATION]

    COND       := "image" STRING "visible" | "text" STRING "visible" | "app" NAME "open"
    DURATION   := NUMBER ("s"|"sec"|"secs"|"seconds")?
    STRING     := "double quoted text"
    KEY        := a bare word ("p", "esc", "f5") or a quoted combo
                  ("ctrl+shift+p") - see backends/panic.py
    NAME       := a bare word or "quoted string" naming a jump target/app
    MARKER     := a bare word or "quoted string" delimiting extracted code
    IDENT      := a bare identifier, not one of the reserved command words
    Comments   := everything after // (outside quotes) or a line starting with #

Each clause becomes an Action(name, args). A "line" of the script is a list
of Actions executed in order - that's what makes "type X and click enter and
wait 1s" a single logical step.
"""
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


class ParseError(Exception):
    pass


@dataclass
class Action:
    name: str
    args: Dict[str, Any] = field(default_factory=dict)

    def __repr__(self):
        return f"Action({self.name!r}, {self.args!r})"


_TOKEN_RE = re.compile(r'"([^"]*)"|(\S+)')
_DURATION_RE = re.compile(r"^(\d+(?:\.\d+)?)(s|sec|secs|seconds)?$", re.IGNORECASE)
_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

_RESERVED_WORDS = {
    "click", "type", "wait", "until", "and", "image", "text", "win", "enter",
    "visible", "on", "at", "exit", "tag", "goto", "if", "not", "open",
    "close", "focus", "app", "apps", "list", "with", "start", "end",
    "execute", "run", "clipboard", "move", "to", "scroll", "up", "down",
    "press", "print", "screenshot", "copy", "error", "continue", "stop",
    "timeout",  # already meaningful in 'wait until ... timeout Ns' and now
                # also 'execute/run ... timeout Ns' - was missing here before,
                # which let a script declare 'timeout = clipboard' and shadow
                # the keyword in a confusing way.
}


def _strip_comment(line: str) -> str:
    """Strip // comments, but not // that appears inside a quoted string."""
    in_quotes = False
    for i, ch in enumerate(line):
        if ch == '"':
            in_quotes = not in_quotes
        elif not in_quotes and line[i : i + 2] == "//":
            return line[:i].rstrip()
    return line.rstrip()


def _tokenize(line: str) -> List[str]:
    tokens = []
    for m in _TOKEN_RE.finditer(line):
        tokens.append(m.group(1) if m.group(1) is not None else m.group(2))
    return tokens


def _split_clauses(tokens: List[str]) -> List[List[str]]:
    clauses: List[List[str]] = []
    current: List[str] = []
    for t in tokens:
        if t.lower() == "and":
            if current:
                clauses.append(current)
            current = []
        else:
            current.append(t)
    if current:
        clauses.append(current)
    return clauses


def _parse_duration(tok: str) -> float:
    m = _DURATION_RE.match(tok)
    if not m:
        raise ParseError(f"bad duration: {tok!r} (expected e.g. '1', '1.5s', '2sec')")
    return float(m.group(1))


def _parse_int(tok: str, what: str) -> int:
    try:
        return int(tok)
    except ValueError:
        raise ParseError(f"expected a whole number for {what}, got {tok!r}") from None


def _parse_trailing_timeout(extra: List[str], command: str) -> Optional[float]:
    """
    Parse an optional trailing '"timeout" DURATION' tail (used by both
    'execute ... with start/end' and 'run ... with start/end'). Returns
    None if no timeout clause was given, so the caller falls back to
    whatever default the backend/engine already uses for that command.
    """
    if not extra:
        return None
    if len(extra) != 2 or extra[0].lower() != "timeout":
        raise ParseError(
            f"expected: {command} <var> with start <marker> end <marker> [timeout Ns]"
        )
    return _parse_duration(extra[1])


def _drop_leading(tokens: List[str], word: str) -> List[str]:
    """Drop an optional filler word like 'on' from the front of a token list."""
    if tokens and tokens[0].lower() == word:
        return tokens[1:]
    return tokens


def _parse_condition(cond_tokens: List[str]):
    """Parse the condition part of 'if [not] COND goto NAME'. Returns (kind, target)."""
    if len(cond_tokens) != 3:
        raise ParseError(
            'unrecognized condition - expected one of: '
            'image "path" visible | text "str" visible | app "name" open '
            '(optionally prefixed with "not")'
        )
    a, target, c = cond_tokens
    a, c = a.lower(), c.lower()
    if a == "image" and c == "visible":
        return "image", target
    if a == "text" and c == "visible":
        return "text", target
    if a == "app" and c == "open":
        return "app_open", target
    raise ParseError(
        'unrecognized condition - expected one of: '
        'image "path" visible | text "str" visible | app "name" open '
        '(optionally prefixed with "not")'
    )


def _parse_clause(tokens: List[str]) -> Action:
    if not tokens:
        raise ParseError("empty clause")

    # Variable assignment - checked before the reserved-word dispatch below,
    # since the first token here is a variable name, not a command.
    if len(tokens) >= 2 and tokens[1] == "=":
        varname = tokens[0]
        if not _IDENT_RE.match(varname):
            raise ParseError(f"invalid variable name: {varname!r}")
        if varname.lower() in _RESERVED_WORDS:
            raise ParseError(f"{varname!r} is a reserved word - choose a different variable name")
        rhs = tokens[2:]
        if len(rhs) == 1 and rhs[0].lower() == "clipboard":
            return Action("set_var_clipboard", {"name": varname})
        if len(rhs) == 1 and rhs[0].lower() == "apps":
            return Action("set_var_apps", {"name": varname})
        raise ParseError(
            'unsupported assignment - only "<name> = clipboard" or '
            '"<name> = apps" is supported'
        )

    head = tokens[0].lower()

    if head == "click":
        rest = tokens[1:]
        if not rest:
            raise ParseError("'click' needs a target: win | enter | text \"...\" | image \"...\"")
        sub = rest[0].lower()
        if sub == "win":
            return Action("click_win")
        if sub == "enter":
            return Action("click_enter")
        if sub in ("text", "image"):
            rest2 = _drop_leading(rest[1:], "on")
            if not rest2:
                raise ParseError(f"'click {sub}' needs a quoted string argument")
            return Action(f"click_{sub}", {"target": rest2[0]})
        if sub == "on" and len(rest) >= 2 and rest[1].lower() in ("text", "image"):
            kind = rest[1].lower()
            rest2 = rest[2:]
            if not rest2:
                raise ParseError(f"'click on {kind}' needs a quoted string argument")
            return Action(f"click_{kind}", {"target": rest2[0]})
        raise ParseError(f"unknown click target: {sub!r}")

    if head == "move":
        rest = _drop_leading(tokens[1:], "to")
        if len(rest) != 2:
            raise ParseError('expected: move to X Y  (e.g. \'move to 640 400\')')
        mx = _parse_int(rest[0], "the X coordinate")
        my = _parse_int(rest[1], "the Y coordinate")
        return Action("move_to", {"x": mx, "y": my})

    if head == "scroll":
        rest = tokens[1:]
        if not rest or rest[0].lower() not in ("up", "down"):
            raise ParseError('expected: scroll up|down [amount]  (e.g. \'scroll down 5\')')
        direction = rest[0].lower()
        amount = 3  # a sensible default "notch" if no amount is given
        if len(rest) >= 2:
            amount = _parse_int(rest[1], "the scroll amount")
            if amount < 0:
                raise ParseError("scroll amount must be a positive whole number - use 'scroll up'/'down' for direction")
        return Action("scroll", {"amount": amount if direction == "up" else -amount})

    if head == "type":
        if len(tokens) < 2:
            raise ParseError("'type' needs a quoted string argument")
        return Action("type_text", {"text": tokens[1]})

    if head == "wait":
        rest = tokens[1:]
        if rest and rest[0].lower() == "until":
            rest = rest[1:]
            if len(rest) < 2 or rest[0].lower() not in ("image", "text"):
                raise ParseError('expected: wait until (image|text) "..." visible [timeout N]')
            kind = rest[0].lower()
            target = rest[1]
            timeout = 15.0  # sensible default so scripts don't hang forever
            if "timeout" in [t.lower() for t in rest]:
                idx = [t.lower() for t in rest].index("timeout")
                if idx + 1 >= len(rest):
                    raise ParseError("'timeout' needs a duration after it")
                timeout = _parse_duration(rest[idx + 1])
            return Action("wait_until", {"kind": kind, "target": target, "timeout": timeout})
        if not rest:
            raise ParseError("'wait' needs a duration, e.g. 'wait 1s'")
        return Action("wait", {"seconds": _parse_duration(rest[0])})

    if head == "at":
        rest = tokens[1:]
        if len(rest) != 2 or rest[-1].lower() != "exit":
            raise ParseError(
                'expected: at <key> exit  (e.g. \'at p exit\' or \'at "ctrl+shift+p" exit\')'
            )
        return Action("panic_key", {"key": rest[0]})

    if head == "tag":
        rest = tokens[1:]
        if len(rest) != 1:
            raise ParseError('expected: tag "name"  (e.g. \'tag "retry"\')')
        return Action("tag", {"name": rest[0]})

    if head == "goto":
        rest = tokens[1:]
        if len(rest) != 1:
            raise ParseError('expected: goto "name"  (e.g. \'goto "retry"\')')
        return Action("goto", {"target": rest[0]})

    if head == "if":
        rest = tokens[1:]
        if len(rest) < 4 or rest[-2].lower() != "goto":
            raise ParseError(
                'expected: if [not] <condition> goto "name"  '
                '(e.g. \'if image "icons/x.png" visible goto "found"\')'
            )
        goto_name = rest[-1]
        cond_tokens = rest[:-2]
        negate = False
        if cond_tokens and cond_tokens[0].lower() == "not":
            negate = True
            cond_tokens = cond_tokens[1:]
        kind, target = _parse_condition(cond_tokens)
        return Action("if_goto", {"kind": kind, "target": target, "negate": negate, "goto_target": goto_name})

    if head == "on":
        rest = tokens[1:]
        if not rest or rest[0].lower() != "error":
            raise ParseError(
                'expected: on error goto "name" | on error continue | on error stop'
            )
        rest2 = rest[1:]
        if len(rest2) == 2 and rest2[0].lower() == "goto":
            return Action("on_error", {"mode": "goto", "target": rest2[1]})
        if len(rest2) == 1 and rest2[0].lower() == "continue":
            return Action("on_error", {"mode": "continue", "target": None})
        if len(rest2) == 1 and rest2[0].lower() == "stop":
            return Action("on_error", {"mode": "stop", "target": None})
        raise ParseError(
            'expected: on error goto "name" | on error continue | on error stop'
        )

    if head == "open":
        rest = tokens[1:]
        if len(rest) != 2 or rest[0].lower() != "app":
            raise ParseError('expected: open app "name"  (e.g. \'open app "notepad"\')')
        return Action("open_app", {"name": rest[1]})

    if head == "close":
        rest = tokens[1:]
        if len(rest) != 2 or rest[0].lower() != "app":
            raise ParseError('expected: close app "name"  (e.g. \'close app "notepad"\')')
        return Action("close_app", {"name": rest[1]})

    if head == "focus":
        rest = tokens[1:]
        if len(rest) != 2 or rest[0].lower() != "app":
            raise ParseError('expected: focus app "name"  (e.g. \'focus app "notepad"\')')
        return Action("focus_app", {"name": rest[1]})

    if head == "list":
        rest = tokens[1:]
        if len(rest) != 1 or rest[0].lower() != "apps":
            raise ParseError('expected: list apps')
        return Action("list_apps", {})

    if head == "press":
        rest = tokens[1:]
        if len(rest) != 1:
            raise ParseError(
                'expected: press <key>  (e.g. \'press esc\' or \'press "ctrl+shift+t"\')'
            )
        return Action("press_key", {"key": rest[0]})

    if head == "print":
        if len(tokens) != 1:
            raise ParseError("'print' takes no arguments - it's shorthand for 'press \"ctrl+p\"'")
        return Action("press_key", {"key": "ctrl+p"})

    if head == "screenshot":
        rest = tokens[1:]
        if len(rest) != 1:
            raise ParseError('expected: screenshot "path.png"')
        return Action("screenshot", {"path": rest[0]})

    if head == "copy":
        rest = tokens[1:]
        if len(rest) != 3 or rest[1].lower() != "to" or rest[2].lower() != "clipboard":
            raise ParseError('expected: copy <var> to clipboard  (e.g. \'copy x to clipboard\')')
        return Action("copy_var_clipboard", {"name": rest[0]})

    if head == "execute":
        rest = tokens[1:]
        if (
            len(rest) < 6
            or rest[1].lower() != "with"
            or rest[2].lower() != "start"
            or rest[4].lower() != "end"
        ):
            raise ParseError(
                'expected: execute <var> with start <marker> end <marker> [timeout Ns]  '
                '(e.g. \'execute x with start << end >>\' or '
                '\'execute x with start << end >> timeout 10s\')'
            )
        timeout = _parse_trailing_timeout(rest[6:], "execute")
        return Action(
            "execute_var",
            {"name": rest[0], "start": rest[3], "end": rest[5], "timeout": timeout},
        )

    if head == "run":
        rest = tokens[1:]
        if (
            len(rest) < 6
            or rest[1].lower() != "with"
            or rest[2].lower() != "start"
            or rest[4].lower() != "end"
        ):
            raise ParseError(
                'expected: run <var> with start <marker> end <marker> [timeout Ns]  '
                '(e.g. \'run x with start [start] end [end]\' or '
                '\'run x with start [start] end [end] timeout 30s\')'
            )
        timeout = _parse_trailing_timeout(rest[6:], "run")
        return Action(
            "run_var_script",
            {"name": rest[0], "start": rest[3], "end": rest[5], "timeout": timeout},
        )

    raise ParseError(f"unknown command: {tokens[0]!r}")


def parse_line(line: str) -> List[Action]:
    line = _strip_comment(line)
    if not line.strip() or line.strip().startswith("#"):
        return []
    tokens = _tokenize(line)
    clauses = _split_clauses(tokens)
    return [_parse_clause(c) for c in clauses]


def find_tags(script: List[List[Action]]) -> Dict[str, int]:
    """
    Map each 'tag "name"' to the index of the line it's declared on, so
    'goto "name"' can jump straight there. Raises ParseError on a duplicate
    tag - reusing the same name twice would make a goto ambiguous about
    which one it means.
    """
    tags: Dict[str, int] = {}
    for idx, line in enumerate(script):
        for action in line:
            if action.name == "tag":
                name = action.args["name"]
                if name in tags:
                    raise ParseError(
                        f"duplicate tag {name!r} - tag names must be unique in a script"
                    )
                tags[name] = idx
    return tags


def parse_script(text: str) -> List[List[Action]]:
    """Returns one entry per non-empty line, each a list of Actions to run in order."""
    lines = []
    for lineno, raw in enumerate(text.splitlines(), start=1):
        try:
            actions = parse_line(raw)
        except ParseError as e:
            raise ParseError(f"line {lineno}: {e}") from e
        if actions:
            lines.append(actions)

    # Validate every goto target up front - a typo'd tag name should fail
    # before the script starts moving the mouse, not mid-run.
    tags = find_tags(lines)
    for line in lines:
        for action in line:
            if action.name == "goto" and action.args["target"] not in tags:
                raise ParseError(
                    f"goto target {action.args['target']!r} has no matching tag - "
                    f"add 'tag \"{action.args['target']}\"' somewhere in the script"
                )
            if action.name == "if_goto" and action.args["goto_target"] not in tags:
                raise ParseError(
                    f"goto target {action.args['goto_target']!r} (from 'if ... goto') has no "
                    f"matching tag - add 'tag \"{action.args['goto_target']}\"' somewhere in the script"
                )
            if (
                action.name == "on_error"
                and action.args["mode"] == "goto"
                and action.args["target"] not in tags
            ):
                raise ParseError(
                    f"goto target {action.args['target']!r} (from 'on error goto') has no "
                    f"matching tag - add 'tag \"{action.args['target']}\"' somewhere in the script"
                )
    return lines
