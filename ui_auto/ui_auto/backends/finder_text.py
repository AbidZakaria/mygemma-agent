"""
Default TextFinder: OCR via pytesseract. Requires the Tesseract binary
installed on the machine (not just the Python wrapper) - see
https://github.com/tesseract-ocr/tesseract for platform install instructions.

Note: on a HiDPI display, pyautogui.screenshot() coordinates and actual
click coordinates can disagree unless DPI awareness is set correctly for
the process. If clicks land offset from where OCR found the text, that's
almost always the cause - worth its own backend-level fix rather than a
workaround in the engine.

Tesseract is tuned for the "normal document" case - dark text on a light
background - and gets noticeably worse the further a screenshot is from
that, which matters a lot for UI screenshots specifically: light-colored
text on a mid or dark background (white text on a grey panel, a light
label on a dark toolbar, etc) is extremely common in real UIs and an
earlier version of this finder handed Tesseract the raw screenshot with no
preprocessing at all, so it would silently just never find that text - not
an error, `locate()` would poll for the full timeout and return None as if
the text genuinely wasn't there. `locate()` now also tries a couple of
preprocessed variants of the same screenshot (see `_variants`) before
giving up on a given poll, which covers that case without needing any new
dependency - Pillow's `ImageOps` is already available since Pillow is a
hard requirement of the whole package.
"""
import time

import pyautogui
from PIL import ImageOps


class OCRTextFinder:
    def __init__(self, poll_interval: float = 0.3):
        self.poll_interval = poll_interval

    def _variants(self, screenshot):
        """
        Yield the same screenshot in a few different forms to run OCR
        against, cheapest/most-common-case first, so a screenshot that
        already looks like normal dark-on-light text (the large majority
        of them) only ever pays for one OCR pass:

        1. the raw screenshot, unmodified - already correct whenever the
           text is reasonably dark on a reasonably light background.
        2. grayscale + autocontrast - stretches whatever contrast exists
           between text and background out to the full black-to-white
           range. Fixes low-contrast combinations (e.g. mid-grey text on
           a slightly lighter grey background) regardless of which side
           happens to be the lighter one.
        3. the autocontrasted image, inverted - flips which side is dark
           and which is light, turning light text on a darker background
           (white text on a grey bg, a light label on a dark toolbar)
           into the dark-text-on-light-background shape Tesseract is
           actually tuned for. This is the specific case the raw
           screenshot alone cannot detect no matter how long it's polled.

        None of these resize the image, so a box found in any variant is
        still in the same coordinate space as the original screenshot -
        safe to click on directly.
        """
        yield screenshot
        gray = ImageOps.grayscale(screenshot)
        gray = ImageOps.autocontrast(gray, cutoff=1)
        yield gray
        yield ImageOps.invert(gray)

    def _find_in(self, image, needle: str):
        import pytesseract  # imported lazily so the package doesn't hard-require it

        data = pytesseract.image_to_data(image, output_type=pytesseract.Output.DICT)
        for i, word in enumerate(data["text"]):
            w = word.strip().lower()
            if w and (w == needle or needle in w):
                return (data["left"][i], data["top"][i], data["width"][i], data["height"][i])
        return None

    def locate(self, text: str, timeout: float = 0.0):
        needle = text.strip().lower()
        deadline = time.time() + timeout
        while True:
            screenshot = pyautogui.screenshot()
            for image in self._variants(screenshot):
                box = self._find_in(image, needle)
                if box is not None:
                    return box
            if time.time() >= deadline:
                return None
            time.sleep(self.poll_interval)
