# Updraft: a local, Skydive-style desktop agent

Updraft is a floating assistant bar for Windows. You call it up with a hotkey,
type or say what you want ("reply to the last message saying I'm on my way",
"open Brave and search for RX 570 drivers", "what's this error on screen?"),
and it reads the screen, then clicks and types in your apps. You can watch and
stop it at any moment. Everything runs on this PC through Ollama, and no
screen, audio or text leaves the machine.

It follows the idea of OpenAI's Skydive (a voice and text agent that watches
the screen and drives apps in real time, pausing before risky actions), but it
is built around what an 8 GB RX 570 and an i7-4790K can do quickly.

## 1. What the hardware allows (measured on this PC, 2027-01-01)

`updraft/bench.py` reproduces these numbers.

| Model | Role test (3 tasks) | Read speed | Write speed | One step, compact reply |
|---|---|---|---|---|
| MyGemma (gemma4 7.5B Q4, 3.2 GB VRAM) | 3 of 3 correct | ~120 to 150 tok/s | ~11.5 tok/s | ~3.5 s |
| phi4-mini (3.8B, 3.1 GB) | wrong ids, invented commands | ~210 tok/s | ~24 tok/s | ~3 s |
| qwen3.5:0.8b (vision, 0.6 GB) | does not follow the format | ~830 tok/s | ~47 tok/s | ~1 s; one screenshot caption ~4.8 s |

Other measurements that shape the design:

* **`localhost` costs 2.05 s per request** on this PC (Windows tries IPv6
  first and Ollama listens only on 127.0.0.1). Updraft always uses
  `http://127.0.0.1:11434`. This alone cut 35 to 50% off each step.
* **Reading is the bottleneck.** A raw 2,300-token screen dump took MyGemma
  ~20 s per step. A pruned 240-token screen took ~2 s. So the screen has to be
  pruned hard, and the fixed part of the prompt has to stay byte-identical so
  Ollama's prompt cache can reuse it.
* **Ollama cannot rewind MyGemma's cache.** gemma4 uses 512-token
  sliding-window attention. Changing anything earlier in the prompt re-reads all
  of it (~5.7 s). Appending reads only the new part (~1.8 s for a new screen),
  and an exact repeat costs 0.1 s. Reuse also works only when the shared prefix
  is longer than ~512 tokens. So the conversation is append-only (section 4),
  and the fixed system prompt is kept above ~560 tokens with worked examples.
  That one change cut the first step of every task from 5.3 s to 2.0 s.
* **`num_ctx` 8192 costs nothing here.** It uses the same 3.2 GB, is 100% on
  the GPU, and steps are slightly faster than at 4096.
* **Replies must be short.** JSON replies were 35 to 60 tokens (3 to 5 s of
  writing). The one-line command language below is 4 to 17 tokens (0.3 to 1.4 s),
  and MyGemma followed it correctly every time.
* **Windows UI Automation (UIA)** reads a busy Explorer window (219
  elements) in ~160 ms and a Brave window in ~35 ms. A vision pass takes ~4.8 s
  and gives no click coordinates. UIA is the main pair of eyes, and vision is a
  fallback.
* Tesseract OCR is installed, for apps that expose no UIA tree (games,
  canvases, some Electron apps).

Target feel: a simple command (open an app, a shortcut, a search) in under
0.5 s with no model call; a step that needs the model in 3 to 5 s, with its
first action starting as soon as the first line streams in.

## 2. The pieces

```
 hotkey / voice            â”Œâ”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€ Updraft process (Python 3.12) â”€â”
 â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â–º Overlay â”€â”¤                                                              â”‚
   Ctrl+Alt+Space  (tkinterâ”‚  Session â”€â”€ Router â”€â”€(match)â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â–º Hands            â”‚
   hold F8 to talk  bar)   â”‚     â”‚          â”‚ no match                    â–²   â”‚            â”‚
                           â”‚     â”‚          â–¼                             â”‚   â–¼            â”‚
                           â”‚     â”‚       Brain (MyGemma, streamed) â”€cmdsâ”€â”€â”˜  Safety gate   â”‚
                           â”‚     â”‚          â–²                                 â”‚ countdown  â”‚
                           â”‚     â–¼          â”‚ pruned screen                   â–¼            â”‚
                           â”‚   Eyes â”€â”€ UIA tree â–¸ OCR â–¸ vision caption     action log      â”‚
                           â”‚     â–²                                                         â”‚
                           â”‚   Voice â”€â”€ mic â–¸ faster-whisper (CPU)                         â”‚
                           â””â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”˜
                                          â”‚ HTTP 127.0.0.1:11434
                                        Ollama â”€â”€ MyGemma (kept warm) Â· qwen3.5:0.8b (on demand)
```

