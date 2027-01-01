"""
Exercises the OCRTextFinder preprocessing fix in isolation, with fake
pyautogui.screenshot() and a fake pytesseract module - no real screen or
Tesseract install needed, and no dependency on test order/import caching
since everything's injected fresh via monkeypatching.

The bug being tested: before this change, OCRTextFinder.locate() ran
Tesseract against the raw screenshot only. Tesseract is tuned for dark
text on a light background, so light-colored text on a mid/dark background
(the reported case: white text on a grey UI panel) was never found, no
matter how long 'wait until text ... visible' polled - it would just
silently time out. The fix tries a couple of preprocessed variants
(grayscale+autocontrast, then that inverted) before giving up.
"""
import sys
import types

from ui_auto.backends.finder_text import OCRTextFinder


class _FakeScreenshot:
    """Stands in for the PIL.Image.Image returned by pyautogui.screenshot().
    Distinguishable per-variant via a 'kind' tag rather than real pixels,
    since these tests care about *which preprocessed image* the match was
    found in, not about actually running OCR."""
    def __init__(self, kind="raw"):
        self.kind = kind


def _install_fake_pil_ops(monkeypatch_grayscale_kind="gray", monkeypatch_invert_suffix="-inverted"):
    """
    finder_text._variants() calls PIL.ImageOps.grayscale/autocontrast/invert
    on a real screenshot. Since our fake screenshot isn't a real image, we
    replace those three functions for the duration of a test with ones that
    just re-tag a _FakeScreenshot with what was done to it, so a test can
    assert on '.kind' to know which variant produced a match.
    """
    from ui_auto.backends import finder_text as ft_module

    def fake_grayscale(img):
        return _FakeScreenshot(img.kind + "+grayscale")

    def fake_autocontrast(img, cutoff=0):
        return _FakeScreenshot(img.kind + "+autocontrast")

    def fake_invert(img):
        return _FakeScreenshot(img.kind + "+inverted")

    ft_module.ImageOps.grayscale = fake_grayscale
    ft_module.ImageOps.autocontrast = fake_autocontrast
    ft_module.ImageOps.invert = fake_invert


def _install_fake_pytesseract(found_in_kinds):
    """
    Injects a fake 'pytesseract' module into sys.modules (finder_text
    imports it lazily inside locate(), so this only has to exist by the
    time locate() actually runs). image_to_data() reports a match for
    'target' only when called with an image whose .kind is in
    found_in_kinds - simulating "Tesseract can only read this particular
    preprocessed version of the screenshot".
    """
    fake_module = types.ModuleType("pytesseract")

    class _Output:
        DICT = "dict"

    def fake_image_to_data(image, output_type=None):
        if image.kind in found_in_kinds:
            return {"text": ["", "target", ""], "left": [0, 42, 0], "top": [0, 84, 0],
                    "width": [0, 30, 0], "height": [0, 12, 0]}
        return {"text": [], "left": [], "top": [], "width": [], "height": []}

    fake_module.image_to_data = fake_image_to_data
    fake_module.Output = _Output
    sys.modules["pytesseract"] = fake_module


def test_finds_text_on_the_raw_screenshot_without_needing_any_preprocessing():
    # The common case: normal dark-on-light text. Should match on the very
    # first (cheapest) variant, with no preprocessing needed at all.
    _install_fake_pil_ops()
    _install_fake_pytesseract(found_in_kinds={"raw"})
    finder = OCRTextFinder()
    finder_module_screenshot = _FakeScreenshot("raw")

    import ui_auto.backends.finder_text as ft_module
    ft_module.pyautogui.screenshot = lambda: finder_module_screenshot

    box = finder.locate("target")
    assert box == (42, 84, 30, 12)
    print("OK: plain dark-on-light text is still found on the first (raw) pass, as before")


def test_finds_light_text_on_a_darker_background_via_the_inverted_variant():
    # The reported bug: white text on a grey background. Simulate Tesseract
    # only being able to read the grayscale+autocontrast+inverted version -
    # i.e. the raw screenshot alone (the old behavior) would never find it.
    _install_fake_pil_ops()
    _install_fake_pytesseract(found_in_kinds={"raw+grayscale+autocontrast+inverted"})
    finder = OCRTextFinder()

    import ui_auto.backends.finder_text as ft_module
    ft_module.pyautogui.screenshot = lambda: _FakeScreenshot("raw")

    box = finder.locate("target")
    assert box == (42, 84, 30, 12), (
        "expected locate() to fall through to the inverted grayscale variant "
        "and find text that only shows up there (e.g. light text on a "
        "darker background) - this is exactly the bug being fixed"
    )
    print("OK: text only visible after grayscale+autocontrast+invert (e.g. white-on-grey) is now found")


def test_returns_none_when_no_variant_finds_the_text():
    _install_fake_pil_ops()
    _install_fake_pytesseract(found_in_kinds=set())  # never matches, in any variant
    finder = OCRTextFinder(poll_interval=0.01)

    import ui_auto.backends.finder_text as ft_module
    ft_module.pyautogui.screenshot = lambda: _FakeScreenshot("raw")

    box = finder.locate("target", timeout=0.03)
    assert box is None
    print("OK: locate() still correctly reports 'not found' when no variant matches")


def main():
    test_finds_text_on_the_raw_screenshot_without_needing_any_preprocessing()
    test_finds_light_text_on_a_darker_background_via_the_inverted_variant()
    test_returns_none_when_no_variant_finds_the_text()
    print("\nOK: all OCR text-finder tests passed against a fake pytesseract/screenshot.")


if __name__ == "__main__":
    main()
