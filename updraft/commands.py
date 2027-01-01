"""The one-line command language the model speaks (see ARCHITECTURE.md section 4).

Parsing is forgiving about what small models tend to add: list numbers,
dashes, backticks, a trailing (comment), missing quotes, 'key: ctrl+s'.
"""
import re

OPS = {"click", "dclick", "rclick", "type", "key", "scroll", "open", "wait", "look", "read", "done", "say", "ask"}
ALIASES = {"doubleclick": "dclick", "double_click": "dclick", "double-click": "dclick",
           "rightclick": "rclick", "right_click": "rclick", "press": "key", "hotkey": "key",
           "write": "type", "launch": "open", "start": "open", "goto": "open", "finish": "done",
           "answer": "say", "tell": "say", "reply": "say", "sleep": "wait", "observe": "look",
           "readpage": "read", "read_page": "read", "read_text": "read"}
NEEDS_ID = {"click", "dclick", "rclick"}


class Command:
    __slots__ = ("op", "id", "text", "raw")

    def __init__(self, op, id=None, text=None, raw=""):
        self.op, self.id, self.text, self.raw = op, id, text, raw

    def __repr__(self):
        return "Command(%r, %r, %r)" % (self.op, self.id, self.text)

    def show(self):
        parts = [self.op]
        if self.id is not None:
            parts.append(str(self.id))
        if self.text is not None:
            parts.append('"%s"' % self.text if self.op not in ("key", "wait", "scroll") else self.text)
        return " ".join(parts)


class ParseError(ValueError):
    pass


_LEAD = re.compile(r"^\s*(?:[-*•>]+|\d+[.)]|step\s*\d+[:.)]?)\s*", re.I)
_QUOTED = re.compile(r'"((?:[^"\\]|\\.)*)"|“([^”]*)”|\'([^\']*)\'')


def _unquote(s):
    m = _QUOTED.search(s)
    if m:
        txt = next(g for g in m.groups() if g is not None)
        return txt.replace('\\"', '"').replace("\\n", "\n").replace("\\t", "\t")
    return s.strip()


def parse_line(line):
    """One reply line -> Command, or None for blank/chatter lines. Raises ParseError
    when the line starts with a known command but is malformed."""
    raw = line.rstrip()
    s = raw.strip().strip("`").strip()
    if not s or s.startswith(("#", "//", "```")):
        return None
    s = _LEAD.sub("", s).strip().strip("`").strip()
    m = re.match(r"([A-Za-z_-]+)\s*:?\s*(.*)$", s)
    if not m:
        return None
    op = m.group(1).lower()
    op = ALIASES.get(op, op)
    rest = m.group(2).strip()
    if op not in OPS:
        return None
    if op in NEEDS_ID:
        n = re.match(r"#?(\d+)", rest)
        if not n:
            raise ParseError("%s needs an element number: %r" % (op, raw))
        return Command(op, int(n.group(1)), None, raw)
    if op == "type":
        n = re.match(r"#?(\d+)\s+(.*)$", rest)
        if n and n.group(2).strip():
            return Command(op, int(n.group(1)), _unquote(n.group(2)), raw)
        if not rest:
            raise ParseError("type needs text: %r" % raw)
        return Command(op, None, _unquote(rest), raw)
    if op == "key":
        combo = _unquote(rest).lower().replace(" + ", "+").split(" (")[0].strip()
        if not combo:
            raise ParseError("key needs a key: %r" % raw)
        return Command(op, None, combo, raw)
    if op == "scroll":
        n = re.match(r"#?(\d+)?\s*(up|down)?\s*(\d+)?", rest, re.I)
        ident = int(n.group(1)) if n and n.group(1) else None
        direction = (n.group(2) or "down").lower() if n else "down"
        return Command(op, ident, direction, raw)
    if op == "wait":
        n = re.match(r"(\d+(?:\.\d+)?)", rest)
        secs = min(float(n.group(1)) if n else 1.0, 10.0)
        return Command(op, None, str(secs), raw)
    if op == "open":
        if not rest:
            raise ParseError("open needs an app or address: %r" % raw)
        return Command(op, None, _unquote(rest), raw)
    if op in ("say", "ask") and not rest.strip(' "'):
        return None  # a bare "Reply:" or "Answer:" label, not a command
    if op in ("done", "say", "ask"):
        return Command(op, None, _unquote(rest) if rest else "", raw)
    return Command(op, None, None, raw)  # look, read


def parse(text):
    out, errors = [], []
    for line in text.splitlines():
        try:
            c = parse_line(line)
        except ParseError as e:
            errors.append(str(e))
            continue
        if c:
            out.append(c)
    return out, errors
