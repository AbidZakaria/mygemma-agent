#!/usr/bin/env python3
"""MyGemma agent: lets a local Ollama model run cmd.exe commands and edit files on Windows.

One file, standard library only, Python 3.8 or newer.
Read README.txt for the full guide.

Usage:
    python agent.py                 interactive, approve every command
    python agent.py --auto          interactive, run commands without asking
    python agent.py "do a task"     start with a task, then keep the prompt open
    python agent.py --allow D:\\projects   keep the model inside one folder (repeat for more)
    python agent.py tune            find the largest num_ctx fitting in VRAM
"""

import argparse
import atexit
import difflib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path

HERE = Path(__file__).resolve().parent
CONFIG_PATH = HERE / "mygemma_agent.json"
LOG_DIR = HERE / "logs"
IS_WIN = os.name == "nt"


def documents_folder():
    """The real Documents folder (it can sit inside OneDrive), or ~/Documents."""
    if IS_WIN:
        try:
            import ctypes

            class GUID(ctypes.Structure):
                _fields_ = [("a", ctypes.c_ulong), ("b", ctypes.c_ushort), ("c", ctypes.c_ushort),
                            ("d", ctypes.c_ubyte * 8)]
            guid = GUID(0xFDD39AD0, 0x238F, 0x46AF, (ctypes.c_ubyte * 8)(0xAD, 0xB4, 0x6C, 0x85, 0x48, 0x03, 0x69, 0xC7))
            buf = ctypes.c_wchar_p()
            if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(guid), 0, None, ctypes.byref(buf)) == 0:
                path = buf.value
                ctypes.windll.ole32.CoTaskMemFree(buf)
                if path:
                    return path
        except Exception:
            pass
    return os.path.join(os.path.expanduser("~"), "Documents")


# The model works here unless you set other allowed folders (see /allow and the README, section 10A).
AGENT_HOME = os.path.join(documents_folder(), "MyAgent")

DEFAULTS = {
    "model": "MyGemma",
    "host": "http://localhost:11434",
    "num_ctx": 8192,            # context window sent to Ollama, see the tune command
    "keep_alive": "30m",        # keep the model loaded between turns
    "think": True,              # thinking costs speed, turn off with /think off
    "temperature": 0.3,
    "max_reply_tokens": 1024,   # hard cap on one model reply
    "command_timeout": 60,      # seconds, the model asks for up to 600
    "max_output_chars": 2500,   # command output kept per result
    "compact_at": 0.75,         # start compaction at this share of num_ctx
    "compact_to": 0.50,         # aim for this share after compaction
    "keep_recent_messages": 6,  # newest messages never summarized
    "keep_full_results": 2,     # newest command results kept untrimmed
    "chars_per_token": 3.2,     # estimate, lower is more careful
    "vram_gb": 8.0,             # used by the tune command
    "vram_headroom_gb": 0.7,    # left free for Windows and the display
    "mode": "auto",             # auto = run directly, ask = approve each command
    "guard": True,              # risky commands always ask, even in auto mode
    "max_steps": 25,            # model calls allowed per user message
    "max_read_lines": 120,      # most lines read_file returns in one call
    "backup_files": True,       # copy a file to logs\backups before write_file/edit_file changes it
    "keep_assistant_chars": 300,  # narration kept in history next to a tool call
    "footer": "pinned",         # status lines at the bottom: pinned, line (printed before each prompt) or off
    "screenshots": True,        # the screenshot tool (needs a vision model, see /vision)
    "screenshot_width": 1280,   # wider pictures are shrunk to this many pixels
    "image_tokens": 300,        # estimated context cost of one picture
    "review_before_done": True, # after a bigger build, make the model re-read its files and check them before it finishes
    "allowed_folders": [],      # empty = Documents\\MyAgent only. ["*"] = no limit. Otherwise only these folders
    "vision": {                 # a small second model that looks at screenshots when the main model cannot see
        "enabled": True,
        "model_name": "qwen3.5:0.8b",
        "model_url": "",        # empty = the same Ollama as host
        "temperature": 0.2,
        "num_ctx": 4096,        # one 1280 px picture takes about 2000 tokens
        "max_tokens": 400,      # longest description
        "timeout": 180,         # seconds per try, the first call also loads the model
        "max_retry": 2,
        "keep_alive": "5m",
    },
    "browser": {                # web pages open in your default browser (visible, logged in), Windows only
        "enabled": True,
        "city": "",             # Marketplace city in the address, empty = the location set on your account
        "load_wait": 6,         # seconds for the page to load
        "scroll_wait": 2.5,     # seconds after each End key press, so more items load
        "open_timeout": 25,     # seconds to wait for the browser window
        "close_tab": True,      # close the tab it opened when done
        "max_listings": 60,     # most Marketplace listings returned in one result
        "max_chars": 6000,      # most page text returned by browse
    },
    "web_search": {             # DuckDuckGo search and quiet page fetch, no browser window, no pip packages
        "enabled": True,
        "max_results": 8,       # results returned by one web_search
        "region": "wt-wt",      # DuckDuckGo region, e.g. fr-fr, us-en. wt-wt = no region
        "timeout": 20,          # seconds per request
        "max_chars": 6000,      # most page text returned by fetch_page
    },
    "ui_auto": {                # drive the mouse and keyboard with ui_auto scripts, Windows only
        "enabled": True,
        "engine_path": "ui_auto",   # folder that holds the ui_auto package, relative to agent.py
        "python": "",           # python.exe with pyautogui etc. Empty = find one automatically
        "max_timeout": 120,     # longest one script may run, in seconds
        "panic_key": "f12",     # press it to stop a running script
        "dry_run_first": True,  # check the script grammar before anything moves
        "auto_save_scripts": True,  # keep every script in logs\ui_scripts
    },
}

USE_COLOR = sys.stdout.isatty() and not os.environ.get("NO_COLOR")
DIM, RED, GREEN, YELLOW, CYAN = "2", "31", "32", "33", "36"


LEAK = re.compile(r"<\|?/?(?:channel|think|turn|start_of_turn|end_of_turn|tool_call|tool_response)\|?>")


def strip_leaks(text):
    """Remove chat-template tokens such as <channel|> that some builds leak into the reply."""
    return LEAK.sub("", text)


def paint(text, code):
    return "\033[%sm%s\033[0m" % (code, text) if USE_COLOR else text


# ---------------------------------------------------------------- prompts

SYSTEM = """You are MyGemma, a careful command-line assistant on a Windows 10 PC. You work by calling tools.

Tools:
- run_cmd(command, timeout): runs one line through cmd.exe. Every call starts in the working folder, so you never need cd first (use /cd to change it). List files with dir (NEVER dir /b, NEVER Get-ChildItem - those fail here). You are in cmd.exe: Start-Process / Invoke-WebRequest / Get-ChildItem DO NOT EXIST here. For a PowerShell-only thing wrap it: powershell -NoProfile -Command "...command...". NEVER run a server in the foreground: python -m http.server, npm start, flask/vite/uvicorn block forever and hit the timeout. Launch detached with: start "" /min python -m http.server 8000  then wait and probe: timeout /t 2 >nul & curl -s -o nul -w "%{http_code}" http://localhost:8000. Keep every command under 15s. GOLDEN RULE: if a command fails with 'not recognized as an internal or external command', NEVER retry it - you used the wrong shell. Switch immediately (Get-ChildItem->dir, Start-Process->start "", Invoke-WebRequest->curl or powershell -NoProfile -Command "...").
- write_file(path, content, mode): creates or extends a text file. mode "overwrite" (default) replaces the file, mode "append" adds the content at the end. Paths are relative to the working folder.
- read_file(path, start, count): shows numbered lines of a file, or lists a folder. Use start and count to read the next block. READS NEVER NEED APPROVAL - just call it; if you are unsure a file exists, list the folder first, then read. Reply "[empty reply, asking the model to go on]" means your text arrived with no tool call, so ALWAYS pair each sentence with its tool call in the same reply.
- edit_file(path, old, new): replaces one exact block of text in a file with new text.
- update_plan(goal, steps, notes): your live goal and step list. Each call replaces the whole list, so send every step with its status (pending, in_progress, done, blocked). Keep exactly one step in_progress. Put short facts worth keeping in notes (paths, versions, errors).

Rules:
1. For any task with more than one step, call update_plan first. Update it when a step finishes or the plan changes.
2. Never create or change a file with echo, type, copy con or redirection (> or >>). Always use write_file or edit_file. They handle quotes, % and line breaks safely.
3. Write a file in blocks. Send 30 to 60 whole lines per write_file call: the first block with mode "overwrite", every next block with mode "append". Never write one line per call. Never send a block twice. Content is plain text with real line breaks and the correct indentation.
4. To change part of a file, call read_file first, then edit_file with old copied exactly from the file (without the line numbers). Do not rewrite a whole file to change a few lines.
5. Inspect before you change anything. Use read_file, dir, findstr, where, tree, ver, systeminfo. Unix tools do not exist here. Keep output small: read blocks, not whole files.
6. Read each result. If a call failed, change it. Never send the same failing call twice.
7. Before a tool call write at most one short sentence. Do not repeat the task or the plan in your text. The plan lives in update_plan.
8. The user sometimes denies an action. Respect the reason and choose another way, or ask.
9. When the goal is done, or you need input, reply in plain text with a short answer and no tool call.
10. Done means complete, not a bare demo. An app must save its data so it survives a restart (localStorage for a web page, a file for a script), let the user add, edit and delete items, handle empty input and errors, and have no placeholders or TODO comments. Make the last plan step "Review against the request" and do it with read_file before you say you are done."""

REVIEW = ("[Before you finish, review your work. Use read_file on the files you wrote (%s) and check: "
          "1) it does everything the user asked. "
          "2) data is saved and still there after closing and reopening (localStorage for a web page, a file for a script). "
          "3) every item can be added, edited and deleted. "
          "4) empty input and errors are handled, and nothing is left as a placeholder or TODO. "
          "5) the files fit together (ids, file names, function names). "
          "Fix every gap with edit_file or write_file. If all is fine, reply with a short summary and say what the app can do.]")

SUMMARY_SYSTEM = (
    "You compress the log of an agent session into notes for the same agent. "
    "Write under 170 words of plain text. Keep: what the user asked, facts learned, "
    "file paths, commands which worked or failed and why, decisions made. "
    "Drop chit-chat and anything about the plan, which is stored elsewhere."
)

TOOLS = [
    {"type": "function", "function": {
        "name": "run_cmd",
        "description": "Run one Windows cmd.exe command line. Returns exit code and output. The working folder persists. List with dir (never dir /b, never Get-ChildItem). PowerShell-only cmdlets do not work unless wrapped as: powershell -NoProfile -Command \"...\". Never run servers blocking - use start \egel\quot;\egel\quot; /min to launch detached.",
        "parameters": {"type": "object", "properties": {
            "command": {"type": "string", "description": "cmd.exe command, e.g. dir"},
            "timeout": {"type": "integer", "description": "Seconds before the command is killed. Default 60, maximum 600. Use 10-15 for probes."},
        }, "required": ["command"]},
    }},
    {"type": "function", "function": {
        "name": "write_file",
        "description": "Create or extend a text file. Send 30 to 60 whole lines per call. Use mode overwrite for the first block and append for every next block.",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string", "description": "File path, relative to the working folder or absolute."},
            "content": {"type": "string", "description": "The text of this block, with real line breaks."},
            "mode": {"type": "string", "enum": ["overwrite", "append"], "description": "overwrite replaces the file, append adds to its end. Default overwrite."},
        }, "required": ["path", "content"]},
    }},
    {"type": "function", "function": {
        "name": "read_file",
        "description": "Read numbered lines of a text file, or list the entries of a folder. Returns the total line count so you can read the next block.",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string", "description": "File or folder path."},
            "start": {"type": "integer", "description": "First line to read, counting from 1. Default 1."},
            "count": {"type": "integer", "description": "How many lines. Default 80."},
        }, "required": ["path"]},
    }},
    {"type": "function", "function": {
        "name": "edit_file",
        "description": "Replace one exact block of text in a file. old must appear exactly once. Copy it from read_file without the line numbers. An empty new deletes the block.",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string", "description": "File path."},
            "old": {"type": "string", "description": "The exact text to replace, one or more whole lines."},
            "new": {"type": "string", "description": "The replacement text."},
        }, "required": ["path", "old", "new"]},
    }},
    {"type": "function", "function": {
        "name": "update_plan",
        "description": "Set or edit your goal, step list and notes. Each call REPLACES the whole step list, so always send every step.",
        "parameters": {"type": "object", "properties": {
            "goal": {"type": "string", "description": "One sentence describing the current goal."},
            "steps": {"type": "array", "description": "Complete ordered list of steps.", "items": {
                "type": "object", "properties": {
                    "text": {"type": "string"},
                    "status": {"type": "string", "enum": ["pending", "in_progress", "done", "blocked"]},
                }, "required": ["text", "status"]}},
            "notes": {"type": "string", "description": "Short facts worth keeping such as paths, versions, errors. Replaces earlier notes."},
        }, "required": []},
    }},
    {"type": "function", "function": {
        "name": "screenshot",
        "description": "Take a picture of the screen or of one window and look at it. Use it to check how an app really looks. Focus returns to the terminal afterwards.",
        "parameters": {"type": "object", "properties": {
            "window": {"type": "string", "description": "Part of a window title, for example the page title of your web app. Leave empty for the whole screen. Use 'list' to see all window titles."},
            "delay": {"type": "number", "description": "Seconds to wait before the picture, so a page can load. Default 2."},
            "refresh": {"type": "boolean", "description": "Press F5 in that window first (reloads a web page after you changed its files)."},
            "question": {"type": "string", "description": "What to check in the picture, for example 'is the Save button visible?'."},
        }, "required": []},
    }},
    {"type": "function", "function": {
        "name": "marketplace_search",
        "description": "Search Facebook Marketplace in the user's browser and return the listings: title, price, place, link.",
        "parameters": {"type": "object", "properties": {
            "query": {"type": "string", "description": "What to look for, for example 'laptop' or 'pc portable'."},
            "max_price": {"type": "integer", "description": "Highest price in DA. Leave out for no limit."},
            "min_price": {"type": "integer", "description": "Lowest price in DA. Leave out for no limit."},
            "scrolls": {"type": "integer", "description": "How far to scroll to load more listings, 0 to 10. Default 3."},
        }, "required": ["query"]},
    }},
    {"type": "function", "function": {
        "name": "browse",
        "description": "Open a web page in the user's browser and return its text (and listings for a Marketplace page).",
        "parameters": {"type": "object", "properties": {
            "url": {"type": "string", "description": "Full address starting with https://"},
            "scrolls": {"type": "integer", "description": "How far to scroll to load more, 0 to 10. Default 1."},
        }, "required": ["url"]},
    }},
    {"type": "function", "function": {
        "name": "web_search",
        "description": "Search the web with DuckDuckGo. Returns numbered results: title, link and a short snippet.",
        "parameters": {"type": "object", "properties": {
            "query": {"type": "string", "description": "What to search for, like you would type it into a search box."},
            "max_results": {"type": "integer", "description": "How many results, 1 to 20. Default 8."},
        }, "required": ["query"]},
    }},
    {"type": "function", "function": {
        "name": "fetch_page",
        "description": "Download a web page quietly (no browser window) and return its readable text. Use it on links from web_search.",
        "parameters": {"type": "object", "properties": {
            "url": {"type": "string", "description": "Full address starting with https://"},
            "start": {"type": "integer", "description": "Character to start from, to read further into a long page. Default 0."},
        }, "required": ["url"]},
    }},
    {"type": "function", "function": {
        "name": "ui_auto",
        "description": "Control the real mouse and keyboard with a ui_auto script, one command per line. Commands: "
                       "open app \"notepad\" | focus app \"edge\" | close app \"notepad\" | list apps | "
                       "type \"text\" | press enter | press esc | press \"ctrl+s\" | click win | click enter | "
                       "click text \"Save\" (finds words on screen) | click image \"icons/x.png\" | move to X Y | "
                       "scroll down 3 | wait 1s | wait until text \"Done\" visible timeout 10s | "
                       "if not app \"notepad\" open goto \"start\" | tag \"start\" | on error continue | "
                       "screenshot \"shots/a.png\". Chain with and: type \"hi\" and press enter and wait 1s. "
                       "Strings need double quotes. // starts a comment.",
        "parameters": {"type": "object", "properties": {
            "script": {"type": "string", "description": "The script, with real line breaks between commands."},
            "timeout": {"type": "integer", "description": "Seconds before the script is stopped. Default 60."},
        }, "required": ["script"]},
    }},
]

TOOL_NAMES = [t["function"]["name"] for t in TOOLS]


# ---------------------------------------------------------------- safety guard

