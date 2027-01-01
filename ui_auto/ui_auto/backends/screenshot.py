"""
Default ScreenCapture: a real full-screen bitmap via pyautogui.screenshot(),
not a simulated PrtScn keypress.

PrtScn (or Win+PrtScn) only works if something is actually listening for it
- normally Windows' own Snipping/clipboard handler - so faking that keypress
from a script is unreliable: it depends on OS settings the script has no
visibility into, and on some machines it silently does nothing. Asking
pyautogui to grab the screen pixels directly and write them to a file
works the same way on every machine, with no dependency on what's bound to
PrtScn there.
"""
import os


class PyautoguiScreenCapture:
    def capture(self, path: str) -> str:
        import pyautogui

        directory = os.path.dirname(path)
        if directory:
            os.makedirs(directory, exist_ok=True)
        image = pyautogui.screenshot()
        image.save(path)
        return path