All of it runs in one process. The overlay runs on the Tk main thread, and the
agent loop runs on a worker thread. They talk through a queue, so the bar never
freezes while the model thinks.

| Module | File | Job |
|---|---|---|
| Overlay + hotkeys | `app.py` | Always-on-top bar: input box, live status line, step list, countdown for risky actions, Stop button. It is click-through and never takes focus while a task runs, is left out of screenshots, and is skipped by the eyes. Global keys via pynput: summon or hide, push-to-talk, and stop (Esc twice, or the summon key while a task runs). Keys Updraft itself sends are ignored. |
| Commands | `commands.py` | Parses the one-line command language, forgiving about list numbers, backticks and missing quotes. |
| Win32 | `winapi.py` | ctypes calls for windows, focus, SendInput keys (any Unicode text) and mouse, with no pyautogui delays. |
| Voice | `voice.py` | Optional. Records while the talk key is held (sounddevice, 16 kHz mono) and transcribes on the CPU with faster-whisper `base.en` int8. The bar works by text when voice isn't installed. |
| Eyes | `eyes.py` | Builds the screen description. See section 3. |
| Router | `router.py` | Instant commands with no model call: open an app, open a URL, web search, press a key or shortcut, type text, switch or close a window, what time is it. |
| Brain | `brain.py` | Talks to Ollama. Builds the cache-friendly prompt, streams the reply, and parses each command line the moment it is complete. |
| Hands | `hands.py` | Runs commands. Uses UIA patterns first (Invoke, Value, Toggle, ExpandCollapse), because they work even when the window is covered or moved. Falls back to a real mouse click at the element's centre. Typing goes through SendInput, or the clipboard for long text. Reuses `ui_auto` backends where they fit. |
| Safety | `safety.py` | Classifies each command before it runs: send, post, delete, buy, pay, close an unsaved file, install, anything in a terminal. Those wait for a 3-second visible countdown (Enter runs now, Esc cancels). Nothing is ever typed into a password field. |
| Session | `session.py` | The loop: observe, think, act, check. Keeps a short step history and stops at a step limit, when the model says `done`, or on the stop key. |
| Config | `updraft.json` | Model names, host, hotkeys, step limit, countdown length, which actions need confirmation. |
| Logs | `logs/updraft-*.jsonl` | What was seen, decided and done, per task. Already ignored by `.gitignore`, because it holds screen text. |

## 3. Eyes: turning the screen into a few hundred tokens

