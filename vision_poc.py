"""Proof-of-concept: route a real screenshot through the small Qwen vision model.

Run with the Python that has pyautogui (3.12). This is READ-ONLY: it only
captures the screen and asks the vision model to describe it. No clicks.
"""
import base64
import json
import sys
import time
import urllib.request

import pyautogui

VISION_URL = "http://localhost:11434"
VISION_MODEL = "qwen3.5:0.8b"


def main():
    print("[poc] waiting 2s so you can switch windows, then capturing screen...")
    time.sleep(2)
    path = "poc_screen.png"
    pyautogui.screenshot(path)
    print(f"[poc] saved screenshot -> {path}")

    with open(path, "rb") as f:
        b64 = base64.b64encode(f.read()).decode("ascii")

    payload = {
        "model": VISION_MODEL,
        "stream": False,
        "messages": [
            {
                "role": "user",
                "content": (
                    "You are a screen understanding assistant. Look at this "
                    "screenshot and describe concisely: what is visible, which "
                    "windows are open, any text you can read, and the (x,y) "
                    "positions of notable elements. Keep it compact."
                ),
                "images": [b64],
            }
        ],
    }
    req = urllib.request.Request(
        VISION_URL + "/api/chat",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=120) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    dt = time.time() - t0
    text = (data.get("message") or {}).get("content") or ""
    print(f"[poc] vision replied in {dt:.1f}s:\n")
    print(text)


if __name__ == "__main__":
    main()
