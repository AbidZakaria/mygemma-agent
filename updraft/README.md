# Updraft

A Skydive-style desktop agent that runs entirely on your own PC. Press a
hotkey, type or say what you want, and it reads the screen and clicks and
types in your apps while you watch. It uses local models through Ollama, so no
screen, audio or text leaves the machine.

How it's built, and why, with the measurements behind each choice:
[ARCHITECTURE.md](ARCHITECTURE.md).

## Start

Needs Ollama running, with `MyGemma` (the brain) and `qwen3.5:0.8b` (eyes for
pictures) pulled. Python 3.12 needs:

```
py -3.12 -m pip install uiautomation pynput pillow numpy sounddevice faster-whisper
```

Then double-click `updraft\run.bat`, or run `py -3.12 -m updraft` from the repo
folder.

| Key | What it does |
|---|---|
| Ctrl+Alt+Space | show or hide the bar (stops a running task) |
| Enter | run what you typed |
| hold F8 | talk; release to run it. Answers are spoken back |
| Esc Esc | stop the current task |
| mouse to the top-left corner | emergency stop |

Things to try: `open notepad` · `type a short poem into notepad` ·
`turn on word wrap` · `open my downloads folder` · `go to the Documents
folder in this window` · `search youtube for lofi hip hop` · `what does this
error mean?` · `close notepad without saving`.

On the web, say what to open and what to do there in one sentence. The opening
is instant, and the model only does the rest:
`look on marketplace for a laptop under 50000 with good battery life` ·
`search google for weather in london and tell me the temperature` ·
`go to en.wikipedia.org/wiki/Algeria and tell me the population` ·
`summarize this page` · `search youtube for lofi hip hop and play the first video`.
Answers appear in green in the bar. Type `are you done?` to hear how the last
task ended.

Starting `run.bat` again closes the bar that is already running, so after an
update just run it again.

Anything that sends, deletes, buys or can't be undone waits 3 seconds with
**Cancel** and **Run now** buttons. It never types into password fields.

## Other commands

```
py -3.12 -m updraft --task "open notepad" --task "type hi into notepad"   run tasks without the bar
py -3.12 -m updraft --screen --delay 3      print what the agent sees in the front window
py -3.12 updraft\bench.py                   model speed on this PC
py -3.12 updraft\tests\test_live.py         real end-to-end tasks with timings (don't touch the PC for ~4 min)
py -3.12 updraft\tests\test_live.py web     only the browser tasks (Facebook must be signed in)
py -3.12 updraft\tests\test_voice.py        microphone and speech-to-text speed
py -3.12 -m unittest discover -s updraft\tests -p "test_units.py"
```

Settings are in `updraft.json`. Logs of what was seen and done go to
`updraft\logs\` (ignored by git, because they contain screen text).
