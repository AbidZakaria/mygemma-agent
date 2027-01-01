"""Hands: carry out one command against the numbered screen.

UI Automation patterns come first (Invoke, Toggle, Select, Expand, SetValue),
because they work even when the window is partly covered and don't move the
mouse. The mouse is the fallback. uiautomation's pattern helpers sleep 0.5 s
after every call by default, so every call here passes waitTime=0.
"""
import difflib
import json
import os
import re
import subprocess
import threading
import time
import urllib.parse

import uiautomation as auto

from . import winapi

INVOKE, SCROLL, SELECT, TOGGLE, EXPAND, VALUE = 10000, 10004, 10010, 10015, 10005, 10002


class ActionError(Exception):
    pass


class Stopped(Exception):
    pass


def _control(el):
    try:
        return auto.Control.CreateControlFromElement(el.raw)
    except Exception:
        return None


def _pattern(ctrl, pid):
    try:
        return ctrl.GetPattern(pid)
    except Exception:
        return None


# ------------------------------------------------------------------ apps
class AppIndex:
    """Start-menu apps (name -> AppID), loaded once in the background."""
    ALIASES = {
        "explorer": "explorer.exe", "file explorer": "explorer.exe", "files": "explorer.exe",
        "my files": "explorer.exe", "this pc": "explorer.exe", "settings": "ms-settings:",
        "cmd": "cmd.exe", "command prompt": "cmd.exe", "powershell": "powershell.exe",
        "task manager": "taskmgr.exe", "control panel": "control.exe", "paint": "mspaint.exe",
        "notepad": "notepad.exe", "calculator": "calc.exe", "calc": "calc.exe",
        "snipping tool": "snippingtool.exe", "browser": "https://",
        "downloads": "shell:Downloads", "documents": "shell:Personal", "desktop folder": "shell:Desktop",
        "pictures": "shell:My Pictures", "music": "shell:My Music", "videos": "shell:My Video",
    }

    def __init__(self):
        self.apps = {}
        self.ready = threading.Event()
        threading.Thread(target=self._load, daemon=True).start()

    def _load(self):
        try:
            out = subprocess.run(["powershell", "-NoProfile", "-Command",
                                  "Get-StartApps | Select-Object Name, AppID | ConvertTo-Json -Compress"],
                                 capture_output=True, text=True, timeout=30, creationflags=0x08000000).stdout
            data = json.loads(out or "[]")
            if isinstance(data, dict):
                data = [data]
            self.apps = {d["Name"].lower(): d["AppID"] for d in data if d.get("Name") and d.get("AppID")}
        except Exception:
            self.apps = {}
        self.ready.set()

    def find(self, name):
        """Best app match for a spoken or typed name, or None."""
        q = re.sub(r"\s+", " ", name.lower().strip().strip('"').strip())
        q = re.sub(r"^(the|my)\s+", "", q)
        q = re.sub(r"\s+(app|application|program|folder|directory)$", "", q)
        if q in self.ALIASES:
            return ("cmd", self.ALIASES[q])
        self.ready.wait(5)
        if q in self.apps:
            return ("app", self.apps[q])
        starts = [n for n in self.apps if n.startswith(q + " ") or n.startswith(q)]
        if starts:
            return ("app", self.apps[min(starts, key=len)])
        words = [n for n in self.apps if re.search(r"\b%s\b" % re.escape(q), n)]
        if words:
            return ("app", self.apps[min(words, key=len)])
        close = difflib.get_close_matches(q, list(self.apps), n=1, cutoff=0.75)
        if close:
            return ("app", self.apps[close[0]])
        return None


URL_RE = re.compile(r"^(https?://\S+|www\.\S+|[\w-]+(\.[\w-]+)*\.(com|org|net|io|dev|ai|app|co|fr|dz|edu|gov|tv|me|gg|uk|de|info|xyz)(/\S*)?)$", re.I)


def looks_like_url(s):
    return bool(URL_RE.match(s.strip()))


