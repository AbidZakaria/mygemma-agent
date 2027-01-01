"""
The Engine owns one instance of each backend (mouse/keyboard/finders/window)
and a dispatch table mapping Action names -> handler methods. It never
imports a concrete backend class directly - only registry.py's factories,
and only as a fallback when you don't supply your own.

Adding a new DSL command later = write one parser rule + one handler method.
Nothing else needs touching.
"""
import threading
import time
from contextlib import contextmanager
from typing import Callable, List, Optional

from .parser import Action, ParseError, find_tags, parse_script
from .registry import (
    default_clipboard,
    default_code_runner,
    default_image_finder,
    default_keyboard,
    default_mouse,
    default_panic_key,
    default_screenshot,
    default_text_finder,
    default_window,
)


class ActionError(Exception):
    pass


class StoppedError(Exception):
    """Raised when a run is cancelled via a stop_event or a panic key ('at ... exit')."""
    pass


class _GotoSignal(Exception):
    """Internal control-flow signal - not an error. Raised by _goto and caught
    by run()'s loop to jump the line pointer instead of unwinding the run."""
    def __init__(self, target_index: int):
        self.target_index = target_index


class _DeadlineStopEvent:
    """
    A stand-in for threading.Event, used only as the stop_event handed to a
    *nested* Engine.run() (via 'run ... timeout Ns'). Engine.run() only ever
    calls .is_set() on whatever it's given, so this satisfies that contract
    while reporting "set" the moment EITHER of two independent things
    happens:

      - the outer run's real stop_event is set (panic key / caller
        cancellation) - checked live, not copied, so it keeps working even
        if the outer event is set after this object is created
      - this nested run's own deadline (if any) has passed

    This lets a per-'run' timeout stop just the nested script without ever
    touching the outer engine's real stop_event - so the outer script keeps
    going afterward - while still reacting immediately to a genuine panic
    key / cancellation, exactly as if the nested run shared the event
    directly.
    """
    def __init__(self, outer_stop_event, deadline: Optional[float]):
        self._outer = outer_stop_event
        self._deadline = deadline

    def is_set(self) -> bool:
        if self._outer.is_set():
            return True
        return self._deadline is not None and time.time() >= self._deadline


