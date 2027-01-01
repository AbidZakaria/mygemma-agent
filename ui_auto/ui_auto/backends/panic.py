"""
Default PanicKeyListener: global hotkey via pynput, so 'at p exit' works
even while some other window (the one the script is controlling) has focus -
that's the whole point of a kill switch, so it needs its own OS-level hook
rather than relying on this Python process having keyboard focus.

Needs: pip install pynput (imported lazily so the rest of the package
doesn't require it unless a script actually uses 'at ... exit').
"""


class PynputPanicKey:
    def start(self, key_spec: str, on_trigger):
        from pynput import keyboard as pynput_keyboard

        parts = {p.strip().lower() for p in key_spec.split("+") if p.strip()}
        if not parts:
            raise ValueError(f"empty key spec: {key_spec!r}")
        pressed = set()

        def norm(key):
            ch = getattr(key, "char", None)
            if ch:
                return ch.lower()
            return str(key).replace("Key.", "").lower()

        def on_press(key):
            pressed.add(norm(key))
            if parts <= pressed:
                on_trigger()

        def on_release(key):
            pressed.discard(norm(key))

        listener = pynput_keyboard.Listener(on_press=on_press, on_release=on_release)
        listener.start()
        return listener

    def stop(self, handle) -> None:
        if handle is not None:
            handle.stop()
