"""The floating bar, global hotkeys and the worker thread.

Tk owns the main thread and is the only thread that touches widgets. The agent
runs on a worker thread and talks to the bar through a queue. While a task runs,
the bar turns click-through and never takes focus, so the agent can click
whatever is underneath it and the user's app keeps the keyboard.
"""
import os
import queue
import threading
import time
import tkinter as tk
from tkinter import font as tkfont

from . import winapi

BG, PANEL, FG, DIM, ACCENT, WARN, ERR, OK = "#16171c", "#1f2128", "#e9eaf0", "#8a8f9e", "#6ea8ff", "#ffb454", "#ff6b6b", "#5fd38d"
WS_EX_TRANSPARENT, WS_EX_LAYERED, WS_EX_NOACTIVATE, WS_EX_TOOLWINDOW = 0x20, 0x80000, 0x08000000, 0x80
HINT = "Enter to run  ·  Ctrl+Alt+Space show/hide  ·  hold F8 to talk  ·  Esc Esc to stop"


class BarUI:
    """What the Session calls. Every call is queued to the Tk thread."""

    def __init__(self, app):
        self.app = app

    def status(self, text, kind="info"):
        self.app.post("status", text, kind)

    def step(self, text):
        self.app.post("step", text)

    def say(self, text):
        self.app.post("say", text)

    def finished(self, summary, seconds):
        self.app.post("finished", summary, seconds)

    def confirm(self, reason, seconds):
        box = {"ok": None, "ev": threading.Event()}
        self.app.post("confirm", reason, seconds, box)
        stop = self.app.session.stop if self.app.session else threading.Event()
        while not box["ev"].wait(0.05):
            if stop.is_set():
                return False
        return bool(box["ok"])


def replace_old_instance(log_dir):
    """Only one bar at a time: two would both grab Ctrl+Alt+Space and F8. A new start
    (run.bat again, after an update) closes the bar that is already running."""
    import subprocess
    me = os.getpid()
    parent = os.getppid()  # the py/pyw launcher that started this bar: killing it would kill us
    script = ("Get-CimInstance Win32_Process -Filter \"CommandLine like '%-m updraft%'\" | "
              "ForEach-Object { '{0}|{1}' -f $_.ProcessId, $_.CommandLine }")
    try:
        lines = subprocess.run(["powershell", "-NoProfile", "-Command", script], capture_output=True, text=True,
                               timeout=15, creationflags=0x08000000).stdout.splitlines()
    except Exception:
        lines = []
    for line in lines:
        pid, _, cmd = line.partition("|")
        if not pid.strip().isdigit() or int(pid) in (me, parent):
            continue
        if "powershell" in cmd.lower() or "--task" in cmd or "--screen" in cmd:
            continue  # a test run or this very query, not a bar
        subprocess.run(["taskkill", "/PID", pid.strip(), "/T", "/F"], capture_output=True, creationflags=0x08000000)
    os.makedirs(log_dir, exist_ok=True)


