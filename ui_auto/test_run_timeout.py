"""
Exercises the new 'timeout Ns' clause on 'run ... with start/end' and
'execute ... with start/end', against fake backends (no real screen needed).

Covers:
  - parser: the clause is optional, parses to a float when given, and a
    malformed trailing clause is still a ParseError.
  - engine: a 'run' timeout stops an otherwise-infinite nested tag/goto
    loop, as an ActionError the outer script's 'on error' can catch,
    WITHOUT stopping the outer script itself.
  - engine: with no 'on error' handler, that same timeout still raises and
    ends the run, same as any other unhandled ActionError.
  - engine: the panic key still stops everything immediately, even when a
    (long) 'run ... timeout' is in effect - a timeout must never weaken
    that guarantee.
  - engine: 'execute ... timeout Ns' forwards the parsed timeout straight
    through to the code_runner backend; with no clause given, no timeout
    kwarg is forced (the backend's own default applies).
"""
from ui_auto.engine import ActionError, Engine, StoppedError
from ui_auto.parser import ParseError, parse_script
from test_smoke import (
    FakeClipboard,
    FakeCodeRunner,
    FakeImageFinder,
    FakeKeyboard,
    FakeMouse,
    FakePanicKey,
    FakeScreenshot,
    FakeTextFinder,
    FakeWindow,
)

# A nested uiscript block that never terminates on its own - the only way
# out is 'run ... timeout Ns' or the panic key. Used by several tests below
# instead of a real 'wait until ... visible' poll, so the tests run fast
# and deterministically regardless of timing.
_INFINITE_LOOP_BLOCK = (
    "some notes before\n"
    "[start]\n"
    'tag "loop"\n'
    'goto "loop"\n'
    "[end]\n"
    "some notes after\n"
)


def _new_engine(window_titles=None, clipboard_text="", code_runner=None, panic_key=None):
    return Engine(
        mouse=FakeMouse(),
        keyboard=FakeKeyboard(),
        image_finder=FakeImageFinder(),
        text_finder=FakeTextFinder(),
        window=FakeWindow(window_titles or []),
        panic_key=panic_key or FakePanicKey(),
        clipboard=FakeClipboard(clipboard_text),
        code_runner=code_runner,
        screenshot=FakeScreenshot(),
    )


# -- parser -----------------------------------------------------------


def test_run_without_timeout_parses_to_none():
    action = parse_script('run x with start [s] end [e]')[0][0]
    assert action.name == "run_var_script"
    assert action.args["timeout"] is None
    print("OK: 'run ... with start/end' with no timeout clause parses timeout=None")


def test_run_with_timeout_parses_to_float():
    action = parse_script('run x with start [s] end [e] timeout 30s')[0][0]
    assert action.args["timeout"] == 30.0
    # bare number (no unit suffix) works the same as everywhere else DURATION is used
    action2 = parse_script('run x with start [s] end [e] timeout 2.5')[0][0]
    assert action2.args["timeout"] == 2.5
    print("OK: 'run ... timeout Ns' parses the duration, with or without a unit suffix")


def test_execute_with_timeout_parses_to_float():
    action = parse_script('execute x with start << end >> timeout 5s')[0][0]
    assert action.name == "execute_var"
    assert action.args["timeout"] == 5.0
    print("OK: 'execute ... timeout Ns' parses the same way as 'run ... timeout Ns'")


def test_malformed_timeout_clause_is_parse_error():
    for bad in [
        'run x with start [s] end [e] timeout',          # missing duration
        'run x with start [s] end [e] bogus 5s',         # wrong keyword
        'run x with start [s] end [e] timeout 5s extra', # trailing junk
    ]:
        try:
            parse_script(bad)
        except ParseError:
            continue
        raise AssertionError(f"expected a ParseError for: {bad!r}")
    print("OK: a malformed trailing timeout clause is still caught as a ParseError")


def test_timeout_is_a_reserved_word():
    # Was missing from _RESERVED_WORDS before this change, which let a
    # script silently declare a variable named 'timeout'.
    try:
        parse_script("timeout = clipboard")
    except ParseError:
        pass
    else:
        raise AssertionError("expected 'timeout' to be rejected as a variable name")
    print("OK: 'timeout' is now a reserved word, matching its use in the grammar")


# -- engine: run timeout ------------------------------------------------


