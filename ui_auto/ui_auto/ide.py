"""
A very basic IDE for .uiscript files.

- Write a script in the editor.
- Paste a screenshot with Ctrl+V (or the "Paste Image" button): if the
  clipboard holds an image, it's saved into an icons/ folder next to your
  script and its quoted path is inserted at the cursor - so you can screenshot
  an icon/button and immediately have `"icons/pasted_....png"` in your script,
  ready to wrap in `click image "..."` or `wait until image "..." visible`.
  If the clipboard doesn't hold an image, Ctrl+V falls back to normal text
  paste.
- Start runs the script for real, through Engine() with the real default
  backends, in a background thread so the window doesn't freeze.
- Stop requests a cancellation between actions (best-effort - see
  Engine.run's docstring for what it can't interrupt mid-flight).

This is a real desktop app, not a browser page - it needs actual OS access
to move your mouse and read your clipboard, which a sandboxed web page can't
do. Run it with:

    python -m ui_auto.ide

Needs: pillow (for clipboard image paste), pynput (only if you use the
'at <key> exit' panic key). Tkinter ships with most desktop Python installs
already.
"""
import datetime
import os
import queue
import re
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, scrolledtext, ttk

try:
    from .engine import Engine, StoppedError
    from .parser import ParseError, parse_script
except ImportError:
    # Allows `py ide.py` run directly from inside the ui_auto/ folder, not
    # just `py -m ui_auto.ide` from one level up. Relative imports (the try
    # branch) only work when Python loads this file as part of the ui_auto
    # package; run any other way, it falls back to an absolute import after
    # putting the package's parent folder on sys.path.
    import os
    import sys

    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from ui_auto.engine import Engine, StoppedError
    from ui_auto.parser import ParseError, parse_script

KEYWORDS = {
    "click", "type", "wait", "until", "and", "image", "text", "win", "enter",
    "visible", "on", "at", "exit", "tag", "goto", "if", "not", "open",
    "close", "focus", "app", "apps", "list", "with", "start", "end",
    "execute", "run", "clipboard", "press", "print", "screenshot", "copy",
    "to", "move", "scroll", "up", "down", "error", "continue", "stop",
    "timeout",
}

_COMMENT_RE = re.compile(r"//.*$")
_STRING_RE = re.compile(r'"[^"]*"')
_WORD_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")

EXAMPLE_SCRIPT = """\
// Write a script, then click Start.
// 'p' is a panic key here - press it anytime while this runs to stop it dead.
at p exit

// Paste a screenshot (Ctrl+V) anywhere to drop in an image path, e.g.
//   click image "icons/pasted_....png"

click win and wait 1s
type "notepad" and wait 1s
click enter and wait 1s
type "hello from the basic IDE"
"""

