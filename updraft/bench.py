"""Measure how fast each local model runs on this PC.

    py -3.12 updraft\\bench.py                 # all installed models
    py -3.12 updraft\\bench.py MyGemma         # one model

For each model it reports: load time, prompt speed (tokens/s reading a
~1500 token screen description, the size of a typical turn), generation
speed (tokens/s writing), and the wall time of one full "pick the next
action" turn, which is the number that decides how responsive the agent
feels. Results are appended to updraft/bench_results.jsonl.
"""
import base64
import io
import json
import os
import sys
import time
import urllib.request

HOST = os.environ.get("OLLAMA_HOST", "http://localhost:11434")
HERE = os.path.dirname(os.path.abspath(__file__))


def post(path, payload, timeout=600):
    req = urllib.request.Request(HOST + path, data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def get(path):
    with urllib.request.urlopen(HOST + path, timeout=30) as r:
        return json.loads(r.read())


def fake_screen(n_items=90):
    """A UI tree of the size a real window produces (~1500 tokens)."""
    rows = ["[window] Untitled - Notepad  (0,0,1920,1040)"]
    kinds = ["button", "menuitem", "edit", "text", "listitem", "tab", "checkbox"]
    for i in range(n_items):
        k = kinds[i % len(kinds)]
        rows.append("#%d %s \"Item number %d label\" @(%d,%d)" % (i, k, i, 40 + (i * 37) % 1800, 60 + (i * 53) % 980))
    return "\n".join(rows)


SYSTEM = ("You control a Windows PC. Reply with ONE JSON object only: "
          '{"action": "click|type|key|done", "target": <element number or null>, "text": <string or null>}')


def unload(model):
    try:
        post("/api/generate", {"model": model, "keep_alive": 0}, timeout=60)
    except Exception:
        pass


def placement(model):
    for m in get("/api/ps").get("models", []):
        if m.get("name", "").split(":")[0].lower() == model.split(":")[0].lower():
            total, vram = m.get("size", 0), m.get("size_vram", 0)
            return "%.1f GB, %d%% on GPU" % (total / 1e9, 100 * vram / total if total else 0)
    return "not loaded"


def bench(model, ctx=4096, think=False):
    unload(model)
    time.sleep(1)
    screen = fake_screen()
    msgs = [{"role": "system", "content": SYSTEM},
            {"role": "user", "content": "Task: type hello into the editor.\n\nScreen:\n" + screen}]
    opts = {"num_ctx": ctx, "temperature": 0.2, "num_predict": 200}
    t0 = time.time()
    r = post("/api/chat", {"model": model, "messages": msgs, "stream": False, "options": opts,
                           "think": think, "format": "json", "keep_alive": "5m"})
    wall_cold = time.time() - t0
    where = placement(model)
    # warm run: model already loaded, a different screen so the prompt cache is mostly cold
    msgs[1]["content"] = "Task: open the File menu.\n\nScreen:\n" + fake_screen(95)
    t0 = time.time()
    r = post("/api/chat", {"model": model, "messages": msgs, "stream": False, "options": opts,
                           "think": think, "format": "json", "keep_alive": "5m"})
    wall_warm = time.time() - t0
    pe_n, pe_ns = r.get("prompt_eval_count", 0), r.get("prompt_eval_duration", 1)
    ev_n, ev_ns = r.get("eval_count", 0), r.get("eval_duration", 1)
    res = {
        "model": model, "ctx": ctx, "think": think, "placement": where,
        "load_s": round(r.get("load_duration", 0) / 1e9, 2),
        "cold_turn_s": round(wall_cold, 2), "warm_turn_s": round(wall_warm, 2),
        "prompt_tokens": pe_n, "prompt_tok_s": round(pe_n / (pe_ns / 1e9), 1),
        "gen_tokens": ev_n, "gen_tok_s": round(ev_n / (ev_ns / 1e9), 1),
        "reply": r.get("message", {}).get("content", "")[:160],
    }
    return res


def bench_vision(model):
    """Time one screenshot description with a vision model."""
    try:
        from PIL import ImageGrab
    except ImportError:
        return {"model": model, "error": "Pillow missing"}
    img = ImageGrab.grab()
    img.thumbnail((1024, 1024))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    b64 = base64.b64encode(buf.getvalue()).decode()
    unload(model)
    out = {}
    for label in ("cold", "warm"):
        t0 = time.time()
        r = post("/api/chat", {"model": model, "stream": False, "think": False, "keep_alive": "5m",
                               "options": {"num_ctx": 4096, "num_predict": 120, "temperature": 0.2},
                               "messages": [{"role": "user", "content": "In two sentences, what app is on screen and what is it showing?",
                                             "images": [b64]}]})
        out[label + "_s"] = round(time.time() - t0, 2)
    out.update({"model": model, "kind": "vision", "placement": placement(model),
                "gen_tok_s": round(r.get("eval_count", 0) / (r.get("eval_duration", 1) / 1e9), 1),
                "reply": r.get("message", {}).get("content", "")[:200]})
    return out


def main():
    names = sys.argv[1:] or [m["name"] for m in get("/api/tags")["models"]]
    results = []
    for name in names:
        caps = post("/api/show", {"model": name}).get("capabilities", [])
        print("== %s  %s" % (name, caps), flush=True)
        try:
            res = bench(name)
            print(json.dumps(res, indent=1), flush=True)
            results.append(res)
            if "vision" in caps:
                v = bench_vision(name)
                print(json.dumps(v, indent=1), flush=True)
                results.append(v)
        except Exception as e:
            print("   failed:", e, flush=True)
        unload(name)
    with open(os.path.join(HERE, "bench_results.jsonl"), "a", encoding="utf-8") as f:
        for r in results:
            r["when"] = time.strftime("%Y-%m-%d %H:%M")
            f.write(json.dumps(r) + "\n")


if __name__ == "__main__":
    main()