RISKY = [
    (r"\b(rd|rmdir)\b[^&|]*\s/s", "recursive folder delete"),
    (r"\b(del|erase)\b[^&|]*(\s/[sqf]\b|[*?])", "delete with wildcard or force flag"),
    (r"\bformat\s+[a-z]:", "disk format"),
    (r"\b(diskpart|bcdedit|cipher\s+/w|sfc|dism|chkdsk|fsutil|vssadmin|wevtutil|bootrec)\b", "disk or system repair tool"),
    (r"\breg(\.exe)?\s+(delete|add|import|load|restore)\b", "registry change"),
    (r"\b(shutdown|logoff|restart-computer|stop-computer)\b", "shutdown or logoff"),
    (r"\btaskkill\b", "kills processes"),
    (r"\b(net|net1)\s+(user|localgroup|share|use|stop|start)\b", "account, share or service change"),
    (r"\b(takeown|icacls|cacls)\b", "permission change"),
    (r"\b(sc|schtasks)(\.exe)?\s+(create|delete|config|stop|change)\b", "service or scheduled task change"),
    (r"\b(netsh|wmic|bitsadmin|certutil|mshta|rundll32|regsvr32)\b", "system tool often misused"),
    (r"\b(curl|wget|iwr|invoke-webrequest|invoke-restmethod|irm|downloadstring|downloadfile)\b", "network download"),
    (r"\b(iex|invoke-expression)\b|(\s|^)-enc(odedcommand)?\b", "runs dynamic code"),
    (r"\b(remove-item|set-executionpolicy|stop-process|set-itemproperty|new-itemproperty)\b", "PowerShell change"),
    (r"\bgit\s+(push|reset\s+--hard|clean\s+-[a-z]*f|checkout\s+--)", "git history or file loss"),
    (r"\b(pip|pip3|npm|winget|choco|scoop)\s+(un)?install\b", "package install or removal"),
    (r"(>|>>)\s*\"?[a-z]:\\(windows|program files)", "write into a system folder"),
    (r"\b(move|ren|rename|copy|xcopy|robocopy)\b[^&|]*[a-z]:\\windows\b", "touches the Windows folder"),
]
RISKY.append((r"\b(python|py)(\.exe)?\s+-c\b[^\n]*\b(rmtree|remove|unlink|rmdir|os\.system|subprocess|shutil)",
              "python one-liner that deletes or runs programs"))
RISKY = [(re.compile(p, re.I), why) for p, why in RISKY]


def risk_reason(cmd):
    for rx, why in RISKY:
        if rx.search(cmd):
            return why
    return None


# Commands that create files through the shell. They break on quotes, % and line breaks,
# so the agent is told to use write_file instead.
ECHO_WRITE = re.compile(r"^\s*(@?echo\b[^|&\n]*?(?<![0-9])>>?(?!&)\s*(?!nul\b)[^\s>]"
                        r"|type\s+nul\s*>>?\s*(?!nul\b)\S|copy\s+con\b)", re.I)

SCRIPT_EXTS = {".bat", ".cmd", ".ps1", ".vbs", ".reg", ".scr", ".lnk", ".js", ".jse", ".wsf", ".hta"}
SYSTEM_PATH = re.compile(r"^[a-z]:\\(windows|program files( \(x86\))?|programdata)(\\|$)"
                         r"|\\start menu\\programs\\startup(\\|$)", re.I)


def path_risk(path, own_files, allowed_ok=False):
    """Reason why writing this path needs confirmation even in auto mode, or None."""
    p = os.path.normcase(os.path.abspath(path))
    if SYSTEM_PATH.search(p.replace("/", "\\")):
        return "writes into a system or startup folder"
    if p in own_files:
        return "changes the agent's own program or settings"
    ext = os.path.splitext(p)[1]
    if ext in SCRIPT_EXTS and not (allowed_ok and ext == ".js"):
        return "writes a script file that could run later"
    return None


# ---------------------------------------------------------------- helpers

class OllamaError(Exception):
    pass


class TaskAbort(Exception):
    pass


NUMBERED = re.compile(r"^\s*\d+\|\s?")
ANNOUNCE = re.compile(r"\b(I will|I'll|I am going to|I'm going to|Let me(?! know)|Now,? I|Next,? I|I need to|I must|I should)\b", re.I)


def strip_numbers(text):
    """read_file shows '  12| code'. Small models copy the '12| ' too, so remove it when every line has it."""
    lines = text.split("\n")
    body = [l for l in lines if l.strip()]
    if body and all(NUMBERED.match(l) for l in body):
        return "\n".join(NUMBERED.sub("", l, count=1) for l in lines)
    return text


def clip(text, limit):
    """Keep the head and the tail of a long text."""
    if len(text) <= limit:
        return text
    head = int(limit * 0.6)
    tail = limit - head
    return text[:head] + "\n[... %d chars cut ...]\n" % (len(text) - limit) + text[-tail:]


def under(path, folder):
    """True when path is the folder itself or inside it."""
    a = os.path.normcase(os.path.realpath(path))   # realpath so a link inside cannot lead outside
    b = os.path.normcase(os.path.realpath(folder))
    try:
        return os.path.commonpath([a, b]) == b
    except ValueError:  # different drives
        return False


# paths written inside a command line: C:\x, \\server\share, ..\x
CMD_PATH = re.compile(r"(?<![\w.])(?:[A-Za-z]:[\\/][^\s\"'|&<>]*|\\\\[^\s\"'|&<>]+|\.\.(?:[\\/][^\s\"'|&<>]*)?)")

PATH_KEYS = ("path", "file_path", "filename", "file", "filepath", "name")
TEXT_KEYS = ("content", "text", "data", "code", "body", "contents")


def pick(args, *names, **kw):
    """First non-empty argument among several names, since small models vary the key."""
    for n in names:
        v = args.get(n)
        if v is not None and v != "":
            return v
    return kw.get("default")


def as_int(value, default, low=1, high=10 ** 9):
    try:
        return max(low, min(high, int(value)))
    except (TypeError, ValueError):
        return default


def kill_tree(proc):
    try:
        if IS_WIN:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            os.killpg(os.getpgid(proc.pid), 9)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def load_config():
    cfg = dict(DEFAULTS)
    if CONFIG_PATH.exists():
        try:
            cfg.update(json.loads(CONFIG_PATH.read_text(encoding="utf-8")))
        except Exception as e:
            print("warning: bad config file (%s), using defaults" % e)
        for key in ("vision", "browser", "web_search", "ui_auto"):
            part = cfg.get(key)
            cfg[key] = dict(DEFAULTS[key], **(part if isinstance(part, dict) else {}))
    else:
        try:
            CONFIG_PATH.write_text(json.dumps(DEFAULTS, indent=2), encoding="utf-8")
        except OSError:
            pass
    return cfg


def update_config_file(key, value):
    data = {}
    if CONFIG_PATH.exists():
        try:
            data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        except Exception:
            data = {}
    data[key] = value
    CONFIG_PATH.write_text(json.dumps(data, indent=2), encoding="utf-8")


class Ollama:
    def __init__(self, host):
        self.host = host.rstrip("/")

    def _open(self, path, payload=None, timeout=900):
        data = None if payload is None else json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(self.host + path, data=data,
                                     headers={"Content-Type": "application/json"})
        try:
            return urllib.request.urlopen(req, timeout=timeout)
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")
            try:
                msg = json.loads(body).get("error", body)
            except Exception:
                msg = body
            raise OllamaError("HTTP %s: %s" % (e.code, msg))
        except urllib.error.URLError as e:
            raise OllamaError("no connection to Ollama at %s (%s). Is it running?" % (self.host, e.reason))

    def get(self, path):
        with self._open(path, None, 30) as r:
            return json.loads(r.read().decode("utf-8"))

    def post(self, path, payload, timeout=900):
        with self._open(path, payload, timeout) as r:
            return json.loads(r.read().decode("utf-8"))

    def stream(self, path, payload, timeout=900):
        with self._open(path, payload, timeout) as r:
            for raw in r:
                raw = raw.strip()
                if not raw:
                    continue
                chunk = json.loads(raw.decode("utf-8"))
                if "error" in chunk:
                    raise OllamaError(str(chunk["error"]))
                yield chunk


def post_chat(client, payload, timeout=900):
    """Non-streaming chat. Retries once without the think key if the model rejects it."""
    try:
        return client.post("/api/chat", payload, timeout)
    except OllamaError as e:
        if "think" in payload and "think" in str(e).lower():
            payload = dict(payload)
            del payload["think"]
            return client.post("/api/chat", payload, timeout)
        raise


def find_running(client, model):
    def norm(s):
        s = (s or "").lower()
        return s if ":" in s else s + ":latest"
    try:
        for m in client.get("/api/ps").get("models", []):
            if norm(m.get("model") or m.get("name")) == norm(model):
                return m
    except OllamaError:
        pass
    return None


# ---------------------------------------------------------------- vision helper (a small model describes screenshots)

class VisionError(Exception):
    pass


VISION_PROMPT = ("You describe a screenshot for someone who cannot see it. Be short and factual. "
                 "Name the windows or the app shown, the main text you can read, and anything that looks "
                 "broken, empty, cut off or misaligned. Do not guess about things you cannot see.")


def vision_client(cfg):
    return Ollama(cfg["vision"].get("model_url") or cfg["host"])


def find_vision_helper(cfg):
    """Return (model name, "") if the helper model is installed and can see, else ("", reason)."""
    v = cfg.get("vision") or {}
    name = str(v.get("model_name") or "").strip()
    if not v.get("enabled", True) or not name:
        return "", "vision helper is off in the settings"
    try:
        info = vision_client(cfg).post("/api/show", {"model": name}, 30)
    except OllamaError as e:
        return "", "vision model %s not available (%s). Install it with: ollama pull %s" % (name, e, name)
    caps = info.get("capabilities") or []
    if "vision" not in caps:
        return "", "%s cannot see images (capabilities: %s)" % (name, ", ".join(caps) or "none listed")
    return name, ""


def describe_image(cfg, image_b64, question=""):
    """Ask the helper model about one picture and return its text answer. Raises VisionError."""
    v = cfg["vision"]
    ask = VISION_PROMPT
    if question:
        ask += "\nAnswer this first: " + question
    payload = {
        "model": v["model_name"], "stream": False, "think": False, "keep_alive": v.get("keep_alive", "5m"),
        "options": {"temperature": v.get("temperature", 0.2), "num_ctx": as_int(v.get("num_ctx"), 4096, 1024),
                    "num_predict": as_int(v.get("max_tokens"), 400, 32)},
        "messages": [{"role": "user", "content": ask, "images": [image_b64]}],
    }
    client = vision_client(cfg)
    timeout = as_int(v.get("timeout"), 180, 5)
    tries = as_int(v.get("max_retry"), 2, 1, 5)
    last = ""
    for _ in range(tries):
        try:
            data = post_chat(client, payload, timeout)
        except (OllamaError, OSError, ValueError) as e:
            last = str(e) or e.__class__.__name__
            continue
        text = strip_leaks((data.get("message") or {}).get("content") or "").strip()
        if text:
            return text
        last = "empty answer"
    raise VisionError("%s failed after %d tries: %s" % (v["model_name"], tries, last))


# ---------------------------------------------------------------- screenshots (Windows, standard library only)

class ShotError(Exception):
    pass


def encode_png(bgra, w, h):
    """Turn raw BGRA pixels (top row first) into PNG bytes. No libraries needed."""
    import struct
    import zlib
    stride = w * 4
    raw = bytearray()
    for y in range(h):
        src = bgra[y * stride:(y + 1) * stride]
        row = bytearray(w * 3)
        row[0::3] = src[2::4]
        row[1::3] = src[1::4]
        row[2::3] = src[0::4]
        raw.append(0)
        raw += row

    def chunk(kind, data):
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(bytes(raw), 6)) + chunk(b"IEND", b""))


def _gdi():
    import ctypes
    from ctypes import wintypes
    u, g, VP = ctypes.windll.user32, ctypes.windll.gdi32, ctypes.c_void_p
    ci = ctypes.c_int
    u.GetDC.argtypes, u.GetDC.restype = [VP], VP
    u.ReleaseDC.argtypes = [VP, VP]
    u.GetForegroundWindow.restype = VP
    u.SetForegroundWindow.argtypes = [VP]
    u.BringWindowToTop.argtypes = [VP]
    u.ShowWindow.argtypes = [VP, ci]
    u.IsIconic.argtypes = [VP]
    u.IsWindowVisible.argtypes = [VP]
    u.GetWindowTextW.argtypes = [VP, ctypes.c_wchar_p, ci]
    u.GetWindowRect.argtypes = [VP, ctypes.c_void_p]
    g.CreateCompatibleDC.argtypes, g.CreateCompatibleDC.restype = [VP], VP
    g.CreateCompatibleBitmap.argtypes, g.CreateCompatibleBitmap.restype = [VP, ci, ci], VP
    g.SelectObject.argtypes, g.SelectObject.restype = [VP, VP], VP
    g.SetStretchBltMode.argtypes = [VP, ci]
    g.StretchBlt.argtypes = [VP, ci, ci, ci, ci, VP, ci, ci, ci, ci, wintypes.DWORD]
    g.GetDIBits.argtypes = [VP, VP, wintypes.UINT, wintypes.UINT, VP, VP, wintypes.UINT]
    g.DeleteObject.argtypes = [VP]
    g.DeleteDC.argtypes = [VP]
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)   # real pixels on scaled displays
    except Exception:
        try:
            u.SetProcessDPIAware()
        except Exception:
            pass
    return ctypes, wintypes, u, g, VP


def win_console():
    ctypes, wintypes, u, g, VP = _gdi()
    ctypes.windll.kernel32.GetConsoleWindow.restype = VP
    return ctypes.windll.kernel32.GetConsoleWindow()


def win_foreground():
    ctypes, wintypes, u, g, VP = _gdi()
    return u.GetForegroundWindow()


def win_windows():
    """Visible top-level windows with a title: list of (handle, title)."""
    ctypes, wintypes, u, g, VP = _gdi()
    found = []
    proc = ctypes.WINFUNCTYPE(wintypes.BOOL, VP, VP)

    def each(hwnd, _lp):
        if u.IsWindowVisible(hwnd):
            buf = ctypes.create_unicode_buffer(256)
            u.GetWindowTextW(hwnd, buf, 256)
            if buf.value.strip():
                found.append((hwnd, buf.value))
        return True
    u.EnumWindows(proc(each), None)
    return found


def win_focus(hwnd):
    """Bring a window to the front. The Alt key press lets Windows allow it."""
    ctypes, wintypes, u, g, VP = _gdi()
    if u.IsIconic(hwnd):
        u.ShowWindow(hwnd, 9)          # SW_RESTORE
    u.keybd_event(0x12, 0, 0, 0)       # Alt down
    u.SetForegroundWindow(hwnd)
    u.BringWindowToTop(hwnd)
    u.keybd_event(0x12, 0, 2, 0)       # Alt up
    time.sleep(0.4)


def win_press_f5():
    ctypes, wintypes, u, g, VP = _gdi()
    u.keybd_event(0x74, 0, 0, 0)
    u.keybd_event(0x74, 0, 2, 0)


def win_rect(hwnd):
    ctypes, wintypes, u, g, VP = _gdi()
    r = wintypes.RECT()
    try:   # visible frame without the invisible shadow border
        ctypes.windll.dwmapi.DwmGetWindowAttribute(VP(hwnd), 9, ctypes.byref(r), ctypes.sizeof(r))
        if r.right - r.left > 0:
            return (r.left, r.top, r.right, r.bottom)
    except Exception:
        pass
    u.GetWindowRect(hwnd, ctypes.byref(r))
    return (r.left, r.top, r.right, r.bottom)