class App:
    def __init__(self, cfg):
        replace_old_instance(cfg["log_dir"])
        self.cfg = cfg
        self.q = queue.Queue()
        self.tasks = queue.Queue()
        self.session = None
        self.running = False
        self.visible = False
        self.target = 0
        self.last_esc = 0.0
        self.confirm_box = None
        self.from_voice = False
        self._build()
        self.voice = None
        self.speaker = None
        if cfg.get("voice"):
            from .voice import Speaker, Voice
            self.voice = Voice(cfg["whisper_model"], on_text=lambda t: self.post("heard", t),
                               on_state=lambda s: self.post("mic", s))
            self.speaker = Speaker() if cfg.get("speak_answers") else None
        threading.Thread(target=self._worker, daemon=True).start()
        self._hotkeys()

    # ------------------------------------------------------------------ window
    def _build(self):
        r = self.root = tk.Tk()
        r.withdraw()
        r.overrideredirect(True)
        r.attributes("-topmost", True)
        r.attributes("-alpha", 1.0)
        r.configure(bg=ACCENT)
        base = tkfont.nametofont("TkDefaultFont").actual("family")
        fam = "Segoe UI" if "Segoe UI" in tkfont.families() else base
        self.f_big = tkfont.Font(family=fam, size=13)
        self.f_small = tkfont.Font(family=fam, size=9)
        self.f_log = tkfont.Font(family=fam, size=10)
        outer = tk.Frame(r, bg=BG, padx=14, pady=10)
        outer.pack(fill="both", expand=True, padx=1, pady=1)
        top = tk.Frame(outer, bg=BG)
        top.pack(fill="x")
        self.dot = tk.Label(top, text="●", fg=ACCENT, bg=BG, font=self.f_big)
        self.dot.pack(side="left", padx=(0, 8))
        self.entry = tk.Entry(top, bg=BG, fg=FG, insertbackground=FG, relief="flat", font=self.f_big,
                              disabledbackground=BG, disabledforeground=DIM)
        self.entry.pack(side="left", fill="x", expand=True)
        self.entry.bind("<Return>", self._submit)
        self.entry.bind("<Escape>", lambda e: self.hide())
        self.placeholder = "Ask or tell Updraft..."
        self._set_placeholder()
        self.entry.bind("<FocusIn>", self._clear_placeholder)
        self.btn = tk.Label(top, text="Stop", fg=ERR, bg=PANEL, font=self.f_small, padx=10, pady=3, cursor="hand2")
        self.btn.bind("<Button-1>", lambda e: self.stop_task())
        self.status = tk.Label(outer, text="starting...", fg=DIM, bg=BG, font=self.f_small, anchor="w")
        self.status.pack(fill="x", pady=(6, 0))
        self.log = tk.Text(outer, height=1, bg=BG, fg=FG, relief="flat", font=self.f_log, wrap="word",
                           highlightthickness=0, padx=0, pady=2)
        self.log.tag_configure("dim", foreground=DIM)
        self.log.tag_configure("say", foreground=OK)
        self.log.tag_configure("err", foreground=ERR)
        self.log.configure(state="disabled")
        self.confirm_row = tk.Frame(outer, bg=BG)
        self.confirm_lbl = tk.Label(self.confirm_row, text="", fg=WARN, bg=BG, font=self.f_log, anchor="w")
        self.confirm_lbl.pack(side="left", fill="x", expand=True)
        self.b_run = tk.Label(self.confirm_row, text="Run now", fg=BG, bg=WARN, font=self.f_small, padx=10, pady=3, cursor="hand2")
        self.b_run.pack(side="right", padx=(6, 0))
        self.b_cancel = tk.Label(self.confirm_row, text="Cancel (Esc)", fg=FG, bg=PANEL, font=self.f_small, padx=10, pady=3, cursor="hand2")
        self.b_cancel.pack(side="right")
        self.b_run.bind("<Button-1>", lambda e: self._answer_confirm(True))
        self.b_cancel.bind("<Button-1>", lambda e: self._answer_confirm(False))
        self.hint = tk.Label(outer, text=HINT, fg=DIM, bg=BG, font=self.f_small, anchor="w")
        self.hint.pack(fill="x", pady=(4, 0))
        w = 760
        sw = r.winfo_screenwidth()
        r.geometry("%dx%d+%d+%d" % (w, 96, (sw - w) // 2, 56))
        r.update_idletasks()
        self.hwnd = winapi.user32.GetAncestor(r.winfo_id(), 2)
        winapi.set_exstyle(self.hwnd, add=WS_EX_TOOLWINDOW)
        if not os.environ.get("UPDRAFT_SHOW_IN_CAPTURE"):
            winapi.hide_from_capture(self.hwnd)  # never in the agent's own screenshots
        r.after(40, self._pump)

    def _set_placeholder(self):
        if not self.entry.get():
            self.entry.insert(0, self.placeholder)
            self.entry.configure(fg=DIM)

    def _clear_placeholder(self, _=None):
        if self.entry.get() == self.placeholder:
            self.entry.delete(0, "end")
            self.entry.configure(fg=FG)

    def _fit(self):
        lines = int(self.log.index("end-1c").split(".")[0])
        shown = min(max(lines, 1), 7) if self.log.get("1.0", "end").strip() else 0
        if shown:
            self.log.configure(height=shown)
            if not self.log.winfo_ismapped():
                self.log.pack(fill="x", pady=(4, 0), before=self.hint)
        elif self.log.winfo_ismapped():
            self.log.pack_forget()
        self.root.update_idletasks()
        h = self.root.winfo_reqheight()
        x, y = self.root.winfo_x(), self.root.winfo_y()
        self.root.geometry("%dx%d+%d+%d" % (760, h, x, y))

    def _log(self, text, tag=None):
        self.log.configure(state="normal")
        if self.log.get("1.0", "end").strip():
            self.log.insert("end", "\n")
        self.log.insert("end", text, tag)
        # keep the last 7 lines
        lines = int(self.log.index("end-1c").split(".")[0])
        if lines > 7:
            self.log.delete("1.0", "%d.0" % (lines - 6))
        self.log.configure(state="disabled")
        self.log.see("end")
        self._fit()

    def _clear_log(self):
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.configure(state="disabled")
        self._fit()

    def _set_status(self, text, kind="info"):
        self.status.configure(text=text, fg={"info": DIM, "warn": WARN, "error": ERR, "ok": OK}.get(kind, DIM))
        self.dot.configure(fg={"info": ACCENT, "warn": WARN, "error": ERR, "ok": OK}.get(kind, ACCENT))

    # ------------------------------------------------------------------ show / hide
    def show(self):
        fg = winapi.top_level(winapi.foreground())
        if fg and fg != self.hwnd:
            self.target = fg
        self.visible = True
        self.root.deiconify()
        self.root.attributes("-topmost", True)
        if not self.running:
            self._interactive(True)
            winapi.focus(self.hwnd)
            self.entry.focus_force()
            self._clear_placeholder()
            self.entry.select_range(0, "end")

    def hide(self):
        if self.running:
            return
        self.visible = False
        self.root.withdraw()
        if self.target:
            winapi.focus(self.target)

    def toggle(self):
        if self.running:
            self.stop_task()
        elif self.visible:
            self.hide()
        else:
            self.show()

    def _interactive(self, on):
        """on: normal window. off: click-through and never focused (while the agent works)."""
        if on:
            winapi.set_exstyle(self.hwnd, remove=WS_EX_TRANSPARENT | WS_EX_NOACTIVATE)
        else:
            winapi.set_exstyle(self.hwnd, add=WS_EX_TRANSPARENT | WS_EX_NOACTIVATE | WS_EX_LAYERED)

    # ------------------------------------------------------------------ tasks
    def _submit(self, _=None):
        text = self.entry.get().strip()
        if not text or text == self.placeholder or self.running:
            return
        self.start_task(text, voice=False)

    def start_task(self, text, voice=False):
        self.from_voice = voice
        self.running = True
        self.entry.delete(0, "end")
        self.entry.insert(0, text)
        self.entry.configure(state="disabled")
        self.btn.pack(side="right", padx=(8, 0))
        self._clear_log()
        self._set_status("working...")
        if not self.visible:
            self.visible = True
            self.root.deiconify()
        self._interactive(False)
        self.tasks.put((text, self.target))

    def stop_task(self):
        if self.session and self.running:
            self.session.stop.set()
            self._set_status("stopping...", "warn")
        if self.confirm_box:
            self._answer_confirm(False)

    def _finished(self, summary, seconds):
        self.running = False
        self.btn.pack_forget()
        self.entry.configure(state="normal")
        self.entry.delete(0, "end")
        self._set_placeholder()
        kind = "warn" if summary in ("stopped", "gave up") or summary.startswith(("error", "stuck", "cancelled", "refused", "the model")) else "ok"
        self._set_status("%s  ·  %.1f s" % (summary, seconds), kind)
        self._interactive(True)
        # hand the keyboard back to the app the user was in
        fg = winapi.top_level(winapi.foreground())
        if fg:
            self.target = fg

    def _answer_confirm(self, ok):
        box = self.confirm_box
        if not box:
            return
        self.confirm_box = None
        self.confirm_row.pack_forget()
        self._interactive(not self.running)
        box["ok"] = ok
        box["ev"].set()
        if not ok:
            self._log("cancelled", "err")
        self._fit()

    def _countdown(self, reason, left):
        if not self.confirm_box:
            return
        if left <= 0:
            self._answer_confirm(True)
            return
        self.confirm_lbl.configure(text="About to %s  ·  runs in %d..." % (reason, left))
        self.root.after(1000, self._countdown, reason, left - 1)

    # ------------------------------------------------------------------ threads
    def post(self, *msg):
        self.q.put(msg)

    def _pump(self):
        try:
            while True:
                msg = self.q.get_nowait()
                kind, args = msg[0], msg[1:]
                if kind == "status":
                    self._set_status(*args)
                elif kind == "step":
                    self._log(args[0], "dim")
                elif kind == "say":
                    self._log(args[0], "say")
                    if self.speaker and self.from_voice:
                        self.speaker.say(args[0])
                elif kind == "finished":
                    self._finished(*args)
                elif kind == "confirm":
                    reason, secs, box = args
                    self.confirm_box = box
                    self.confirm_row.pack(fill="x", pady=(6, 0), before=self.hint)
                    winapi.set_exstyle(self.hwnd, remove=WS_EX_TRANSPARENT)  # buttons clickable, still no focus
                    self._countdown(reason, int(secs))
                    self._fit()
                elif kind == "toggle":
                    self.toggle()
                elif kind == "esc":
                    if self.confirm_box:
                        self._answer_confirm(False)
                    elif self.running:
                        now = time.time()
                        if now - self.last_esc < 0.7:
                            self.stop_task()
                        self.last_esc = now
                elif kind == "mic":
                    s = args[0]
                    if s == "listening":
                        if not self.visible:
                            self.show()
                        self._set_status("listening... (release F8 when done)", "error")
                    elif s == "transcribing":
                        self._set_status("transcribing...", "info")
                    elif s != "idle":
                        self._set_status(s, "warn")
                elif kind == "heard":
                    if not self.running:
                        self.start_task(args[0], voice=True)
                elif kind == "ready":
                    self._set_status(args[0], "ok")
        except queue.Empty:
            pass
        self.root.after(40, self._pump)

    def _worker(self):
        import uiautomation as auto
        from .session import Session
        with auto.UIAutomationInitializerInThread():
            self.session = Session(self.cfg, BarUI(self))
            try:
                secs = self.session.brain.warmup()
                self.post("ready", "ready  ·  %s loaded in %.1f s" % (self.cfg["model"], secs))
                threading.Thread(target=self.session.brain.warm_vision, daemon=True).start()
            except Exception as e:
                self.post("status", str(e), "error")
            while True:
                text, target = self.tasks.get()
                self.session.run(text, target)

    def _hotkeys(self):
        from pynput import keyboard as kb
        talk = self.cfg.get("talk_key", "f8").lower()

        def on_toggle():
            self.post("toggle")

        self.hk = kb.GlobalHotKeys({self.cfg["hotkey"]: on_toggle})
        self.hk.daemon = True
        self.hk.start()
        held = {"talk": False}

        def name(key):
            return (getattr(key, "char", None) or str(key).replace("Key.", "")).lower()

        def on_press(key, injected=False):
            if injected:  # our own SendInput keys must never trigger anything
                return
            n = name(key)
            if n == "esc":
                self.post("esc")
            elif n == talk and self.voice and not held["talk"] and not self.running:
                held["talk"] = True
                self.voice.start()

        def on_release(key, injected=False):
            if injected:
                return
            if name(key) == talk and held["talk"]:
                held["talk"] = False
                self.voice.stop()

        self.kl = kb.Listener(on_press=on_press, on_release=on_release)
        self.kl.daemon = True
        self.kl.start()

    def run(self):
        self.show()
        self._set_status("loading %s..." % self.cfg["model"])
        try:
            self.root.mainloop()
        except KeyboardInterrupt:
            pass
