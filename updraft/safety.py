"""Safety gate: decide whether a command runs now, waits for a countdown, or is refused.

Like Skydive, anything that sends, deletes, buys or can't easily be undone
pauses for a few visible seconds so the user can cancel it.
"""
import re

RISKY = re.compile(
    r"\b(send|sent|post|publish|submit|reply|tweet|share|delete|remove|erase|trash|empty|uninstall|install|"
    r"buy|purchase|order|checkout|check out|pay|payment|transfer|donate|subscribe|unsubscribe|confirm|"
    r"sign out|log ?out|format (?:disk|drive|partition)|discard|don'?t save|overwrite|block|report|accept|agree|"
    r"place order|reset|wipe|shut ?down|restart|end task)\b", re.I)
CHAT = re.compile(r"discord|whatsapp|telegram|messenger|slack|teams|signal|outlook|thunderbird|\bmail\b|gmail|"
                  r"instagram|facebook|twitter|x\.com|linkedin|reddit|skype|viber|chatgpt|claude", re.I)
TERMINAL_CLASSES = {"ConsoleWindowClass", "CASCADIA_HOSTING_WINDOW_CLASS", "PseudoConsoleWindow"}
TERMINAL_APPS = {"cmd", "powershell", "pwsh", "windowsterminal", "wt", "conhost", "openconsole", "bash", "wsl"}
RISKY_KEYS = {"alt+f4", "shift+delete", "shift+del", "ctrl+shift+delete", "ctrl+shift+esc"}


def is_terminal(screen, class_name=""):
    return (class_name in TERMINAL_CLASSES or screen.app in TERMINAL_APPS
            or re.search(r"powershell|command prompt|\bcmd\b|terminal", screen.title or "", re.I) is not None)


SEARCHY = re.compile(r"search|address|find|filter|url|location|price|range|minimum|maximum|zip|city|go to", re.I)


def check(cmd, el, screen, class_name="", focus=None):
    """-> ("ok" | "confirm" | "block", reason shown to the user)"""
    where = screen.title or screen.app
    if cmd.op == "type":
        if el is not None and el.password:
            return "block", "won't type into a password field"
        if el is None and any(e.focused and e.password for e in screen.elements):
            return "block", "won't type into a password field"
        if is_terminal(screen, class_name):
            return "confirm", 'type "%s" into a terminal' % (cmd.text or "")[:50]
        return "ok", ""
    if cmd.op in ("click", "dclick", "rclick") and el is not None:
        label = " ".join(x for x in (el.name, el.detail) if x)
        m = RISKY.search(label)
        if m:
            return "confirm", 'click "%s" in %s' % ((el.name or label)[:50], where[:40])
        return "ok", ""
    if cmd.op == "key":
        combo = (cmd.text or "").lower()
        if combo in RISKY_KEYS:
            return "confirm", "press %s in %s" % (combo, where[:40])
        if combo in ("delete", "del") and screen.app == "explorer":
            return "confirm", "delete the selected files"
        if combo in ("enter", "return", "ctrl+enter", "shift+enter") and combo != "shift+enter":
            if focus and focus[0] in ("edit", "combobox") and SEARCHY.search(focus[1] or ""):
                return "ok", ""  # Enter in a search or address box only searches
            if CHAT.search(where) or CHAT.search(screen.app or ""):
                return "confirm", "press Enter in %s (this can send a message)" % where[:40]
            if is_terminal(screen, class_name):
                return "confirm", "press Enter in a terminal (runs the command)"
        return "ok", ""
    return "ok", ""