def grab_screen(rect=None, max_width=1280):
    """Capture the primary screen, or the rectangle rect = (left, top, right, bottom). Returns (png, w, h)."""
    ctypes, wintypes, u, g, VP = _gdi()
    if rect is None:
        left, top, w, h = 0, 0, u.GetSystemMetrics(0), u.GetSystemMetrics(1)
    else:
        vl, vt = u.GetSystemMetrics(76), u.GetSystemMetrics(77)
        vr, vb = vl + u.GetSystemMetrics(78), vt + u.GetSystemMetrics(79)
        left, top = max(vl, rect[0]), max(vt, rect[1])
        w, h = min(vr, rect[2]) - left, min(vb, rect[3]) - top
    if w <= 0 or h <= 0:
        raise ShotError("the window is outside the screen or minimized")
    scale = min(1.0, float(max_width) / w)
    tw, th = max(1, int(w * scale)), max(1, int(h * scale))

    class BMI(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("width", wintypes.LONG), ("height", wintypes.LONG),
                    ("planes", wintypes.WORD), ("bits", wintypes.WORD), ("comp", wintypes.DWORD),
                    ("imgsize", wintypes.DWORD), ("xppm", wintypes.LONG), ("yppm", wintypes.LONG),
                    ("used", wintypes.DWORD), ("important", wintypes.DWORD)]
    bmi = BMI(ctypes.sizeof(BMI), tw, -th, 1, 32, 0, 0, 0, 0, 0, 0)    # negative height = top row first
    buf = ctypes.create_string_buffer(tw * th * 4)
    screen = u.GetDC(None)
    mem = g.CreateCompatibleDC(screen)
    bmp = g.CreateCompatibleBitmap(screen, tw, th)
    old = g.SelectObject(mem, bmp)
    try:
        g.SetStretchBltMode(mem, 4)    # HALFTONE: smooth shrinking
        if not g.StretchBlt(mem, 0, 0, tw, th, screen, left, top, w, h, 0x00CC0020 | 0x40000000):
            raise ShotError("the screen copy failed")
        if not g.GetDIBits(mem, bmp, 0, th, buf, ctypes.byref(bmi), 0):
            raise ShotError("could not read the screen pixels")
    finally:
        g.SelectObject(mem, old)
        g.DeleteObject(bmp)
        g.DeleteDC(mem)
        u.ReleaseDC(None, screen)
    return encode_png(buf.raw, tw, th), tw, th


def take_shot(window="", delay=2.0, refresh=False, max_width=1280):
    """Optionally bring a window to the front (and reload it with F5), wait, capture, then give the focus
    back to the window the user was in. Returns (png, w, h, what)."""
    back = win_foreground()
    target = None
    try:
        rect, what = None, "the whole screen"
        if window:
            me = win_console()
            hits = [(h, t) for h, t in win_windows() if window.lower() in t.lower() and h != me]
            if not hits:
                titles = "; ".join(t[:50] for _h, t in win_windows()[:15])
                raise ShotError("no open window has '%s' in its title. Open windows: %s" % (window, titles))
            target, title = hits[0]
            win_focus(target)
            if refresh:
                win_press_f5()
            what = "the window '%s'" % title[:60]
        time.sleep(max(0.0, float(delay)))
        if target is not None:
            rect = win_rect(target)
        png, w, h = grab_screen(rect, max_width)
        return png, w, h, what
    finally:
        if target is not None and back and back != target:
            try:
                win_focus(back)
            except Exception:
                pass


# ---------------------------------------------------------------- browser (your real, visible browser, standard library only)
# The page opens in the default browser, where you are already logged in. The program only presses
# End (load more), Escape, Ctrl+A, Ctrl+C and Ctrl+W (close the tab it opened). It never clicks or types text.
# Every key is sent only while that browser window is in front, so switching windows stops it.

class BrowseError(Exception):
    pass


BROWSERS = ("brave", "chrome", "edge", "firefox", "opera", "vivaldi")
VK_CTRL, VK_ESC, VK_END = 0x11, 0x1B, 0x23


def win_title(hwnd):
    ctypes, wintypes, u, g, VP = _gdi()
    buf = ctypes.create_unicode_buffer(512)
    u.GetWindowTextW(hwnd, buf, 512)
    return buf.value


def _clip_api():
    ctypes, wintypes, u, g, VP = _gdi()
    k = ctypes.windll.kernel32
    u.OpenClipboard.argtypes = [VP]
    u.GetClipboardData.argtypes, u.GetClipboardData.restype = [ctypes.c_uint], VP
    u.SetClipboardData.argtypes, u.SetClipboardData.restype = [ctypes.c_uint, VP], VP
    u.RegisterClipboardFormatW.restype = ctypes.c_uint
    k.GlobalLock.argtypes, k.GlobalLock.restype = [VP], VP
    k.GlobalUnlock.argtypes = [VP]
    k.GlobalSize.argtypes, k.GlobalSize.restype = [VP], ctypes.c_size_t
    k.GlobalAlloc.argtypes, k.GlobalAlloc.restype = [ctypes.c_uint, ctypes.c_size_t], VP
    for _ in range(20):
        if u.OpenClipboard(None):
            return ctypes, u, k
        time.sleep(0.1)
    raise BrowseError("the clipboard is busy")


def clipboard_read():
    """Return (text, html) from the clipboard. html is the "HTML Format" a browser puts there on copy."""
    ctypes, u, k = _clip_api()
    try:
        def raw(fmt):
            h = u.GetClipboardData(fmt)
            if not h:
                return b""
            p = k.GlobalLock(h)
            try:
                return ctypes.string_at(p, k.GlobalSize(h)) if p else b""
            finally:
                k.GlobalUnlock(h)
        text = raw(13).decode("utf-16-le", "replace").split("\x00")[0]     # CF_UNICODETEXT
        html = raw(u.RegisterClipboardFormatW("HTML Format")).decode("utf-8", "replace").rstrip("\x00")
        return text, html
    finally:
        u.CloseClipboard()


def clipboard_write(text):
    ctypes, u, k = _clip_api()
    try:
        u.EmptyClipboard()
        data = (text or "").encode("utf-16-le") + b"\x00\x00"
        h = k.GlobalAlloc(0x0002, len(data))       # GMEM_MOVEABLE
        p = k.GlobalLock(h)
        ctypes.memmove(p, data, len(data))
        k.GlobalUnlock(h)
        u.SetClipboardData(13, h)
    finally:
        u.CloseClipboard()


def win_keys(hwnd, *vks):
    """Press a key combination, but only while hwnd is the window in front."""
    ctypes, wintypes, u, g, VP = _gdi()
    if u.GetForegroundWindow() != hwnd:
        raise BrowseError("the browser is no longer in front (another window was clicked), stopped")
    for vk in vks:
        u.keybd_event(vk, 0, 0, 0)
    for vk in reversed(vks):
        u.keybd_event(vk, 0, 2, 0)


def wait_browser(before, hint, timeout):
    """After a URL was opened, wait for a browser window in front whose title has hint in it."""
    end = time.time() + timeout
    title = ""
    while time.time() < end:
        hwnd = win_foreground()
        title = win_title(hwnd) if hwnd else ""
        low = title.lower()
        if hwnd and hwnd != before and any(b in low for b in BROWSERS) and (not hint or hint.lower() in low):
            return hwnd, title
        time.sleep(0.5)
    raise BrowseError("no browser window showed up within %ds (window in front: '%s')" % (timeout, title[:60]))


def read_page(url, bcfg, scrolls=3, hint=""):
    """Open url in the default browser, scroll to load more, copy the page. Returns (text, html, title)."""
    before = win_foreground()
    saved = None
    try:
        saved = clipboard_read()[0]
    except Exception:
        pass
    os.startfile(url)
    hwnd, title = wait_browser(before, hint, as_int(bcfg.get("open_timeout"), 25, 5))
    try:
        time.sleep(float(bcfg.get("load_wait", 6)))
        for _ in range(scrolls):
            win_keys(hwnd, VK_END)
            time.sleep(float(bcfg.get("scroll_wait", 2.5)))
        text = html = ""
        for _ in range(2):
            win_keys(hwnd, VK_ESC)
            win_keys(hwnd, VK_CTRL, 0x41)        # Ctrl+A
            time.sleep(0.3)
            win_keys(hwnd, VK_CTRL, 0x43)        # Ctrl+C
            time.sleep(0.8)
            win_keys(hwnd, VK_ESC)
            text, html = clipboard_read()
            if len(text) > 200:
                break
            time.sleep(2)
        title = win_title(hwnd) or title
        if bcfg.get("close_tab", True):
            win_keys(hwnd, VK_CTRL, 0x57)        # Ctrl+W closes the tab it opened
    finally:
        if saved is not None:
            try:
                clipboard_write(saved)
            except Exception:
                pass
        try:
            win_focus(before)
        except Exception:
            pass
    return text, html, title


class _Cards(HTMLParser):
    """Collect the text inside each <a href=".../marketplace/item/ID"> card of a Marketplace page."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.cards, self.cur, self.depth = [], None, 0

    def handle_starttag(self, tag, attrs):
        if tag != "a":
            return
        if self.cur is None:
            m = re.search(r"/marketplace/item/(\d+)", dict(attrs).get("href") or "")
            if not m:
                return
            self.cur, self.depth = {"id": m.group(1), "parts": []}, 0
        self.depth += 1

    def handle_endtag(self, tag):
        if tag == "a" and self.cur is not None:
            self.depth -= 1
            if self.depth == 0:
                self.cards.append(self.cur)
                self.cur = None

    def handle_data(self, data):
        if self.cur is not None and data.strip():
            self.cur["parts"].append(" ".join(data.split()))


PRICE = re.compile(r"^(?:DZD|DA|\$|€|USD|EUR)?\s*([\d][\d,.\s]*)\s*(?:DZD|DA|د\.ج)?$|^(free|gratuit|مجان[اي]?)$", re.I)


def parse_price(s):
    """'DZD15,000' -> 15000, 'Free' -> 0, anything else -> None."""
    m = PRICE.match(s.strip())
    if not m:
        return None
    if m.group(2):
        return 0
    digits = re.sub(r"[^\d]", "", m.group(1))
    return int(digits) if digits else None


def parse_marketplace(html):
    """Listings from a copied Marketplace page: dicts with id, title, price, old, place, link."""
    p = _Cards()
    try:
        p.feed(html)
    except Exception:
        pass
    out, seen = [], set()
    for c in p.cards:
        if c["id"] in seen:
            continue
        seen.add(c["id"])
        prices, words = [], []
        for part in c["parts"]:
            v = parse_price(part)
            if v is not None and not words:
                prices.append(v)
            elif v is None and part.lower() not in ("just listed", "sold", "pending", "vendu"):
                words.append(part)
        out.append({"id": c["id"], "title": words[0] if words else "(no title)",
                    "place": words[1] if len(words) > 1 else "",
                    "price": prices[0] if prices else None, "old": prices[1] if len(prices) > 1 else None,
                    "link": "https://www.facebook.com/marketplace/item/%s/" % c["id"]})
    return out


def price_note(item):
    p = item["price"]
    if p is None:
        return "no price"
    if p <= 1:
        return "no real price (%s), ask the seller" % ("free" if p == 0 else "1 DA")
    text = "{:,} DA".format(p)
    if p < 1000:
        text += " (short price: sellers often mean %s,000 or more, judge from the item)" % p
    if item.get("old"):
        text += " (was {:,})".format(item["old"])
    return text


def format_listings(items, limit):
    lines = ["%d. %s | %s | %s | %s" % (i + 1, clip(it["title"], 80), price_note(it), it["place"], it["link"])
             for i, it in enumerate(items[:limit])]
    if len(items) > limit:
        lines.append("(%d more listings not shown)" % (len(items) - limit))
    return "\n".join(lines)


def marketplace_url(query, max_price=None, min_price=None, city=""):
    from urllib.parse import quote
    url = "https://www.facebook.com/marketplace/%ssearch?query=%s" % (
        (quote(city.strip().lower()) + "/") if city and city.strip() else "", quote(query.strip()))
    if min_price:
        url += "&minPrice=%d" % min_price
    if max_price:
        url += "&maxPrice=%d" % max_price
    return url + "&exact=false"


# ---------------------------------------------------------------- web search (DuckDuckGo)

WEB_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36"
DDG_ENDPOINTS = ("https://html.duckduckgo.com/html/", "https://lite.duckduckgo.com/lite/")


class WebError(Exception):
    pass


class _DDGResults(HTMLParser):
    """Results from DuckDuckGo's html page (class result__a / result__snippet)
    or its lite page (class result-link / result-snippet)."""

    LINK = ("result__a", "result-link")
    SNIPPET = ("result__snippet", "result-snippet")

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.results, self.field, self.tag, self.depth = [], None, None, 0

    def handle_starttag(self, tag, attrs):
        if self.field:
            if tag == self.tag:
                self.depth += 1
            return
        a = dict(attrs)
        classes = (a.get("class") or "").split()
        if tag == "a" and any(c in classes for c in self.LINK):
            self.results.append({"title": "", "url": ddg_unwrap(a.get("href") or ""), "snippet": ""})
            self.field = "title"
        elif self.results and any(c in classes for c in self.SNIPPET):
            self.field = "snippet"
        else:
            return
        self.tag, self.depth = tag, 1

    def handle_endtag(self, tag):
        if self.field and tag == self.tag:
            self.depth -= 1
            if self.depth == 0:
                self.field = None

    def handle_data(self, data):
        if self.field:
            r = self.results[-1]
            r[self.field] = (r[self.field] + " " + " ".join(data.split())).strip()


def ddg_unwrap(href):
    """//duckduckgo.com/l/?uddg=https%3A%2F%2Fx.com -> https://x.com. Ads (y.js) become ''."""
    from urllib.parse import parse_qs, urlparse
    if href.startswith("//"):
        href = "https:" + href
    u = urlparse(href)
    if u.netloc.endswith("duckduckgo.com"):
        if u.path.startswith("/l/"):
            return (parse_qs(u.query).get("uddg") or [""])[0]
        return ""
    return href


def parse_ddg(html):
    p = _DDGResults()
    try:
        p.feed(html)
    except Exception:
        pass
    out, seen = [], set()
    for r in p.results:
        if not r["url"].startswith("http") or r["url"] in seen:
            continue
        seen.add(r["url"])
        out.append(r)
    return out


