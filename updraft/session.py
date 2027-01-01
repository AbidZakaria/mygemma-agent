"""Session: the observe -> think -> act -> check loop for one task."""
import json
import os
import re
import threading
import time

from . import eyes, safety, winapi
from .brain import Brain, OllamaError
from .commands import ParseError, parse_line
from .hands import ActionError, AppIndex, Hands, Stopped
from .router import route

QUESTION = re.compile(r"^(what|what's|whats|why|how|who|where|which|when|is|are|does|do|can you see|explain|read|"
                      r"summari[sz]e|translate|describe|tell me)\b|\?\s*$", re.I)
PICTURE = re.compile(r"\b(image|picture|photo|pic|video|color|colour|look like|looks like|see|chart|graph|drawing|meme)\b", re.I)
NEEDS_ID = {"click", "dclick", "rclick"}
# tasks that are about what a page says, not only where to click
CONTENT = re.compile(r"\b(look for|looking for|find|which|best|cheapest|cheaper|compare|under|below|less than|"
                     r"price|prices|review|reviews|summari[sz]e|read|list|good|tell me|how much|what)\b", re.I)
STATUS = re.compile(r"^(are you (done|finished|there|working|stuck)|did you (finish|do it)|what are you doing|"
                    r"status|what happened|are you ok)\b", re.I)


def _live_focus():
    """(kind, name) of the element that has keyboard focus right now."""
    try:
        import uiautomation as auto
        c = auto.GetFocusedControl()
        return (c.ControlTypeName.replace("Control", "").lower(), c.Name or "")
    except Exception:
        return None


class ConsoleUI:
    """Used by the command line and tests; the overlay implements the same calls."""

    def __init__(self, auto_confirm=True):
        self.auto_confirm = auto_confirm

    def status(self, text, kind="info"):
        print("  ..", text, flush=True)

    def step(self, text):
        print("  ->", text, flush=True)

    def say(self, text):
        print("  Updraft:", text, flush=True)

    def confirm(self, reason, seconds):
        print("  !! about to: %s (%s)" % (reason, "auto-yes" if self.auto_confirm else "refused"), flush=True)
        return self.auto_confirm

    def finished(self, summary, seconds):
        print("  == %s  (%.1f s)" % (summary, seconds), flush=True)


