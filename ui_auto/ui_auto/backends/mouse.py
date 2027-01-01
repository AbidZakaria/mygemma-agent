"""
Default MouseMover: moves along a randomized cubic-bezier curve with jittered
per-step timing, instead of pyautogui's straight-line teleport-y default -
and, for longer moves, overshoots the target a little and then makes a
small corrective glide, the way a real hand does after a fast reach.

This is exactly the module you'll eventually replace with a neural-net
mouse mover. The contract is defined in interfaces.MouseMover - move_to(x, y),
click(x, y), and scroll(amount). As long as your replacement satisfies that,
nothing else in the codebase needs to know or care what's inside.
"""
import math
import random
import time

import pyautogui

pyautogui.FAILSAFE = True
# pyautogui inserts a 0.1s pause after every call by default - about 10x
# bigger than the per-step delay this module uses on purpose (~0.007s). With
# the default pause left on, every step in _glide() becomes "hop, wait
# 100ms, hop, wait 100ms" no matter what timing you coded, which is what
# actually caused the choppiness - not the bezier/overshoot logic. Turning
# it off here lets the timing below be the only thing in control.
pyautogui.PAUSE = 0


class NaturalMouseMover:
    def __init__(self, speed: float = 1.0):
        # speed multiplier: >1 = faster/less human, <1 = slower/more deliberate
        self.speed = speed

    def _bezier_points(self, x0, y0, x1, y1, n, bow: float = 40.0):
        # Random control points bowed off the straight line - this is what
        # gives the path a natural, non-robotic curve instead of a
        # ruler-line. `bow` caps how far the curve can bulge; a small bow
        # is used for the short corrective glide after an overshoot, since
        # a real "let me fix that" adjustment is a much tighter motion than
        # the initial reach.
        cx1 = x0 + (x1 - x0) * random.uniform(0.2, 0.4) + random.uniform(-bow, bow)
        cy1 = y0 + (y1 - y0) * random.uniform(0.2, 0.4) + random.uniform(-bow, bow)
        cx2 = x0 + (x1 - x0) * random.uniform(0.6, 0.8) + random.uniform(-bow, bow)
        cy2 = y0 + (y1 - y0) * random.uniform(0.6, 0.8) + random.uniform(-bow, bow)
        points = []
        for i in range(n + 1):
            t = i / n
            x = (1 - t) ** 3 * x0 + 3 * (1 - t) ** 2 * t * cx1 + 3 * (1 - t) * t ** 2 * cx2 + t ** 3 * x1
            y = (1 - t) ** 3 * y0 + 3 * (1 - t) ** 2 * t * cy1 + 3 * (1 - t) * t ** 2 * cy2 + t ** 3 * y1
            points.append((x, y))
        return points

    def _glide(self, x0, y0, x1, y1, bow: float = 40.0) -> None:
        """Move along one bezier arc from (x0,y0) to (x1,y1). No overshoot
        logic here - move_to() decides whether this is the whole trip or
        just one leg of an overshoot-then-correct trip."""
        dist = math.hypot(x1 - x0, y1 - y0)
        if dist < 1:
            pyautogui.moveTo(x1, y1)
            return
        steps = max(6, int(dist / 12))
        points = self._bezier_points(x0, y0, x1, y1, steps, bow=bow)
        base_delay = 0.007 / self.speed
        for px, py in points:
            pyautogui.moveTo(px, py)
            time.sleep(base_delay * random.uniform(0.6, 1.4))

    def move_to(self, x: int, y: int) -> None:
        x0, y0 = pyautogui.position()
        dist = math.hypot(x - x0, y - y0)
        if dist < 2:
            return

        # A real fast reach usually sails a little past the target and gets
        # corrected with a small follow-up adjustment, rather than landing
        # exactly on it in one ballistic motion - a dead-accurate landing
        # every single time is itself an automation tell. Tiny moves rarely
        # get this treatment (there's not enough distance for an overshoot
        # to look like anything other than noise), longer ones often do.
        overshoot_chance = 0.55 if dist > 25 else 0.12
        if random.random() < overshoot_chance:
            overshoot_frac = random.uniform(0.04, 0.14)
            # Wobble the miss off the dead-straight line to the target too -
            # a real overshoot doesn't land exactly past the target on the
            # same bearing, it drifts a bit to one side.
            wobble = random.uniform(-0.25, 0.25)
            angle = math.atan2(y - y0, x - x0) + wobble
            miss_dist = dist * overshoot_frac
            mx = x + math.cos(angle) * miss_dist
            my = y + math.sin(angle) * miss_dist

            self._glide(x0, y0, mx, my, bow=40.0)
            time.sleep(random.uniform(0.04, 0.10))  # the "oops" beat before correcting
            self._glide(mx, my, x, y, bow=10.0)  # short, careful corrective glide
        else:
            self._glide(x0, y0, x, y, bow=40.0)

    def click(self, x=None, y=None) -> None:
        if x is not None and y is not None:
            self.move_to(x, y)
        time.sleep(random.uniform(0.03, 0.09))  # human hover-then-press gap
        pyautogui.click()

    def scroll(self, amount: int) -> None:
        """Scroll `amount` notches (positive = up, negative = down), in a
        few smaller bursts with a short pause between each rather than one
        flat pyautogui.scroll() call, so a long scroll doesn't read as a
        single mechanically uniform tick."""
        remaining = amount
        step = 3 if amount >= 0 else -3
        while remaining != 0:
            this_step = step if abs(remaining) >= abs(step) else remaining
            pyautogui.scroll(this_step)
            remaining -= this_step
            time.sleep(random.uniform(0.02, 0.07))
