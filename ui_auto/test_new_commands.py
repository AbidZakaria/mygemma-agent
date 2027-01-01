"""
Exercises everything added in this change: the pyautogui.PAUSE=0 fix, and
the new 'press', 'print', 'screenshot', 'x = apps', 'copy x to clipboard'
commands - parser -> engine dispatch, against fake backends (no real
screen/keyboard/clipboard needed).
"""
from ui_auto.engine import Engine
from ui_auto.parser import parse_script
from test_smoke import (
    FakeClipboard,
    FakeImageFinder,
    FakeKeyboard,
    FakeMouse,
    FakePanicKey,
    FakeScreenshot,
    FakeTextFinder,
    FakeWindow,
)


def _new_engine(window_titles=None, clipboard_text=""):
    return Engine(
        mouse=FakeMouse(),
        keyboard=FakeKeyboard(),
        image_finder=FakeImageFinder(),
        text_finder=FakeTextFinder(),
        window=FakeWindow(window_titles or []),
        panic_key=FakePanicKey(),
        clipboard=FakeClipboard(clipboard_text),
        screenshot=FakeScreenshot(),
    )


def test_pause_is_disabled():
    import pyautogui

    from ui_auto.backends import keyboard as kb_module
    from ui_auto.backends import mouse as mouse_module

    # Importing the backend modules is what sets pyautogui.PAUSE = 0 - this
    # is the actual fix for the "choppy" movement (see backends/mouse.py's
    # module docstring). Re-check it here so a future edit can't silently
    # reintroduce the default 0.1s pause.
    assert pyautogui.PAUSE == 0, "pyautogui.PAUSE should be 0 - see backends/mouse.py"
    assert kb_module and mouse_module  # keep the imports from being "unused"
    print("OK: pyautogui.PAUSE == 0")


def test_press_single_key():
    engine = _new_engine()
    engine.run_script('press esc')
    print("OK: press <single key> parses and dispatches")


def test_press_combo_quoted_and_unquoted():
    # This DSL only splits tokens on whitespace, not on '+', so an unquoted
    # combo with no spaces in it ("ctrl+shift+t") is already a single token
    # and parses the same as the quoted form. Quoting is just the
    # documented convention, not something the parser enforces.
    quoted = parse_script('press "ctrl+shift+t"')
    unquoted = parse_script("press ctrl+shift+t")
    assert quoted[0][0].args["key"] == "ctrl+shift+t"
    assert unquoted[0][0].args["key"] == "ctrl+shift+t"

    engine = _new_engine()
    engine.run_script('press "ctrl+shift+t"')
    print("OK: press \"combo\" (quoted and unquoted) both parse to the same key")


def test_print_shorthand():
    parsed = parse_script("print")
    assert parsed[0][0].name == "press_key"
    assert parsed[0][0].args["key"] == "ctrl+p"
    engine = _new_engine()
    engine.run_script("print")
    print("OK: print == press \"ctrl+p\"")


def test_screenshot():
    engine = _new_engine()
    engine.run_script('screenshot "out/shot.png"')
    assert engine.screenshot.saved == ["out/shot.png"]
    print("OK: screenshot dispatches to the screenshot backend with the given path")


def test_apps_to_variable_and_clipboard():
    # The exact workflow this change was built for: capture the open
    # window list into a variable, then copy that variable to the
    # clipboard.
    engine = _new_engine(window_titles=["Untitled - Notepad", "Inbox - Mail"])
    engine.run_script("x = apps\ncopy x to clipboard")
    assert engine.clipboard.text == "Untitled - Notepad\nInbox - Mail"
    print("OK: x = apps, then copy x to clipboard, ends up with the app list on the clipboard")


def test_copy_undefined_variable_raises():
    from ui_auto.engine import ActionError

    engine = _new_engine()
    try:
        engine.run_script("copy y to clipboard")
    except ActionError:
        pass
    else:
        raise AssertionError("expected copying an undefined variable to raise ActionError")
    print("OK: copying an undefined variable raises a clear error")


def test_clipboard_roundtrip_independent_of_apps():
    # x = clipboard still works unchanged alongside the new x = apps.
    engine = _new_engine(clipboard_text="hello from clipboard")
    engine.run_script('x = clipboard\ncopy x to clipboard')
    assert engine.clipboard.text == "hello from clipboard"
    print("OK: x = clipboard / copy x to clipboard round-trip unaffected by the new commands")


def test_on_error_goto_jumps_and_sets_error_var():
    # focus app with no matching window is a deterministic ActionError from
    # a fake backend, with no need to touch FakeTextFinder/FakeImageFinder
    # (which always report "found").
    engine = _new_engine(window_titles=[])
    engine.run_script(
        'on error goto "handled"\n'
        'focus app "nothing_open"\n'
        'goto "end"\n'
        'tag "handled"\n'
        "copy error to clipboard\n"
        'tag "end"\n'
    )
    assert "nothing_open" in engine.clipboard.text
    print("OK: on error goto jumps to the tag and 'error' holds the failure message")


def test_on_error_continue_skips_rest_of_line():
    # 'focus app ... and copy x to clipboard' - the focus fails, so with
    # 'on error continue' the copy on the same line must NOT run (x was
    # never defined, so running it would itself raise).
    engine = _new_engine(window_titles=[])
    engine.run_script(
        "on error continue\n"
        'focus app "nothing_open" and copy x to clipboard\n'
        'x = clipboard\n'
    )
    print("OK: on error continue skips the rest of the failing line without raising")


def test_on_error_stop_restores_default_behavior():
    from ui_auto.engine import ActionError

    engine = _new_engine(window_titles=[])
    try:
        engine.run_script(
            'on error goto "handled"\n'
            "on error stop\n"
            'focus app "nothing_open"\n'
            'tag "handled"\n'
        )
    except ActionError:
        pass
    else:
        raise AssertionError("expected 'on error stop' to restore the default stop-on-error behavior")
    print("OK: on error stop turns handling back off - errors stop the run again")


def test_no_handler_still_stops_by_default():
    from ui_auto.engine import ActionError

    engine = _new_engine(window_titles=[])
    try:
        engine.run_script('focus app "nothing_open"')
    except ActionError:
        pass
    else:
        raise AssertionError("expected an unhandled error to stop the run")
    print("OK: with no 'on error' set, a failing action still stops the run")


def main():
    test_pause_is_disabled()
    test_press_single_key()
    test_press_combo_quoted_and_unquoted()
    test_print_shorthand()
    test_screenshot()
    test_apps_to_variable_and_clipboard()
    test_copy_undefined_variable_raises()
    test_clipboard_roundtrip_independent_of_apps()
    test_on_error_goto_jumps_and_sets_error_var()
    test_on_error_continue_skips_rest_of_line()
    test_on_error_stop_restores_default_behavior()
    test_no_handler_still_stops_by_default()
    print("\nOK: all new-command tests passed against fake backends.")


if __name__ == "__main__":
    main()
