"""Eyes: turn the active window into a short numbered list the model can act on.

One cached UI Automation call fetches the whole window tree with every
property at once (one trip across processes instead of thousands). The tree
is then folded (a file row's Name / Date / Type cells become one line), pruned,
ranked against the task and capped. If a window exposes almost nothing (games,
canvases), it is OCR'd with Tesseract instead. For questions about pictures, a
screenshot is captioned by the small vision model (see brain.caption).
"""
import base64
import io
import os
import re
import subprocess
import tempfile
import time

import uiautomation as auto
from uiautomation import uiautomation as _uia_core

from . import winapi

# UIA property ids
P_NAME, P_TYPE, P_RECT, P_OFFSCREEN, P_ENABLED = 30005, 30003, 30001, 30022, 30010
P_FOCUS, P_PASSWORD, P_VALUE, P_TOGGLE, P_READONLY = 30008, 30019, 30045, 30086, 30046
P_HAS_INVOKE, P_HAS_VALUE, P_HAS_TOGGLE, P_HAS_SELECT, P_HAS_EXPAND = 30031, 30043, 30041, 30036, 30028
P_SELECTED, P_FOCUSABLE = 30079, 30009
PROPS = [P_NAME, P_TYPE, P_RECT, P_OFFSCREEN, P_ENABLED, P_FOCUS, P_PASSWORD, P_VALUE, P_TOGGLE,
         P_READONLY, P_HAS_INVOKE, P_HAS_VALUE, P_HAS_TOGGLE, P_HAS_SELECT, P_HAS_EXPAND, P_SELECTED,
         P_FOCUSABLE]

TYPES = {50000: "button", 50002: "checkbox", 50003: "combobox", 50004: "edit", 50005: "link",
         50006: "image", 50007: "listitem", 50008: "list", 50009: "menu", 50010: "menubar",
         50011: "menuitem", 50012: "progress", 50013: "radio", 50014: "scrollbar", 50015: "slider",
         50016: "spinner", 50017: "statusbar", 50018: "tabs", 50019: "tab", 50020: "text",
         50021: "toolbar", 50022: "tooltip", 50023: "tree", 50024: "treeitem", 50025: "custom",
         50026: "group", 50027: "thumb", 50028: "grid", 50029: "dataitem", 50030: "document",
         50031: "splitbutton", 50032: "window", 50033: "pane", 50034: "header", 50035: "headeritem",
         50036: "table", 50037: "titlebar", 50038: "separator"}
INTERACTIVE = {"button", "checkbox", "combobox", "edit", "link", "listitem", "menuitem", "radio",
               "slider", "spinner", "tab", "treeitem", "dataitem", "splitbutton", "headeritem", "document"}
ROWS = {"listitem", "treeitem", "dataitem", "menuitem", "tab", "link", "button", "splitbutton"}
DROP = {"scrollbar", "thumb", "separator", "titlebar", "tooltip", "progress"}
CONTAINERS = {"pane", "group", "window", "custom", "toolbar", "menubar", "menu", "tabs", "list",
              "tree", "grid", "table", "header", "statusbar", "document"}
STOP = set("the a an to in on of for and or with into from this that my me it is at be by please "
           "can you then now open click type press go find show tell what".split())
_MARKS = re.compile("[\u200e\u200f\u202a-\u202e\u2066-\u2069]")


def clean(s):
    return _MARKS.sub("", s or "").replace("\r", " ").replace("\n", " ").strip()


def _redundant(detail, name):
    """'Dell latitude in Westtown' adds nothing to 'Dell latitude, DZD0, Westtown'."""
    d = set(re.findall(r"\w+", detail.lower())) - {"in", "at", "the", "a", "of"}
    return bool(d) and d <= set(re.findall(r"\w+", name.lower()))


BROWSERS = {"brave", "chrome", "msedge", "firefox", "opera", "vivaldi", "arc", "thorium", "chromium"}
BROWSER_KEEP = re.compile(r"^(back|forward|reload|refresh|stop|address and search bar|address|search or enter address|"
                          r"search with .*|new tab)$", re.I)