GUIDE_TEXT = """\
UI_AUTO SCRIPT GUIDE
=====================

A script is plain text, one instruction (or several chained with "and") per
line. Nothing here is case-sensitive for command words.


PANIC KEY - READ THIS FIRST
----------------------------
    at p exit
    at "ctrl+shift+p" exit

Put this near the top of a script. From that point on, pressing the given
key (or key combo) AT ANY TIME - even if some other window has focus -
immediately stops the script. Use a single bare word for one key (p, esc,
f5, space) or a quoted "+"-joined combo for multiple keys held together
("ctrl+shift+p"). Needs: pip install pynput.

Separately: pyautogui's built-in fail-safe is always on - slam the mouse
into any screen corner and the run aborts too, no script line needed.


CLICKING
--------
    click win
        Press the Windows / Start key.

    click enter
        Press Enter.

    click text "search"
    click on text "search"
        Find "search" on screen using OCR and click its center.
        ("on" is optional filler - both lines mean the same thing.)

    click image "icons/some_icon.png"
    click on image "icons/some_icon.png"
        Find that image on screen (template matching) and click its center.
        Path is relative to wherever you run the script from - the IDE's
        "Paste Image" / Ctrl+V feature drops in a working relative path
        for you automatically.


CLICKING A DESKTOP SHORTCUT / ICON
-------------------------------------
"Shortcut" here means any icon you'd otherwise double-click by hand - a
desktop icon, a taskbar pin, a toolbar button. There's no separate
"shortcut" command; you click it the same way as anything else on screen,
by image or by its text label. Two ways to do it:

    METHOD 1 - by image (most reliable for icons with no visible label)
        1. Open the IDE's Script tab and put your cursor where you want
           the click line.
        2. Take a screenshot that includes just the icon (see SCREENSHOTS
           below, or any screenshot tool), then Ctrl+V (or "Paste Image")
           in the editor - if what's on the clipboard is an image, it gets
           saved into an icons/ folder next to your script and its path is
           dropped in at the cursor automatically.
        3. Wrap the inserted path:
               click image "icons/pasted_20260101_120000.png"
           Double-clicking something (most desktop icons) needs two clicks
           close together:
               click image "icons/pasted_....png" and wait 0.1s and click image "icons/pasted_....png"

    METHOD 2 - by visible text label (e.g. an icon captioned "Notepad")
               click text "Notepad"
           Uses OCR to find that word on screen and click its center. Only
           works if the label is real on-screen text, legible, and unique
           enough not to match something else.

If the icon might not be on screen yet (e.g. right after opening a folder),
pair either method with "wait until" first so the click doesn't fire before
it's there:
    wait until image "icons/pasted_....png" visible timeout 10s
    click image "icons/pasted_....png"


PRESSING KEYS AND SHORTCUTS
------------------------------
    press esc
    press f5
    press "ctrl+shift+t"
        Press a single key (bare word) or hold several down together (a
        quoted "+"-joined combo) - same syntax as the panic key. Use this
        for anything "click win"/"click enter" don't already cover:
        closing a tab (press "ctrl+w"), undo (press "ctrl+z"), switching
        windows (press "alt+tab"), refreshing (press f5), and so on.

    print
        Shorthand for press "ctrl+p" - opens the standard print dialog in
        whatever app has focus. It only opens the dialog; it doesn't click
        "Print" for you, since that button's position differs per app -
        follow it with a "wait" then a "click image"/"click text" for the
        actual Print button if you want the whole thing unattended:
            print and wait 1s
            click text "Print"


SCREENSHOTS
-------------
    screenshot "shot.png"
    screenshot "captures/before_click.png"
        Saves a real full-screen PNG to that path (parent folders are
        created for you if needed) - a direct pixel grab, not a simulated
        PrtScn keypress, so it works the same on every machine regardless
        of what PrtScn happens to be bound to there. Handy for: building
        up an icons/ library of things to "click image" on later, or just
        leaving yourself a record of what the screen looked like at a
        given step in a long unattended run.

        Note: this captures the WHOLE screen, not a single window or
        region - crop the file afterward if you only need part of it.


MOVING THE MOUSE AND SCROLLING
--------------------------------
    move to 640 400
    move 640 400
        Move the mouse to that exact screen position (x, y), without
        clicking. ("to" is optional filler - both lines mean the same
        thing.) Unlike a straight teleport, the path there is a curved,
        speed-varying glide - and on longer moves, it often overshoots the
        target slightly and then makes a small corrective adjustment,
        the way a real hand does after a fast reach. It always ends up
        exactly on the coordinate you asked for either way; only the path
        getting there varies.

    scroll up
    scroll down
    scroll up 5
    scroll down 10
        Scroll at the current mouse position. A bare "scroll up"/"scroll
        down" does a default small scroll (3 notches); add a number for
        more. Done as a few smaller bursts with brief pauses rather than
        one flat motion.


TYPING
------
    type "weather today"
        Types the exact text, with natural randomized timing between
        characters (not an instant dump).


WAITING
-------
    wait 1
    wait 1.5
    wait 2s
    wait 3sec
    wait 4seconds
        Pause for that many seconds. No space between the number and the
        unit - "wait 2 s" (with a space) will NOT parse the way you expect.

    wait until image "icons/loaded.png" visible
    wait until image "icons/loaded.png" visible timeout 10s
    wait until text "Search" visible
    wait until text "Search" visible timeout 30s
        Poll (checking a few times a second) until that image/text appears
        on screen, then continue. If "timeout" is omitted, it defaults to
        15 seconds; if it's never found in time, the script stops with an
        error rather than clicking the wrong thing blindly.


CHAINING WITH "and"
-------------------
    click win and wait 1s
    type "brave" and wait 1s
    click enter and wait until image "icons/loaded.png" visible timeout 10s

Everything joined by "and" on one line runs in that order, as one logical
step. Purely a readability choice - three separate lines would behave
identically.


COMMENTS
--------
    // this whole line is ignored
    click win and wait 1s  // this part is ignored, the command still runs
    # this line is also ignored

Use // or a line starting with # for notes to your future self - especially
useful for jotting down "or: wait until image ... instead" alternatives
next to a line, the way you sketched the language originally.


LOOPS AND JUMPS - "tag" / "goto"
-----------------------------------
    tag "loop_start"
        Marks this line as a named jump target. Does nothing by itself when
        it's reached in normal top-to-bottom execution - it only matters as
        a destination for goto.

    goto "loop_start"
        Immediately jumps execution to wherever that tag was declared (can
        jump backward for a loop, or forward to skip ahead). Every goto's
        target is checked when you click Start - a typo'd tag name is caught
        immediately, before anything on screen moves.

There's no "goto 5 times then stop" counter built in - this is a plain,
unconditional jump. The realistic pattern is an intentional loop guarded by
your panic key, e.g. "keep checking for this icon forever, until I press p":

    at p exit

    tag "poll"
    wait until image "icons/notification.png" visible timeout 2s
    goto "poll"

(Note: if the image is never found, "wait until ... visible" raises an
error and stops the script rather than looping forever by itself - the loop
above only keeps going because it succeeds and the timeout is short. Design
your retry loops around that.)


A FULL EXAMPLE
---------------
    at p exit

    click win and wait 1s
    type "brave" and wait 1s
    click enter and wait until image "icons/brave_loaded.png" visible timeout 10s
    click on text "search"
    type "weather today" and click enter


APP CONTROL
------------
    open app "notepad"
        Same as pressing Win, typing "notepad", and pressing Enter - a
        shortcut for the Start-menu-search pattern, not a different
        mechanism.

    close app "notepad"
        Closes every currently open window whose title contains "notepad"
        (case-insensitive substring match - "notepad" matches
        "Untitled - Notepad"). If nothing matches, this just logs that
        there was nothing to close - it does not stop the script.

    focus app "notepad"
        Brings the first matching window to the front (restoring it first
        if minimized). Unlike close, this DOES stop the script with an
        error if nothing matches - there's no sensible way to "focus
        nothing".

    list apps
        Logs every currently open window's title to this run's output, but
        doesn't save it anywhere. Useful for checking what "notepad" or
        "edge" will actually match before you write close/focus/if lines
        against it, or just to see what's running. If you want that list
        as data you can use later in the script (not just print it), see
        "x = apps" below.

    Needs: pip install pygetwindow


CONDITIONALS - "if ... goto"
-------------------------------
    if image "icons/x.png" visible goto "somewhere"
    if not image "icons/x.png" visible goto "somewhere"
    if text "Search" visible goto "somewhere"
    if app "notepad" open goto "somewhere"
    if not app "notepad" open goto "somewhere"

There's no if/else block - "if COND goto NAME" jumps only when COND is
true; otherwise execution just falls through to the next line as normal.
A very common pattern is "skip work I don't need to redo":

    if app "notepad" open goto "already_open"
    open app "notepad"
    tag "already_open"
    type "this runs either way"

If Notepad's already open, the goto skips straight past "open app" without
launching a second copy.


VARIABLES, CLIPBOARD, AND RUNNING CODE
-------------------------------------------
    x = clipboard
        Reads the current clipboard text into a variable named x (any
        name you like - just letters/digits/underscore, not one of the
        words already used by this language).

    x = apps
        Reads the currently open window titles into a variable named x,
        one title per line - the same list "list apps" prints, but
        captured as text you can then do something with (like copy it
        somewhere) instead of it just scrolling past in the log.

    copy x to clipboard
        Writes variable x's text to the system clipboard, replacing
        whatever was there. Works with any variable, whichever way it was
        set - this is what actually answers "how do I take a list of apps
        and copy it to my clipboard":

            x = apps
            copy x to clipboard

        After this runs, pasting anywhere (Ctrl+V in any app) gives you
        the open-window list as plain text, one per line. The same pattern
        works for any variable - e.g. round-tripping the clipboard through
        a "fixed" version of itself: x = clipboard, do something that
        changes what x holds, then copy x to clipboard.

        WARNING: this overwrites the current clipboard contents. If a
        later step in the same script still needs the ORIGINAL clipboard
        text, read it into its own variable first (x = clipboard) before
        anything copies over it.

    execute x with start << end >> [timeout Ns]
        Finds the first "<<" in x, then the next ">>" after that, and runs
        whatever text sits between them as Python code - in its own
        process, with its printed output shown back in this log. This is
        for copying a document that has some free-form notes AND a code
        block in it, and running just the code part without manually
        cutting it out:

            (clipboard contents)
            bla bla bla, some notes here
            more notes
            <<
            print(6 * 7)
            <<
            bla bla, more notes after

            x = clipboard
            execute x with start << end >>

        The start/end markers don't have to be << >> - any bare word or
        "quoted string" works, e.g. execute x with start "###CODE###" end
        "###END###" if you'd rather use something less likely to appear
        by accident in your notes.

        Optional "timeout Ns" caps how long the extracted code is allowed
        to run before it's killed and treated as a failure (e.g. execute x
        with start << end >> timeout 10s). If omitted, it defaults to 60s -
        the extracted code always runs in its own subprocess, so a hang
        there can't freeze the IDE, but it also can't run forever unnoticed.

    WARNING - SECURITY: this runs whatever Python code is between your
    markers, with no sandboxing beyond it being a separate process. Only
    use this on clipboard content YOU put there and trust - never on text
    copied from a website, an email, a chat with someone else, or
    anywhere you haven't read every line of yourself. Copying a code
    block from an untrusted source and executing it is exactly how a lot
    of real-world attacks work.

    run x with start [start] end [end] [timeout Ns]
        Same marker-extraction as execute, but the extracted text is
        treated as ANOTHER .uiscript instead of raw Python - click/type/
        wait/tag/goto/if-goto/open app/etc. all work inside it, and it
        actually drives your real mouse/keyboard/screen, not a subprocess.
        Use this instead of execute when what you pasted is itself a
        uiscript snippet:

            (clipboard contents)
            bla bla, some notes
            [start]
            tag "loop"
            open app "sublime"
            wait 2s
            close app "sublime"
            goto "loop"
            [end]
            more notes after

            x = clipboard
            run x with start [start] end [end]

        The nested script gets its OWN tag table - a tag/goto pair inside
        the [start]..[end] block only jumps within that block, it can't
        see or collide with tags in your outer script. It DOES share your
        outer script's panic key: pressing it stops the nested run too,
        even mid-loop, since both watch the same stop signal.

        Optional "timeout Ns" caps how long the nested script is allowed
        to run before it's stopped and treated as a failure - useful for
        a nested 'tag'/'goto' loop or a 'wait until ... visible' that might
        otherwise poll forever:

            run x with start [start] end [end] timeout 30s

        With no timeout given, a nested run can only be ended by the panic
        key or by however long its own steps take - same as before this
        option existed. Hitting the timeout stops only the nested script
        (as an error your own 'on error' can catch, same as any other
        failed action) - the outer script carries on from the next line,
        it does NOT stop the whole run the way the panic key does.

        Same security note as execute applies: only run clipboard content
        you put there yourself.


GOTCHAS WORTH KNOWING
-----------------------
- "wait until image ... visible" / "click image ..." need opencv-python for
  reliable fuzzy matching (pip install opencv-python). Without it, matches
  must be pixel-exact, which real screenshots (DPI scaling, anti-aliasing,
  slight recompression) usually aren't - so images that are genuinely on
  screen can still fail to match. If a "wait until image" keeps timing out
  on something you can plainly see, this is the first thing to check.
- OCR ("click text" / "wait until text") needs Tesseract installed on your
  machine (not just the pytesseract Python package), and it's the least
  reliable piece here - screen text that's small, low-contrast, or an
  unusual font can get missed or misread. If a click keeps landing wrong,
  try switching that line to an image match instead.
  It now also automatically tries a couple of preprocessed versions of the
  screenshot (grayscale + autocontrast, and that inverted) if the plain
  screenshot doesn't turn up a match - this specifically fixes light-colored
  text on a mid/dark background (e.g. white text on a grey panel), which
  earlier versions could never find at all no matter how long they polled.
  If a piece of text still isn't being found, it's more likely to be small
  size or an unusual font at this point than its color.
- A different display scaling, browser zoom level, or OS theme can make a
  screenshot you took earlier stop matching. Re-paste a fresh screenshot if
  a script that used to work suddenly can't find something.
- Image paths are relative to your current working directory when run from
  the CLI, or to the script's own folder when run from the IDE.
- "close app" / "focus app" / "list apps" / "if app ... open" all need
  pip install pygetwindow.
- "app open" matching, like image/text matching, is a case-insensitive
  substring match against the window title - "notepad" matches
  "Untitled - Notepad", but a too-short or too-common substring can match
  more windows than you meant it to. Use "list apps" to check first.
- Mouse movement (used by "click text"/"click image"/"move to") is
  deliberately non-deterministic in both path and timing - it sometimes
  overshoots and self-corrects, sometimes glides straight there, and the
  per-step delay is randomized either way. It always ends on the exact
  coordinate you asked for, but if you're timing a script tightly around
  a click landing, budget a little slack rather than assuming a fixed
  duration.
- A multi-key combo for "press"/"at ... exit" doesn't strictly need quotes
  as long as it has no spaces in it - "press ctrl+shift+t" and
  press "ctrl+shift+t" parse identically, since this language only splits
  on whitespace, not on "+". Quoting it is the convention used throughout
  this guide (reads more clearly next to a bare single key like
  press esc), but it isn't enforced.
- "print" only opens the print dialog - it doesn't click the Print button
  for you. Give the dialog a moment to render before anything tries to
  interact with it (print and wait 1s and click text "Print"), or a fast
  follow-up action can fire before the dialog's actually up.
- "screenshot" always captures the full screen, never a single window or
  region - if you only need part of it, crop the saved file afterward.
- "copy x to clipboard" overwrites the clipboard. If you still need the
  clipboard's ORIGINAL contents later in the same script, capture it into
  its own variable (x = clipboard) before anything copies over it.
"""


