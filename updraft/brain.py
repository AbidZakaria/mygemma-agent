"""Brain: talk to Ollama.

Measured on this PC: Ollama cannot rewind MyGemma's cache (gemma4 uses
sliding-window attention). Any change earlier in the prompt makes it re-read
the whole prompt (~5.7 s), while appending costs only the new tokens (~3 s for
a new screen), and an exact repeat costs 0.1 s. So the brain keeps ONE
conversation that only ever grows: every task, screen, reply and result is
appended, replies are stored exactly as generated, and the conversation is
reset only when it nears the context limit.

Replies stream in, and each command line is handed over the moment its
newline arrives, so the first action runs while the model is still writing.
"""
import json
import re
import time
import urllib.request

SYSTEM = """You are Updraft. You operate this Windows PC for the user by giving commands.
You get a task, then after each of your replies the result and the new screen: the active window and a numbered list of its elements.
Reply ONLY with commands, one per line, no other words:
click N            click element N
dclick N           double-click element N (open a file or folder)
rclick N           right-click element N
type N "text"      put text into field N (replaces what is there)
type "text"        type at the cursor
key COMBO          press keys: enter, tab, esc, ctrl+s, ctrl+l, alt+f4, win ...
scroll N down      scroll element N (or up); without N scrolls the window
open "name"        open an app, folder or website, e.g. open "notepad", open "youtube.com"
wait S             wait S seconds (at most 10) for something to load
look               see the screen again before deciding more
read               get the text of the whole page or window (prices, descriptions, parts not on screen)
say "text"         tell the user something (answers to questions)
ask "question"     ask the user, only when the task is unclear
done "summary"     the task is finished (summary of at most 6 words)
Rules:
- Use only element numbers from the latest screen. Never invent numbers.
- Give every command you are sure of, at most 5, then end with done if they finish the task, or look if you must see the result first.
- After look or read, stop writing. You will get the result and the new screen in the next message.
- When the screen shows the task is already complete, reply only: done "summary".
- For a question about the screen or page, answer with say, then done.
- When the task asks you to find, compare or judge something, answer it: say what you found, with names and prices. Opening the page alone is not done.
- In a browser, to go to a site: key ctrl+l, type "address", key enter.
- Prefer shortcuts you know over menus: ctrl+a select all, ctrl+c copy, ctrl+v paste, ctrl+z undo, ctrl+s save, ctrl+f find, ctrl+t new tab, ctrl+w close tab.
- A menu you opened shows its items marked (in open menu). Click the item you need.
- Element numbers stay the same between screens; new things get new numbers.
- Never type passwords. If something needs the user, use ask.

Examples. Each shows a task, the part of the screen that matters, and one whole reply:

Task: turn on word wrap. Screen: 9 menuitem "Format" in Notepad.
Reply:
click 9
look

Task: turn on word wrap. Screen: 9 menuitem "Format", 23 menuitem "Word Wrap" (in open menu).
Reply:
click 23
done "word wrap on"

Task: search youtube for lofi music. Screen: a browser.
Reply:
key ctrl+l
type "youtube.com/results?search_query=lofi+music"
key enter
done "searched YouTube"

Task: select all the text and replace it with hi. Screen: 5 edit "Text Editor" in Notepad.
Reply:
key ctrl+a
type "hi"
done "replaced the text"

Task: which of these phones has the best camera? Page text: "Pixel 7, DZD40,000" "Galaxy A14, DZD22,000" "iPhone 8, DZD30,000".
Reply:
say "The Pixel 7 for DZD40,000 has the best camera. The Galaxy A14 for DZD22,000 is the cheapest."
done "compared phones"

Task: open my downloads folder. Screen: the desktop.
Reply:
open "downloads"
done "opened Downloads"

Task: write a short thank-you note in this email. Screen: 14 document "Message body" <focus>.
Reply:
type 14 "Hi, thank you for your help today. Best regards"
done "wrote the note"

Task: what does this error mean? Screen: 12 text "Error 0x80070005: Access is denied".
Reply:
say "Windows refused access: run it as administrator or check the file's permissions."
done "answered"

Task: rename the file report.txt to final.txt. Screen: 22 listitem "report.txt" in Explorer.
Reply:
rclick 22
look"""

LEAK = re.compile(r"<\|?[a-z_]+\|?>|<channel\|>|<turn\|>", re.I)


class OllamaError(Exception):
    pass