class Element:
    __slots__ = ("id", "kind", "name", "value", "detail", "rect", "focused", "enabled", "password",
                 "toggled", "selected", "patterns", "editable", "raw", "source", "order")

    def __init__(self, **kw):
        for k in self.__slots__:
            setattr(self, k, kw.get(k))

    @property
    def center(self):
        l, t, r, b = self.rect
        return (l + r) // 2, (t + b) // 2

    def line(self):
        name = self.name or ""
        if len(name) > 80:
            name = name[:77] + "..."
        s = '%d %s "%s"' % (self.id, self.kind, name)
        # a link's or page's value is its URL: ~25 tokens the model never needs
        if self.value and self.value != self.name and self.kind not in ("link", "document"):
            v = self.value
            s += ' = "%s"' % (v[:60] + ("..." if len(v) > 60 else ""))
        if self.detail and not _redundant(self.detail, name):
            s += " (%s)" % self.detail
        if self.toggled is not None:
            s += " [x]" if self.toggled else " [ ]"
        flags = [f for f, on in (("selected", self.selected), ("focus", self.focused),
                                 ("password", self.password), ("disabled", not self.enabled)) if on]
        if flags:
            s += " " + " ".join("<%s>" % f for f in flags)
        return s


class Screen:
    def __init__(self, hwnd, title, app, elements, others, source, ms):
        self.hwnd, self.title, self.app = hwnd, title, app
        self.elements, self.others, self.source, self.ms = elements, others, source, ms
        self.caption = ""

    def get(self, n):
        for e in self.elements:
            if e.id == n:
                return e
        return None

    def text(self):
        rows = ['Window: "%s" (%s)' % (self.title, self.app)]
        if self.others:
            rows.append("Also open: " + " | ".join(self.others[:8]))
        if self.caption:
            rows.append("Picture of the screen (from a vision model): " + self.caption)
        if not self.elements:
            rows.append("(no readable elements)")
        rows += [e.line() for e in self.elements]
        return "\n".join(rows)


_uia = None
_cache_req = None


def _client():
    global _uia, _cache_req
    if _uia is None:
        _uia = _uia_core._AutomationClient.instance().IUIAutomation
    if _cache_req is None:
        cr = _uia.CreateCacheRequest()
        for p in PROPS:
            cr.AddProperty(p)
        cr.TreeScope = 7  # element + descendants, with parent/child links
        cr.TreeFilter = _uia.ControlViewCondition
        _cache_req = cr
    return _uia, _cache_req


def _words(task):
    return {w for w in re.findall(r"[\w']{3,}", (task or "").lower()) if w not in STOP}


def _short_app(hwnd):
    name = winapi.process_name(winapi.pid_of(hwnd)).lower().replace(".exe", "")
    return name or winapi.class_name(hwnd)


def _prop(el, pid, default=None):
    try:
        return el.GetCachedPropertyValue(pid)
    except Exception:
        return default


def _children(el):
    try:
        arr = el.GetCachedChildren()
    except Exception:
        return []
    if not arr:
        return []
    return [arr.GetElement(i) for i in range(arr.Length)]


def _make(el, kind, rect):
    name = clean(el.CachedName)
    v = _prop(el, P_VALUE)
    value = clean(v) if isinstance(v, str) else ""
    patterns = {tag for pid_, tag in ((P_HAS_INVOKE, "invoke"), (P_HAS_VALUE, "value"),
                                      (P_HAS_TOGGLE, "toggle"), (P_HAS_SELECT, "select"),
                                      (P_HAS_EXPAND, "expand")) if _prop(el, pid_)}
    toggled = None
    if "toggle" in patterns or kind == "checkbox":
        toggled = _prop(el, P_TOGGLE) == 1
    editable = kind in ("edit", "document", "combobox") and not (_prop(el, P_READONLY) is True)
    return Element(kind=kind, name=name, value=value, detail="", rect=rect,
                   focused=bool(_prop(el, P_FOCUS)), enabled=bool(_prop(el, P_ENABLED, True)),
                   password=bool(_prop(el, P_PASSWORD)), toggled=toggled,
                   selected=bool(_prop(el, P_SELECTED)) if "select" in patterns else False,
                   patterns=patterns, editable=editable, raw=el, source="uia")