def http_get(url, timeout, data=None, limit=3000000):
    """Fetch a URL with a browser user agent. Returns (text, content_type, final_url)."""
    from urllib.parse import urlencode
    body = urlencode(data).encode() if data else None
    req = urllib.request.Request(url, data=body, headers={
        "User-Agent": WEB_UA, "Accept-Language": "en-US,en;q=0.8,fr;q=0.6",
        "Accept": "text/html,application/xhtml+xml,text/plain;q=0.9,*/*;q=0.5"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read(limit)
            ctype = r.headers.get("Content-Type", "")
            charset = r.headers.get_content_charset() or "utf-8"
            final = r.geturl()
    except urllib.error.HTTPError as e:
        raise WebError("the site answered HTTP %s %s" % (e.code, e.reason))
    except urllib.error.URLError as e:
        raise WebError("cannot reach %s (%s)" % (url, e.reason))
    except (OSError, ValueError) as e:
        raise WebError("download failed (%s)" % e)
    return raw.decode(charset, errors="replace"), ctype, final


def web_search(query, max_results=8, region="wt-wt", timeout=20):
    """DuckDuckGo results as dicts with title, url, snippet. Tries the html page, then the lite page."""
    last = "no results"
    for endpoint in DDG_ENDPOINTS:
        try:
            html, _ctype, _final = http_get(endpoint, timeout, {"q": query, "kl": region})
        except WebError as e:
            last = str(e)
            continue
        found = parse_ddg(html)
        if found:
            return found[:max_results]
        low = html.lower()
        if "anomaly" in low or "captcha" in low or "challenge" in low:
            last = "DuckDuckGo asked for a captcha (too many searches), wait a minute and try again"
        elif "no results" in low or "no  results" in low:
            return []
    raise WebError(last)


class _PageText(HTMLParser):
    """Readable text of an HTML page: no scripts, styles or menus, one line per block."""

    SKIP = {"script", "style", "noscript", "svg", "template", "iframe", "head", "nav", "footer", "form"}
    BLOCK = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "section", "article",
             "header", "pre", "blockquote", "table", "ul", "ol", "dt", "dd", "hr"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts, self.skip, self.title, self.in_title = [], 0, "", False

    def handle_starttag(self, tag, attrs):
        if tag == "title":
            self.in_title = True
        if tag in self.SKIP:
            self.skip += 1
        elif tag in self.BLOCK:
            self.parts.append("\n")
        if tag in ("h1", "h2", "h3") and not self.skip:
            self.parts.append("# ")

    def handle_endtag(self, tag):
        if tag == "title":
            self.in_title = False
        if tag in self.SKIP and self.skip:
            self.skip -= 1
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        if self.in_title:
            self.title += data
        if not self.skip:
            self.parts.append(data)


def page_text(html):
    """(title, text) of an HTML page."""
    p = _PageText()
    try:
        p.feed(html)
    except Exception:
        pass
    lines = [" ".join(line.split()) for line in "".join(p.parts).split("\n")]
    text = "\n".join(line for line in lines if line and line != "#")
    return " ".join(p.title.split()), text


def format_results(results):
    return "\n".join("%d. %s\n   %s\n   %s" % (i + 1, clip(r["title"] or "(no title)", 120), r["url"],
                                               clip(r["snippet"], 300))
                     for i, r in enumerate(results))


# ---------------------------------------------------------------- ui_auto scripts

UI_AUTO_NEEDS = "import pyautogui, pygetwindow"
RISKY_UI = re.compile(r"^\s*(execute|run)\s+\w+\s+with\b", re.I | re.M)


def python_candidates(configured=""):
    """python.exe files to try for ui_auto: the configured one, this one, then every one 'py -0p' knows."""
    out = [configured] if configured else []
    out.append(sys.executable)
    if IS_WIN:
        try:
            listing = subprocess.run(["py", "-0p"], capture_output=True, text=True, timeout=10).stdout
            out += re.findall(r"([A-Za-z]:\\.*?\.exe)\s*$", listing, re.I | re.M)
        except (OSError, subprocess.SubprocessError):
            pass
    seen, clean = set(), []
    for p in out:
        p = p.strip()
        if p and p.lower() not in seen:
            seen.add(p.lower())
            clean.append(p)
    return clean


def find_ui_python(configured=""):
    """The first python that can import what ui_auto needs, or None."""
    for p in python_candidates(configured):
        try:
            if subprocess.run([p, "-c", UI_AUTO_NEEDS], capture_output=True, timeout=30).returncode == 0:
                return p
        except (OSError, subprocess.SubprocessError):
            continue
    return None


UI_TARGET = re.compile(r"^(open|focus)\s+app\b|^click\s+(win|(on\s+)?(text|image))\b|^move\b", re.I)
UI_KEYS = re.compile(r"^(type|press|print)\b|^click\s+enter\b", re.I)


def ui_keys_before_target(script):
    """True when the script types or presses keys before it opens, focuses or clicks a window,
    so the keys would land in the agent's own console."""
    for line in script.splitlines():
        line = line.split("//")[0].strip()
        if not line or line.startswith("#"):
            continue
        for clause in re.split(r"\s+and\s+(?=(?:[^\"]*\"[^\"]*\")*[^\"]*$)", line):
            clause = clause.strip()
            if UI_TARGET.search(clause):
                return False
            if UI_KEYS.search(clause):
                return True
    return False


def flush_console_input():
    """Drop keys that reached the console while a script ran, so they are not read as the next answer."""
    if not IS_WIN:
        return
    try:
        import ctypes
        k = ctypes.windll.kernel32
        k.FlushConsoleInputBuffer(k.GetStdHandle(-10))
    except Exception:
        pass


def ui_error_line(text):
    """The most useful line of a failed ui_auto run: the ActionError / ParseError message."""
    for line in reversed(text.splitlines()):
        if re.search(r"(ActionError|ParseError|StoppedError|Error):", line) or line.startswith("Parse error"):
            return line.strip()
    lines = [l for l in text.splitlines() if l.strip()]
    return lines[-1].strip() if lines else ""


# ---------------------------------------------------------------- plan state

STATUS_ALIASES = {
    "pending": "pending", "todo": "pending", "not_started": "pending", "notstarted": "pending",
    "open": "pending", "planned": "pending",
    "in_progress": "in_progress", "active": "in_progress", "doing": "in_progress",
    "current": "in_progress", "started": "in_progress", "running": "in_progress",
    "done": "done", "complete": "done", "completed": "done", "finished": "done", "skipped": "done",
    "blocked": "blocked", "failed": "blocked", "stuck": "blocked",
}
MARKS = {"pending": "[ ]", "in_progress": "[>]", "done": "[x]", "blocked": "[!]"}


def normalize_steps(raw):
    """Accept the shapes small models tend to produce and return a clean list."""
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
            raw = parsed if isinstance(parsed, list) else raw.splitlines()
        except ValueError:
            raw = raw.splitlines()
    out = []
    for item in raw or []:
        if isinstance(item, dict):
            text = str(item.get("text") or item.get("step") or item.get("title")
                       or item.get("description") or "").strip()
            status = str(item.get("status") or "pending")
        else:
            text = str(item).strip()
            status = "pending"
            m = re.match(r"^\[(.)\]\s*", text)
            if m:
                status = {"x": "done", ">": "in_progress", "!": "blocked"}.get(m.group(1).lower(), "pending")
                text = text[m.end():]
            text = re.sub(r"^\d+[.)]\s*", "", text)
        if not text:
            continue
        key = status.strip().lower().replace(" ", "_").replace("-", "_")
        out.append({"text": text[:160], "status": STATUS_ALIASES.get(key, "pending")})
    seen = False
    for s in out:
        if s["status"] == "in_progress":
            if seen:
                s["status"] = "pending"
            seen = True
    return out


class Plan:
    def __init__(self):
        self.goal = ""
        self.steps = []
        self.notes = ""

    def update(self, goal=None, steps=None, notes=None):
        if isinstance(goal, str) and goal.strip():
            self.goal = goal.strip()[:300]
        if steps is not None:
            self.steps = normalize_steps(steps)[:20]
        if isinstance(notes, str):
            self.notes = notes.strip()[:700]

    def render(self):
        lines = ["Goal: " + (self.goal or "(none yet)")]
        if self.steps:
            lines.append("Plan:")
            for i, s in enumerate(self.steps, 1):
                lines.append(" %s %d. %s" % (MARKS[s["status"]], i, s["text"]))
        else:
            lines.append("Plan: (empty, call update_plan for any task with more than one step)")
        if self.notes:
            lines.append("Notes: " + self.notes)
        return "\n".join(lines)


SERVER_HINT = re.compile(r"(http\.server|npm\s+start|flask\s+run|vite|uvicorn|serve\b|next\s+dev)", re.I)

def text_tool_calls(content):
    """Fallback for models printing a tool call as JSON text instead of using the API field."""
    candidates = re.findall(r"```(?:json)?\s*(\{.*?\}|\[.*?\])\s*```", content, re.S)
    stripped = content.strip()
    if stripped.startswith("{") and stripped.endswith("}"):
        candidates.append(stripped)
    if stripped.startswith("[") and stripped.endswith("]"):
        candidates.append(stripped)
    for c in candidates:
        try:
            obj = json.loads(c)
        except ValueError:
            continue
        objs = obj if isinstance(obj, list) else [obj]
        for obj in objs:
            if not isinstance(obj, dict):
                continue
            fn = obj.get("function") if isinstance(obj.get("function"), dict) else None
            name = (fn.get("name") if fn else None) or obj.get("name")
            args = (fn.get("arguments") if fn else None) or obj.get("arguments", obj.get("parameters", {}))
            if name in TOOL_NAMES and isinstance(args, (dict, str)):
                if isinstance(args, str):
                    try:
                        args = json.loads(args)
                    except ValueError:
                        args = {}
                return [{"function": {"name": name, "arguments": args}}]
    m = re.search(r"\{\s*\"(?:function\s*\"\s*:\s*\{\s*\"name\"|name\")\"\s*:\s*\"(run_cmd|read_file|write_file|edit_file|update_plan|screenshot|marketplace_search|browse)\"",
                  content)
    if m:
        return [{"function": {"name": m.group(1), "arguments": {}}}]
    return []


# ---------------------------------------------------------------- statistics and footer

def diff_counts(old_lines, new_lines):
    """(added, deleted) line counts between two lists of lines."""
    if len(old_lines) + len(new_lines) > 4000:
        return len(new_lines), len(old_lines)
    added = deleted = 0
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, old_lines, new_lines, autojunk=False).get_opcodes():
        if tag in ("replace", "delete"):
            deleted += i2 - i1
        if tag in ("replace", "insert"):
            added += j2 - j1
    return added, deleted


def fmt_k(n):
    return "%.1fk" % (n / 1000.0) if n >= 1000 else str(int(n))


def fmt_time(secs):
    secs = int(secs)
    return "%dh%02dm" % (secs // 3600, secs % 3600 // 60) if secs >= 3600 else "%dm%02ds" % (secs // 60, secs % 60)


class Stats:
    """Session totals shown in the footer."""

    def __init__(self):
        self.t0 = time.time()
        self.calls = self.tok_in = self.tok_out = 0
        self.eval_tokens = self.eval_ns = 0
        self.last_speed = 0.0
        self.compactions = self.compact_saved = 0
        self.reads = self.lines_read = 0
        self.writes = self.edits = 0
        self.added = self.deleted = 0
        self.cmds = self.shots = self.errors = self.nudges = 0

    def lines(self, ctx_used, ctx_max):
        avg = self.eval_tokens / (self.eval_ns / 1e9) if self.eval_ns else 0.0
        speed = "%.1f tok/s (avg %.1f)" % (self.last_speed, avg) if self.last_speed else "speed n/a"
        l1 = "ctx %s/%s %d%% | in %s out %s tok | %s | compact %dx | calls %d" % (
            fmt_k(ctx_used), fmt_k(ctx_max), 100 * ctx_used // max(1, ctx_max),
            fmt_k(self.tok_in), fmt_k(self.tok_out), speed, self.compactions, self.calls)
        l2 = "read %d (%d lines) | write %d edit %d | +%d -%d lines | cmd %d | shots %d | err %d | nudge %d | %s" % (
            self.reads, self.lines_read, self.writes, self.edits, self.added, self.deleted,
            self.cmds, self.shots, self.errors, self.nudges, fmt_time(time.time() - self.t0))
        return [l1, l2]


class Footer:
    """Two status lines at the bottom of the console.
    pinned: the lines stay on the last two rows while the text scrolls above them (ANSI scroll region).
    line:   the lines are printed before each prompt.   off: nothing."""
    ROWS = 2

    def __init__(self, agent):
        self.agent = agent
        self.mode = str(agent.cfg.get("footer") or "pinned").lower()
        self.size = None
        self.on = False
        if self.mode not in ("pinned", "line", "off"):
            self.mode = "pinned"
        if not sys.stdout.isatty():
            self.mode = "off"

    def text(self, width):
        try:
            used = self.agent.build()[1]
        except Exception:
            used = self.agent.last_used
        out = []
        for l in self.agent.stats.lines(used, self.agent.cfg["num_ctx"]):
            out.append(l[:max(10, width - 1)].ljust(max(10, width - 1)))
        return out

    def _write(self, text):
        try:
            sys.stdout.write(text)
            sys.stdout.flush()
        except (OSError, ValueError):
            pass

    def start(self):
        if self.mode != "pinned" or self.on:
            return
        w, h = shutil.get_terminal_size((100, 30))
        if h < 12:
            self.mode = "line"
            return
        self.size = (w, h)
        self.on = True
        self._write("\033[2J\033[H\033[1;%dr" % (h - self.ROWS))   # clear, then scroll only the rows above the footer
        atexit.register(self.stop)

    def stop(self):
        if not self.on:
            return
        self.on = False
        h = shutil.get_terminal_size((100, 30))[1]
        self._write("\033[r\033[%d;1H\n" % h)

    def draw(self):
        if self.mode == "pinned" and self.on:
            w, h = shutil.get_terminal_size((100, 30))
            seq = ""
            if (w, h) != self.size:                      # window was resized
                self.size = (w, h)
                seq += "\033[1;%dr" % (h - self.ROWS)
            lines = self.text(w)
            seq += "\0337"                               # save the cursor
            for i, l in enumerate(lines):
                seq += "\033[%d;1H\033[7m%s\033[0m" % (h - self.ROWS + 1 + i, l)
            seq += "\0338"                               # put the cursor back
            self._write(seq)

    def before_prompt(self):
        if self.mode == "line":
            w = shutil.get_terminal_size((100, 30))[0]
            print(paint("\n".join(l.rstrip() for l in self.text(w)), DIM))
        else:
            self.draw()


# ---------------------------------------------------------------- the agent

class Agent:
    def __init__(self, cfg, cwd=None):
        self.cfg = cfg
        self.client = Ollama(cfg["host"])
        self.plan = Plan()
        self.history = []
        self.cwd = os.path.abspath(cwd) if cwd else os.getcwd()
        self.cwd_moved = False
        self.cwd_note = ""
        win = os.environ.get("SystemRoot") or r"C:\Windows"
        if not cwd and IS_WIN and under(self.cwd, win):
            self.cwd = os.path.expanduser("~")
            self.cwd_note = "the start folder was inside the Windows folder, moved to your home folder"
        folders = self.allowed()
        for f in folders:
            try:
                os.makedirs(f, exist_ok=True)
            except OSError:
                pass
        if folders and not self.inside_allowed(self.cwd):
            self.cwd, self.cwd_moved = folders[0], True
        self.mode = cfg["mode"]
        self.recent_calls = []
        self.edit_fails = {}
        self.turn_files = {}
        self.pending_images = []
        self.own_files = {os.path.normcase(str(Path(__file__).resolve())), os.path.normcase(str(CONFIG_PATH))}
        self.force_compact = False
        self.last_used = 0
        self.stats = Stats()
        self.footer = Footer(self)
        LOG_DIR.mkdir(exist_ok=True)
        self.log_path = LOG_DIR / ("session-%s.jsonl" % datetime.now().strftime("%Y%m%d-%H%M%S"))

    # -- logging
    def log(self, event, **kw):
        rec = {"t": datetime.now().isoformat(timespec="seconds"), "event": event}
        rec.update(kw)
        try:
            with open(self.log_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except OSError:
            pass

    # -- context accounting
    def estimate(self, messages):
        chars = len(json.dumps(self.tools()))
        images = 0
        for m in messages:
            images += len(m.get("images") or [])
            chars += len(m.get("content") or "")
            if m.get("tool_calls"):
                chars += len(json.dumps(m["tool_calls"]))
        return int(chars / self.cfg["chars_per_token"]) + 6 * len(messages) + images * self.cfg["image_tokens"]

    def state_block(self, used):
        c = self.cfg
        lim = self.allowed()
        limit_line = ("Allowed folders: %s. Never touch anything outside them.\n" % "; ".join(lim)) if lim else ""
        return ("[STATE]\n%s\nFolder: %s | Mode: %s | Context: about %.1fk of %.1fk tokens used\n%s"
                "Keep the plan current with update_plan."
                % (self.plan.render(), self.cwd, self.mode, used / 1000.0, c["num_ctx"] / 1000.0, limit_line))

    def screenshots_on(self):
        return bool(IS_WIN and self.cfg.get("screenshots", True) and self.cfg.get("_vision", True))

    def vision_status(self):
        if not self.screenshots_on():
            why = self.cfg.get("_vision_why")
            return "off (%s. Try /vision on)" % why if why else "off (no vision in the model, or not Windows. Try /vision on)"
        if self.cfg.get("_helper"):
            return "on, %s describes them" % self.cfg["_helper"]
        return "on, the model looks at them itself"

    def browser_on(self):
        return bool(IS_WIN and (self.cfg.get("browser") or {}).get("enabled", True))

    def web_on(self):
        return bool((self.cfg.get("web_search") or {}).get("enabled", True))

    def ui_auto_dir(self):
        raw = str((self.cfg.get("ui_auto") or {}).get("engine_path") or "ui_auto")
        return os.path.normpath(os.path.join(str(HERE), os.path.expandvars(raw)))

    def ui_auto_on(self):
        u = self.cfg.get("ui_auto") or {}
        return bool(IS_WIN and u.get("enabled", True)
                    and os.path.isfile(os.path.join(self.ui_auto_dir(), "ui_auto", "cli.py")))

    def tools(self):
        off = set()
        if not self.screenshots_on():
            off.add("screenshot")
        if not self.browser_on():
            off.update(("marketplace_search", "browse"))
        if not self.web_on():
            off.update(("web_search", "fetch_page"))
        if not self.ui_auto_on():
            off.add("ui_auto")
        return [t for t in TOOLS if t["function"]["name"] not in off]

    def system_text(self):
        tools, rules = "", ""
        if self.screenshots_on():
            if self.cfg.get("_helper"):
                tools += "\n- screenshot(window, delay, refresh, question): takes a picture of the screen or of one window. " \
                         "A small vision model looks at it and answers in text. Put what you want checked in question."
            else:
                tools += "\n- screenshot(window, delay, refresh, question): shows you a picture of the screen or of one window."
            rules += "\n11. To check how an app looks, start it with run_cmd (a web page: start index.html), " \
                "then call screenshot with window set to the page title and delay 3. After you change the files, call it again " \
                "with refresh true. Look for blank or broken layout, missing buttons, cut-off or wrong text. Fix what you see " \
                "before you say you are done."
        if self.browser_on():
            tools += "\n- marketplace_search(query, max_price, min_price, scrolls): searches Facebook Marketplace in the " \
                     "user's browser (prices in DA) and returns numbered listings with title, price, place and link." \
                     "\n- browse(url, scrolls): opens a web page in the user's browser and returns its text."
            rules += "\n12. To find things for sale, call marketplace_search. Never use run_cmd, curl or screenshot for web pages. " \
                "Try a second query in French or Arabic if the first finds little (laptop -> pc portable). " \
                "Sellers in Algeria often write short prices: 21 can mean 21,000 DA, 15 can mean 15,000 or 150,000 DA. " \
                "Judge the real price from what the item is (a recent gaming laptop is not 15,000 DA). " \
                "Skip parts, broken items (panne) and listings with no real price unless nothing else fits. " \
                "Answer with a short list: title, price, place, link, and one line why each one fits."
        if self.web_on():
            tools += "\n- web_search(query, max_results): searches the web with DuckDuckGo and returns titles, links and snippets." \
                     "\n- fetch_page(url, start): downloads a page quietly and returns its text. Use start to read further."
            rules += "\n13. For facts, news, prices, docs or anything you are not sure of, call web_search, then fetch_page " \
                "on the one or two best links to read the details. Never use curl or run_cmd for this. " \
                "Answer from what you read and give the links you used." \
                + (" Use browse only for pages that need the user's login." if self.browser_on() else "")
        if self.ui_auto_on():
            key = (self.cfg.get("ui_auto") or {}).get("panic_key") or "f12"
            tools += "\n- ui_auto(script, timeout): moves the real mouse and types on the real keyboard with a small script " \
                     "language (see the tool description). The user can stop it with %s." % key
            rules += "\n14. Use ui_auto only to work an app's window: open app, focus app, type, press, click text. " \
                "Start or focus the window first, wait 1s to 2s after opening something, and keep each script short (under 15 lines). " \
                "You cannot see the screen: use click text with words you know are there, and avoid move to X Y unless you know the spot. " \
                "To launch a program prefer run_cmd (start \"\" program). " \
                + ("After a script, call screenshot to check it worked. " if self.screenshots_on() else "") \
                + "If a line fails, the result says which. Fix that line, do not resend the same script."
        if not tools:
            return SYSTEM
        head, _sep, tail = SYSTEM.partition("\n\nRules:")
        return head + tools + "\n\nRules:" + tail + rules

    def build(self):
        """Messages for the next request. The state block rides on the last message only,
        so the long stable prefix stays identical and Ollama reuses its cache."""
        msgs = [{"role": "system", "content": self.system_text()}] + [dict(m) for m in self.history]
        used = self.estimate(msgs)
        block = self.state_block(used)
        last = msgs[-1]
        last["content"] = (last.get("content") or "") + "\n\n" + block
        return msgs, used + int(len(block) / self.cfg["chars_per_token"])

    def prepare(self):
        msgs, used = self.build()
        if self.force_compact or used > self.cfg["compact_at"] * self.cfg["num_ctx"]:
            self.compact()
            msgs, used = self.build()
        self.last_used = used
        return msgs, used

    # -- compaction
    def groups(self):
        out = []
        for m in self.history:
            if m["role"] == "tool" and out:
                out[-1].append(m)
            else:
                out.append([m])
        return out

    def trim_old_results(self):
        idx = [i for i, m in enumerate(self.history) if m["role"] == "tool"]
        keep = self.cfg["keep_full_results"]
        old = idx[:-keep] if keep else idx
        for i in old:
            c = self.history[i]["content"]
            if len(c) > 320 and not c.startswith("[trimmed"):
                self.history[i]["content"] = "[trimmed from %d chars] %s ... %s" % (len(c), c[:200], c[-80:])
        # file text the model sent is already on disk, so old copies only waste context
        calls = [i for i, m in enumerate(self.history) if m["role"] == "assistant" and m.get("tool_calls")]
        for i in (calls[:-keep] if keep else calls):
            for tc in self.history[i]["tool_calls"]:
                a = tc.get("function", {}).get("arguments")
                if tc.get("function", {}).get("name") in ("write_file", "edit_file") and isinstance(a, dict):
                    for k in TEXT_KEYS + ("old", "new"):
                        v = a.get(k)
                        if isinstance(v, str) and len(v) > 120:
                            a[k] = "[%d chars, already saved in the file]" % len(v)

    def render_transcript(self, msgs):
        lines = []
        for m in msgs:
            c = (m.get("content") or "").strip()
            if m["role"] == "user":
                limit = 1500 if c.startswith("[Summary of earlier work") else 500
                lines.append("USER: " + clip(c, limit))
            elif m["role"] == "assistant":
                if c:
                    lines.append("ASSISTANT: " + clip(c, 400))
                for tc in m.get("tool_calls") or []:
                    fn = tc.get("function", {})
                    a = fn.get("arguments") or {}
                    shown = fn.get("name")
                    if isinstance(a, dict):
                        shown = a.get("command") or pick(a, *PATH_KEYS) or shown
                    lines.append("CALL %s: %s" % (fn.get("name"), clip(str(shown), 200)))
            else:
                lines.append("RESULT: " + clip(c, 300))
        return "\n".join(lines)

    def ledger(self, msgs):
        out = []
        for m in msgs:
            for tc in m.get("tool_calls") or []:
                fn = tc.get("function", {})
                a = fn.get("arguments") or {}
                if not isinstance(a, dict):
                    continue
                if fn.get("name") == "run_cmd":
                    out.append("- ran: " + clip(str(a.get("command")), 120))
                elif fn.get("name") in ("write_file", "edit_file"):
                    out.append("- %s: %s" % (fn.get("name"), clip(str(pick(a, *PATH_KEYS)), 120)))
        return "Actions done earlier (details dropped):\n" + "\n".join(out[-15:]) if out else "(earlier details dropped)"

    def ask_summary(self, transcript):
        cfg = self.cfg
        cap = int(cfg["num_ctx"] * cfg["chars_per_token"] * 0.5)
        if len(transcript) > cap:
            transcript = "[older part cut]\n" + transcript[-cap:]
        payload = {
            "model": cfg["model"], "stream": False, "think": False, "keep_alive": cfg["keep_alive"],
            "messages": [{"role": "system", "content": SUMMARY_SYSTEM},
                         {"role": "user", "content": transcript}],
            "options": {"num_ctx": cfg["num_ctx"], "temperature": 0.1, "num_predict": 350},
        }
        try:
            r = post_chat(self.client, payload)
            return ((r.get("message") or {}).get("content") or "").strip()
        except OllamaError as e:
            print(paint("[summary call failed: %s]" % e, RED))
            return ""

    def summarize_old(self):
        groups = self.groups()
        kept, count = [], 0
        for g in reversed(groups):
            if count >= self.cfg["keep_recent_messages"]:
                break
            kept.insert(0, g)
            count += len(g)
        old = groups[:len(groups) - len(kept)]
        if not old:
            return
        old_msgs = [m for g in old for m in g]
        summary = self.ask_summary(self.render_transcript(old_msgs)) or self.ledger(old_msgs)
        note = "[Summary of earlier work in this session]\n" + summary
        kept_msgs = [m for g in kept for m in g]
        if kept_msgs and kept_msgs[0]["role"] == "user":
            kept_msgs[0] = dict(kept_msgs[0], content=note + "\n\n[Latest message]\n" + kept_msgs[0]["content"])
        else:
            kept_msgs.insert(0, {"role": "user", "content": note})
        self.history = kept_msgs

    def compact(self):
        limit = self.cfg["num_ctx"]
        before = self.build()[1]
        forced = self.force_compact
        self.force_compact = False
        self.trim_old_results()
        used = self.build()[1]
        if forced or used > self.cfg["compact_to"] * limit:
            self.summarize_old()
            used = self.build()[1]
        guard = 0
        while used > 0.9 * limit and len(self.groups()) > 2 and guard < 30:
            self.history = [m for g in self.groups()[1:] for m in g]
            if self.history and self.history[0]["role"] != "user":
                self.history.insert(0, {"role": "user", "content":
                                        "[Older work was dropped to save space. Continue from the state below.]"})
            used = self.build()[1]
            guard += 1
        self.stats.compactions += 1
        self.stats.compact_saved += max(0, before - used)
        print(paint("[context compacted: about %.1fk -> %.1fk tokens]" % (before / 1000.0, used / 1000.0), YELLOW))
        self.footer.draw()
        self.log("compact", before=before, after=used)

    # -- model call
    def call_model(self, messages):
        c = self.cfg
        payload = {
            "model": c["model"], "messages": messages, "tools": self.tools(), "stream": True,
            "think": bool(c["think"]), "keep_alive": c["keep_alive"],
            "options": {"num_ctx": c["num_ctx"], "temperature": c["temperature"],
                        "num_predict": c["max_reply_tokens"] * (2 if c["think"] else 1)},
        }
        try:
            return self.collect(self.client.stream("/api/chat", payload))
        except OllamaError as e:
            if "think" in str(e).lower():
                del payload["think"]
                return self.collect(self.client.stream("/api/chat", payload))
            raise

    def collect(self, chunks):
        content, thinking, calls, stats = [], [], [], {}
        for ch in chunks:
            msg = ch.get("message") or {}
            if msg.get("thinking"):
                t = strip_leaks(msg["thinking"])
                thinking.append(t)
                print(paint(t, DIM), end="", flush=True)
            if msg.get("content"):
                piece = strip_leaks(msg["content"])
                if not piece:
                    continue
                if thinking and not content:
                    print()
                content.append(piece)
                print(piece, end="", flush=True)
            for tc in msg.get("tool_calls") or []:
                fn = tc.get("function") or {}
                calls.append({"function": {"name": fn.get("name", ""), "arguments": fn.get("arguments") or {}}})
            if ch.get("done"):
                stats = ch
        if content or thinking:
            print()
        return {"content": "".join(content), "thinking": "".join(thinking),
                "tool_calls": calls, "stats": stats}

    def report(self, stats, used):
        n = stats.get("eval_count") or 0
        d = stats.get("eval_duration") or 0
        pe = stats.get("prompt_eval_count") or 0
        speed = "%.1f tok/s" % (n / (d / 1e9)) if n and d else "speed n/a"
        st = self.stats
        st.calls += 1
        st.tok_in += pe
        st.tok_out += n
        if n and d:
            st.eval_tokens += n
            st.eval_ns += d
            st.last_speed = n / (d / 1e9)
        if not self.footer.on:
            print(paint("  [ctx about %.1fk/%.1fk | %d tokens out | %s]"
                        % (used / 1000.0, self.cfg["num_ctx"] / 1000.0, n, speed), DIM))
        if pe >= self.cfg["num_ctx"] - 8:
            print(paint("  [prompt filled the window, Ollama might have cut old text. Compacting next turn]", RED))
            self.force_compact = True
        self.footer.draw()

    # -- tools
    def dispatch(self, call):
        fn = call.get("function") or {}
        name = fn.get("name", "")
        args = fn.get("arguments") or {}
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except ValueError:
                args = {}
        if not isinstance(args, dict):
            args = {}
        if name in ("write_file", "read_file", "edit_file", "run_cmd"):
            refused = self.repeat_check(name, args)
            if refused:
                return refused
        if name == "run_cmd":
            return self.tool_run_cmd(args)
        if name == "write_file":
            return self.tool_write_file(args)
        if name == "read_file":
            return self.tool_read_file(args)
        if name == "edit_file":
            return self.tool_edit_file(args)
        if name == "update_plan":
            return self.tool_update_plan(args)
        if name == "screenshot":
            return self.tool_screenshot(args)
        if name in ("marketplace_search", "browse") and self.browser_on():
            refused = self.repeat_check(name, args)
            return refused or (self.tool_marketplace(args) if name == "marketplace_search" else self.tool_browse(args))
        if name in ("web_search", "fetch_page") and self.web_on():
            refused = self.repeat_check(name, args)
            return refused or (self.tool_web_search(args) if name == "web_search" else self.tool_fetch_page(args))
        if name == "ui_auto" and self.ui_auto_on():
            return self.repeat_check(name, args) or self.tool_ui_auto(args)
        return "Unknown tool '%s'. Use one of: %s." % (name, ", ".join(TOOL_NAMES))

    def repeat_check(self, name, args):
        """Stop loops. Identical calls are refused after two repeats in a row.
        An identical append is refused at once, because it would duplicate code in the file."""
        sig = name + json.dumps(args, sort_keys=True, default=str)
        recent = self.recent_calls
        is_append = name == "write_file" and str(args.get("mode") or "").lower() == "append"
        if recent and recent[-1] == sig and is_append:
            return ("Refused: this exact block was just appended. It is already in the file. "
                    "Use read_file to check the end of the file, then send the NEXT block.")
        if len(recent) >= 1 and recent[-1] == sig:
            return ("Refused: this exact call just ran. NEVER repeat a failed command. "
                    "If it said 'not recognized', you used the wrong shell - switch now "
                    "(Get-ChildItem->dir, Start-Process->start \"\" /min, "
                    "Invoke-WebRequest->curl). If a file write failed, read_file first. "
                    "Change the approach or ask the user.")
        self.recent_calls = (recent + [sig])[-3:]
        return None

    def tool_screenshot(self, a):
        if not self.screenshots_on():
            return "Error: screenshots are off (Windows and a vision model are needed). Check the app by reading its files."
        window = str(a.get("window") or "").strip()
        if window.lower() == "list":
            try:
                titles = [t[:70] for _h, t in win_windows()][:25]
            except Exception as e:
                return "Error: cannot list windows (%s)" % e
            return "Open windows:\n" + "\n".join(titles)
        try:
            delay = max(0.0, min(30.0, float(a.get("delay") if a.get("delay") is not None else 2)))
        except (TypeError, ValueError):
            delay = 2.0
        refresh = a.get("refresh") in (True, "true", "True", 1, "1")
        print(paint("\n> screenshot  [%s]" % (window or "whole screen"), YELLOW))
        try:
            png, w, h, what = take_shot(window, delay, refresh, self.cfg["screenshot_width"])
        except ShotError as e:
            return "Error: %s" % e
        except Exception as e:
            return "Error: screenshot failed (%s)" % e
        import base64
        shots = LOG_DIR / "shots"
        saved = ""
        try:
            shots.mkdir(parents=True, exist_ok=True)
            for old in sorted(shots.glob("*.png"))[:-29]:
                old.unlink()
            path = shots / ("%s.png" % datetime.now().strftime("%Y%m%d-%H%M%S"))
            path.write_bytes(png)
            saved = str(path)
        except OSError:
            pass
        self.stats.shots += 1
        b64 = base64.b64encode(png).decode("ascii")
        helper = self.cfg.get("_helper")
        if helper:
            question = str(a.get("question") or "").strip()
            print(paint("  asking %s about the picture..." % helper, DIM))
            t0 = time.time()
            try:
                seen = describe_image(self.cfg, b64, question)
            except VisionError as e:
                self.log("screenshot", window=window, what=what, w=w, h=h, bytes=len(png), file=saved, error=str(e))
                return "Error: the screenshot was taken but the vision model failed (%s). " \
                       "Check the app by reading its files instead." % e
            self.log("screenshot", window=window, what=what, w=w, h=h, bytes=len(png), file=saved,
                     helper=helper, question=question, seen=seen, secs=round(time.time() - t0, 1))
            result = "OK: screenshot of %s, %dx%d. %s looked at it and says:\n%s\n" \
                     "(A small model wrote this, it can miss small details. Focus is back on the terminal.)" \
                     % (what, w, h, helper, clip(seen, self.cfg["max_output_chars"]))
            self.show_result(result)
            return result
        self.pending_images.append(b64)
        self.log("screenshot", window=window, what=what, w=w, h=h, bytes=len(png), file=saved)
        result = "OK: screenshot of %s, %dx%d. The picture is attached in the next message. Look at it, " \
                 "say what is wrong or missing, then continue. Focus is back on the terminal." % (what, w, h)
        self.show_result(result)
        return result

    def tool_marketplace(self, a):
        query = str(a.get("query") or "").strip()
        if not query:
            return "Error: query is empty. Example: marketplace_search(query=\"laptop\", max_price=15000)"
        lo = as_int(a.get("min_price"), 0, 0) or None
        hi = as_int(a.get("max_price"), 0, 0) or None
        url = marketplace_url(query, hi, lo, self.cfg["browser"].get("city", ""))
        return self.open_page(url, as_int(a.get("scrolls"), 3, 0, 10), "facebook", "marketplace_search")

    def tool_browse(self, a):
        url = str(a.get("url") or "").strip()
        if not re.match(r"^https?://[^\s]+$", url, re.I):
            return "Error: url must be a full address starting with https://"
        hint = "facebook" if "facebook.com" in url.lower() else ""
        return self.open_page(url, as_int(a.get("scrolls"), 1, 0, 10), hint, "browse")

    def open_page(self, url, scrolls, hint, label):
        b = self.cfg["browser"]
        ok, _url, why = self.approve(url, title=label, risk_fn=lambda _c: None, editable=False)
        if not ok:
            return "DENIED: the user did not allow opening %s.%s" % (url, (" Reason: " + why) if why else "")
        print(paint("  opening it in your browser. Do not touch the mouse or keyboard for about %ds..."
                    % int(float(b["load_wait"]) + scrolls * float(b["scroll_wait"]) + 3), DIM))
        t0 = time.time()
        try:
            text, html, title = read_page(url, b, scrolls, hint)
        except BrowseError as e:
            self.log(label, url=url, error=str(e))
            return "Error: %s" % e
        except Exception as e:
            self.log(label, url=url, error=repr(e))
            return "Error: the browser step failed (%s)" % e
        items = parse_marketplace(html) if "/marketplace" in url or "marketplace/item/" in html else []
        self.log(label, url=url, title=title, chars=len(text), listings=len(items), secs=round(time.time() - t0, 1))
        if "log in" in text.lower()[:3000] and not items and "facebook" in url.lower():
            return "Error: Facebook asks to log in. Ask the user to log in to Facebook in their browser, then try again."
        if items:
            result = "OK: %d listings from %s\n%s" % (len(items), url, format_listings(items, as_int(b["max_listings"], 60)))
        elif text.strip():
            result = "OK: page '%s', %d chars of text:\n%s" % (title, len(text), clip(text.strip(), as_int(b["max_chars"], 6000)))
        else:
            result = "Error: the page was opened but no text could be copied from it (title: '%s')." % title
        self.show_result(result)
        return result

    def tool_web_search(self, a):
        query = str(a.get("query") or "").strip()
        if not query:
            return "Error: query is empty. Example: web_search(query=\"python 3.14 release date\")"
        w = self.cfg["web_search"]
        n = as_int(a.get("max_results"), as_int(w.get("max_results"), 8, 1, 20), 1, 20)
        print(paint("\n> web_search  [%s]" % query, YELLOW))
        t0 = time.time()
        try:
            results = web_search(query, n, str(w.get("region") or "wt-wt"), as_int(w.get("timeout"), 20, 3, 120))
        except WebError as e:
            self.log("web_search", query=query, error=str(e))
            return "Error: web search failed (%s)" % e
        self.log("web_search", query=query, results=len(results), secs=round(time.time() - t0, 1))
        if not results:
            result = "OK: no results for '%s'. Try fewer or different words." % query
        else:
            result = "OK: %d results for '%s'\n%s\nCall fetch_page on a link to read it." % (
                len(results), query, format_results(results))
        self.show_result(result)
        return result

    def tool_fetch_page(self, a):
        url = str(a.get("url") or "").strip()
        if not re.match(r"^https?://[^\s]+$", url, re.I):
            return "Error: url must be a full address starting with https://"
        w = self.cfg["web_search"]
        start = as_int(a.get("start"), 0, 0)
        limit = as_int(w.get("max_chars"), 6000, 500)
        print(paint("\n> fetch_page  [%s]" % url, YELLOW))
        t0 = time.time()
        try:
            html, ctype, final = http_get(url, as_int(w.get("timeout"), 20, 3, 120))
        except WebError as e:
            self.log("fetch_page", url=url, error=str(e))
            return "Error: %s" % e
        if "html" in ctype or (not ctype and "<html" in html[:2000].lower()):
            title, text = page_text(html)
        elif ctype.startswith("text/") or "json" in ctype or "xml" in ctype:
            title, text = "", html
        else:
            self.log("fetch_page", url=url, error="not text: " + ctype)
            return "Error: %s is not a text page (%s). It cannot be read with fetch_page." % (url, ctype or "unknown type")
        self.log("fetch_page", url=url, final=final, chars=len(text), secs=round(time.time() - t0, 1))
        if not text.strip():
            return ("Error: the page has no readable text (it may need JavaScript)."
                    + (" Try browse(url) instead." if self.browser_on() else ""))
        part = text[start:start + limit]
        more = len(text) - start - len(part)
        result = "OK: page '%s', %d chars%s:\n%s%s" % (
            title or final, len(text), (", from char %d" % start) if start else "", part,
            ("\n[%d more chars. Call fetch_page with start=%d to read on.]" % (more, start + len(part))) if more > 0 else "")
        self.show_result(result)
        return result

    def tool_ui_auto(self, a):
        script = str(a.get("script") or "").replace("\r\n", "\n").strip()
        if not script:
            return "Error: script is empty. Example: ui_auto(script=\"open app \\\"notepad\\\" and wait 2s\\ntype \\\"hello\\\"\")"
        if ui_keys_before_target(script):
            return ("Refused: the script types or presses keys before it opens or focuses a window, so the keys would go "
                    "into this terminal. Start with open app \"name\" or focus app \"name\" (and wait 1s).")
        u = self.cfg["ui_auto"]
        folder = self.ui_auto_dir()
        cap = as_int(u.get("max_timeout"), 120, 5, 600)
        timeout = as_int(a.get("timeout"), min(60, cap), 1, cap)
        py = self.cfg.get("_ui_python") or find_ui_python(str(u.get("python") or ""))
        if not py:
            return ("Error: ui_auto cannot run, no Python with pyautogui and pygetwindow was found. Tell the user to run: "
                    "py -m pip install pyautogui pygetwindow pillow opencv-python pytesseract pynput pyperclip")
        self.cfg["_ui_python"] = py
        env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
        if u.get("dry_run_first", True):
            try:
                chk = subprocess.run([py, "-c", "import sys\nfrom ui_auto.parser import parse_script\n"
                                      "parse_script(sys.stdin.read())"], input=script.encode("utf-8"),
                                     cwd=folder, env=env, capture_output=True, timeout=30)
            except (OSError, subprocess.SubprocessError) as e:
                return "Error: cannot start %s (%s)" % (py, e)
            if chk.returncode != 0:
                why = ui_error_line(chk.stderr.decode("utf-8", errors="replace"))
                self.log("ui_auto", script=script, error="parse: " + why)
                return "Error: the script has a mistake, nothing was run. %s\nCheck the command list in the tool description." % why
        risky = "runs code that is inside the script" if RISKY_UI.search(script) else None
        ok, _c, reason = self.approve("ui_auto", title="ui_auto", preview=script, risk_fn=lambda _c: risky, editable=False)
        if not ok:
            self.log("denied", tool="ui_auto", script=script, reason=reason)
            return "DENIED: the user did not allow this script.%s" % ((" Reason: " + reason) if reason else "")
        key = str(u.get("panic_key") or "f12").strip()
        body = script
        if not re.search(r"^\s*at\s+\S+\s+exit\s*$", script, re.I | re.M):
            body = "at %s exit\n%s" % (('"%s"' % key) if "+" in key else key, script)
        saved = LOG_DIR / "ui_scripts"
        try:
            saved.mkdir(parents=True, exist_ok=True)
            path = saved / ("%s.uiscript" % datetime.now().strftime("%Y%m%d-%H%M%S-%f"))
            path.write_text(body, encoding="utf-8")
        except OSError as e:
            return "Error: cannot save the script (%s)" % e
        print(paint("  ui_auto is using your mouse and keyboard for up to %ds. Press %s to stop it." % (timeout, key.upper()), DIM))
        t0 = time.time()
        timed_out = False
        try:
            proc = subprocess.Popen([py, "-u", "-m", "ui_auto.cli", str(path)], cwd=folder, env=env,
                                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        except OSError as e:
            return "Error: cannot start %s (%s)" % (py, e)
        try:
            out, _ = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            kill_tree(proc)
            out, _ = proc.communicate()
        except KeyboardInterrupt:
            kill_tree(proc)
            proc.communicate()
            raise TaskAbort()
        finally:
            flush_console_input()
            if not u.get("auto_save_scripts", True):
                try:
                    path.unlink()
                except OSError:
                    pass
        text = out.decode("utf-8", errors="replace").replace("\r\n", "\n")
        steps = [l[3:] for l in text.splitlines() if l.startswith("-> ")]
        steps = [s for s in steps if not s.startswith("Action('panic_key'")]
        said = [l for l in text.split("Traceback (most recent call last):")[0].splitlines()
                if l.strip() and not l.startswith("-> ")]
        secs = time.time() - t0
        last = steps[-1] if steps else "before the first step"
        self.stats.cmds += 1
        self.log("ui_auto", script=script, exit=proc.returncode, steps=len(steps), secs=round(secs, 1), timeout=timed_out,
                 file=str(path) if u.get("auto_save_scripts", True) else "")
        if timed_out:
            result = "TIMEOUT after %ds, the script was stopped at step %d: %s" % (timeout, len(steps), last)
        elif proc.returncode != 0:
            why = ui_error_line(text)
            if "StoppedError" in why:
                why = "the user pressed %s to stop it" % key
            result = "Error: the script stopped at step %d (%s): %s" % (len(steps), last, why)
        else:
            result = "OK: script finished, %d steps in %.1fs." % (len(steps), secs)
            if said:
                result += "\n" + clip("\n".join(said), self.cfg["max_output_chars"])
        self.show_result(result)
        return result

    def add_images(self):
        """Attach the new screenshot as a user message and drop the pictures of older ones to save context."""
        for m in self.history:
            if m.get("images"):
                m.pop("images")
                m["content"] = (m.get("content") or "") + " (picture dropped to save context)"
        self.history.append({"role": "user", "images": self.pending_images[-1:],
                             "content": "[Screenshot. Compare it with the plan and the request. List what is wrong or missing, "
                                        "fix it, and take another one after the fix.]"})
        self.pending_images = []

    def tool_update_plan(self, a):
        self.plan.update(a.get("goal"), a.get("steps"), a.get("notes"))
        print(paint("\n" + self.plan.render(), CYAN))
        self.log("plan", goal=self.plan.goal, steps=self.plan.steps, notes=self.plan.notes)
        return "Plan saved.\n" + self.plan.render()

    def approve(self, cmd, title="run_cmd", preview=None, risk_fn=None, editable=True):
        """Ask the user before an action. cmd is the command (or a label for file actions),
        preview is the text shown for file actions, risk_fn gives the risk reason."""
        def show(c):
            print(paint("\n> %s  [%s]" % (title, self.cwd), YELLOW))
            print(paint("  " + (preview if preview is not None else c).replace("\n", "\n  "), YELLOW))
        show(cmd)
        while True:
            if self.cfg["guard"]:
                risk = risk_fn(cmd) if risk_fn else risk_reason(cmd)
            else:
                risk = None
            if self.mode == "auto" and not risk:
                return True, cmd, ""
            if risk:
                print(paint("  RISKY: %s. Confirmation is required even in auto mode." % risk, RED))
            try:
                menu = "[y]es / [n]o / [e]dit / " if editable else "[y]es / [n]o / "
                ans = input("  run it? %s[a]uto from now on / [q]uit task: " % menu).strip().lower()
            except EOFError:
                return False, cmd, "no input available"
            if ans in ("y", "yes"):
                return True, cmd, ""
            if ans in ("a", "auto"):
                self.mode = "auto"
                print(paint("  mode is now auto", GREEN))
                return True, cmd, ""
            if editable and ans in ("e", "edit"):
                new = input("  new command: ").strip()
                if new:
                    cmd = new
                    show(cmd)
                continue
            if ans in ("q", "quit"):
                raise TaskAbort()
            if ans in ("", "n", "no"):
                try:
                    reason = input("  reason for the model (optional): ").strip()
                except EOFError:
                    reason = ""
                return False, cmd, reason

    def builtin_cd(self, cmd):
        m = re.fullmatch(r"\s*(?:cd|chdir)(?:\s+/d)?(?:\s+(.+?))?\s*", cmd, re.I)
        drive = re.fullmatch(r"\s*([A-Za-z]:)\s*", cmd)
        if not m and not drive:
            return None
        if drive:
            target = drive.group(1) + os.sep
        elif not m.group(1):
            return "exit=0 cwd=%s" % self.cwd
        else:
            target = m.group(1).strip().strip('"')
        target = os.path.expanduser(os.path.expandvars(target))
        path = os.path.normpath(os.path.join(self.cwd, target))
        if os.path.isdir(path):
            if self.outside_error(path):
                return "exit=1 " + self.outside_error(path)
            self.cwd = path
            return "exit=0 cwd is now %s" % path
        return "exit=1 no such folder: %s" % path

    def execute(self, cmd, timeout):
        start = time.time()
        kw = dict(shell=True, cwd=self.cwd, stdin=subprocess.DEVNULL,
                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        if not IS_WIN:
            kw["start_new_session"] = True
        try:
            proc = subprocess.Popen(cmd, **kw)
        except OSError as e:
            return "exit=1 failed to start the command (%s)" % e
        timed_out = False
        try:
            out, _ = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            kill_tree(proc)
            out, _ = proc.communicate()
        except KeyboardInterrupt:
            kill_tree(proc)
            proc.communicate()
            raise TaskAbort()
        text = out.decode("oem" if IS_WIN else "utf-8", errors="replace")
        text = text.replace("\r\n", "\n").replace("\r", "\n").rstrip()
        if "is not recognized as an internal or external command" in text:
            bad = ""
            for line in text.split("\n"):
                if "is not recognized" in line:
                    bad = line.split("'")[1] if "'" in line else line[:40]
                    break
            fix = {"get-childitem": "dir", "start-process": 'start "" /min',
                   "invoke-webrequest": 'curl or powershell -NoProfile -Command "..."',
                   "ls": "dir", "cat": "type", "rm": "del"}.get(bad.strip().lower(), "a cmd.exe command like dir")
            text += ("\n\nSHELL MISMATCH: '%s' does not exist in cmd.exe. "
                     "NEVER run it again. Retry now with %s." % (bad, fix))
        cap = min(self.cfg["max_output_chars"], int(self.cfg["num_ctx"] * self.cfg["chars_per_token"] * 0.12))
        shown = clip(text, cap)
        head = "exit=%s time=%.1fs cwd=%s" % (proc.returncode, time.time() - start, self.cwd)
        if timed_out:
            head = ("TIMEOUT after %ss, process killed. %s\n"
                    "TIP: this was a blocking server (http.server / npm start / flask / vite). "
                    "Do NOT rerun it the same way. Launch detached with: start \"\" /min python -m http.server 8000 "
                    "then probe with: timeout /t 2 >nul & curl -s -o nul -w \"%{http_code}\" http://localhost:8000"
                    % (timeout, head))
        self.log("command", cmd=cmd, cwd=self.cwd, exit=proc.returncode, secs=round(time.time() - start, 2),
                 timeout=timed_out, out_chars=len(text))
        return head + "\n" + (shown or "(no output)")

    def tool_run_cmd(self, a):
        original = str(a.get("command") or "").strip()
        if not original:
            return "Error: missing 'command'."
        try:
            timeout = max(1, min(600, int(a.get("timeout") or self.cfg["command_timeout"])))
        except (TypeError, ValueError):
            timeout = self.cfg["command_timeout"]
        if ECHO_WRITE.search(original):
            self.log("refused_echo", cmd=original)
            return ("Refused: do not create files with echo or redirection, it breaks quotes and indentation. "
                    "Use write_file(path, content, mode) instead, in blocks of 30 to 60 lines "
                    "(mode overwrite first, then append).")
        ok, cmd, reason = self.approve(original, risk_fn=self.cmd_risk)
        if not ok:
            self.log("denied", cmd=original, reason=reason)
            return "DENIED by the user.%s Do not run it. Pick another way or ask." % (
                " Reason: " + reason if reason else "")
        result = self.builtin_cd(cmd)
        if result is None:
            result = self.execute(cmd, timeout)
        self.stats.cmds += 1
        if cmd != original:
            result = "(the user edited your command to: %s)\n%s" % (cmd, result)
        self.show_result(result)
        return result

    def show_result(self, result):
        lines = result.splitlines()
        print(paint("\n".join(lines[:14]) + ("\n  ..." if len(lines) > 14 else ""), DIM))

    # -- file tools
    def resolve(self, raw):
        p = os.path.expanduser(os.path.expandvars(str(raw).strip().strip('"').strip("'")))
        return os.path.normpath(os.path.join(self.cwd, p))

    # -- allowed folders
    def allowed(self):
        raw = [str(f).strip() for f in (self.cfg.get("allowed_folders") or []) if str(f).strip()]
        if self.cfg.get("_no_limit") or "*" in raw:
            return []
        out = [os.path.abspath(os.path.expanduser(os.path.expandvars(f))) for f in raw]
        return out or [AGENT_HOME]

    def inside_allowed(self, path):
        folders = self.allowed()
        return not folders or any(under(path, f) for f in folders)

    def outside_error(self, path):
        if self.inside_allowed(path):
            return None
        return "Refused: %s is outside the allowed folders (%s). Work only inside them." % (
            path, "; ".join(self.allowed()))

    def cmd_risk(self, cmd):
        """Risk check for run_cmd: the pattern list plus paths outside the allowed folders."""
        why = risk_reason(cmd)
        if why:
            return why
        if self.allowed():
            if not self.inside_allowed(self.cwd):
                return "the working folder is outside the allowed folders"
            for m in CMD_PATH.finditer(cmd):
                raw = m.group(0)
                fixed = raw.replace("\\", os.sep).replace("/", os.sep)
                if not self.inside_allowed(os.path.normpath(os.path.join(self.cwd, fixed))):
                    return "mentions a path outside the allowed folders (%s)" % raw[:60]
        return None

    def max_result_chars(self):
        return min(self.cfg["max_output_chars"], int(self.cfg["num_ctx"] * self.cfg["chars_per_token"] * 0.12))

    @staticmethod
    def read_text(path):
        """Return (text, encoding, eol). Raises ValueError for binary files."""
        with open(path, "rb") as f:
            raw = f.read()
        if b"\0" in raw[:4096]:
            raise ValueError("binary file")
        eol = "\r\n" if b"\r\n" in raw else "\n"
        for enc in ("utf-8-sig", "cp1252"):
            try:
                text = raw.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        else:
            text, enc = raw.decode("latin-1"), "latin-1"
        return text.replace("\r\n", "\n"), ("utf-8" if enc == "utf-8-sig" else enc), eol

    def backup(self, path):
        if not self.cfg.get("backup_files") or not os.path.isfile(path):
            return
        try:
            dest = LOG_DIR / "backups"
            dest.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            with open(path, "rb") as src, open(dest / ("%s-%s" % (stamp, os.path.basename(path))), "wb") as dst:
                dst.write(src.read())
        except OSError:
            pass

    @staticmethod
    def preview_lines(text, limit=8, width=110):
        lines = text.rstrip("\n").split("\n")
        shown = [("+ " + l[:width]) for l in lines[:limit]]
        if len(lines) > limit:
            shown.append("  ... %d more lines" % (len(lines) - limit))
        return "\n".join(shown)

    def tool_read_file(self, a):
        raw = pick(a, *PATH_KEYS)
        if not raw:
            return "Error: missing 'path'."
        path = self.resolve(raw)
        if self.outside_error(path):
            return self.outside_error(path)
        if os.path.isdir(path):
            try:
                names = sorted(os.listdir(path), key=lambda n: (not os.path.isdir(os.path.join(path, n)), n.lower()))
            except OSError as e:
                return "Error: cannot list %s (%s)" % (path, e)
            shown = [n + ("\\" if os.path.isdir(os.path.join(path, n)) else "") for n in names[:100]]
            more = "\n[... %d more entries ...]" % (len(names) - 100) if len(names) > 100 else ""
            result = "Folder %s: %d entries\n%s%s" % (path, len(names), "\n".join(shown) or "(empty)", more)
            self.show_result("> read_file %s (folder)" % path)
            self.stats.reads += 1
            return result
        if not os.path.isfile(path):
            return "Error: no such file: %s" % path
        start = as_int(a.get("start"), 1)
        count = as_int(a.get("count"), 80, 1, self.cfg["max_read_lines"])
        try:
            with open(path, "rb") as f:
                head = f.read(4096)
            if b"\0" in head:
                return "Error: %s looks like a binary file." % path
            enc = "utf-8"
            try:
                head.decode("utf-8")
            except UnicodeDecodeError as e:
                if e.start < len(head) - 4:
                    enc = "cp1252"
            picked, total, size = [], 0, 0
            cap = self.max_result_chars()
            truncated_at = None
            with open(path, "r", encoding=enc, errors="replace", newline=None) as f:
                for n, line in enumerate(f, 1):
                    total = n
                    if n < start or len(picked) >= count or truncated_at is not None:
                        continue
                    line = line.rstrip("\n")
                    if len(line) > 300:
                        line = line[:300] + " [... line cut ...]"
                    if size + len(line) + 8 > cap and picked:
                        truncated_at = n
                        continue
                    picked.append("%4d| %s" % (n, line))
                    size += len(line) + 8
        except OSError as e:
            return "Error: cannot read %s (%s)" % (path, e)
        if total == 0:
            return "File %s is empty (0 lines)." % path
        if not picked:
            return "File %s has %d lines. start=%d is past the end." % (path, total, start)
        last = start + len(picked) - 1
        head_line = "File %s: %d lines, showing %d-%d" % (path, total, start, last)
        tail = ("\n[more lines: call read_file again with start=%d]" % (last + 1)) if last < total else "\n[end of file]"
        self.stats.reads += 1
        self.stats.lines_read += len(picked)
        self.show_result("> read_file %s lines %d-%d of %d" % (path, start, last, total))
        self.log("read_file", path=path, start=start, last=last, total=total)
        return head_line + "\n" + "\n".join(picked) + tail

    def tool_write_file(self, a):
        raw = pick(a, *PATH_KEYS)
        if not raw:
            return "Error: missing 'path'."
        content = pick(a, *TEXT_KEYS)
        if content is None:
            return "Error: missing 'content'. Send the text of this block in 'content'."
        if not isinstance(content, str):
            content = json.dumps(content, indent=2, ensure_ascii=False)
        mode = str(a.get("mode") or "overwrite").strip().lower()
        if mode in ("a", "add", "ap"):
            mode = "append"
        if mode not in ("overwrite", "append"):
            mode = "overwrite"
        path = self.resolve(raw)
        if self.outside_error(path):
            return self.outside_error(path)
        if os.path.isdir(path):
            return "Error: %s is a folder." % path
        content = content.replace("\r\n", "\n").replace("\r", "\n")
        exists = os.path.isfile(path)
        old_text, eol = "", "\r\n" if os.path.splitext(path)[1].lower() in (".bat", ".cmd") else "\n"
        if exists:
            try:
                old_text, _, old_eol = self.read_text(path)
            except ValueError:
                return "Error: %s looks like a binary file." % path
            except OSError as e:
                return "Error: cannot read %s (%s)" % (path, e)
            if old_text:
                eol = old_eol
        if mode == "overwrite" and exists and old_text.rstrip("\n") == content.rstrip("\n"):
            return ("OK: no change. %s already has exactly this content. Do not write it again, go to the next step."
                    % path)
        n_lines = len(content.split("\n")) - (1 if content.endswith("\n") else 0)
        if mode == "append":
            action = "append %d lines to" % n_lines
        elif exists:
            action = "OVERWRITE (file has %d lines) with %d lines in" % (len(old_text.splitlines()), n_lines)
        else:
            action = "create (%d lines)" % n_lines
        label = "%s %s" % (action, path)
        preview = label + "\n" + self.preview_lines(content)
        ok, _, reason = self.approve(label, title="write_file", preview=preview, editable=False,
                                     risk_fn=lambda _c: path_risk(path, self.own_files, bool(self.allowed()) and self.inside_allowed(path)))
        if not ok:
            self.log("denied", cmd=label, reason=reason)
            return "DENIED by the user.%s Do not write it. Pick another way or ask." % (
                " Reason: " + reason if reason else "")
        try:
            os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
            self.backup(path)
            if mode == "append" and old_text:
                text = old_text + ("" if old_text.endswith("\n") else "\n") + content
            else:
                text = content
            if text and not text.endswith("\n"):
                text += "\n"
            with open(path, "w", encoding="utf-8", newline="") as f:
                f.write(text.replace("\n", eol))
        except OSError as e:
            return "Error: cannot write %s (%s)" % (path, e)
        total = len(text.splitlines())
        new_lines = content.rstrip("\n").split("\n") if content else []
        if mode == "append" or not old_text:
            added, deleted = len(new_lines), 0
        else:
            added, deleted = diff_counts(old_text.rstrip("\n").split("\n"), new_lines)
        self.stats.writes += 1
        self.stats.added += added
        self.stats.deleted += deleted
        self.turn_files[path] = total
        self.log("write_file", path=path, mode=mode, lines=n_lines, total=total, chars=len(content))
        result = "OK: %s, %d lines added, file now has %d lines." % (
            "appended to " + path if mode == "append" and old_text else "wrote " + path, n_lines, total)
        if mode == "append":
            result += " Send the next block with mode append, or reply when the file is complete."
        else:
            result += " Send further blocks with mode append."
        self.show_result(result)
        return result

    def tool_edit_file(self, a):
        raw = pick(a, *PATH_KEYS)
        if not raw:
            return "Error: missing 'path'."
        old = pick(a, "old", "old_text", "old_string", "find", "search", "before")
        new = pick(a, "new", "new_text", "new_string", "replace", "replacement", "after", default="")
        if not isinstance(old, str) or not old.strip():
            return "Error: missing 'old'. Use read_file, then send the exact lines to replace in 'old'."
        if not isinstance(new, str):
            new = str(new)
        path = self.resolve(raw)
        if self.outside_error(path):
            return self.outside_error(path)
        if not os.path.isfile(path):
            return "Error: no such file: %s. Use write_file to create it." % path
        try:
            text, _, eol = self.read_text(path)
        except ValueError:
            return "Error: %s looks like a binary file." % path
        except OSError as e:
            return "Error: cannot read %s (%s)" % (path, e)
        old = strip_numbers(old.replace("\r\n", "\n").replace("\r", "\n"))
        new = strip_numbers(new.replace("\r\n", "\n").replace("\r", "\n"))
        how = "exact match"
        count = text.count(old)
        if count == 1:
            updated = text.replace(old, new, 1)
        elif count > 1:
            return ("Error: old text appears %d times in %s, nothing was changed. Add the lines around it "
                    "to make it unique." % (count, path))
        else:
            # tolerant fallback: same lines, ignoring indentation and trailing spaces
            lines = text.split("\n")
            want = old.strip("\n").split("\n")
            n = len(want)
            hits = [i for i in range(len(lines) - n + 1)
                    if all(lines[i + j].strip() == want[j].strip() for j in range(n))]
            if len(hits) != 1:
                if new.strip() and new.strip() in text:
                    return ("OK: nothing to do. The new text is already in %s, so this edit was applied earlier. "
                            "Do not repeat it. Use read_file to check, then go to the next step." % path)
                return self.edit_miss(path, lines, want, len(hits))
            i = hits[0]
            updated = "\n".join(lines[:i] + new.strip("\n").split("\n") + lines[i + n:]) if new.strip("\n") \
                else "\n".join(lines[:i] + lines[i + n:])
            how = "matched ignoring indentation, check the indentation of your new text"
        removed = "\n".join("- " + l[:110] for l in old.split("\n")[:6])
        added = self.preview_lines(new, 6) if new else "(deleted)"
        label = "edit %s" % path
        preview = "%s\n%s\n%s" % (label, removed, added)
        ok, _, reason = self.approve(label, title="edit_file", preview=preview, editable=False,
                                     risk_fn=lambda _c: path_risk(path, self.own_files, bool(self.allowed()) and self.inside_allowed(path)))
        if not ok:
            self.log("denied", cmd=label, reason=reason)
            return "DENIED by the user.%s Do not edit it. Pick another way or ask." % (
                " Reason: " + reason if reason else "")
        try:
            self.backup(path)
            with open(path, "w", encoding="utf-8", newline="") as f:
                f.write(updated.replace("\n", eol))
        except OSError as e:
            return "Error: cannot write %s (%s)" % (path, e)
        self.edit_fails.pop(path, None)
        a_, d_ = diff_counts(old.strip("\n").split("\n"), new.strip("\n").split("\n") if new.strip("\n") else [])
        self.stats.edits += 1
        self.stats.added += a_
        self.stats.deleted += d_
        self.log("edit_file", path=path, how=how, old_chars=len(old), new_chars=len(new))
        result = "OK: edited %s (%s). Use read_file to check the result if needed." % (path, how)
        self.show_result(result)
        return result

    def edit_miss(self, path, lines, want, hits):
        """Error text for an edit that did not match. Shows the real lines so the model can copy them."""
        self.edit_fails[path] = self.edit_fails.get(path, 0) + 1
        if hits > 1:
            msg = "Error: old text matches %d places in %s, nothing was changed. Add the lines around it." % (hits, path)
        else:
            msg = "Error: old text not found in %s, nothing was changed." % path
            first = want[0].strip()
            start = next((i for i, l in enumerate(lines) if first and l.strip() == first), None)
            if start is None:
                start = next((i for i, l in enumerate(lines) if first and first in l), None)
            if start is None:
                msg += " Not even its first line exists in the file. Use read_file."
            else:
                shown = "\n".join(l[:200] for l in lines[start:start + min(len(want), 8)])
                msg += " The file really has this from line %d:\n%s\nCopy these lines exactly, without line numbers." % (start + 1, shown)
        if self.edit_fails[path] >= 2:
            msg += "\nIf edit_file keeps failing, rewrite the whole file with write_file mode overwrite."
        return msg

    # -- turns
    def run_turn(self, text):
        self.recent_calls = []
        self.turn_files = {}
        self.pending_images = []
        reviewed = False
        self.history.append({"role": "user", "content": text})
        if not self.plan.goal:
            self.plan.goal = " ".join(text.split())[:160]
        nudges = 0
        for _ in range(self.cfg["max_steps"]):
            msgs, used = self.prepare()
            try:
                reply = self.call_model(msgs)
            except OllamaError as e:
                low = str(e).lower()
                pictures = [m for m in self.history if m.get("images")]
                if pictures and ("multimodal" in low or "vision" in low or ("image" in low and "support" in low)):
                    for m in pictures:
                        m.pop("images")
                        m["content"] = (m.get("content") or "") + " (picture removed: the model cannot see images)"
                    helper, _why = find_vision_helper(self.cfg)
                    self.cfg["_helper"] = helper
                    self.cfg["_vision"] = bool(helper)
                    if helper:
                        print(paint("[this model cannot see images, screenshots now go through %s]" % helper, YELLOW))
                        self.history.append({"role": "user", "content":
                                             "[You cannot see pictures yourself. Call screenshot again: a vision model "
                                             "will now describe the picture to you in text.]"})
                    else:
                        print(paint("[this model cannot see images, screenshots are off now. Continuing without them]", YELLOW))
                        self.history.append({"role": "user", "content":
                                             "[Screenshots do not work: this model cannot see images. "
                                             "Check the app by reading its files with read_file instead.]"})
                    continue
                raise
            self.report(reply["stats"], used)
            content, calls = reply["content"], reply["tool_calls"]
            cut = content.lstrip()
            if (reply["stats"].get("done_reason") == "length" and not calls and content.strip()
                    and (cut[:1] in ("{", "`") or re.search(r'"(arguments|content|command)"|write_file|edit_file', content))):
                # The reply hit max_reply_tokens. A tool call cut in the middle is unusable, so drop it
                # and ask for a smaller block instead of running half a file.
                print(paint("[reply cut by max_reply_tokens, asking for a smaller block]", RED))
                self.history.append({"role": "assistant", "content": clip(content, 200) or "(cut off)"})
                self.history.append({"role": "user", "content":
                                     "[Your last reply was cut off by the length limit and was NOT run. "
                                     "Send a smaller block: at most 30 lines per write_file call, and no long explanation.]"})
                continue
            if not calls:
                calls = text_tool_calls(content)
                if calls:
                    content = ""
            keep = self.cfg["keep_assistant_chars"]
            if calls and len(content) > keep:
                content = content[:keep].rstrip() + " [...]"
            msg = {"role": "assistant", "content": content}
            if calls:
                msg["tool_calls"] = calls
            self.history.append(msg)
            if not calls and nudges < 5:
                why = self.nudge_reason(content)
                if why:
                    nudges += 1
                    self.stats.nudges += 1
                    if not content.strip():
                        self.history.pop()          # do not keep an empty assistant message
                    print(paint("[%s, asking the model to go on]" % why[0], YELLOW))
                    self.history.append({"role": "user", "content": why[1]})
                    continue
            if not calls and SERVER_HINT.search(content or ""):
                self.history.append({"role": "user", "content":
                                     "[That server command would block forever in cmd.exe. Do NOT run "
                                     "'python -m http.server 8000' in the foreground. "
                                     "Launch it detached with: start \"\" /min python -m http.server 8000 "
                                     "then probe with: timeout /t 2 >nul & curl -s -o nul -w \"%{http_code}\" http://localhost:8000. "
                                     "For a PowerShell probe wrap it: powershell -NoProfile -Command "
                                     "\"Invoke-WebRequest -UseBasicParsing http://localhost:8000\".]"})
                continue
            if not calls and not reviewed and self.needs_review():
                reviewed = True
                self.stats.nudges += 1
                names = ", ".join(os.path.basename(f) for f in self.turn_files)
                print(paint("[review before finishing]", YELLOW))
                extra = (" 6) look at the running app with the screenshot tool (start it with run_cmd first) and fix "
                         "what looks wrong." if self.screenshots_on() else "")
                self.history.append({"role": "user", "content": (REVIEW % names).rstrip("]") + extra + "]"})
                continue
            if not calls:
                if not content.strip():
                    if reply["thinking"]:
                        print(paint("[reply used all tokens on thinking. Try /think off or raise max_reply_tokens]", RED))
                    else:
                        print(paint("[empty reply]", RED))
                return
            for call in calls:
                result = self.dispatch(call)
                if result.startswith(("Refused", "Error", "DENIED")):
                    self.stats.errors += 1
                    first = result.splitlines()[0]
                    print(paint("  %s: %s%s" % (call["function"]["name"], first[:150], "..." if len(first) > 150 else ""), YELLOW))
                self.history.append({"role": "tool", "tool_name": call["function"]["name"], "content": result})
                self.footer.draw()
            if self.pending_images:
                self.add_images()
        print(paint("[paused after %d model calls. Type 'continue' to go on]" % self.cfg["max_steps"], YELLOW))

    def needs_review(self):
        """True after a bigger build: two or more files, or 40 or more lines written in this task."""
        if not self.cfg.get("review_before_done", True):
            return False
        return len(self.turn_files) >= 2 or sum(self.turn_files.values()) >= 40

    def nudge_reason(self, content):
        """(label, message) when the model stopped without a tool call but is clearly not finished."""
        open_steps = any(s["status"] in ("pending", "in_progress") for s in self.plan.steps)
        if not content.strip():
            if open_steps:
                return ("empty reply", "[Your last reply was empty. Continue with the next step of the plan "
                                       "by calling a tool.]")
            return ("empty reply", "[Your last reply was empty. Give a short final answer to the user.]")
        tail = content.strip()[-300:]
        if open_steps and not tail.endswith("?") and ANNOUNCE.search(tail):
            return ("action announced but no tool called",
                    "[You said what you will do but did not call a tool. Reply again with ONE sentence plus the tool call. "
                     "Example: I will list the files. "
                     '[{"function": {"name": "run_cmd", "arguments": {"command": "Get-ChildItem -Force", "timeout": 15}}}] '
                     "If everything is really done, call update_plan to mark every step done, then give a short final answer. "
                     "NEVER describe a read_file or run_cmd without calling it in the same reply.]")
        if open_steps and len(content.strip()) > 20 and not tail.endswith("?"):
            return ("progress without tool call",
                    "[You wrote an update but called no tool. Reply with the next tool call now, "
                     "or call update_plan if the step is done. NEVER send two text-only replies in a row when steps are open.]")
        return None

    def repair_history(self):
        for i in range(len(self.history) - 1, -1, -1):
            m = self.history[i]
            if m["role"] == "assistant":
                calls = m.get("tool_calls") or []
                have, j = 0, i + 1
                while j < len(self.history) and self.history[j]["role"] == "tool":
                    have += 1
                    j += 1
                for k in range(have, len(calls)):
                    self.history.append({"role": "tool", "tool_name": calls[k]["function"]["name"],
                                         "content": "Not run: the task was stopped by the user."})
                break

    def safe_turn(self, text):
        try:
            self.run_turn(text)
        except TaskAbort:
            print(paint("\n[task stopped]", YELLOW))
            self.repair_history()
        except KeyboardInterrupt:
            print(paint("\n[interrupted]", YELLOW))
            self.repair_history()
        except OllamaError as e:
            print(paint("\n[ollama error] %s" % e, RED))
            self.repair_history()

    # -- interactive prompt
    HELP = """Commands:
  /auto            run commands without asking (risky ones still ask)
  /ask             approve every command
  /plan            show goal, steps and notes
  /goal TEXT       set the goal yourself
  /ctx             show context use and GPU use
  /compact         compact the context now
  /clear           forget the conversation, plan and notes
  /think on|off    turn model thinking on or off
  /numctx N        change the context size (the model reloads)
  /guard on|off    turn the risky-command check on or off
  /vision on|off   turn the screenshot tool on or off
  /footer MODE     status lines at the bottom: pinned, line or off
  /stats           show the session numbers once
  /cd PATH         change the working folder
  /allow [PATH]    show the allowed folders, or add one (this session)
  /allow save      keep the current allowed folders in the settings file
  /allow off       remove the folder limit for this session
  /model NAME      switch model
  /help            show this text
  /quit            leave
Ctrl+C stops the current task. Anything else you type goes to the model."""

    def command(self, line):
        parts = line.split(None, 1)
        cmd = parts[0].lower()
        arg = parts[1].strip() if len(parts) > 1 else ""
        c = self.cfg
        if cmd in ("/quit", "/exit"):
            return True
        if cmd == "/help":
            print(self.HELP)
        elif cmd == "/auto":
            self.mode = "auto"
            print(paint("mode: auto", GREEN))
        elif cmd == "/ask":
            self.mode = "ask"
            print(paint("mode: ask", GREEN))
        elif cmd == "/plan":
            print(paint(self.plan.render(), CYAN))
        elif cmd == "/goal":
            if arg:
                self.plan.goal = arg[:300]
            print(paint(self.plan.render(), CYAN))
        elif cmd == "/ctx":
            msgs, used = self.build()
            print("context: about %d of %d tokens (%.0f%%), compaction starts at %.0f%%"
                  % (used, c["num_ctx"], 100.0 * used / c["num_ctx"], 100.0 * c["compact_at"]))
            ps = find_running(self.client, c["model"])
            if ps and ps.get("size"):
                print("loaded: %.2f GB total, %.2f GB in VRAM (%.0f%% GPU), context %s"
                      % (ps["size"] / 1024.0 ** 3, ps.get("size_vram", 0) / 1024.0 ** 3,
                         100.0 * ps.get("size_vram", 0) / ps["size"], ps.get("context_length", "?")))
        elif cmd == "/compact":
            self.force_compact = True
            self.compact()
        elif cmd == "/clear":
            self.history = []
            self.plan = Plan()
            print("cleared")
        elif cmd == "/think":
            c["think"] = arg.lower() in ("on", "true", "1", "yes")
            print("think: %s" % ("on" if c["think"] else "off"))
        elif cmd == "/numctx":
            try:
                c["num_ctx"] = max(1024, int(arg))
                print("num_ctx: %d (the model reloads on the next message)" % c["num_ctx"])
            except ValueError:
                print("usage: /numctx 16384")
        elif cmd == "/guard":
            c["guard"] = arg.lower() not in ("off", "false", "0", "no")
            print("guard: %s" % ("on" if c["guard"] else "off"))
        elif cmd == "/stats":
            used = self.build()[1]
            print("\n".join(self.stats.lines(used, c["num_ctx"])))
            print("context saved by compaction: about %s tokens" % fmt_k(self.stats.compact_saved))
        elif cmd == "/footer":
            if arg.lower() in ("pinned", "line", "off"):
                self.footer.stop()
                self.footer.mode = arg.lower() if sys.stdout.isatty() else "off"
                c["footer"] = arg.lower()
                if self.footer.mode == "pinned":
                    self.footer.start()
            print("footer: %s" % self.footer.mode)
        elif cmd == "/vision":
            if arg:
                c["_vision"] = arg.lower() in ("on", "true", "1", "yes")
                c["_vision_why"] = "" if c["_vision"] else "switched off with /vision off"
                self.history = [m for m in self.history if not m.get("images")]
            print("screenshots: %s%s" % (self.vision_status(), "" if IS_WIN else " (Windows only)"))
        elif cmd == "/cd":
            print(self.builtin_cd("cd " + arg) if arg else self.cwd)
        elif cmd == "/allow":
            if arg.lower() in ("off", "none", "clear"):
                c["_no_limit"] = True
            elif arg.lower() == "save":
                update_config_file("allowed_folders", self.allowed() or ["*"])
                print("saved to %s" % CONFIG_PATH.name)
            elif arg:
                path = self.resolve(arg)
                if os.path.isdir(path):
                    c["_no_limit"] = False
                    c["allowed_folders"] = self.allowed() + [path]
                    if not self.inside_allowed(self.cwd):
                        self.cwd = path
                else:
                    print("no such folder: %s" % path)
            lim = self.allowed()
            print("allowed folders: " + ("; ".join(lim) if lim else "NO LIMIT, the model can reach any folder"))
        elif cmd == "/model":
            if arg:
                c["model"] = arg
            print("model: %s" % c["model"])
        else:
            print("unknown command, try /help")
        return False

    def repl(self, first_task=None, once=False):
        c = self.cfg
        self.footer.start()
        try:
            self.repl_body(first_task, once)
        finally:
            self.footer.stop()

    def repl_body(self, first_task, once):
        c = self.cfg
        print(paint("MyGemma agent", GREEN))
        print("model %s | mode %s | num_ctx %d | think %s | guard %s"
              % (c["model"], self.mode, c["num_ctx"], "on" if c["think"] else "off", "on" if c["guard"] else "off"))
        print("folder %s\nlog    %s" % (self.cwd, self.log_path))
        print("screenshots: %s" % self.vision_status())
        lim = self.allowed()
        print(("allowed folders: " + "; ".join(lim)) if lim else
              paint("allowed folders: NO LIMIT, the model can reach any folder", YELLOW))
        if self.cwd_note:
            print(paint(self.cwd_note, YELLOW))
        if self.cwd_moved:
            print(paint("the start folder was outside the allowed folders, moved to the first allowed one", YELLOW))
        print("Type /help for commands.")
        if first_task:
            self.safe_turn(first_task)
            if once:
                return
        while True:
            self.footer.before_prompt()
            try:
                line = input("\nyou> ").strip()
            except (EOFError, KeyboardInterrupt):
                print()
                break
            if not line:
                continue
            if line.startswith("/"):
                if self.command(line):
                    break
                continue
            self.safe_turn(line)


# ---------------------------------------------------------------- tune

def tune(cfg, sizes, vram_gb, headroom_gb, save):
    client = Ollama(cfg["host"])
    model = cfg["model"]
    try:
        info = client.post("/api/show", {"model": model}, 60)
    except OllamaError as e:
        print("error: %s" % e)
        return 1
    max_ctx = None
    for k, v in (info.get("model_info") or {}).items():
        if k.endswith(".context_length"):
            try:
                max_ctx = int(v)
            except (TypeError, ValueError):
                pass
    limit = (vram_gb - headroom_gb) * 1024 ** 3
    print("model %s | model maximum %s | VRAM budget %.1f GB (%.1f GB total minus %.1f GB headroom)"
          % (model, max_ctx or "unknown", limit / 1024 ** 3, vram_gb, headroom_gb))
    print("%8s  %8s  %8s  %5s  %7s  %9s  %9s" % ("num_ctx", "total GB", "VRAM GB", "GPU", "load s", "tok/s", "Ollama ctx"))
    best = None
    for size in sizes:
        if max_ctx and size > max_ctx:
            print("%8d  above the model maximum, stopping" % size)
            break
        payload = {"model": model, "stream": False, "think": False, "keep_alive": "5m",
                   "messages": [{"role": "user", "content": "Reply with the word OK."}],
                   "options": {"num_ctx": size, "num_predict": 24, "temperature": 0}}
        try:
            r = post_chat(client, payload)
        except OllamaError as e:
            print("%8d  failed to load: %s" % (size, e))
            break
        ps = find_running(client, model)
        if not ps or not ps.get("size"):
            print("%8d  loaded, but /api/ps shows no data" % size)
            continue
        total, vram = ps["size"], ps.get("size_vram", 0)
        gpu = 100.0 * vram / total
        n, d = r.get("eval_count") or 0, r.get("eval_duration") or 0
        speed = n / (d / 1e9) if n and d else 0.0
        load = (r.get("load_duration") or 0) / 1e9
        fits = gpu >= 99.5 and vram <= limit
        seen = ps.get("context_length")
        note = "" if not seen or seen == size else "  <- Ollama loaded %s, not %d" % (seen, size)
        print("%8d  %8.2f  %8.2f  %4.0f%%  %7.1f  %9.1f  %9s  %s%s"
              % (size, total / 1024 ** 3, vram / 1024 ** 3, gpu, load, speed, seen or "?",
                 "ok" if fits else "STOP", note))
        if not fits:
            print("         spills out of VRAM or exceeds the budget, stopping here")
            break
        best = size
    if best is None:
        print("\nNo size fit entirely in VRAM. Check the model, the driver and the budget flags.")
        return 1
    print("\nLargest size fitting in VRAM: %d" % best)
    print("Consider one step lower when you run other GPU programs (games, browsers with video).")
    print("Note: the GB columns are Ollama's own estimate. Task Manager can show about 1 GB more (your 4096 reading was 4.5 GB against 3.2 GB here).")
    if save:
        update_config_file("num_ctx", best)
        print("Saved num_ctx=%d to %s" % (best, CONFIG_PATH.name))
    return 0


def shot_test(window, cfg):
    """python agent.py shot [window title]: check that screenshots and the vision helper work, without the main model."""
    if not IS_WIN:
        print("screenshots work on Windows only")
        return 1
    print("taking a picture in 3 seconds of %s ..." % (("the window '%s'" % window) if window else "the whole screen"))
    time.sleep(3)
    try:
        png, w, h, what = take_shot(window, 0.5, False, cfg["screenshot_width"])
    except Exception as e:
        print("failed: %s" % e)
        return 1
    folder = LOG_DIR / "shots"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / ("test-%s.png" % datetime.now().strftime("%H%M%S"))
    path.write_bytes(png)
    print("OK: %s, %dx%d, %d KB\nsaved: %s\nOpen that file and check it shows what you expect." % (what, w, h, len(png) // 1024, path))
    helper, why = find_vision_helper(cfg)
    if not helper:
        print("vision helper: %s" % why)
        return 0
    import base64
    print("asking %s what it sees..." % helper)
    t0 = time.time()
    try:
        seen = describe_image(cfg, base64.b64encode(png).decode("ascii"))
    except VisionError as e:
        print("vision helper failed: %s" % e)
        return 1
    print("%s answered in %.1fs:\n%s" % (helper, time.time() - t0, seen))
    return 0


# ---------------------------------------------------------------- main

def main():
    if IS_WIN:
        os.system("")  # switches on ANSI colors in the Windows 10 console
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(errors="replace")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description="MyGemma agent for Ollama.")
    ap.add_argument("task", nargs="*", help="optional first task, or the word tune")
    ap.add_argument("--auto", action="store_true", help="run commands without asking")
    ap.add_argument("--ask", action="store_true", help="approve every command")
    ap.add_argument("--model")
    ap.add_argument("--host")
    ap.add_argument("--num-ctx", type=int)
    ap.add_argument("--think", action="store_true", help="enable model thinking")
    ap.add_argument("--cwd", help="starting folder")
    ap.add_argument("--allow", action="append", metavar="FOLDER",
                    help="keep file tools and cd inside this folder (repeat for more, replaces the settings file list)")
    ap.add_argument("--once", action="store_true", help="run the first task, then exit")
    ap.add_argument("--sizes", help="tune: comma list of num_ctx values")
    ap.add_argument("--vram-gb", type=float)
    ap.add_argument("--headroom-gb", type=float)
    ap.add_argument("--no-save", action="store_true", help="tune: do not write num_ctx to the config")
    args = ap.parse_args()

    cfg = load_config()
    if args.model:
        cfg["model"] = args.model
    if args.host:
        cfg["host"] = args.host
    if args.num_ctx:
        cfg["num_ctx"] = args.num_ctx
    if args.think:
        cfg["think"] = True
    if args.auto:
        cfg["mode"] = "auto"
    if args.ask:
        cfg["mode"] = "ask"
    if args.allow:
        cfg["allowed_folders"] = [os.path.abspath(x) for x in args.allow]

    if args.task and args.task[0].lower() == "tune":
        sizes = [4096, 6144, 8192, 12288, 16384, 24576, 32768, 49152, 65536]
        if args.sizes:
            sizes = [int(x) for x in args.sizes.split(",") if x.strip()]
        return tune(cfg, sizes, args.vram_gb or cfg["vram_gb"],
                    args.headroom_gb if args.headroom_gb is not None else cfg["vram_headroom_gb"],
                    not args.no_save)

    if args.task and args.task[0].lower() == "shot":
        return shot_test(" ".join(args.task[1:]), cfg)

    client = Ollama(cfg["host"])
    try:
        info = client.post("/api/show", {"model": cfg["model"]}, 60)
    except OllamaError as e:
        print("error: %s" % e)
        return 1
    caps = info.get("capabilities")
    cfg["_vision"] = bool(caps and "vision" in caps)
    cfg["_helper"] = ""
    if not cfg["_vision"]:
        cfg["_helper"], cfg["_vision_why"] = find_vision_helper(cfg)
        cfg["_vision"] = bool(cfg["_helper"])
    if caps and "tools" not in caps:
        print(paint("warning: the model does not list the tools capability, tool calls might fail", RED))

    agent = Agent(cfg, args.cwd)
    first = " ".join(args.task).strip() or None
    agent.repl(first, args.once)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print()
