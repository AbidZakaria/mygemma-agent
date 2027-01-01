"""Settings. Defaults below; updraft/updraft.json overrides any of them."""
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
PATH = os.path.join(HERE, "updraft.json")

DEFAULTS = {
    # 127.0.0.1, not localhost: on this PC localhost costs 2 s per request (IPv6 is tried first)
    "host": "http://127.0.0.1:11434",
    "model": "MyGemma",
    "vision_model": "qwen3.5:0.8b",
    "num_ctx": 8192,  # measured: still 3.2 GB and 100% on the RX 570, and fewer slow resets
    "temperature": 0.1,
    "max_reply_tokens": 90,
    "keep_alive": "30m",
    "max_steps": 12,
    "max_elements": 45,
    "confirm_seconds": 3,
    "hotkey": "<ctrl>+<alt>+<space>",
    "talk_key": "f8",
    "voice": True,
    "whisper_model": "base.en",
    "speak_answers": True,
    "search_url": "https://www.google.com/search?q={q}",
    "log_dir": os.path.join(HERE, "logs"),
}


def load():
    cfg = dict(DEFAULTS)
    if os.path.exists(PATH):
        try:
            with open(PATH, encoding="utf-8") as f:
                cfg.update(json.load(f))
        except (OSError, ValueError) as e:
            print("updraft.json ignored:", e)
    if "localhost" in cfg["host"]:
        cfg["host"] = cfg["host"].replace("localhost", "127.0.0.1")
    return cfg