def _inside(outer, inner, slack=4):
    return (inner[0] >= outer[0] - slack and inner[1] >= outer[1] - slack
            and inner[2] <= outer[2] + slack and inner[3] <= outer[3] + slack)


def _page_only(items, doc_rects):
    """In a browser, keep the web page plus the few controls a task needs (back, reload,
    the address bar, tabs). Measured on Facebook: Brave's own buttons (Wallet, Leo,
    VPN, Rewards...) took 19 of the 45 slots and left room for only 4 listings."""
    if not doc_rects:
        return items
    page = max(doc_rects, key=lambda r: (r[2] - r[0]) * (r[3] - r[1]))
    return [e for e in items if e.kind in ("tab", "document") or _inside(page, e.rect)
            or BROWSER_KEEP.match(e.name or "")]


def read_uia(hwnd, task="", max_elements=45, browser=False):
    """Numbered, folded, pruned elements of one top-level window."""
    uia, cr = _client()
    try:
        root = uia.ElementFromHandle(hwnd).BuildUpdatedCache(cr)
    except Exception:
        return []
    wl, wt_, wr, wb = winapi.rect(hwnd)
    out, doc_rects = [], []

    def texts_under(el, depth=0):
        """Names and values of plain children, used to describe a row."""
        bits = []
        for c in _children(el):
            k = TYPES.get(c.CachedControlType, "custom")
            if k in DROP or k in ROWS:  # child rows (tree nodes, sub-items) are listed on their own
                continue
            n = clean(c.CachedName)
            v = _prop(c, P_VALUE)
            v = clean(v) if isinstance(v, str) else ""
            piece = v or n  # a cell's value is the data, its name is only the column label
            if piece and piece not in bits:
                bits.append(piece)
            if depth < 2:
                bits += [b for b in texts_under(c, depth + 1) if b not in bits]
        return bits

    def walk(el, depth):
        if depth > 40:
            return
        for c in _children(el):
            try:
                kind = TYPES.get(c.CachedControlType, "custom")
                if kind in DROP:
                    continue
                r = c.CachedBoundingRectangle
                rect = (r.left, r.top, r.right, r.bottom)
                visible = not c.CachedIsOffscreen and rect[2] - rect[0] >= 2 and rect[3] - rect[1] >= 2 \
                    and rect[2] > wl and rect[0] < wr and rect[3] > wt_ and rect[1] < wb
                if not visible:
                    if kind in CONTAINERS:
                        walk(c, depth + 1)  # a scrolled container can still hold visible children
                    continue
                if kind == "document" and rect[2] - rect[0] > 200:
                    doc_rects.append(rect)
                e = _make(c, kind, rect)
                if kind in ROWS:
                    # fold plain text children into the row, keep interactive children separate
                    inner = [b for b in texts_under(c) if b != e.name]
                    if inner:
                        e.detail = " · ".join(inner)[:70]
                    if not e.name and inner:
                        e.name, e.detail = inner[0], " · ".join(inner[1:])[:70]
                    if e.name or e.detail:
                        e.order = len(out)
                        out.append(e)
                    for cc in _children(c):
                        k2 = TYPES.get(cc.CachedControlType, "custom")
                        if k2 in INTERACTIVE and k2 not in ("edit",) or (k2 == "edit" and _prop(cc, P_FOCUSABLE)
                                                                             and not _prop(cc, P_READONLY)):
                            walk_one(cc, k2)
                    continue
                if kind in CONTAINERS:
                    if kind == "document" and (e.editable or e.focused):
                        e.order = len(out)
                        out.append(e)
                    walk(c, depth + 1)
                    continue
                if not e.name and not e.value and kind not in ("edit", "combobox"):
                    walk(c, depth + 1)
                    continue
                e.order = len(out)
                out.append(e)
                walk(c, depth + 1)
            except Exception:
                continue

    def walk_one(c, kind):
        r = c.CachedBoundingRectangle
        rect = (r.left, r.top, r.right, r.bottom)
        if c.CachedIsOffscreen or rect[2] - rect[0] < 2:
            return
        e = _make(c, kind, rect)
        if e.name or e.value or kind == "edit":
            e.order = len(out)
            out.append(e)

    walk(root, 0)

    # drop exact duplicates (same kind, name and place)
    seen, items = set(), []
    for e in out:
        key = (e.kind, e.name, e.rect[0] // 6, e.rect[1] // 6)
        if key not in seen:
            seen.add(key)
            items.append(e)

    if browser:
        items = _page_only(items, doc_rects)

    words = _words(task)

    def score(e):
        low = " ".join((e.name or "", e.value or "", e.detail or "")).lower()
        s = 5 * sum(1 for w in words if w in low)
        s += 2 if e.kind in INTERACTIVE else 0
        s += 4 if e.focused else 0
        s += 2 if e.editable else 0
        s -= 2 if e.kind in ("text", "image") and not words.intersection(low.split()) else 0
        return s

    if len(items) > max_elements:
        keep = sorted(range(len(items)), key=lambda i: (-score(items[i]), i))[:max_elements]
        items = [items[i] for i in sorted(keep)]
    for i, e in enumerate(items):
        e.id = i
    return items


def _grab(rect_):
    from PIL import ImageGrab
    sw, sh = winapi.user32.GetSystemMetrics(78) or 1920, winapi.user32.GetSystemMetrics(79) or 1080
    l, t, r, b = rect_
    l, t, r, b = max(l, 0), max(t, 0), min(r, sw), min(b, sh)
    if r - l < 10 or b - t < 10:
        return None, (0, 0)
    return ImageGrab.grab(bbox=(l, t, r, b), all_screens=True), (l, t)


TESSERACT = r"C:\Program Files\Tesseract-OCR\tesseract.exe"


def read_ocr(hwnd, max_elements=45):
    """OCR the window into numbered text lines with boxes (for apps with no UIA)."""
    if not os.path.exists(TESSERACT):
        return []
    img, (ox, oy) = _grab(winapi.rect(hwnd))
    if img is None:
        return []
    fd, path = tempfile.mkstemp(suffix=".png")
    os.close(fd)
    try:
        img.save(path)
        out = subprocess.run([TESSERACT, path, "stdout", "--psm", "11", "tsv"], capture_output=True,
                             text=True, encoding="utf-8", errors="replace", timeout=20,
                             creationflags=0x08000000).stdout
    except Exception:
        return []
    finally:
        try:
            os.remove(path)
        except OSError:
            pass
    lines = {}
    for row in out.splitlines()[1:]:
        f = row.split("\t")
        try:
            if len(f) < 12 or not f[11].strip() or float(f[10] or -1) < 45:
                continue
            x, y, w, h = int(f[6]), int(f[7]), int(f[8]), int(f[9])
        except ValueError:
            continue
        lines.setdefault((f[2], f[3], f[4]), []).append((x, y, w, h, f[11].strip()))
    items = []
    for words in lines.values():
        text = " ".join(w[4] for w in words)
        if len(text) < 2:
            continue
        rect = (min(w[0] for w in words) + ox, min(w[1] for w in words) + oy,
                max(w[0] + w[2] for w in words) + ox, max(w[1] + w[3] for w in words) + oy)
        items.append(Element(kind="text", name=text, value="", detail="", rect=rect, focused=False,
                             enabled=True, password=False, toggled=None, selected=False,
                             patterns=set(), editable=False, raw=None, source="ocr"))
    items.sort(key=lambda e: (e.rect[1] // 12, e.rect[0]))
    items = items[:max_elements]
    for i, e in enumerate(items):
        e.id = i
    return items


def target_window(own_pid=None):
    """The window the user is working in: the foreground one, skipping our own bar."""
    hwnd = winapi.top_level(winapi.foreground())
    if hwnd and own_pid and winapi.pid_of(hwnd) == own_pid:
        wins = winapi.app_windows(skip_pid=own_pid)
        hwnd = wins[0] if wins else 0
    return hwnd


def observe(task="", hwnd=None, own_pid=None, max_elements=45, ocr_below=5):
    t0 = time.perf_counter()
    hwnd = hwnd or target_window(own_pid)
    others = []
    for h in winapi.app_windows(skip_pid=own_pid):
        if h != hwnd:
            t = winapi.title(h)
            others.append(t if len(t) < 40 else t[:37] + "...")
    if not hwnd or winapi.class_name(hwnd) in winapi.SHELL_CLASSES:
        tray = winapi.user32.FindWindowW("Shell_TrayWnd", None)
        els = read_uia(tray, task, max_elements) if tray else []
        return Screen(hwnd, "Desktop (no window in front)", "explorer", els, others, "uia",
                      (time.perf_counter() - t0) * 1000)
    if winapi.user32.IsIconic(hwnd):
        return Screen(hwnd, winapi.title(hwnd), _short_app(hwnd), [], others, "minimized",
                      (time.perf_counter() - t0) * 1000)
    # open menus and dropdowns live in their own popup windows: read them first, they're on top
    pops = []
    for p in winapi.popups(winapi.pid_of(hwnd), main=hwnd):
        pops += read_uia(p, task, max_elements // 2)
    app = _short_app(hwnd)
    els = read_uia(hwnd, task, max_elements - min(len(pops), max_elements // 2), browser=app in BROWSERS)
    source = "uia"
    if pops:
        for e in pops:
            e.detail = ("in open menu · " + e.detail) if e.detail else "in open menu"
        # an expanded menu is also listed under its parent in the main tree: keep one copy
        spots = {(e.kind, e.name, e.rect[0] // 6, e.rect[1] // 6) for e in pops}
        els = pops + [e for e in els if (e.kind, e.name, e.rect[0] // 6, e.rect[1] // 6) not in spots]
        for i, e in enumerate(els):
            e.id = i
    if sum(1 for e in els if e.kind in INTERACTIVE) < ocr_below:
        ocr = read_ocr(hwnd, max_elements)
        if len(ocr) > len(els):
            els, source = ocr, "ocr"
    return Screen(hwnd, winapi.title(hwnd), app, els, others, source,
                  (time.perf_counter() - t0) * 1000)


def read_text(hwnd, task="", limit=1400):
    """The text of the page or window, offscreen parts included: headings, paragraphs,
    link titles, prices. For a browser, only the web page. Lines that share words with
    the task come first when it doesn't all fit."""
    uia, cr = _client()
    try:
        root = uia.ElementFromHandle(hwnd).BuildUpdatedCache(cr)
    except Exception:
        return ""
    browser = _short_app(hwnd) in BROWSERS
    lines, seen = [], set()

    def walk(el, in_page, depth):
        if depth > 60:
            return
        for c in _children(el):
            kind = TYPES.get(c.CachedControlType, "custom")
            if kind in DROP:
                continue
            page = in_page or kind == "document"
            if browser and not page and kind != "document":
                walk(c, False, depth + 1)
                continue
            name = clean(c.CachedName)
            if kind == "document":
                name = ""  # the page title is already known
            v = _prop(c, P_VALUE)
            v = clean(v) if isinstance(v, str) and kind not in ("link", "document") else ""
            for piece in (name, v):
                if lines and piece and _redundant(piece, lines[-1]):
                    continue  # "Dell latitude in Westtown" right after "Dell latitude, DZD0, Westtown"
                if piece and len(piece) > 1 and piece not in seen and piece != "\ufffc":
                    seen.add(piece)
                    lines.append(piece)
            walk(c, page, depth + 1)

    walk(root, False, 0)
    text = "\n".join(lines)
    if len(text) <= limit:
        return text
    words = _words(task)
    hits = [i for i, l in enumerate(lines) if any(w in l.lower() for w in words)]
    keep = set()
    for i in hits:
        keep.update(range(max(0, i - 1), min(len(lines), i + 3)))
    picked = [lines[i] for i in sorted(keep)] if keep else []
    out, n = [], 0
    for l in picked + [l for i, l in enumerate(lines) if i not in keep]:
        if n + len(l) + 1 > limit:
            break
        out.append(l)
        n += len(l) + 1
    return "\n".join(out) + "\n(more text not shown)"


def screenshot_b64(hwnd=None, max_side=1024):
    r = winapi.rect(hwnd) if hwnd else (0, 0, 10000, 10000)
    img, _ = _grab(r)
    if img is None:
        return ""
    img.thumbnail((max_side, max_side))
    buf = io.BytesIO()
    img.convert("RGB").save(buf, "JPEG", quality=85)
    return base64.b64encode(buf.getvalue()).decode()
