"""
Default Typer + KeyPresser: per-character delays sampled from a gaussian
instead of pyautogui.write()'s fixed interval, so typed text doesn't have
the dead-even rhythm that's an easy automation tell.
"""
import random
import time

import pyautogui

# Same fix as mouse.py: pyautogui's default 0.1s post-call pause otherwise
# stacks on top of the delays this module already samples on purpose.
pyautogui.PAUSE = 0


class NaturalTyper:
    def __init__(self, base_delay: float = 0.07):
        self.base_delay = base_delay

    def type_text(self, text: str) -> None:
        for ch in text:
            pyautogui.write(ch)
            delay = max(0.01, random.gauss(self.base_delay, self.base_delay * 0.4))
            if ch == " ":
                delay *= random.uniform(1.0, 1.6)  # slight pause after words
            time.sleep(delay)

    def press(self, key: str) -> None:
        """
        Press a single key ('enter', 'esc', 'f5') or a '+'-joined combo
        ('ctrl+shift+t') - same combo syntax as the panic key
        (backends/panic.py). A single key uses pyautogui.press(); a combo
        uses pyautogui.hotkey() so the keys are actually held together
        instead of pressed one after another.
        """
        time.sleep(random.uniform(0.02, 0.06))
        parts = [p.strip() for p in key.split("+") if p.strip()]
        if len(parts) > 1:
            pyautogui.hotkey(*parts)
        else:
            pyautogui.press(key)