1. **Foreground window first.** Read the UIA subtree of the active window
   only, plus a one-line list of other open windows ("also open: Brave,
   Explorer, Discord"), plus the taskbar buttons if the task mentions an app.
2. **Keep what can be used.** Keep elements that are visible, on screen,
   enabled, and either have a name or value or are interactive (button, edit,
   menu item, list item, tab, link, checkbox, combo box). Drop empty panes,
   separators, scroll bars and duplicates of a parent's name.
3. **Rank and cap.** Score each element by how many task words appear in
   its name, then interactive before static, then focused or selected first,
   then top-left to bottom-right. Cap at 60 elements and 80 characters per
   name. This is the step that turned 2,300 tokens into about 300.
4. **Number them.** Each element becomes one line, `12 button "Send"`, and
   the agent keeps a table from number to element (the live UIA element plus
   its rectangle). The model only ever speaks in these numbers, so it never has
   to guess pixel coordinates. Small models are poor at guessing coordinates.
5. **Fallbacks.** If the window gives fewer than 5 useful elements, OCR the
   window with Tesseract and number the words or lines with their boxes
   (`40 text "Play" (ocr)`). If the task is a question about what's on screen
   ("what does this error mean"), caption a 1024-pixel screenshot with
   qwen3.5:0.8b and pass the caption to the brain as text. MyGemma has no
   vision, so the two models together act as one that can see.
6. **Open menus.** Dropdown and context menus are separate popup windows
   (class `#32768`, or popups of the same process). They are read too, and
   their items are marked `(in open menu)`. Without this, the live test showed
   the model clicking "Format" over and over, because it never saw the menu
   open.
7. **Stable numbers.** The session gives each element the same number on
   every screen of the conversation, and new things (an opened menu, a dialog)
   get new numbers at the end. Small models tend to repeat an earlier plan. With
   numbers that shift, a repeated plan clicked "Find..." instead of "Edit", and
   one bad click broke the next three tests.

## 4. Brain: the command language and the prompt

The model answers with commands only, one per line. It may give up to 5 when
it is sure of them, so easy tasks finish in one call:

```
click N                 click element N
type N "text"           focus element N, replace its text
type "text"             type at the current focus
key COMBO               enter, tab, esc, ctrl+s, alt+f4, win+d ...
scroll N up|down        scroll inside element N
open "app or url"       start an app by name, or open a link
wait SECONDS            let a page or app load (max 10)
look                    read the screen again before going on
ask "question"          ask the user something, then stop and wait
say "text"              show text to the user (answers to questions)
done "summary"          task finished
```

This is close to the `ui_auto` script language on purpose, so the two can be
shared later.

**Prompt layout: one conversation that only grows.** Ollama can't rewind this
model's cache (section 1), so nothing already sent is ever changed:

```
[system]    rules, command list, 7 worked examples   ~800 tokens, sent once
[user]      Task: none yet                            warm-up at start
[assistant] done "ready"
[user]      New task: <request>  Screen: <list>       each task is appended...
[assistant] click 9 / look                            ...replies stored word for word
[user]      Result: ok: click 9 -> expanded; a menu or dialog opened  Screen: <list>
[assistant] click 23 / done "word wrap on"
[user]      New task: now save it  Screen: <list>     follow-ups can refer to earlier tasks
...
```

Each step pays only for its new screen. The whole reply is always read to the
end and stored exactly as generated, even after a stop condition, so the next
request is an exact extension of what Ollama has cached. When the conversation
nears 90% of `num_ctx` (8192), it starts over with the system prompt and a
short note of what was already done. That reset is the only slow step.
Settings: `temperature 0.1`, `num_predict 90`, thinking off (thinking text
isn't part of the stored reply, so it would break the cache chain).
`keep_alive: 30m` keeps MyGemma loaded, and the vision model is preloaded next
to it (cold caption ~15 s, warm ~5 s).

**Streaming execution.** Each line runs as soon as its newline arrives, while
the model is still writing the next one. The rest of a reply is skipped (but
still read) when:

* a command fails (unknown element, the element vanished): the failure goes
  back as the result;
* **an action opened a menu or dialog**: the model hasn't seen its items, so
  anything after that is a guess. In testing the model wrote `click 5` (File),
  `click 1` (guessing Exit), `key enter` in one go, and Enter on "Save changes?"
  presses **Save**. Now it looks first, sees Save / Don't Save / Cancel, and
  "Don't Save" goes through the countdown;
* another window came to the front, except right after `open`, where typing
  into the new app is expected.

## 5. Hands and safety

* Click: UIA `Invoke` / `Toggle` / `SelectionItem` / `ExpandCollapse`, else
  the mouse to the rectangle's centre. The cursor moves straight and fast,
  since this is an assistant the user watches, not a bot hiding from anyone.
* Type into element N: `ValuePattern.SetValue` when the element supports it,
  else focus it and send keys. Text over 200 characters goes through the
  clipboard, and the clipboard is restored afterwards.
* Open: the Start-menu app list (the UIA names of installed apps) via
  `shell:AppsFolder`, else the Windows `start` command. URLs open in the
  default browser.
* Before every command, Safety checks the target element's name and the window
  title against patterns (send, post, reply, delete, remove, buy, pay, order,
  checkout, confirm, install, format, sign out...). It also flags enter inside a
  chat or mail window and any typing into a terminal. A flagged command shows
  `About to: click "Send" in Discord` with a 3-second countdown.
* Stop: Esc twice, the summon hotkey, the bar's Stop button, or the mouse in
  the top-left corner (the pyautogui fail-safe). Any of them stops the stream
  and the action queue before the next command runs.
* Step limit: 15 model calls per task (configurable). After two failed steps
  in a row, the agent asks the user instead of guessing.

## 6. Latency budget per model step

| Part | Time on this PC |
|---|---|
| Read screen (UIA, prune, rank) | 0.05 to 0.2 s |
| Prompt read (cached prefix + ~300 new tokens) | 0.5 to 2 s |
| First command line streamed | ~0.5 s after reading |
| Action (UIA pattern or mouse) | 0.05 to 0.3 s |
| Total per step | ~2 to 4 s; router commands < 0.5 s |

`updraft/bench.py` measures the models, and `updraft/test_live.py` measures
real end-to-end tasks on this PC.

## 7. Dependencies (Python 3.12)

Used from what was already installed: pynput, pillow, numpy, plus Tesseract.
Added: `uiautomation` (pulls in `comtypes`) for UIA, and for voice
`sounddevice`, `faster-whisper` and the Whisper `base.en` model (~145 MB,
downloaded once from Hugging Face). Without the voice packages, the bar still
works by text.

## 8. Measured on this PC (2027-01-01)

`updraft/tests/test_live.py` runs real tasks on the desktop and checks each
result through UI Automation. Two runs in a row both passed 9 of 9:

| Task | Path | Time |
|---|---|---|
| warm-up: load MyGemma, cache the system prompt | - | 5.1 s (once, at start) |
| open notepad | router | 0.5 s |
| type hello from updraft into the notepad editor | 1 model step | 3.6 s |
| select all the text and replace it with banana | 1 model step | 3.6 s |
| what word is written in notepad right now? | 1 model step | 3.2 s |
| use the Edit menu to insert the time and date | 3 model steps | 9.5 s |
| go to the Documents folder (Explorer, 46 elements) | 1 model step | 7.7 s |
| close notepad without saving (File, Exit, dialog, countdown) | 3 model steps | 11.6 s |
| open my downloads folder | router | 0.7 s |
| search youtube for lofi hip hop | router | 0.2 s |

Per model step: reading the screen with UIA 20 to 450 ms, reading the new
prompt part 1.5 to 3 s (up to 5.7 s for a 46-element Explorer window), first
command ~0.5 s later.

Voice (`updraft/tests/test_voice.py`): 4.6 s of speech becomes text in
0.7 to 1.0 s on the CPU, 100% of words right. Whisper loads in 1.3 s.

## 9. Web tasks (added after the first real use)

The first real request, "open my fb account in brave and look for a laptop
under 50000dzd with good battery life", looked like a freeze. The model opened
Marketplace and wrote `done` in the same reply, before it had seen the page.
Letting it find its way there instead took 8 steps and 65 s, clicking filters
it didn't need, and it recommended DZD0 placeholder listings. What fixed it:

* **Open first, then let the model finish.** The router now handles "X and Y"
  (and shopping requests) by doing X with no model call: it opens the search URL,
  with `maxPrice` kept in its original case. The model then gets only Y, with
  the page already on screen.
* **Read the page, not just the buttons.** `eyes.read_text` collects the page's
  text (offscreen parts included) through UI Automation in ~40 ms, and the new
  `read` command asks for it. In a browser, the numbered list also drops the
  browser's own buttons (Wallet, Leo, VPN...), which took 19 of the 45 slots,
  and link URLs (~25 tokens each).
* **Answer-only mode.** When Y is a question ("tell me", "which", "find"), the
  model sees only the page text, and its reply is started for it with `say "`.
  Without that, the model clicked into listings and share menus (6 wasted steps).
* **Wait for what matters.** On Marketplace the sidebar is complete a second
  before the listings arrive, so the route says what "loaded" means: prices on
  the page. Placeholder prices and over-budget listings are removed before the
  model sees them.
* **No `done` on a screen it hasn't seen** for tasks that need more than opening.
  Commands skipped after a stop are reported as "not run", because the model's
  stored reply still shows them.

| Task | Before | Now |
|---|---|---|
| the Marketplace request above | 65 s, 8 steps, DZD0 listings | 10 s, 1 step, in-budget listings (4/4 runs) |
| search google for weather in a city and tell me the temperature | opened only | 9 s, correct |
| go to en.wikipedia.org/wiki/Algeria and tell me the population | - | 11â€“15 s, correct (47.6 million) |
| summarize this page in one sentence | - | 15 s |
| search youtube for lofi hip hop and play the first video | opened only | 16â€“17 s, plays |

With these, the live suite has 14 cases; the last three full runs passed
14/14, 13/14 and 14/14.

## 10. Where to go next

* Split a large window into regions and send only the part near the focus
  or the task words, to cut the 5.7 s reads on big Explorer and browser pages.
* Learned shortcuts: remember command sequences that worked ("turn on word
  wrap" â†’ its two clicks) and replay them through the router with no model.
* A second, faster model for the common one-step tasks once a small model
  follows the command format reliably (qwen3.5:0.8b and phi4-mini don't yet).