class Brain:
    def __init__(self, cfg, stop_event):
        self.cfg = cfg
        self.stop = stop_event
        self.host = cfg["host"].rstrip("/")
        self.last = {}
        self.used = 0  # tokens in the conversation after the last reply
        self.reset()

    # ------------------------------------------------------------ conversation
    def reset(self):
        self.convo = [{"role": "system", "content": SYSTEM}]
        self.used = 0

    def add_user(self, text):
        self.convo.append({"role": "user", "content": text})

    def room_left(self):
        return self.cfg["num_ctx"] - self.used

    def needs_reset(self, next_chars):
        """True when the next message might overflow the context window."""
        est = next_chars / 3.0 + self.cfg["max_reply_tokens"] + 64
        return self.used and self.used + est > self.cfg["num_ctx"] * 0.9

    # ------------------------------------------------------------ http
    def _req(self, path, body, timeout=300):
        req = urllib.request.Request(self.host + path, data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
        try:
            return urllib.request.urlopen(req, timeout=timeout)
        except Exception as e:
            raise OllamaError("Ollama is not answering at %s (%s). Is it running?" % (self.host, e))

    def _options(self):
        c = self.cfg
        return {"num_ctx": c["num_ctx"], "temperature": c["temperature"], "num_predict": c["max_reply_tokens"]}

    def warmup(self):
        """Load the model and put the system prompt in the cache: the first real task
        then only pays for its own words and screen."""
        t0 = time.time()
        self.reset()
        # Measured here: Ollama reuses MyGemma's cache only when the shared prefix is longer
        # than its 512-token sliding window, which is why SYSTEM is kept above ~560 tokens.
        self.add_user('Task: none yet. Reply: done "ready"')
        for _ in self.stream_lines():
            pass
        return time.time() - t0

    def stream_lines(self, prefix=""):
        """Stream a reply to the conversation, yielding complete lines as they arrive.
        The whole reply is always read to the end and appended word for word, so the
        next request is an exact extension of what Ollama has cached.

        prefix starts the reply for the model (e.g. 'say "' when only an answer makes
        sense). Measured: after a fresh start the model ignored "answer from the page
        text" and invented clicks; with the reply begun for it, it answers. The cache
        stays warm either way (next message read in 0.8 s)."""
        msgs = self.convo + ([{"role": "assistant", "content": prefix}] if prefix else [])
        body = {"model": self.cfg["model"], "messages": msgs, "stream": True, "think": False,
                "keep_alive": self.cfg["keep_alive"], "options": self._options()}
        t0 = time.time()
        self.last = {"first_token_s": None}
        text, buf, held = "", "", ""
        resp = self._req("/api/chat", body)
        try:
            for raw in resp:
                if self.stop.is_set():
                    break
                d = json.loads(raw)
                if d.get("error"):
                    raise OllamaError(d["error"])
                piece = d.get("message", {}).get("content", "")
                if piece and self.last["first_token_s"] is None:
                    self.last["first_token_s"] = time.time() - t0
                if prefix:
                    # hold the start back until it shows whether the model continued the
                    # started reply ('The HP...') or began again with it ('say "The HP...')
                    held += piece
                    if len(held.strip()) < 4 and not d.get("done"):
                        continue
                    piece = held if held.lstrip().lower().startswith(prefix.split()[0]) else prefix + held
                    prefix = ""
                text += piece
                buf += piece
                while "\n" in buf:
                    line, buf = buf.split("\n", 1)
                    line = LEAK.sub("", line)
                    if line.strip():
                        yield line
                if d.get("done"):
                    self.last.update(
                        prompt_tokens=d.get("prompt_eval_count", 0),
                        prompt_s=d.get("prompt_eval_duration", 0) / 1e9,
                        gen_tokens=d.get("eval_count", 0), gen_s=d.get("eval_duration", 0) / 1e9,
                        cut=d.get("done_reason") == "length")
                    self.used = self.last["prompt_tokens"] + self.last["gen_tokens"]
                    break
            tail = LEAK.sub("", buf)
            if tail.strip() and not self.stop.is_set():
                yield tail
        finally:
            self.last["total_s"] = time.time() - t0
            resp.close()
            self.convo.append({"role": "assistant", "content": text})
            self.last["reply"] = text

    def warm_vision(self):
        """Load the small vision model too (0.6 GB next to MyGemma's 3.2 GB on the 8 GB card):
        a cold screenshot caption measured ~15 s, a warm one ~5 s."""
        body = {"model": self.cfg["vision_model"], "prompt": "", "keep_alive": self.cfg["keep_alive"]}
        try:
            with self._req("/api/generate", body, timeout=120) as r:
                r.read()
            return True
        except Exception:
            return False

    def caption(self, image_b64, question):
        """Describe a screenshot with the small vision model (MyGemma has no vision)."""
        body = {"model": self.cfg["vision_model"], "stream": False, "think": False, "keep_alive": self.cfg["keep_alive"],
                "options": {"num_ctx": 4096, "num_predict": 160, "temperature": 0.2},
                "messages": [{"role": "user", "images": [image_b64],
                              "content": "Describe this screen for someone who can't see it, in at most 4 sentences. "
                                         "Include any text that matters to this question: " + question}]}
        with self._req("/api/chat", body, timeout=120) as r:
            d = json.loads(r.read())
        return LEAK.sub("", d.get("message", {}).get("content", "")).strip().replace("\n", " ")[:700]