def _center(box) -> Optional[tuple]:
    if box is None:
        return None
    left, top, width, height = box
    return (left + width // 2, top + height // 2)


class Engine:
    def __init__(
        self, mouse=None, keyboard=None, image_finder=None, text_finder=None,
        window=None, panic_key=None, clipboard=None, code_runner=None,
        screenshot=None,
    ):
        self.mouse = mouse or default_mouse()
        self.keyboard = keyboard or default_keyboard()
        self.image_finder = image_finder or default_image_finder()
        self.text_finder = text_finder or default_text_finder()
        self.window = window or default_window()
        self.panic_key = panic_key or default_panic_key()
        self.clipboard = clipboard or default_clipboard()
        self.code_runner = code_runner or default_code_runner()
        self.screenshot = screenshot or default_screenshot()
        self._stop_event = None
        self._panic_handle = None
        self._suppress_panic = False
        self._tags = {}
        self._vars = {}
        self._on_log = None
        self._on_step = None
        self._error_handler = None

        self._handlers = {
            "click_win": self._click_win,
            "click_enter": self._click_enter,
            "click_text": self._click_text,
            "click_image": self._click_image,
            "move_to": self._move_to,
            "scroll": self._scroll,
            "type_text": self._type_text,
            "wait": self._wait,
            "wait_until": self._wait_until,
            "panic_key": self._panic_key_action,
            "tag": self._tag,
            "goto": self._goto,
            "if_goto": self._if_goto,
            "on_error": self._on_error_directive,
            "open_app": self._open_app,
            "close_app": self._close_app,
            "focus_app": self._focus_app,
            "list_apps": self._list_apps,
            "press_key": self._press_key,
            "screenshot": self._screenshot,
            "set_var_clipboard": self._set_var_clipboard,
            "set_var_apps": self._set_var_apps,
            "copy_var_clipboard": self._copy_var_clipboard,
            "execute_var": self._execute_var,
            "run_var_script": self._run_var_script,
        }

    # -- public API ---------------------------------------------------

    def run_script(self, text: str, **kwargs) -> None:
        script = parse_script(text)
        self.run(script, **kwargs)

    def run_file(self, path: str, **kwargs) -> None:
        with open(path, "r", encoding="utf-8") as f:
            self.run_script(f.read(), **kwargs)

    def run(
        self,
        script: List[List[Action]],
        verbose: bool = True,
        on_step: Optional[Callable[[Action], None]] = None,
        on_log: Optional[Callable[[str], None]] = None,
        stop_event=None,
    ) -> None:
        """
        on_step(action): called right before each action runs, instead of the
        default print - lets a caller (like the IDE) stream progress into its
        own log widget.

        on_log(message): called for informational output a handler wants to
        surface (e.g. 'list apps', or a subprocess's stdout from 'execute').
        Falls back to print() if not given.

        stop_event: any object with .is_set() (e.g. threading.Event). If you
        don't pass one, an internal one is created - which matters because a
        script's own 'at <key> exit' panic key sets this same event, so it
        works even when called from a plain script with no caller-supplied
        stop_event (e.g. the CLI). Checked between every top-level action,
        during `wait` in small slices, and during `wait until` polling - so
        the panic key can interrupt a long wait/poll, not just the gaps
        between lines. It can't interrupt mid single mouse-movement or
        mid-keystroke - that's still best-effort.

        `goto "tag"` jumps the execution pointer to wherever `tag "tag"` was
        declared, which is why this loop is index-based (a plain for-each
        over the lines can't jump backward or forward). parse_script()
        already validated that every goto target has a matching tag, so the
        lookup here can't fail on a well-formed script, but a script built
        by hand (bypassing parse_script) gets a clear ActionError instead of
        a KeyError - see _goto.

        Script variables ('<name> = clipboard'), any panic-key listener, and
        the 'on error' handler are scoped to a single run() call - all reset
        here.

        'on error goto "tag"' / 'on error continue' / 'on error stop' let a
        script decide what happens when an action raises ActionError (a
        target not found, a timed-out 'wait until', a non-zero 'execute',
        etc) instead of the run just stopping. While a handler is active,
        such an error is caught, its message is stashed in the built-in
        'error' variable (readable like any other, e.g. 'copy error to
        clipboard'), and then either the run jumps to the given tag ('goto'),
        skips the rest of the current line and moves on ('continue'), or -
        'stop' - reverts to the default behaviour of letting the error
        propagate and end the run. Only ActionError is caught this way;
        StoppedError (panic key / cancellation) and genuine bugs still
        propagate immediately.
        """
        self._stop_event = stop_event if stop_event is not None else threading.Event()
        self._panic_handle = None
        self._on_log = on_log
        self._on_step = on_step
        self._vars = {}
        self._error_handler = None
        self._tags = find_tags(script)
        line_idx = 0
        try:
            while line_idx < len(script):
                jump_to = None
                try:
                    for action in script[line_idx]:
                        if self._stop_event.is_set():
                            raise StoppedError("run cancelled")
                        if on_step is not None:
                            on_step(action)
                        elif verbose:
                            print(f"-> {action}")
                        try:
                            self._run_action(action)
                        except ActionError as e:
                            if self._error_handler is None:
                                raise
                            self._vars["error"] = str(e)
                            mode = self._error_handler["mode"]
                            if mode == "goto":
                                target = self._error_handler["target"]
                                if target not in self._tags:
                                    # Only reachable if the script was
                                    # hand-built bypassing parse_script's
                                    # up-front validation.
                                    raise ActionError(
                                        f"on error goto target not found: {target!r}"
                                    ) from e
                                self._log(f"on error: caught ({e}) - jumping to tag {target!r}")
                                raise _GotoSignal(self._tags[target]) from e
                            # mode == "continue": skip the rest of this
                            # line's clauses and fall through to the next
                            # line, same as reaching the end of the for loop
                            # normally.
                            self._log(f"on error: caught ({e}) - continuing at next line")
                            break
                except _GotoSignal as g:
                    jump_to = g.target_index
                line_idx = jump_to if jump_to is not None else line_idx + 1
        finally:
            # Always tear down a registered panic-key listener, win/lose/stop,
            # so it doesn't keep listening globally after the run is over.
            if self._panic_handle is not None:
                self.panic_key.stop(self._panic_handle)
                self._panic_handle = None

    # -- dispatch -------------------------------------------------------

    def _run_action(self, action: Action) -> None:
        handler = self._handlers.get(action.name)
        if handler is None:
            raise ActionError(f"no handler registered for action {action.name!r}")
        handler(action)

    def _log(self, message: str) -> None:
        if self._on_log is not None:
            self._on_log(message)
        else:
            print(message)

    # -- panic-key suppression ------------------------------------------

    @contextmanager
    def _panic_suppressed(self):
        """
        Wrap around any handler that emits synthetic keystrokes (typing,
        pressing enter/win). Without this, a panic key like 'p' would fire
        the moment the script types a word containing a 'p' - the global
        listener can't otherwise tell "the script just typed that" from
        "the user pressed that". Suppressed only for the duration of the
        actual keystroke-emitting call, so the panic key stays live for
        everything else.
        """
        self._suppress_panic = True
        try:
            yield
        finally:
            self._suppress_panic = False

    # -- handlers ---------------------------------------------------------

    def _click_win(self, action: Action) -> None:
        with self._panic_suppressed():
            self.window.open_start_menu()

    def _click_enter(self, action: Action) -> None:
        with self._panic_suppressed():
            self.keyboard.press("enter")

    def _click_text(self, action: Action) -> None:
        box = self.text_finder.locate(action.args["target"], timeout=0.0)
        if box is None:
            raise ActionError(f"text not found on screen: {action.args['target']!r}")
        x, y = _center(box)
        self.mouse.click(x, y)

    def _click_image(self, action: Action) -> None:
        box = self.image_finder.locate(action.args["target"], timeout=0.0)
        if box is None:
            raise ActionError(f"image not found on screen: {action.args['target']!r}")
        x, y = _center(box)
        self.mouse.click(x, y)

    def _move_to(self, action: Action) -> None:
        self.mouse.move_to(action.args["x"], action.args["y"])

    def _scroll(self, action: Action) -> None:
        self.mouse.scroll(action.args["amount"])

    def _type_text(self, action: Action) -> None:
        with self._panic_suppressed():
            self.keyboard.type_text(action.args["text"])

    def _wait(self, action: Action) -> None:
        # Sleep in small slices so a stop_event (or panic key) can cancel a
        # long `wait` instead of blocking until it fully elapses.
        remaining = action.args["seconds"]
        slice_s = 0.1
        while remaining > 0:
            if self._stop_event.is_set():
                raise StoppedError("run cancelled")
            step = min(slice_s, remaining)
            time.sleep(step)
            remaining -= step

    def _wait_until(self, action: Action) -> None:
        kind = action.args["kind"]
        target = action.args["target"]
        timeout = action.args["timeout"]
        finder = self.image_finder if kind == "image" else self.text_finder
        # Poll here (single-shot locate() calls) rather than handing the full
        # timeout to the backend, so the stop_event/panic key is checked
        # between polls instead of only after the whole wait_until finishes.
        poll_interval = 0.3
        deadline = time.time() + timeout
        while True:
            if self._stop_event.is_set():
                raise StoppedError("run cancelled")
            box = finder.locate(target, timeout=0.0)
            if box is not None:
                return
            if time.time() >= deadline:
                raise ActionError(f"timed out waiting for {kind} {target!r} to become visible")
            time.sleep(poll_interval)

    def _panic_key_action(self, action: Action) -> None:
        # If the script declares 'at ... exit' more than once, only the
        # latest one stays active.
        if self._panic_handle is not None:
            self.panic_key.stop(self._panic_handle)
        stop_event = self._stop_event

        def guarded_trigger():
            if not self._suppress_panic:
                stop_event.set()

        self._panic_handle = self.panic_key.start(action.args["key"], guarded_trigger)

    def _tag(self, action: Action) -> None:
        pass  # markers do nothing when executed - they only matter as a jump target

    def _goto(self, action: Action) -> None:
        target = action.args["target"]
        if target not in self._tags:
            # Only reachable if the script was hand-built bypassing
            # parse_script's up-front validation.
            raise ActionError(f"goto target not found: {target!r}")
        raise _GotoSignal(self._tags[target])

    def _if_goto(self, action: Action) -> None:
        kind = action.args["kind"]
        target = action.args["target"]
        negate = action.args["negate"]
        if kind == "image":
            found = self.image_finder.locate(target, timeout=0.0) is not None
        elif kind == "text":
            found = self.text_finder.locate(target, timeout=0.0) is not None
        elif kind == "app_open":
            found = self.window.is_open(target)
        else:
            raise ActionError(f"unknown condition kind: {kind!r}")
        condition_true = (not found) if negate else found
        if not condition_true:
            return
        goto_target = action.args["goto_target"]
        if goto_target not in self._tags:
            raise ActionError(f"goto target not found: {goto_target!r}")
        raise _GotoSignal(self._tags[goto_target])

    def _on_error_directive(self, action: Action) -> None:
        mode = action.args["mode"]
        if mode == "stop":
            self._error_handler = None
            self._log("on error: cleared - errors will stop the run again")
        elif mode == "goto":
            self._error_handler = {"mode": "goto", "target": action.args["target"]}
            self._log(f"on error: now jumping to tag {action.args['target']!r} on failure")
        else:  # "continue"
            self._error_handler = {"mode": "continue", "target": None}
            self._log("on error: now skipping to the next line on failure")

    def _open_app(self, action: Action) -> None:
        # Same "press win, type the name, press enter" sequence you'd do by
        # hand via the Start menu search - suppressed as one unit since the
        # app name itself might contain the panic-key letter (e.g. 'notepad'
        # has a 'p' in it).
        name = action.args["name"]
        with self._panic_suppressed():
            self.window.open_start_menu()
            time.sleep(0.4)
            self.keyboard.type_text(name)
            time.sleep(0.4)
            self.keyboard.press("enter")

    def _close_app(self, action: Action) -> None:
        name = action.args["name"]
        count = self.window.close(name)
        if count == 0:
            self._log(f"close app: no open window matching {name!r} (nothing to close)")
        else:
            self._log(f"close app: closed {count} window(s) matching {name!r}")

    def _focus_app(self, action: Action) -> None:
        name = action.args["name"]
        if not self.window.focus(name):
            raise ActionError(f"focus app: no open window matching {name!r}")

    def _list_apps(self, action: Action) -> None:
        titles = self.window.list_titles()
        self._log(f"Open windows ({len(titles)}):")
        for t in titles:
            self._log(f"  - {t}")

    def _press_key(self, action: Action) -> None:
        # Same suppression as click_enter/type_text - a combo like
        # "ctrl+shift+p" could otherwise trip a panic key that shares one
        # of those letters/modifiers.
        with self._panic_suppressed():
            self.keyboard.press(action.args["key"])

    def _screenshot(self, action: Action) -> None:
        path = action.args["path"]
        saved_path = self.screenshot.capture(path)
        self._log(f"screenshot saved: {saved_path}")

    def _set_var_clipboard(self, action: Action) -> None:
        name = action.args["name"]
        text = self.clipboard.read()
        self._vars[name] = text
        self._log(f"{name} = <clipboard: {len(text)} chars>")

    def _set_var_apps(self, action: Action) -> None:
        # One title per line, so the variable is immediately useful both as
        # something to 'copy ... to clipboard' (a human-readable list) and
        # as text you could later paste/search - not a Python repr of a list.
        name = action.args["name"]
        titles = self.window.list_titles()
        text = "\n".join(titles)
        self._vars[name] = text
        self._log(f"{name} = <apps: {len(titles)} window title(s)>")

    def _copy_var_clipboard(self, action: Action) -> None:
        name = action.args["name"]
        text = self._vars.get(name)
        if text is None:
            raise ActionError(
                f"undefined variable {name!r} - did you forget "
                f"'{name} = clipboard' or '{name} = apps'?"
            )
        self.clipboard.write(text)
        self._log(f"clipboard <- {name} ({len(text)} chars)")

    def _extract_between(self, name: str, start_marker: str, end_marker: str) -> str:
        """
        Shared by 'execute ... with start/end' and 'run ... with start/end':
        pull the variable's text, find the first start_marker, then the next
        end_marker after that, and return whatever's between them, stripped.
        """
        text = self._vars.get(name)
        if text is None:
            raise ActionError(f"undefined variable {name!r} - did you forget '{name} = clipboard'?")

        start_idx = text.find(start_marker)
        if start_idx == -1:
            raise ActionError(f"start marker {start_marker!r} not found in {name!r}")
        start_idx += len(start_marker)
        end_idx = text.find(end_marker, start_idx)
        if end_idx == -1:
            raise ActionError(f"end marker {end_marker!r} not found after start marker in {name!r}")
        return text[start_idx:end_idx].strip()

    def _execute_var(self, action: Action) -> None:
        name = action.args["name"]
        code = self._extract_between(name, action.args["start"], action.args["end"])
        timeout = action.args.get("timeout")

        if timeout is not None:
            self._log(f"execute {name}: running {len(code)} extracted chars as Python (timeout {timeout}s)...")
            stdout, stderr, returncode = self.code_runner.run(code, timeout=timeout)
        else:
            self._log(f"execute {name}: running {len(code)} extracted chars as Python...")
            stdout, stderr, returncode = self.code_runner.run(code)
        if stdout:
            self._log(stdout.rstrip())
        if stderr:
            self._log("stderr: " + stderr.rstrip())
        if returncode != 0:
            raise ActionError(f"execute {name}: extracted code exited with status {returncode}")

    def _run_var_script(self, action: Action) -> None:
        """
        'run <var> with start/end [timeout Ns]' - like execute_var, but the
        extracted text is treated as another .uiscript instead of raw
        Python. Parsed and run through a *nested* Engine that shares this
        engine's real backends (same mouse/keyboard/window/etc - so it
        actually controls the screen) - but gets its own tag table and line
        pointer, since those live on the nested Engine instance, not this
        one. That's what makes 'tag'/'goto' work correctly inside the
        extracted script: nesting a second parse_script() call gives it an
        independent namespace instead of colliding with the outer script's
        tags.

        Without an explicit 'timeout', a nested script can only be stopped
        by the panic key or an outer cancellation - same as before, it can
        otherwise run (or hang, e.g. a 'wait until ... visible' polling
        something that's never going to appear, or a 'tag'/'goto' loop with
        no exit condition of its own) indefinitely. 'timeout Ns' caps how
        long this nested run is allowed to take: if it's still going when
        the deadline hits, only the nested run is stopped (raised here as an
        ActionError, which 'on error' can catch like any other failure) -
        the outer script keeps going from the next line, exactly as if
        'run' were any other action that failed.
        """
        name = action.args["name"]
        code = self._extract_between(name, action.args["start"], action.args["end"])
        timeout = action.args.get("timeout")

        try:
            nested_script = parse_script(code)
        except ParseError as e:
            raise ActionError(f"run {name}: nested script has a parse error: {e}") from e

        if timeout is not None:
            self._log(f"run {name}: running {len(nested_script)} nested script line(s) (timeout {timeout}s)...")
        else:
            self._log(f"run {name}: running {len(nested_script)} nested script line(s)...")
        nested_engine = Engine(
            mouse=self.mouse,
            keyboard=self.keyboard,
            image_finder=self.image_finder,
            text_finder=self.text_finder,
            window=self.window,
            panic_key=self.panic_key,
            clipboard=self.clipboard,
            code_runner=self.code_runner,
            screenshot=self.screenshot,
        )
        # Share the panic-suppression *context manager itself*, not just the
        # panic_key backend: 'at ... exit' is registered on this (outer)
        # engine, and its guarded_trigger checks self._suppress_panic on
        # THIS instance. Without this line, a nested 'type "..."' would set
        # nested_engine._suppress_panic instead - which the outer trigger
        # never looks at - so typing a word containing the panic-key letter
        # inside a nested script would wrongly stop the whole run. Binding
        # nested_engine's instance attribute to this engine's bound method
        # makes every nested handler's `self._panic_suppressed()` call
        # actually toggle this engine's flag instead of its own.
        nested_engine._panic_suppressed = self._panic_suppressed

        deadline = (time.time() + timeout) if timeout is not None else None
        # A _DeadlineStopEvent, not self._stop_event directly: it still
        # reacts instantly to the outer panic key/cancellation (it checks
        # self._stop_event live), but ALSO trips on its own once the
        # deadline passes - without ever setting self._stop_event itself,
        # so a timeout only ends the nested run, never the outer script.
        nested_stop = _DeadlineStopEvent(self._stop_event, deadline)
        try:
            nested_engine.run(
                nested_script,
                verbose=(self._on_step is None and self._on_log is None),
                on_step=self._on_step,
                on_log=self._on_log,
                stop_event=nested_stop,
            )
        except StoppedError:
            if self._stop_event.is_set():
                # Real cancellation (panic key / caller-supplied
                # stop_event) - propagate so it stops the outer run too,
                # same as before this timeout feature existed.
                raise
            # Otherwise the only thing that could have tripped nested_stop
            # is our own deadline.
            raise ActionError(f"run {name}: nested script timed out after {timeout}s") from None