def test_run_timeout_stops_infinite_loop_without_stopping_outer_script():
    engine = _new_engine(clipboard_text=_INFINITE_LOOP_BLOCK)
    engine.run_script(
        "on error continue\n"
        "x = clipboard\n"
        "run x with start [start] end [end] timeout 0.05s\n"
        'screenshot "after_timeout.png"\n'
    )
    # The line after 'run' still executed - the timeout ended only the
    # nested script, not the outer one.
    assert engine.screenshot.saved == ["after_timeout.png"]
    print("OK: 'run ... timeout Ns' stops an infinite nested loop without ending the outer script")


def test_run_timeout_raises_actionerror_with_no_handler():
    engine = _new_engine(clipboard_text=_INFINITE_LOOP_BLOCK)
    try:
        engine.run_script(
            "x = clipboard\n"
            "run x with start [start] end [end] timeout 0.05s\n"
        )
    except ActionError as e:
        assert "timed out" in str(e)
    else:
        raise AssertionError("expected the run timeout to raise ActionError with no 'on error' set")
    print("OK: with no 'on error' handler, a 'run' timeout raises ActionError like any other failure")


def test_run_without_timeout_is_unaffected_by_the_new_feature():
    # A normal (non-looping) nested script with no timeout clause at all
    # still runs to completion exactly as before this change.
    engine = _new_engine(
        clipboard_text=(
            "[start]\n"
            'type "hello"\n'
            "[end]\n"
        )
    )
    engine.run_script(
        "x = clipboard\n"
        "run x with start [start] end [end]\n"
    )
    print("OK: 'run ... with start/end' with no timeout clause behaves exactly as before")


def test_panic_key_still_stops_nested_run_even_with_a_long_timeout_set():
    fake_panic = FakePanicKey()
    engine = _new_engine(clipboard_text=_INFINITE_LOOP_BLOCK, panic_key=fake_panic)

    def fire_panic_on_first_nested_tag(action):
        if action.name == "tag":
            fake_panic.triggered_with()  # simulate the panic key being pressed

    try:
        engine.run_script(
            'at p exit\n'
            "x = clipboard\n"
            "run x with start [start] end [end] timeout 30s\n",
            on_step=fire_panic_on_first_nested_tag,
        )
    except StoppedError:
        pass
    else:
        raise AssertionError("expected the panic key to stop the run even with a long timeout set")
    print("OK: the panic key still stops a nested 'run' immediately, regardless of any timeout")


# -- engine: execute timeout ---------------------------------------------


def test_execute_forwards_custom_timeout_to_code_runner():
    fake_runner = FakeCodeRunner()
    engine = _new_engine(
        clipboard_text="notes\n[c]\nprint(1)\n[c]\nmore notes",
        code_runner=fake_runner,
    )
    engine.run_script(
        "x = clipboard\n"
        "execute x with start [c] end [c] timeout 5s\n"
    )
    assert fake_runner.ran == ["print(1)"]
    assert fake_runner.timeouts == [5.0]
    print("OK: 'execute ... timeout Ns' forwards the parsed timeout to the code runner")


def test_execute_without_timeout_uses_code_runner_default():
    fake_runner = FakeCodeRunner()
    engine = _new_engine(
        clipboard_text="[c]\nprint(1)\n[c]",
        code_runner=fake_runner,
    )
    engine.run_script(
        "x = clipboard\n"
        "execute x with start [c] end [c]\n"
    )
    # No timeout clause given -> the engine doesn't force a value, so the
    # backend's own default (60.0 on FakeCodeRunner/SubprocessPythonRunner) applies.
    assert fake_runner.timeouts == [60.0]
    print("OK: 'execute' with no timeout clause leaves the code runner's own default in place")


def main():
    test_run_without_timeout_parses_to_none()
    test_run_with_timeout_parses_to_float()
    test_execute_with_timeout_parses_to_float()
    test_malformed_timeout_clause_is_parse_error()
    test_timeout_is_a_reserved_word()
    test_run_timeout_stops_infinite_loop_without_stopping_outer_script()
    test_run_timeout_raises_actionerror_with_no_handler()
    test_run_without_timeout_is_unaffected_by_the_new_feature()
    test_panic_key_still_stops_nested_run_even_with_a_long_timeout_set()
    test_execute_forwards_custom_timeout_to_code_runner()
    test_execute_without_timeout_uses_code_runner_default()
    print("\nOK: all run/execute timeout tests passed against fake backends.")


if __name__ == "__main__":
    main()
