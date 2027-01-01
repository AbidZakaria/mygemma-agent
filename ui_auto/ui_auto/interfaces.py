"""
The entire "absurdly modular" promise lives in this file.

Each capability the engine needs is a Protocol with the smallest possible
surface area. Anything that implements the right method signatures IS a
valid backend - no base class to inherit from, no registration boilerplate.

To swap in your future neural-net mouse mover, you just need a class with
move_to(x, y) and click(x, y). Then:

    engine.mouse = MyNeuralMouseMover()

That's the whole integration. Nothing else in the codebase needs to change,
because parser.py and engine.py only ever talk to these interfaces, never
to a concrete backend class.
"""
from typing import List, Optional, Protocol, Tuple

# A "box" is (left, top, width, height) in screen pixels - the same shape
# pyautogui.locateOnScreen and pytesseract both use, so backends can return
# it directly without translation.
Box = Tuple[int, int, int, int]


class MouseMover(Protocol):
    def move_to(self, x: int, y: int) -> None:
        """Move the cursor to (x, y). Implementation decides how 'natural'."""
        ...

    def click(self, x: Optional[int] = None, y: Optional[int] = None) -> None:
        """Click at (x, y), or at the current position if x/y are None."""
        ...

    def scroll(self, amount: int) -> None:
        """
        Scroll by `amount` notches: positive scrolls up, negative scrolls
        down (same sign convention as pyautogui.scroll). Implementation
        decides pacing - a single call or several smaller bursts.
        """
        ...


class Typer(Protocol):
    def type_text(self, text: str) -> None:
        """Type a string. Implementation decides pacing/jitter."""
        ...


class KeyPresser(Protocol):
    def press(self, key: str) -> None:
        """
        Press a single named key ('enter', 'win', 'tab', 'esc') or a
        '+'-joined combo held together ('ctrl+shift+t'), same syntax as the
        panic key spec.
        """
        ...


class ImageFinder(Protocol):
    def locate(self, path: str, timeout: float = 0.0) -> Optional[Box]:
        """
        Find `path` (an image file) on screen. Poll until `timeout` seconds
        elapse. Return a Box or None if never found.
        """
        ...


class TextFinder(Protocol):
    def locate(self, text: str, timeout: float = 0.0) -> Optional[Box]:
        """Same contract as ImageFinder, but searching for on-screen text."""
        ...


class WindowManager(Protocol):
    def open_start_menu(self) -> None:
        ...

    def list_titles(self) -> List[str]:
        """All current window titles (non-empty only)."""
        ...

    def is_open(self, name_substring: str) -> bool:
        """Whether any window's title contains name_substring (case-insensitive)."""
        ...

    def close(self, name_substring: str) -> int:
        """Close every window whose title contains name_substring. Returns how many."""
        ...

    def focus(self, name_substring: str) -> bool:
        """Bring the first matching window to the front. Returns whether one was found."""
        ...


class PanicKeyListener(Protocol):
    def start(self, key_spec: str, on_trigger) -> object:
        """
        Start listening globally (even when the target app has focus, not
        this script) for key_spec - a single key name ('p', 'esc', 'f5') or
        a '+'-joined combo ('ctrl+shift+p'). Call on_trigger() with no
        arguments the moment it's pressed. Return an opaque handle to pass
        to stop().
        """
        ...

    def stop(self, handle: object) -> None:
        """Stop a listener previously returned by start()."""
        ...


class ClipboardReader(Protocol):
    def read(self) -> str:
        """Return the current clipboard text (empty string if there isn't any)."""
        ...


class ClipboardWriter(Protocol):
    def write(self, text: str) -> None:
        """Replace the current clipboard contents with `text`."""
        ...


class ScreenCapture(Protocol):
    def capture(self, path: str) -> str:
        """
        Save a full-screen screenshot to `path` (any parent directories are
        created if needed). Return the path written.
        """
        ...


class CodeRunner(Protocol):
    def run(self, code: str, timeout: float = 60.0) -> Tuple[str, str, int]:
        """Run `code`. Return (stdout, stderr, returncode)."""
        ...
