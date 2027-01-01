# ui_auto

A tiny interpreted DSL for UI automation, built so every moving part is a
swappable object behind a one- or two-method interface.

## Install (on the machine that will actually run scripts)

```
pip install pyautogui pillow
pip install opencv-python        # strongly recommended - without it, image matching needs
                                  # pixel-exact matches and will silently miss real screenshots
                                  # (see the "opencv-python" gotcha below if wait_until/click
                                  # image keeps timing out on something clearly on screen)
pip install pytesseract          # optional, only needed for "click text" / "wait until text"
pip install pynput               # optional, only needed for 'at <key> exit'
pip install pygetwindow          # optional, only needed for open/close/focus/list app
pip install pyperclip            # optional, only needed for '<var> = clipboard' / 'copy ... to clipboard'
```
`pytesseract` also needs the Tesseract binary installed separately (not just
the pip package) - see https://github.com/tesseract-ocr/tesseract.

## The script language

```
click win and wait 1s
type "brave" and wait 1s
click enter and wait until image "icons/brave_loaded.png" visible timeout 10s
click on text "search"
type "weather today" and click enter
```

- `//` starts a comment (also works mid-line, outside quotes)
- `and` chains multiple actions on one line, run in order
- `click win` / `click enter` — key presses
- `click text "..."` / `click on text "..."` — OCR-find text, click its center
- `click image "path.png"` / `click on image "..."` — template-match an image, click its center
- `move to X Y` / `move X Y` — move the mouse to that screen position without clicking; see "Mouse movement" below for how the path there behaves
- `scroll up [N]` / `scroll down [N]` — scroll at the current mouse position, N notches (default 3)
- `type "..."` — type a literal string
- `wait 1s` / `wait 1.5` — sleep
- `wait until image "..." visible [timeout Ns]` — poll until found (default timeout 15s)
- `wait until text "..." visible [timeout Ns]` — same, via OCR
- `press KEY` — press a single key (`press esc`) or hold a combo together (`press "ctrl+shift+t"`)
- `print` — shorthand for `press "ctrl+p"` (opens the print dialog; doesn't click Print for you)
- `screenshot "path.png"` — save a real full-screen PNG to that path
- `list apps` — log every open window's title
- `x = apps` — capture the open window titles into a variable, one per line
- `x = clipboard` — capture the current clipboard text into a variable
- `copy x to clipboard` — write a variable's text to the system clipboard
- `execute x with start <m> end <m> [timeout Ns]` — run extracted text as Python in a subprocess (default timeout 60s)
- `run x with start <m> end <m> [timeout Ns]` — run extracted text as a nested `.uiscript` (no timeout by default, i.e. unchanged behavior)

Run one:
```
python -m ui_auto.cli myscript.uiscript
```

## Architecture — why swapping is a one-liner

```
script text --> parser.py --> [Action, Action, ...] --> engine.py --> backend calls
```

`parser.py` only knows the grammar. It never touches pyautogui or anything
screen-related — it just produces `Action("click_text", {"target": "search"})`
style objects.

`engine.py` only knows how to route an `Action` to a handler method, and
each handler only knows how to call methods on `self.mouse`,
`self.keyboard`, `self.image_finder`, `self.text_finder`, `self.window`,
`self.panic_key`, `self.clipboard`, `self.code_runner`, `self.screenshot`
— never a concrete class.

`interfaces.py` defines what those roles have to look like:

| role           | interface     | required methods                          |
|----------------|----------------|--------------------------------------------|
| `mouse`        | `MouseMover`   | `move_to(x, y)`, `click(x=None, y=None)`, `scroll(amount)` |
| `keyboard`     | `Typer`/`KeyPresser` | `type_text(text)`, `press(key)` (single key or `"+"`-joined combo) |
| `image_finder` | `ImageFinder`  | `locate(path, timeout=0) -> box\|None`     |
| `text_finder`  | `TextFinder`   | `locate(text, timeout=0) -> box\|None`     |
| `window`       | `WindowManager`| `open_start_menu()`, `list_titles()`, `is_open(name)`, `close(name)`, `focus(name)` |
| `panic_key`    | `PanicKeyListener` | `start(key_spec, on_trigger) -> handle`, `stop(handle)` |
| `clipboard`    | `ClipboardReader`/`ClipboardWriter` | `read() -> str`, `write(text)` |
| `code_runner`  | `CodeRunner`   | `run(code, timeout=60) -> (stdout, stderr, returncode)` |
| `screenshot`   | `ScreenCapture` | `capture(path) -> path`                  |

`registry.py` just wires up the current default implementation for each
role. Nothing else in the codebase imports a backend class directly.

### Swapping in your future neural-net mouse mover

Write a class satisfying `MouseMover`:

```python
class NeuralMouseMover:
    def __init__(self, model):
        self.model = model

    def move_to(self, x, y):
        for px, py in self.model.plan_path(current_pos(), (x, y)):
            pyautogui.moveTo(px, py)

    def click(self, x=None, y=None):
        if x is not None:
            self.move_to(x, y)
        pyautogui.click()

    def scroll(self, amount):
        pyautogui.scroll(amount)
```

Then either:

```python
engine = Engine(mouse=NeuralMouseMover(my_model))
```

or swap mid-run:

```python
engine.mouse = NeuralMouseMover(my_model)
```

No changes to `parser.py`, `engine.py`, or any `.uiscript` file. Same story
for a better OCR engine (replace `text_finder`), a Linux/macOS window
manager (replace `window`), etc.

## Mouse movement - overshoot and correct

```
move to 640 400
scroll down 5
```

The default `MouseMover` (`backends/mouse.py`) never teleports in a straight
line. It glides along a randomized bezier curve with jittered per-step
timing, and on longer moves it will often overshoot the target by a small,
randomized amount - off to one side, not dead along the line to the target
- pause briefly, then make a short corrective glide onto the exact
coordinate. Short moves mostly skip this (there's not enough distance for
an overshoot to look like anything but noise). Either way, `move_to`
always ends up exactly on the coordinate you asked for - only the path
getting there varies, call to call.

`click text "..."` / `click on image "..."` move the mouse the same way
before clicking; `move to X Y` / `move X Y` does the move on its own,
with no click. `scroll up [N]` / `scroll down [N]` scrolls at the current
mouse position, N notches (default 3), split into a few smaller bursts
with short pauses rather than one flat motion.

If you're timing a script tightly around exactly when a click lands, note
that both the path and the per-step delay are randomized - budget some
slack rather than assuming a fixed duration.

## Clicking a shortcut / icon

There's no separate "shortcut" command — a desktop icon, a taskbar pin, a
toolbar button, all get clicked the same way as anything else on screen:
by image or by its visible text label.

**By image** (most reliable for icons with no visible label):

```
click image "icons/pasted_20260101_120000.png"
```

Get that path by pasting a screenshot straight into the IDE (see "Basic
IDE" below) — Ctrl+V drops in a working relative path automatically. Most
desktop icons need a double-click to open:

```
click image "icons/pasted_....png" and wait 0.1s and click image "icons/pasted_....png"
```

**By visible text label** (e.g. an icon captioned "Notepad"):

```
click text "Notepad"
```

Uses OCR to find that word on screen. Only works if the label is real
on-screen text, legible, and specific enough not to match something else.

If the icon might not be there yet (e.g. right after opening a folder),
pair either method with `wait until` so the click doesn't fire too early:

```
wait until image "icons/pasted_....png" visible timeout 10s
click image "icons/pasted_....png"
```

## Pressing keys and shortcuts

```
press esc
press f5
press "ctrl+shift+t"
print
```

`press KEY` presses a single key (bare word) or holds several down together
(a quoted `"+"`-joined combo — same syntax as the panic key). Use it for
anything `click win`/`click enter` don't already cover: closing a tab
(`press "ctrl+w"`), undo (`press "ctrl+z"`), switching windows
(`press "alt+tab"`), refreshing (`press f5`).

`print` is shorthand for `press "ctrl+p"` — it opens the print dialog, it
doesn't click the Print button for you, since that button's position
differs per app. Chain a `wait` and a click if you want the whole thing
unattended:

```
print and wait 1s
click text "Print"
```

## Screenshots

```
screenshot "shot.png"
screenshot "captures/before_click.png"
```

Saves a real full-screen PNG to that path (any parent folders are created
for you). This is a direct pixel grab via `pyautogui.screenshot()`, not a
simulated PrtScn keypress — a fake PrtScn depends on whatever's bound to
that key on the machine running the script (usually the OS's own
Snipping/clipboard handler), which is unreliable to fake and sometimes does
nothing at all. A direct capture works the same way on every machine.
Note it always grabs the whole screen, not a single window or region — crop
the file afterward if you only need part of it.

## App control - open / close / focus / list

```
open app "notepad"          // same win-key-search-enter pattern as before
close app "notepad"         // closes every window whose title contains "notepad"
focus app "edge"             // brings the first match to the front
list apps                    // logs every currently open window's title
```

`close`/`focus`/`list` are real window control, not screen-scraping — they
use actual window titles via `pygetwindow`, so they don't depend on OCR or
image matching at all. `close` on nothing found just logs that there was
nothing to do; `focus` on nothing found stops the script with an error,
since there's no sensible way to "focus nothing." Matching is a
case-insensitive substring against the window title — use `list apps`
first if you're not sure what a name will actually match.

Needs: `pip install pygetwindow`

`list apps` only logs the titles — it doesn't save them anywhere. If you
want that list as data to use later in the script (not just print it), use
`x = apps` — see "Variables, clipboard, and running code" below.

## Conditionals - "if ... goto"

```
if image "icons/x.png" visible goto "somewhere"
if not app "notepad" open goto "somewhere"
if text "Search" visible goto "somewhere"
```

No if/else block — it's a conditional jump: if the condition is true, jump
to the tag; otherwise fall through to the next line. The main use is
skipping redundant work:

```
if app "notepad" open goto "already_open"
open app "notepad"
tag "already_open"
type "this runs either way"
```

## Error handling - "on error"

```
on error goto "handle_failure"
on error continue
on error stop
```

By default, when an action fails (a `click text`/`click image` target isn't
on screen, a `wait until ... visible` times out, `focus app` finds no
matching window, `execute` exits non-zero, etc), the whole run stops right
there. `on error ...` changes that for everything *after* it in the script:

```
on error goto "handle_failure"
click text "Submit" 
type "done" and click enter
goto "after"

tag "handle_failure"
copy error to clipboard   // the failed action's error message
screenshot "out/failure.png"

tag "after"
```

- **`on error goto "tag"`** - on failure, jump straight to that tag instead
  of stopping, same as a manual `goto`.
- **`on error continue`** - on failure, skip whatever's left on that line
  and move on to the next one.
- **`on error stop`** - go back to the default: an error ends the run. Use
  this to turn handling off again partway through a script (e.g. around one
  risky block only).

Either way, the failed action's message is stashed in a built-in variable
called `error`, so you can read it like any other variable - `copy error to
clipboard`, or feed it into `execute`/`run` between markers. It's
overwritten by the next handled error.

Only the kind of error a script author would reasonably want to react to is
caught this way (`ActionError` - not found, timed out, non-zero exit, and
so on). The panic key (`at ... exit`) still stops the run immediately no
matter what `on error` is set to.

## Variables, clipboard, and running code

```
x = clipboard
x = apps
copy x to clipboard
execute x with start << end >>
```

`x = clipboard` reads the clipboard into a variable. `x = apps` reads the
currently open window titles into a variable instead, one per line — the
same list `list apps` prints, but captured as text you can actually do
something with rather than it just scrolling past in the log.

`copy x to clipboard` writes a variable's text to the system clipboard,
replacing whatever was there. This is the whole "capture a list of apps,
then copy it to my clipboard" workflow:

```
x = apps
copy x to clipboard
```

After that runs, pasting anywhere gives you the open-window list as plain
text. The same pattern works for any variable, however it was set.

**Note:** `copy x to clipboard` overwrites the clipboard. If a later step
in the same script still needs the *original* clipboard contents, read it
into its own variable (`x = clipboard`) before anything copies over it.

`execute x with start <start> end <end> [timeout Ns]` finds the first
`<start>` marker in `x`, then the next `<end>` marker after that, and runs
whatever's between them as Python — in its own subprocess, with its output
streamed back into the log. Built for copying a document that mixes
free-form notes and a code block, and running just the code without
manually cutting it out. `timeout` caps how long the subprocess is allowed
to run before it's killed and reported as a failure; defaults to 60s if
omitted.

**Security note:** this executes arbitrary Python from whatever's on your
clipboard, with no sandboxing beyond ordinary process isolation. Only point
it at clipboard content you put there yourself and have read — never at
text copied from a website, email, or chat with someone else.

If what's between your markers is itself a `.uiscript` snippet rather than
Python, use `run` instead of `execute`:

```
x = clipboard
run x with start [start] end [end]
run x with start [start] end [end] timeout 30s
```

Same marker-extraction, but the extracted text is parsed and run as a
nested `.uiscript` — `click`/`type`/`wait`/`tag`/`goto`/`if...goto`/`open
app`/etc. all work inside it, driving your real mouse/keyboard/screen
directly (no subprocess). The nested script gets its own tag table, so a
`tag`/`goto` pair inside the block is scoped to that block and can't
collide with tags in your outer script — but it does share your outer
script's panic key, so pressing it stops the nested run too, even
mid-`goto`-loop. Same rule applies: only `run` clipboard content you put
there yourself.

Optional `timeout Ns` caps how long the nested script is allowed to run —
useful since a nested `tag`/`goto` loop or a `wait until ... visible` with
nothing ever appearing could otherwise run indefinitely with no built-in
way to stop it short of the panic key. When the deadline passes, only the
nested run is stopped; it's reported as an ordinary `ActionError` (so your
own `on error` can catch it, same as any other failure) and the *outer*
script continues from the next line — a timeout does not stop the whole
run the way the panic key does. With no `timeout` given, behavior is
unchanged from before this option existed.

## Loops - "tag" / "goto"

```
tag "loop_start"
...
goto "loop_start"
```

`tag "name"` marks a jump target; `goto "name"` jumps straight there,
forward or backward. Every `goto`'s target is validated when the script is
parsed (i.e. the moment you click Start), so a typo'd tag name is caught
before anything on screen moves — the same way an unknown command is.

There's no counter or condition built in — it's a plain unconditional jump.
The realistic pattern is a loop guarded by the panic key:

```
at p exit

tag "poll"
wait until image "icons/notification.png" visible timeout 2s
goto "poll"
```

That polls forever until you press `p`. (If the image is never found,
`wait until ... visible` raises an error and stops the script rather than
looping by itself — the loop above only keeps going because it succeeds
each time within its short timeout.)

## Panic key - "at KEY exit"

```
at p exit
at "ctrl+shift+p" exit
```

Put this near the top of a script. From then on, pressing that key (or key
combo) **at any time** — even if a different window has focus, since it's
what the script is controlling — stops the run immediately, including
mid-`wait` and mid-`wait until ... visible` polling, not just between lines.

Needs: `pip install pynput` (only if you actually use `at ... exit` — it's
imported lazily).

Separately, pyautogui's built-in fail-safe is always on: slam the mouse into
any screen corner and the run aborts too, no script line required. The panic
key is for when your hands are on the keyboard, not the mouse.

## Basic IDE

A minimal desktop editor for `.uiscript` files, so you're not hand-editing
text files and switching to a terminal to run them:

```
pip install pillow   # needed for clipboard image paste
pip install pynput   # needed only if a script uses 'at <key> exit'
python -m ui_auto.ide
```

It now has two tabs: **Script** (the editor + run controls, as before) and
**Guide** — a full plain-English reference of every command variant, since
that's the whole DSL and there's no reason to make you memorize it.

- Write your script in the top pane.
- **Ctrl+V** (or the "Paste Image" button): if the clipboard holds an image
  (e.g. you just pressed a screenshot-to-clipboard shortcut), it's saved into
  an `icons/` folder next to your script and its quoted path is dropped in at
  the cursor - so screenshotting a button and getting
  `"icons/pasted_20260101_120000.png"` in your script is one keystroke. If
  the clipboard doesn't hold an image, Ctrl+V does a normal text paste.
- **▶ Start** parses the script first (catching typos before anything moves)
  and then runs it for real through `Engine()`, in a background thread so the
  window stays responsive. Each action is streamed into the log pane below as
  it runs.
- **■ Stop** requests cancellation between actions. It's best-effort: it can't
  interrupt mid mouse-movement or mid an image/text poll already in flight,
  but it does check during an explicit `wait N`, so long waits are cancellable.

This has to be a real desktop app, not a browser artifact — actually moving
your mouse and reading your clipboard requires OS-level access that a
sandboxed web page never gets.

## Gotchas worth knowing

- OCR (`click text` / `wait until text`) automatically retries a couple of
  preprocessed versions of the screenshot — grayscale with contrast
  stretched to the full range, and that same image inverted — if the plain
  screenshot doesn't find a match. This specifically fixes light-colored
  text on a mid/dark background (e.g. white text on a grey panel), which
  Tesseract otherwise misses entirely no matter how long you poll, since
  it's tuned for dark text on a light background. If text still isn't
  found after that, the more likely culprits are small font size, an
  unusual typeface, or the label not actually being real on-screen text
  (an icon glyph, for instance) — try an image match instead.
- A multi-key combo for `press` / `at ... exit` doesn't strictly need
  quotes as long as it has no spaces in it — `press ctrl+shift+t` and
  `press "ctrl+shift+t"` parse identically, since this DSL only splits
  tokens on whitespace, not on `+`. Quoting it is still the convention
  used throughout this doc (it reads more clearly next to a bare single
  key like `press esc`), but it isn't enforced by the parser.
- `print` only opens the print dialog — it doesn't click the Print button.
  Give the dialog a moment before anything tries to interact with it
  (`print and wait 1s and click text "Print"`), or a fast follow-up action
  can fire before the dialog's actually up.
- `screenshot` always captures the full screen, never a single window or
  region.
- `copy x to clipboard` overwrites the clipboard — capture the original
  first (`x = clipboard`) if a later step still needs it.

## Testing without a real screen

`test_smoke.py` runs the example script through the engine with fake
backends that just print what they were called with — useful for CI or for
sanity-checking parser changes without needing an actual display.