class IDE(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("ui_auto - basic IDE")
        self.geometry("900x650")

        self.current_path = None
        self.icons_dir = os.path.join(os.getcwd(), "icons")
        os.makedirs(self.icons_dir, exist_ok=True)

        self.msg_queue = queue.Queue()
        self.stop_event = threading.Event()
        self.run_thread = None

        self._build_ui()
        self._poll_queue()

    # -- UI construction --------------------------------------------------

    def _build_ui(self):
        notebook = ttk.Notebook(self)
        notebook.pack(fill=tk.BOTH, expand=True)

        script_tab = tk.Frame(notebook)
        guide_tab = tk.Frame(notebook)
        notebook.add(script_tab, text="Script")
        notebook.add(guide_tab, text="Guide")

        self._build_script_tab(script_tab)
        self._build_guide_tab(guide_tab)

    def _build_script_tab(self, parent):
        toolbar = tk.Frame(parent)
        toolbar.pack(side=tk.TOP, fill=tk.X)

        tk.Button(toolbar, text="New", command=self.new_file).pack(side=tk.LEFT, padx=2, pady=4)
        tk.Button(toolbar, text="Open", command=self.open_file).pack(side=tk.LEFT, padx=2, pady=4)
        tk.Button(toolbar, text="Save", command=self.save_file).pack(side=tk.LEFT, padx=2, pady=4)
        tk.Button(toolbar, text="Paste Image", command=self.paste_image).pack(side=tk.LEFT, padx=2, pady=4)

        self.start_btn = tk.Button(
            toolbar, text="\u25b6 Start", bg="#2e7d32", fg="white",
            activebackground="#256428", command=self.start_run,
        )
        self.start_btn.pack(side=tk.LEFT, padx=(20, 2), pady=4)
        self.stop_btn = tk.Button(
            toolbar, text="\u25a0 Stop", bg="#b71c1c", fg="white",
            activebackground="#8f1515", command=self.stop_run, state=tk.DISABLED,
        )
        self.stop_btn.pack(side=tk.LEFT, padx=2, pady=4)

        self.status_var = tk.StringVar(value="idle")
        tk.Label(toolbar, textvariable=self.status_var).pack(side=tk.RIGHT, padx=8)

        paned = tk.PanedWindow(parent, orient=tk.VERTICAL, sashwidth=6)
        paned.pack(fill=tk.BOTH, expand=True)

        self.editor = scrolledtext.ScrolledText(paned, wrap=tk.NONE, undo=True, font=("Consolas", 11))
        self.editor.insert("1.0", EXAMPLE_SCRIPT)
        paned.add(self.editor, height=420)

        self.editor.tag_configure("comment", foreground="#6a9955")
        self.editor.tag_configure("string", foreground="#ce9178")
        self.editor.tag_configure("keyword", foreground="#569cd6")
        self.editor.bind("<KeyRelease>", lambda e: self._highlight())
        self.editor.bind("<Control-v>", self._on_ctrl_v)
        self._highlight()

        self.output = scrolledtext.ScrolledText(
            paned, wrap=tk.WORD, font=("Consolas", 10),
            bg="#1e1e1e", fg="#d4d4d4", state=tk.DISABLED,
        )
        paned.add(self.output, height=180)

    def _build_guide_tab(self, parent):
        guide = scrolledtext.ScrolledText(parent, wrap=tk.WORD, font=("Consolas", 10))
        guide.insert("1.0", GUIDE_TEXT)

        # Bold the ALL-CAPS section headers so it's scannable, not a wall of text.
        guide.tag_configure("header", font=("Consolas", 11, "bold"), foreground="#264d99")
        for lineno, line in enumerate(GUIDE_TEXT.splitlines(), start=1):
            stripped = line.strip()
            if stripped and stripped == stripped.upper() and any(c.isalpha() for c in stripped) and "=" not in stripped and "-" not in stripped:
                guide.tag_add("header", f"{lineno}.0", f"{lineno}.end")

        guide.config(state=tk.DISABLED)
        guide.pack(fill=tk.BOTH, expand=True)

    # -- file menu ----------------------------------------------------------

    def new_file(self):
        self.editor.delete("1.0", tk.END)
        self.current_path = None
        self.status_var.set("new file")

    def open_file(self):
        path = filedialog.askopenfilename(filetypes=[("uiscript", "*.uiscript"), ("All files", "*.*")])
        if not path:
            return
        with open(path, "r", encoding="utf-8") as f:
            content = f.read()
        self.editor.delete("1.0", tk.END)
        self.editor.insert("1.0", content)
        self.current_path = path
        self.icons_dir = os.path.join(os.path.dirname(path), "icons")
        os.makedirs(self.icons_dir, exist_ok=True)
        self._highlight()
        self.status_var.set(f"opened {os.path.basename(path)}")

    def save_file(self):
        path = self.current_path
        if not path:
            path = filedialog.asksaveasfilename(defaultextension=".uiscript", filetypes=[("uiscript", "*.uiscript")])
            if not path:
                return
            self.current_path = path
            self.icons_dir = os.path.join(os.path.dirname(path), "icons")
            os.makedirs(self.icons_dir, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(self.editor.get("1.0", tk.END))
        self.status_var.set(f"saved {os.path.basename(path)}")

    # -- image paste ------------------------------------------------------

    def _on_ctrl_v(self, event):
        if self.paste_image():
            return "break"  # swallow the default text-paste behavior
        return None  # not an image on the clipboard - let normal paste run

    def paste_image(self) -> bool:
        try:
            from PIL import ImageGrab
        except ImportError:
            messagebox.showerror("Missing dependency", "Image paste needs Pillow:\npip install pillow")
            return False
        img = ImageGrab.grabclipboard()
        if img is None or not hasattr(img, "save"):
            return False
        name = f"pasted_{datetime.datetime.now():%Y%m%d_%H%M%S}.png"
        full_path = os.path.join(self.icons_dir, name)
        img.save(full_path)
        base_dir = os.path.dirname(self.current_path) if self.current_path else os.getcwd()
        rel_path = os.path.relpath(full_path, base_dir).replace("\\", "/")
        self.editor.insert(tk.INSERT, f'"{rel_path}"')
        self._highlight()
        self.status_var.set(f"pasted image -> {rel_path}")
        return True

    # -- syntax highlight (best-effort, whole-buffer re-tag) -----------

    def _highlight(self):
        for tag in ("comment", "string", "keyword"):
            self.editor.tag_remove(tag, "1.0", tk.END)
        text = self.editor.get("1.0", tk.END)
        for lineno, line in enumerate(text.splitlines(), start=1):
            for m in _STRING_RE.finditer(line):
                self.editor.tag_add("string", f"{lineno}.{m.start()}", f"{lineno}.{m.end()}")
            cm = _COMMENT_RE.search(line)
            if cm:
                self.editor.tag_add("comment", f"{lineno}.{cm.start()}", f"{lineno}.end")
            for m in _WORD_RE.finditer(line):
                if m.group(0).lower() in KEYWORDS:
                    self.editor.tag_add("keyword", f"{lineno}.{m.start()}", f"{lineno}.{m.end()}")

    # -- run / stop -----------------------------------------------------

    def start_run(self):
        if self.run_thread and self.run_thread.is_alive():
            return
        text = self.editor.get("1.0", tk.END)
        try:
            script = parse_script(text)
        except ParseError as e:
            messagebox.showerror("Parse error", str(e))
            return

        self._clear_output()
        self.stop_event.clear()
        self.start_btn.config(state=tk.DISABLED)
        self.stop_btn.config(state=tk.NORMAL)
        self.status_var.set("running...")

        def worker():
            engine = Engine()
            try:
                engine.run(
                    script,
                    on_step=self._log_step,
                    on_log=self._log_message,
                    stop_event=self.stop_event,
                )
                self.msg_queue.put(("status", "done"))
            except StoppedError:
                self.msg_queue.put(("status", "stopped"))
            except Exception as e:  # noqa: BLE001 - surface any backend error to the log
                self.msg_queue.put(("error", str(e)))
                self.msg_queue.put(("status", "error"))

        self.run_thread = threading.Thread(target=worker, daemon=True)
        self.run_thread.start()

    def stop_run(self):
        self.stop_event.set()
        self.status_var.set("stopping...")

    def _log_step(self, action):
        self.msg_queue.put(("log", f"-> {action}"))

    def _log_message(self, message):
        # For informational output a handler wants to surface directly -
        # 'list apps' output, an 'execute'd subprocess's stdout, etc. -
        # rather than an Action being dispatched.
        self.msg_queue.put(("log", message))

    def _clear_output(self):
        self.output.config(state=tk.NORMAL)
        self.output.delete("1.0", tk.END)
        self.output.config(state=tk.DISABLED)

    def _append_output(self, text):
        self.output.config(state=tk.NORMAL)
        self.output.insert(tk.END, text + "\n")
        self.output.see(tk.END)
        self.output.config(state=tk.DISABLED)

    def _poll_queue(self):
        # Tkinter isn't thread-safe, so the worker thread only ever pushes
        # onto msg_queue - all widget updates happen here, on the main thread.
        try:
            while True:
                kind, payload = self.msg_queue.get_nowait()
                if kind == "log":
                    self._append_output(payload)
                elif kind == "error":
                    self._append_output(f"ERROR: {payload}")
                elif kind == "status":
                    self.status_var.set(payload)
                    if payload in ("done", "stopped", "error"):
                        self.start_btn.config(state=tk.NORMAL)
                        self.stop_btn.config(state=tk.DISABLED)
        except queue.Empty:
            pass
        self.after(80, self._poll_queue)


def main():
    IDE().mainloop()


if __name__ == "__main__":
    main()