class Session:
    def __init__(self, cfg, ui=None, apps=None):
        self.cfg = cfg
        self.ui = ui or ConsoleUI()
        self.stop = threading.Event()
        self.pid = os.getpid()
        self.apps = apps or AppIndex()
        self.brain = Brain(cfg, self.stop)
        self.hands = Hands(self.stop, self.apps)
        os.makedirs(cfg["log_dir"], exist_ok=True)
        self.log_path = os.path.join(cfg["log_dir"], time.strftime("updraft-%Y%m%d-%H%M%S.jsonl"))
        self.busy = threading.Lock()
        self.idmap, self.next_id = {}, 0
        self.changed = False
        self.last_summary = ""

    def log(self, event, **kw):
        kw.update(event=event, t=round(time.time(), 3))
        try:
            with open(self.log_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(kw, ensure_ascii=False, default=str) + "\n")
        except OSError:
            pass

    # ------------------------------------------------------------------ entry
    def run(self, task, target=None):
        """Run one task to the end. Returns a dict of what happened (used by tests)."""
        if not self.busy.acquire(blocking=False):
            self.ui.status("still working on the last task", "warn")
            return {"ok": False, "summary": "busy"}
        self.stop.clear()
        t0 = time.time()
        out = {"task": task, "ok": False, "summary": "", "steps": [], "route": None}
        try:
            if STATUS.match(task.strip()):
                msg = self.last_summary or "I haven't done anything yet."
                self.ui.say("Last task: " + msg)
                out.update(ok=True, summary="last task: " + msg, route="status")
                return out
            if target:
                winapi.focus(target)
            r = route(task, self.apps, self.pid)
            if r:
                out["route"] = r.label
                self._run_route(r)
                out.update(ok=True, summary=r.label)
                if r.then:  # the route did the opening; the model does the rest
                    out["ok"] = False
                    self._loop(r.then, out, fresh_page=True, text_filter=r.text_filter, answer_only=r.answer_only,
                               ready=r.ready)
            else:
                self._loop(task, out)
        except Stopped:
            out["summary"] = "stopped"
            self.ui.status("stopped", "warn")
        except OllamaError as e:
            out["summary"] = str(e)
            self.ui.status(str(e), "error")
        except Exception as e:  # keep the bar alive whatever happens
            out["summary"] = "error: %s" % e
            self.ui.status("error: %s" % e, "error")
            self.log("crash", error=repr(e))
        finally:
            out["seconds"] = round(time.time() - t0, 2)
            self.log("task_end", **{k: v for k, v in out.items() if k != "steps"})
            if out.get("route") != "status":
                self.last_summary = "%s -> %s" % (task, out["summary"] or "gave up")
            self.ui.finished(out["summary"] or ("done" if out["ok"] else "gave up"), out["seconds"])
            self.busy.release()
        return out

    def _run_route(self, r):
        screen = eyes.Screen(eyes.target_window(self.pid), "", "", [], [], "none", 0)
        for op, arg in r.steps:
            self.hands.check()
            if op == "key":
                self.hands.key(screen, arg)
            elif op == "open":
                self.ui.step("open " + arg)
                self.ui.step(self.hands.open(arg, self.cfg["search_url"]))
            elif op == "url":
                self.ui.step(self.hands.open(arg))
            elif op == "type":
                self.hands.type_here(screen, arg)
            elif op == "focus":
                winapi.focus(arg)
            elif op == "window":
                h = screen.hwnd
                if not h:
                    raise ActionError("no window in front")
                if op == "window" and arg == "close":
                    winapi.close(h)
                else:
                    winapi.show(h, {"minimize": "min", "maximize": "max", "restore": "restore"}[arg])
            elif op == "scroll":
                self.hands.scroll(screen, None, arg)
            elif op == "say":
                self.ui.say(arg)
        self.ui.step(r.label)

    # ------------------------------------------------------------------ model loop
    def _loop(self, task, out, fresh_page=False, text_filter=None, answer_only=False, ready=None):
        cfg = self.cfg
        brain = self.brain
        fails = empty = 0
        nudged = False  # answer-only: the model tried to click instead of answering
        done_so_far = []  # plain record, used only if the conversation has to be reset
        last_result = None
        page_text = None
        question = bool(QUESTION.search(task.strip()))
        content = question or bool(CONTENT.search(task))
        for step in range(cfg["max_steps"]):
            self.hands.check()
            st = {"step": step}
            if step == 0 and fresh_page and eyes._short_app(eyes.target_window(self.pid) or 0) in eyes.BROWSERS:
                # a page the route just opened is still loading ("Untitled - Brave"):
                # wait for its text first, so the element list is of the real page too
                self.ui.status("waiting for the page...")
                page_text = self._page_text(task, wait=8.0 if ready else 6.0, ready=ready)
                if not answer_only and not content:
                    page_text = None  # waited for the load; "play the first video" needs clicks, not text
            screen = eyes.observe(task, own_pid=self.pid, max_elements=cfg["max_elements"])
            self._stable_ids(screen)
            st.update(observe_ms=round(screen.ms), elements=len(screen.elements), source=screen.source)
            if step == 0 and question and (PICTURE.search(task) or len(screen.elements) < 8):
                self.ui.status("looking at the screen...")
                tc = time.time()
                try:
                    screen.caption = self.brain.caption(eyes.screenshot_b64(screen.hwnd), task)
                except Exception as e:
                    self.log("caption_failed", error=repr(e))
                st["caption_s"] = round(time.time() - tc, 2)
            in_browser = screen.app in eyes.BROWSERS
            if step == 0 and content and in_browser and page_text is None:
                page_text = self._page_text(task)
            gave_text = bool(page_text)
            if page_text and text_filter:
                page_text = text_filter(page_text)
            extra = ""
            if page_text:
                extra = "\n\nPage text (also parts you can't see yet):\n" + page_text
                st["page_text"] = len(page_text)
                page_text = None

            def view():
                if answer_only:
                    # only the page text: the numbered list would invite clicks, and its link
                    # names carry the placeholder prices the text filter removed
                    return 'Window: "%s" (%s)%s' % (screen.title, screen.app, extra)
                return screen.text() + extra

            if step == 0:
                msg = "New task: %s\n\nScreen:\n%s" % (task, view())
            else:
                msg = "Result: %s\n\nScreen:\n%s" % (last_result, view())
            if brain.needs_reset(len(msg)):
                # Measured: a reset re-reads ~1,600 tokens (~9 s), while a long context only
                # slows each step by ~1 s (4.3 s at 4,600 tokens vs 3.5 s at 1,600), so the
                # conversation is kept until it nearly overflows
                brain.reset()
                self.idmap, self.next_id = {}, 0
                self._stable_ids(screen)
                recap = ("\nAlready done for this task: " + "; ".join(done_so_far[-8:])) if done_so_far else ""
                msg = "New task: %s%s\n\nScreen:\n%s" % (task, recap, view())
                st["reset"] = True
            brain.add_user(msg)
            st["msg_tail"] = msg[-1200:]
            self.ui.status("thinking...")
            results, finish, acted = [], None, 0
            said, moved, halt, looked, moved_by_open = None, False, False, False, False
            opened = wants_read = False
            cls = winapi.class_name(screen.hwnd) if screen.hwnd else ""
            # every line is read (so the stored reply matches what the model wrote),
            # but after a stop condition the rest is not carried out
            skipped = []
            for line in brain.stream_lines(prefix='say "' if answer_only and (step == 0 or nudged) else ""):
                if halt:
                    try:
                        c = parse_line(line)
                    except ParseError:
                        c = None
                    if c is not None and c.op not in ("look", "read") and len(skipped) < 3:
                        skipped.append(c.show())
                    continue
                try:
                    cmd = parse_line(line)
                except ParseError as e:
                    results.append("error: %s" % e)
                    halt = True
                    continue
                if cmd is None:
                    continue
                if cmd.op == "look":
                    halt = looked = True
                elif cmd.op == "read":
                    if not gave_text:  # it already has this screen's text: nothing to wait for
                        halt = looked = wants_read = True
                elif cmd.op == "say" and re.match(r"^(look|read|wait|click \d+|scroll)\b", cmd.text or "", re.I):
                    halt = looked = True  # a command inside the started say "...": it wants to look first
                elif cmd.op == "say":
                    said = cmd.text
                    self.ui.say(cmd.text)
                elif cmd.op == "done" and (opened or moved) and content:
                    # it opened a page or app it hasn't seen yet, and the task needs more
                    # than opening it ("open marketplace and find a laptop..."): look first
                    results.append("not done yet: check the new screen, then finish the task")
                    halt = looked = True
                elif cmd.op in ("done", "ask"):
                    finish, halt = cmd, True
                elif answer_only and cmd.op in ("click", "dclick", "rclick", "type", "key", "open"):
                    # the route already opened the right page: clicking around (into single
                    # listings, share menus) only loses it. Measured: 6 wasted steps, 98 s.
                    results.append("not allowed: %s. The answer is in the page text: reply with say, then done"
                                   % cmd.show())
                    halt = looked = nudged = True
                elif moved and (cmd.id is not None or not moved_by_open):
                    # a dialog or window the model hasn't seen yet: never act on it blind
                    # (Enter on "Save changes?" would press Save). After `open`, typing into
                    # the new app is expected, so plain type/key may go on.
                    results.append("skipped %s: a new window appeared, look first" % cmd.show())
                    halt = True
                else:
                    res = self._do(cmd, screen, cls)
                    results.append(res)
                    if res.startswith(("failed", "refused", "cancelled")):
                        halt = True
                        continue
                    acted += 1
                    done_so_far.append(cmd.show())
                    if cmd.op == "open":
                        opened = True
                    if self.changed:
                        # a menu or dialog just opened: the model hasn't seen its items,
                        # so anything else in this reply would be a guess
                        results.append("a menu or dialog opened")
                        halt = True
                        continue
                    # another window came to the front (an app opened, a dialog popped up)
                    fg = winapi.top_level(winapi.foreground())
                    if fg and fg != screen.hwnd and winapi.pid_of(fg) != self.pid \
                            and winapi.class_name(fg) != "#32768":  # an open menu is not a new window
                        results.append('now in "%s"' % winapi.title(fg)[:60])
                        screen = eyes.Screen(fg, winapi.title(fg), "", [], [], "moved", 0)
                        cls = winapi.class_name(fg)
                        moved, moved_by_open = True, cmd.op == "open"
            if skipped:
                # the model's own reply (kept word for word) still shows these lines, so say
                # plainly they never happened, or it will think it already answered
                results.append("not run: " + "; ".join(skipped))
            b = brain.last
            st.update(reply=b.get("reply", ""), results=results, prompt_tokens=b.get("prompt_tokens"),
                      prompt_s=round(b.get("prompt_s") or 0, 2), gen_tokens=b.get("gen_tokens"),
                      first_token_s=b.get("first_token_s") and round(b["first_token_s"], 2),
                      model_s=round(b.get("total_s") or 0, 2), context=brain.used)
            out["steps"].append(st)
            self.log("step", task=task, **st)
            bad = [r for r in results if r.startswith(("failed", "error"))]
            fails = fails + 1 if bad else 0
            stopped = [r for r in results if r.startswith(("refused", "cancelled"))]
            if stopped:
                out["summary"] = stopped[-1]
                return
            if finish is not None and not bad:
                if finish.op == "ask":
                    self.ui.say(finish.text)
                    out.update(ok=True, summary="asked: " + finish.text)
                else:
                    out.update(ok=True, summary=finish.text or "done")
                return
            if said is not None and acted == 0 and not bad:
                out.update(ok=True, summary=said[:120])
                return
            if acted == 0 and not bad and finish is None and not looked:
                empty += 1
                results.append("no command was run; reply with commands only")
                if empty >= 2:
                    out["summary"] = "the model gave no usable commands"
                    return
            if fails >= 3:
                out["summary"] = "stuck after 3 failed steps"
                return
            last_result = "; ".join(results) or "ok"
            if wants_read or (opened and content):
                page_text = self._page_text(task, wait=3.0 if opened else 0.0)
        out["summary"] = "stopped after %d steps" % cfg["max_steps"]

    def _page_text(self, task, wait=0.0, ready=None):
        """Text of the front page. A page that just opened (Facebook, shops) fills in
        for a few seconds: wait until its text stops growing, at most `wait` s."""
        end = time.time() + wait
        text, prev = "", -1
        while True:
            self.hands.check()
            fg = eyes.target_window(self.pid)
            text = eyes.read_text(fg, task) if fg else ""
            loading = fg and winapi.title(fg).lower().startswith(("untitled", "new tab", "loading"))
            # Measured on Marketplace: the sidebar's text is complete (and stable) a second
            # before the listings arrive, so a page can say what "loaded" means (ready)
            if time.time() >= end or (len(text) > 300 and len(text) == prev and not loading
                                      and (ready is None or ready(text))):
                break
            prev = len(text)
            time.sleep(0.5)
        return text or "(no text found)"

    def _stable_ids(self, screen):
        """Give each element the same number it had on earlier screens of this
        conversation; new elements (an opened menu, a dialog) get new numbers at the
        end. Small models tend to repeat an earlier plan, and with stable numbers an
        old plan still points at the right things."""
        used = set()
        fresh = []
        for e in screen.elements:
            k = (e.kind, e.name, e.rect[0] // 8, e.rect[1] // 8)
            old = self.idmap.get(k)
            if old is not None and old not in used:
                e.id = old
                used.add(old)
            else:
                fresh.append((e, k))
        for e, k in fresh:
            e.id = self.next_id
            self.next_id += 1
            self.idmap[k] = e.id
        screen.elements.sort(key=lambda e: e.id)

    def _do(self, cmd, screen, cls):
        el = None
        if cmd.id is not None:
            el = screen.get(cmd.id)
            if el is None:
                return "failed: there is no element %d" % cmd.id
        focus = None
        if cmd.op == "key" and (cmd.text or "").lower() in ("enter", "return", "ctrl+enter"):
            focus = _live_focus()
        level, reason = safety.check(cmd, el, screen, cls, focus)
        if level == "block":
            self.ui.step("refused: " + reason)
            return "refused: " + reason
        if level == "confirm":
            self.log("confirm", reason=reason)
            if not self.ui.confirm(reason, self.cfg["confirm_seconds"]):
                return "cancelled by the user: " + reason
        label = cmd.show() + ("  (%s)" % el.name[:40] if el is not None and el.name else "")
        self.ui.step(label)
        try:
            h = self.hands
            if cmd.op == "click":
                r = h.click(screen, el)
            elif cmd.op == "dclick":
                r = h.click(screen, el, double=True)
            elif cmd.op == "rclick":
                r = h.click(screen, el, button="right")
            elif cmd.op == "type":
                r = h.type_into(screen, el, cmd.text) if el is not None else h.type_here(screen, cmd.text)
            elif cmd.op == "key":
                r = h.key(screen, cmd.text)
            elif cmd.op == "scroll":
                r = h.scroll(screen, el, cmd.text)
            elif cmd.op == "open":
                r = h.open(cmd.text, self.cfg["search_url"])
            elif cmd.op == "wait":
                r = h.wait(cmd.text)
            else:
                return "failed: unknown command %s" % cmd.op
        except ActionError as e:
            return "failed: %s: %s" % (cmd.show(), e)
        except Stopped:
            raise
        except Exception as e:  # COM errors: the element vanished or the app is busy
            self.log("action_error", cmd=cmd.show(), error=repr(e))
            return "failed: %s: element %s is gone or not ready" % (cmd.show(), cmd.id)
        self.changed = self._settle(screen, cmd)
        return "ok: %s -> %s" % (cmd.show(), r)

    def _settle(self, screen, cmd):
        """Let the app react before the next look. Menus and dialogs take a moment to
        draw: wait until one appears (or the front window changes), at most 0.8 s."""
        if cmd.op not in ("click", "dclick", "rclick", "key"):
            time.sleep(0.12)
            return False
        el = screen.get(cmd.id) if cmd.id is not None else None
        menuish = cmd.op == "rclick" or (el is not None and el.kind in ("menuitem", "combobox", "splitbutton"))
        pid = winapi.pid_of(screen.hwnd) if screen.hwnd else 0
        before = (len(winapi.popups(pid, main=screen.hwnd)) if pid else 0, winapi.foreground())
        end = time.time() + (0.8 if menuish else 0.35)
        time.sleep(0.1)
        while time.time() < end:
            now = (len(winapi.popups(pid, main=screen.hwnd)) if pid else 0, winapi.foreground())
            if now != before:
                time.sleep(0.12)  # changed: give it one more beat to finish drawing
                return now[0] > before[0] or now[1] != before[1]
            time.sleep(0.05)
        return False
