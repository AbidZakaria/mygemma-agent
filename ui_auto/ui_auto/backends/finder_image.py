"""
Default ImageFinder: template matching via pyautogui.locateOnScreen.

Fuzzy matching (the `confidence=` argument) needs opencv-python. Without it,
pyscreeze (which pyautogui delegates to) raises:

    NotImplementedError: The confidence keyword argument is only available
    if OpenCV is installed.

An earlier version of this file caught *any* exception here and treated it
as "not found yet", which silently ate that error on every single poll -
every wait_until/click_image would just time out with zero indication of
why, even though the icon was genuinely on screen the whole time. This
version only swallows the one exception that actually means "not found
yet" (ImageNotFoundException) and lets everything else - missing opencv,
a bad/missing file path, a corrupt image - propagate as a real, visible
error instead.
"""
import time

import pyautogui

try:
    import cv2  # noqa: F401
    _HAS_OPENCV = True
except ImportError:
    _HAS_OPENCV = False

_warned_no_opencv = False


class TemplateImageFinder:
    def __init__(self, confidence: float = 0.85, poll_interval: float = 0.3):
        self.confidence = confidence
        self.poll_interval = poll_interval
        global _warned_no_opencv
        if not _HAS_OPENCV and not _warned_no_opencv:
            _warned_no_opencv = True
            print(
                "[ui_auto] opencv-python isn't installed, so image matching "
                "falls back to an exact pixel match instead of fuzzy "
                "matching - much more likely to miss on a real screenshot "
                "(DPI scaling, anti-aliasing, slight recompression). "
                "Run: pip install opencv-python"
            )

    def locate(self, path: str, timeout: float = 0.0):
        deadline = time.time() + timeout
        while True:
            box = self._try_once(path)
            if box is not None:
                return tuple(box)
            if time.time() >= deadline:
                return None
            time.sleep(self.poll_interval)

    def _try_once(self, path: str):
        try:
            if _HAS_OPENCV:
                return pyautogui.locateOnScreen(path, confidence=self.confidence)
            return pyautogui.locateOnScreen(path)
        except pyautogui.ImageNotFoundException:
            return None  # expected while polling - genuinely not on screen yet