class Hands:
    def __init__(self, stop_event, apps=None, log=None):
        self.stop = stop_event
        self.apps = apps or AppIndex()
        self.log = log or (lambda *a, **k: None)

    def check(self):
        if self.stop.is_set():
            raise Stopped()
        x, y = winapi.cursor_pos()
        if x <= 1 and y <= 1:  # mouse in the top-left corner: emergency stop
            self.stop.set()
            raise Stopped()

    # --------------------------------------------------------------- focus
    def ensure_front(self, hwnd):
        if hwnd and winapi.top_level(winapi.foreground()) != hwnd:
            winapi.focus(hwnd)

    # --------------------------------------------------------------- actions
    def click(self, screen, el, button="left", double=False):
        self.check()
        if el.source == "uia" and button == "left" and not double and el.kind not in ("edit", "document"):
            ctrl = _control(el)
            if ctrl and el.kind == "menuitem" and "expand" in el.patterns:
                p = _pattern(ctrl, EXPAND)
                try:
                    if p and p.ExpandCollapseState == 1:  # already open: clicking again would close it
                        return "already open"
                except Exception:
                    pass
            if ctrl:
                if "invoke" in el.patterns:
                    p = _pattern(ctrl, INVOKE)
                    if p and p.Invoke(waitTime=0):
                        return "invoked"
                if "toggle" in el.patterns:
                    p = _pattern(ctrl, TOGGLE)
                    if p and p.Toggle(waitTime=0):
                        return "toggled"
                if "select" in el.patterns and el.kind in ("tab", "radio"):
                    p = _pattern(ctrl, SELECT)
                    if p and p.Select(waitTime=0):
                        return "selected"
                if "expand" in el.patterns and el.kind in ("combobox", "menuitem", "splitbutton"):
                    p = _pattern(ctrl, EXPAND)
                    if p:
                        try:
                            (p.Collapse if p.ExpandCollapseState == 1 else p.Expand)(waitTime=0)
                            return "expanded"
                        except Exception:
                            pass
        self.ensure_front(screen.hwnd)
        x, y = el.center
        if not self._on_screen(x, y):
            raise ActionError("element %d is off screen" % el.id)
        winapi.click(x, y, button=button, double=double)
        return "clicked at %d,%d" % (x, y)

    def _on_screen(self, x, y):
        w = winapi.user32.GetSystemMetrics(78) or 1920
        h = winapi.user32.GetSystemMetrics(79) or 1080
        return 0 <= x < w and 0 <= y < h

    def type_into(self, screen, el, text):
        self.check()
        if el.password:
            raise ActionError("refusing to type into a password field")
        if el.source == "uia" and "value" in el.patterns and "\n" not in text:
            ctrl = _control(el)
            p = _pattern(ctrl, VALUE) if ctrl else None
            if p:
                try:
                    if p.SetValue(text, waitTime=0):
                        try:
                            ctrl.SetFocus()
                        except Exception:
                            pass
                        return "set value"
                except Exception:
                    pass
        # focus the field, select what's there, type over it
        self.ensure_front(screen.hwnd)
        ctrl = _control(el) if el.source == "uia" else None
        focused = False
        if ctrl:
            try:
                focused = ctrl.SetFocus()
            except Exception:
                focused = False
        if not focused:
            winapi.click(*el.center)
        time.sleep(0.05)
        winapi.press("ctrl+a")
        self.type_here(screen, text)
        return "typed"

    def type_here(self, screen, text):
        self.check()
        self.ensure_front(screen.hwnd)
        for i in range(0, len(text), 200):
            self.check()
            winapi.type_text(text[i:i + 200])
        return "typed %d chars" % len(text)

    def key(self, screen, combo):
        self.check()
        try:
            winapi.parse_combo(combo)
        except ValueError as e:
            raise ActionError(str(e))
        if not combo.startswith("win") and "volume" not in combo and "mute" not in combo:
            self.ensure_front(screen.hwnd)
        winapi.press(combo)
        return "pressed " + combo

    def scroll(self, screen, el, direction, notches=5):
        self.check()
        n = notches if direction == "up" else -notches
        if el is not None and el.source == "uia":
            ctrl = _control(el)
            p = _pattern(ctrl, SCROLL) if ctrl else None
            if p:
                try:
                    # ScrollAmount: 0 LargeDecrement, 2 NoAmount, 3 LargeIncrement
                    p.Scroll(2, 0 if direction == "up" else 3, waitTime=0)
                    return "scrolled"
                except Exception:
                    pass
        self.ensure_front(screen.hwnd)
        x, y = el.center if el is not None else self._window_center(screen.hwnd)
        winapi.wheel(x, y, n)
        return "scrolled %s" % direction

    def _window_center(self, hwnd):
        l, t, r, b = winapi.rect(hwnd) if hwnd else (0, 0, 1920, 1080)
        return (l + r) // 2, (t + b) // 2

    def open(self, what, search_url="https://www.google.com/search?q={q}"):
        """Open an app, folder or website. Waits for a new window to appear."""
        self.check()
        what = what.strip().strip('"')
        before = set(winapi.app_windows())
        fg0 = winapi.top_level(winapi.foreground())
        title0 = winapi.title(fg0)
        if looks_like_url(what):
            url = what if "://" in what else "https://" + what
            os.startfile(url)
            kind = "website"
        else:
            hit = self.apps.find(what)
            if hit is None:
                if re.search(r"[\\/]", what) and os.path.exists(os.path.expandvars(what)):
                    os.startfile(os.path.expandvars(what))
                    kind = "path"
                else:
                    raise ActionError("no app called %r" % what)
            else:
                k, target = hit
                if k == "app":
                    subprocess.Popen(["explorer.exe", "shell:AppsFolder\\" + target])
                elif target == "https://":
                    os.startfile(urllib.parse.urlsplit(search_url)._replace(path="", query="").geturl())
                else:
                    os.startfile(target)
                kind = "app"
        new = self._wait_new_window(before, fg0, title0, 6.0)
        if new:
            winapi.focus(new)
            return "opened %s: %s" % (kind, winapi.title(new))
        return "opened %s (no new window yet)" % kind

    def _wait_new_window(self, before, fg0, title0, timeout):
        """A new window, another window in front, or (a browser opening a new tab)
        the front window's title changing."""
        end = time.time() + timeout
        while time.time() < end:
            self.check()
            fg = winapi.top_level(winapi.foreground())
            fresh = [h for h in winapi.app_windows() if h not in before]
            if fresh:
                time.sleep(0.3)  # let it finish drawing its first frame
                return fresh[0]
            if fg and fg != fg0 and winapi.title(fg):
                return fg
            if fg and fg == fg0 and winapi.title(fg) != title0:
                time.sleep(0.2)
                return fg
            time.sleep(0.1)
        return None

    def wait(self, secs):
        end = time.time() + float(secs)
        while time.time() < end:
            self.check()
            time.sleep(0.05)
        return "waited %ss" % secs

    def search(self, query, url="https://www.google.com/search?q={q}"):
        return self.open(url.format(q=urllib.parse.quote_plus(query)))
