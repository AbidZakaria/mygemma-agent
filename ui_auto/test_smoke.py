"""
Runs the example script through the Engine with fake backends that just log
calls, instead of the real pyautogui/pytesseract ones. Proves the parser and
dispatch wiring works, and doubles as a template for how easy it is to swap
in your own backend (this IS a from-scratch backend swap, just for testing
instead of a neural net).
"""
from ui_auto.engine import Engine


class FakeMouse:
    def move_to(self, x, y):
        print(f"  [mouse] move_to({x}, {y})")

    def click(self, x=None, y=None):
        print(f"  [mouse] click({x}, {y})")

    def scroll(self, amount):
        print(f"  [mouse] scroll({amount})")


class FakeKeyboard:
    def type_text(self, text):
        print(f"  [keyboard] type_text({text!r})")

    def press(self, key):
        print(f"  [keyboard] press({key!r})")


class FakeImageFinder:
    def locate(self, path, timeout=0.0):
        print(f"  [image_finder] locate({path!r}, timeout={timeout}) -> (100, 100, 40, 40)")
        return (100, 100, 40, 40)


class FakeTextFinder:
    def locate(self, text, timeout=0.0):
        print(f"  [text_finder] locate({text!r}, timeout={timeout}) -> (200, 300, 60, 20)")
        return (200, 300, 60, 20)


class FakeWindow:
    def __init__(self, open_titles=None):
        self.open_titles = list(open_titles or [])
        self.closed = []
        self.focused = []

    def open_start_menu(self):
        print("  [window] open_start_menu()")

    def list_titles(self):
        return list(self.open_titles)

    def is_open(self, name_substring):
        needle = name_substring.lower()
        return any(needle in t.lower() for t in self.open_titles)

    def close(self, name_substring):
        needle = name_substring.lower()
        matches = [t for t in self.open_titles if needle in t.lower()]
        for t in matches:
            self.open_titles.remove(t)
            self.closed.append(t)
        return len(matches)

    def focus(self, name_substring):
        needle = name_substring.lower()
        matches = [t for t in self.open_titles if needle in t.lower()]
        if not matches:
            return False
        self.focused.append(matches[0])
        return True


class FakeClipboard:
    def __init__(self, text=""):
        self.text = text

    def read(self):
        return self.text

    def write(self, text):
        self.text = text


class FakeScreenshot:
    """Records what path it was asked to save to instead of grabbing a real
    screen (there isn't one in a test/CI environment)."""
    def __init__(self):
        self.saved = []

    def capture(self, path):
        self.saved.append(path)
        print(f"  [screenshot] capture({path!r})")
        return path


class FakeCodeRunner:
    """Records what it was asked to run (and with what timeout) instead of
    spawning a real subprocess."""
    def __init__(self, stdout="", stderr="", returncode=0):
        self.stdout, self.stderr, self.returncode = stdout, stderr, returncode
        self.ran = []
        self.timeouts = []

    def run(self, code, timeout=60.0):
        self.ran.append(code)
        self.timeouts.append(timeout)
        return self.stdout, self.stderr, self.returncode


class FakePanicKey:
    """Lets us test the 'at <key> exit' wiring without needing real pynput
    or a real keyboard - start() just remembers the callback so a test can
    fire it manually."""
    def __init__(self):
        self.triggered_with = None
        self.stopped = False

    def start(self, key_spec, on_trigger):
        print(f"  [panic_key] start({key_spec!r})")
        self.triggered_with = on_trigger
        return "fake-handle"

    def stop(self, handle):
        print(f"  [panic_key] stop({handle!r})")
        self.stopped = True


def main():
    engine = Engine(
        mouse=FakeMouse(),
        keyboard=FakeKeyboard(),
        image_finder=FakeImageFinder(),
        text_finder=FakeTextFinder(),
        window=FakeWindow(),
    )
    engine.run_file("example_open_brave.uiscript")
    print("\nOK: script parsed and executed against fake backends with no errors.")


if __name__ == "__main__":
    main()
