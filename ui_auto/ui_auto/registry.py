"""
Default backend factories. This is the ONLY file that knows the concrete
default implementations exist. Engine just calls these if you don't pass
your own backend in - swap by either:

  1. engine = Engine(mouse=MyNeuralMouseMover())          # at construction
  2. engine.mouse = MyNeuralMouseMover()                  # any time after

Imports are lazy (inside the functions) so that, e.g., importing the OCR
finder doesn't force pytesseract to be installed if you never use it.
"""


def default_mouse():
    from .backends.mouse import NaturalMouseMover
    return NaturalMouseMover()


def default_keyboard():
    from .backends.keyboard import NaturalTyper
    return NaturalTyper()


def default_image_finder():
    from .backends.finder_image import TemplateImageFinder
    return TemplateImageFinder()


def default_text_finder():
    from .backends.finder_text import OCRTextFinder
    return OCRTextFinder()


def default_window():
    from .backends.window import WindowsWindowManager
    return WindowsWindowManager()


def default_panic_key():
    from .backends.panic import PynputPanicKey
    return PynputPanicKey()


def default_clipboard():
    from .backends.clipboard import PyperclipReader
    return PyperclipReader()


def default_code_runner():
    from .backends.code_runner import SubprocessPythonRunner
    return SubprocessPythonRunner()


def default_screenshot():
    from .backends.screenshot import PyautoguiScreenCapture
    return PyautoguiScreenCapture()
