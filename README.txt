MYGEMMA AGENT
A guide to agent.py

A small program for Windows 10. It lets your local Ollama model (MyGemma) run cmd commands on your PC one at a time, and read, write and edit text files through its own file tools (section 7A). You approve each action or switch to auto mode. The model keeps a goal, a list of steps and a few notes, edits them as it works, and the program compacts old conversation so the context window stays useful on an 8 GB card.

I tested it against a mock Ollama server on Linux. I have not run it on your Windows PC with the real model, so expect to adjust small things. Section 13 lists what to check first.


1. REQUIREMENTS

Windows 10 and Python 3.8 or newer. Run "python --version" in cmd to see yours.
Ollama running, with the model MyGemma. Run "ollama list" to confirm the name.
No pip packages. The program uses only the Python standard library.


2. FILES

agent.py              the program
README.txt            this guide
mygemma_agent.json    settings, created on the first run
logs\                 one session-DATE.jsonl file per run, listing every command and file change
logs\backups\         a copy of every file before write_file or edit_file changed it


3. FIRST RUN

Step 1. Copy this folder to a place such as C:\Users\you\mygemma-agent and open cmd inside it.
Step 2. Run:  python agent.py tune
        This finds the largest context size your VRAM holds and saves it. See section 4.
Step 3. Run:  python agent.py
        You get a "you>" prompt. The mode is ask, so every command waits for your answer.
Step 4. Try a safe task:  list the five largest files in my Downloads folder
Step 5. Type /auto when you trust the model for read-only work, /ask to go back.

Other ways to start:
  python agent.py --auto                      start in auto mode
  python agent.py "check my disk space"       start with a task, then keep the prompt open
  python agent.py --once "check disk space"   run one task and exit
  python agent.py --num-ctx 16384 --think     override settings for this run
  python agent.py --cwd D:\projects           start in another folder
  python agent.py --allow D:\projects         keep the model inside D:\projects (section 10A)


4. CHOOSING THE CONTEXT SIZE ON 8 GB OF VRAM

What you measured: at the default 4096 tokens, MyGemma used 4.5 of 8 GB, and "ollama ps" listed 3.2 GB for the model. The context window costs memory because Ollama stores a key and value entry for every token (the KV cache). Gemma models use sliding-window attention in most layers, so the cost per token is lower than a Llama-style estimate suggests. I found no published figure for your exact model, so the program measures it.

The tune command:
  python agent.py tune
It loads MyGemma at 4096, 6144, 8192, 12288, 16384, 24576, 32768, 49152 and 65536. After each load it reads Ollama's /api/ps and prints total size, VRAM use, the share of the model on the GPU, load time and speed. It stops at the first size where the GPU share falls below 100 percent or VRAM use passes your budget (8 GB minus 0.7 GB for Windows and the display). It then saves the largest passing size as num_ctx in mygemma_agent.json.

Useful flags:
  --sizes 8192,12288,16384     test only these sizes
  --vram-gb 8 --headroom-gb 1  change the budget
  --no-save                    print the table without saving

Read the speed column with care. It measures a 24-token reply with an almost empty window, so it shows the cost of the allocation only. Real speed drops as the window fills, because every token in the prompt must be processed before the model answers.

My judgment: start at 8192 and move up only if compaction interrupts you often. On an older card, prompt processing is slow, so a window you never fill gives no benefit, while a nearly full one makes each compaction expensive. If tune says 32768 fits, 16384 is still a sensible daily choice. I have no measurements from your card to prove it.

Optional memory savers (not verified on your card or with Gemma 4):
  setx OLLAMA_FLASH_ATTENTION 1
  setx OLLAMA_KV_CACHE_TYPE q8_0
Quit Ollama from the tray icon, start it again, then run tune again and compare the tables. Cache quantization only takes effect when flash attention is on. It roughly halves cache memory at a small cost in quality. Keep it only if tune shows more room and the tok/s column does not drop. To undo:
  reg delete HKCU\Environment /v OLLAMA_KV_CACHE_TYPE /f
Then restart Ollama.

If your card runs Ollama through Vulkan, you set this up before and need no change. Do not touch OLLAMA_VULKAN unless the model stops using the GPU. The Ollama log is at %LOCALAPPDATA%\Ollama\server.log and names the backend in use.


5. MODES AND APPROVALS

Ask mode (default). Before each command the program shows the folder and the command, then asks:
  y      run it
  n      do not run it. You are asked for a reason, which goes to the model
  e      edit the command. The model is told what ran
  a      run this one and switch to auto mode
  q      stop the whole task
Pressing Enter alone counts as n.

File actions (write_file, edit_file) show the path and the first lines of the new text, or the removed and added lines for an edit. The question is the same without the e option. Reading files never asks.

Auto mode. Commands and file changes run without asking, except risky ones (section 10). Switch with /auto and /ask, or start with --auto.

The model sees every denial and every edit, so it adapts. Typing a clear reason in the n prompt works better than a bare no.


6. COMMANDS YOU TYPE AT THE PROMPT

  /auto            run commands without asking (risky ones still ask)
  /ask             approve every command
  /plan            show goal, steps and notes
  /goal TEXT       set the goal yourself
  /ctx             show context use, and GPU use from Ollama
  /compact         compact the context now
  /clear           forget the conversation, plan and notes
  /think on|off    turn model thinking on or off
  /numctx N        change the context size (the model reloads)
  /guard on|off    turn the risky-command check on or off
  /vision on|off   turn the screenshot tool on or off
  /footer MODE     status lines at the bottom: pinned, line or off
  /stats           show the session numbers once
  /cd PATH         change the working folder
  /allow           show the allowed folders
  /allow PATH      add an allowed folder for this session
  /allow save      keep the current allowed folders in the settings file
  /allow off       remove the folder limit for this session
  /model NAME      switch model
  /help            show the list
  /quit            leave

Ctrl+C stops the current task and returns to the prompt. Any other text goes to the model.


7. THE PLAN

The model has a tool called update_plan with three fields: goal, steps and notes.
  goal    one sentence
  steps   the complete ordered list. Each call replaces the whole list
  notes   short facts worth keeping, such as paths and versions. Each call replaces the old notes

Step statuses are pending, in_progress, done and blocked. At most one step is in_progress. The program fixes extra ones.

Every plan change prints in cyan so you watch progress. The current state (goal, steps, notes, folder, mode, context use) is attached to the end of every request. The model sees it on every turn, and compaction never removes it, because the plan lives in the program and not in the chat history.

If you give a task and the model never sets a goal, the first line of your message becomes the goal. You change it with /goal. The model changes it by calling update_plan.

Small models send odd shapes. The program accepts steps as objects, as strings like "[x] text" or "[>] text", and as one JSON string. Limits: 20 steps, 160 characters per step, 700 characters of notes.


7A. THE FILE TOOLS

Writing files through cmd with echo breaks on quotes, percent signs, pipes and indentation. That is what produced lines such as "        tasks = []" with the quotes inside app.py. The model now has three tools that write through Python, so the text arrives exactly as sent.

write_file(path, content, mode)
  mode overwrite (default) replaces the file. mode append adds the content at the end.
  The model is told to write in blocks: 30 to 60 whole lines per call, the first block with overwrite, each next block with append. A block ends on a line break, so the next block starts on a new line.
  The program keeps the line endings of an existing file (CRLF stays CRLF). New .bat and .cmd files get CRLF, everything else gets plain line breaks. Text is saved as UTF-8. Missing folders are created.
  The same block sent twice in a row with append is refused at once, so code is not duplicated. The model is told to check the end of the file with read_file.

read_file(path, start, count)
  Returns numbered lines, the total line count, and a hint with the start value of the next block. count is capped by max_read_lines (120) and by the output limit in characters. Lines longer than 300 characters are cut. For a folder it lists the entries (folders end with a backslash). Binary files are refused.

edit_file(path, old, new)
  Replaces one block of text. old must match exactly once. If it does not match, the program tries again ignoring indentation and trailing spaces, and says so in the result. Several matches, or none, return an error that tells the model what to do (add surrounding lines, or call read_file). An empty new deletes the block.

Echo protection. A command that creates a file with echo, type nul or copy con and a redirection is refused with a message that points to write_file. Redirection to nul and 2>&1 still work.

Cut replies. If a reply stops at max_reply_tokens in the middle of a tool call, the half call is not run. The program tells the model to send a smaller block (30 lines at most) and goes on. Raise max_reply_tokens if you want bigger blocks. The speed cost is real on your card, so 1024 is a fair default.

Safety for files. Every change makes a copy in logs\backups first (turn off with backup_files). Section 10 lists which paths always ask for confirmation.


7B. SCREENSHOTS

The model has a sixth tool, screenshot(window, delay, refresh, question). It takes a picture and the model learns what is on it, in one of two ways (see "Who looks at the picture" below). The program uses only the Windows API through ctypes. No pip packages, nothing paid.

  window   part of a window title, for example the title of the web page. Empty means the whole screen. "list" shows all window titles.
  delay    seconds to wait before the picture, so a page can load. Default 2.
  refresh  press F5 in that window first, to reload a web page after the files changed.
  question what to check, for example "is the Save button visible?". Used by the vision helper.

What happens in one call:
  1. The program remembers which window has the focus (your terminal).
  2. If a window title was given, it brings that window to the front, and presses F5 if refresh is true.
  3. It waits, then captures that window alone (or the whole primary screen).
  4. It gives the focus back to the window you were in, so the agent can continue and your approvals still work.

The picture is shrunk to screenshot_width (1280) pixels, saved in logs\shots (the newest 30 stay), and sent to the model in the next message. Only the newest picture stays in the conversation, older ones are replaced by a short note. A picture costs about image_tokens (300) tokens of context.

The model is told to start its app with run_cmd (start index.html), call screenshot with the page title, fix what it sees, and call screenshot again with refresh true. After a bigger build, the review step also asks for a screenshot.

Who looks at the picture:
  - If Ollama lists "vision" for the main model (ollama show MyGemma, under Capabilities), the picture is attached and the model looks at it itself.
  - If not (MyGemma has no vision), a small second model looks at it: the vision helper, qwen3.5:0.8b by default. It gets the picture and the question and writes a short description. That text is the tool result, so MyGemma never sees the picture and the context cost is only the text. Install the helper with: ollama pull qwen3.5:0.8b
  - If neither works, screenshots are off.
The start screen says which one is used, for example "screenshots: on, qwen3.5:0.8b describes them". If Ollama refuses a picture ("model does not support multimodal requests"), the program switches to the helper by itself, or switches screenshots off if there is no helper. /vision off and /vision on switch the tool.

The helper has its own block in mygemma_agent.json:
  "vision": {"enabled": true, "model_name": "qwen3.5:0.8b", "model_url": "", "temperature": 0.2,
             "num_ctx": 4096, "max_tokens": 400, "timeout": 180, "max_retry": 2, "keep_alive": "5m"}
Keys you leave out keep these defaults. model_url empty means the same Ollama as host. The helper runs with thinking off. On this PC one answer took about 8 to 15 seconds once the model was loaded, and both models fit in 8 GB together. A 0.8B model reads big text well and misses small details, so treat its answer as a hint.

Test it without the model:
  python agent.py shot               whole screen after 3 seconds
  python agent.py shot Chrome        the window with Chrome in its title
It saves the picture in logs\shots and prints the path. Open it and check it. If the vision helper is available, it also prints what the helper sees.

Limits. Only the primary screen is captured when no window is given. A window on another monitor is captured by its position. A minimized window is restored first. Games and some video players show black. F5 goes to whatever window was brought to the front, so use refresh only for web pages. There is no approval question for screenshots, they are logged in the session file.

7C. THE STATUS FOOTER

Two lines stay at the bottom of the window while the text scrolls above them:
  ctx 5.4k/16.4k 33% | in 41.2k out 6.3k tok | 10.7 tok/s (avg 10.5) | compact 2x | calls 14
  read 6 (310 lines) | write 5 edit 3 | +210 -12 lines | cmd 4 | shots 2 | err 1 | nudge 2 | 12m03s

  ctx      estimated context use now, against num_ctx
  in/out   tokens the model processed and wrote, added up over the session. "in" counts only the tokens Ollama had to process, and Ollama reuses its cache, so it is lower than the full prompt size
  tok/s    speed of the last reply, and the average
  compact  how many times the memory was compacted (/stats also shows the tokens saved)
  calls    model calls
  read     read_file calls and the lines they returned
  write/edit  write_file and edit_file calls
  +/-      lines added and removed in files, counted by comparing old and new text
  cmd      commands run, shots = screenshots, err = refused, denied or failed tool calls
  nudge    times the program pushed the model on (empty reply, "I will..." without a tool, final review)

Modes: "footer": "pinned" (default), "line" (the two lines are printed before each prompt) or "off". Change it with /footer pinned|line|off. /stats prints the numbers once. If the pinned footer looks wrong in your console, use /footer line. A resized window redraws the footer, and old copies of it can stay on screen until the text scrolls. Pinning needs a console that understands ANSI codes (Windows 10 cmd and Windows Terminal do).

8. CONTEXT AND COMPACTION

Budget. Fixed text costs about 1650 tokens: the instructions plus the five tool descriptions. That is about a fifth of an 8192 window, so a larger num_ctx pays off more now. The state block adds roughly 100 to 250 tokens. The program estimates tokens from text length at 3.2 characters per token, so all figures are estimates. The status line after each reply shows the estimate against your window.

Command output limit. Each result is cut to 2500 characters or 12 percent of the window, whichever is smaller, keeping 60 percent head and 40 percent tail.

Compaction runs in three stages when the estimate passes 75 percent of the window:
  Stage 1. Results older than the newest two shrink to about 280 characters (start and end).
  Stage 2. If usage is still above 50 percent, MyGemma summarizes everything older than the newest six messages into notes of about 170 words. The summary call uses the same num_ctx, so the model does not reload. If the call fails, a list of earlier commands replaces it.
  Stage 3. If usage is still above 90 percent, the oldest groups are dropped.

Stage 1 also shrinks the text of old write_file and edit_file calls to a short placeholder, because that text is already saved in the file. The newest two calls stay whole.

Narration written next to a tool call is kept to 300 characters in the history (keep_assistant_chars). Models tend to repeat the whole task before every call, and that repetition fills the window.

Tool calls stay paired with their results throughout, so the history never breaks.

Why the state block sits at the end. Ollama reuses its cached copy of the start of a prompt when the next request begins the same way. The program keeps the start stable, so only new text is processed. Compaction changes the start, so the next call processes the whole prompt once. This pause is the cost of compaction. Reduce it with a larger window, shorter outputs, or /clear between unrelated tasks.

If Ollama reports a prompt as large as the window, the program warns you and compacts on the next turn. Ollama cuts old text silently in this case, so the warning matters.


9. SPEED NOTES

Thinking is off by default. Thinking tokens cost speed on a card like yours. Turn it on with /think on when the model makes planning mistakes. If a reply ends with no text, the thinking used the whole reply budget. Turn thinking off or raise max_reply_tokens.
Each reply is limited to 1024 tokens by default, which is room for a block of about 40 lines of code. Temperature is 0.3 for steadier tool use.
keep_alive is 30 minutes, so the model stays loaded between your messages.
The status line prints tok/s after every reply.
Use /ctx to see the GPU share. Below 100 percent means some layers run on the CPU and speed falls sharply. Lower num_ctx or close other GPU programs.
A clean history is faster than a compacted one. Use /clear between tasks.


10. SAFETY

Commands run with the permissions of your Windows account. There is no sandbox. A 7.5B model picks a wrong command now and then, so treat auto mode as a tool for read-only work.

The risky-command check asks for confirmation, even in auto mode, when a command matches one of these groups:
  recursive folder delete, delete with wildcard or force flag, disk format
  disk and system repair tools (diskpart, bcdedit, sfc, dism, chkdsk, fsutil and similar)
  registry changes, shutdown or logoff, taskkill
  user, share and service changes (net, sc, schtasks), permission changes (takeown, icacls)
  network downloads (curl, wget, PowerShell web calls, certutil, bitsadmin)
  dynamic code (iex, encoded PowerShell), PowerShell removal and policy changes
  git push, hard reset and forced clean
  package installs and removals (pip, npm, winget, choco, scoop)
  writes into the Windows or Program Files folders
  python -c with a delete, shutil or subprocess call inside

For write_file and edit_file the program asks, even in auto mode, when the path is:
  inside the Windows, Program Files or ProgramData folders, or a Startup folder
  a script type that can run later (.bat .cmd .ps1 .vbs .reg .hta and similar). .js files inside an allowed folder do not ask
  agent.py or mygemma_agent.json, because changing them would change the safety rules

This check matches text patterns. It does not understand commands. A command that runs a script holding a bad command passes, so read scripts the model wrote before you run them. Use /guard off only when you accept this.

Habits I suggest:
  Try new tasks on a folder of test files first.
  Keep auto mode for inspection tasks (dir, type, findstr, systeminfo).
  For risky work, use a separate Windows user or a virtual machine.
  Review logs\session-*.jsonl. Each command is recorded with its folder, exit code and duration.

Other protections: commands get no keyboard input (an interactive program exits instead of hanging), a timeout kills the command and its child processes (60 seconds by default, up to 600 when the model asks), and an identical call (command, read, write or edit) is refused after two repeats in a row. A repeated append is refused at once.

The model changes folders with "cd" as its own call. A cd inside a longer command line applies to its own command only. The program tracks the folder itself and shows it in every state block.


10A. ALLOWED FOLDERS

By default the model is kept inside Documents\MyAgent (the program creates it, and starts there). You need no flag. To use other folders, there are three ways:

  1. For one run:     python agent.py --allow D:\projects
                      Repeat the flag for more folders. It replaces the list in the settings file for that run.
  2. For good:        edit mygemma_agent.json and write the list with doubled backslashes:
                        "allowed_folders": ["D:\\projects", "C:\\Users\\you\\Desktop\\gg"]
                      Or type /allow D:\projects inside the program, then /allow save.
  3. In the program:  /allow PATH adds a folder, /allow shows the list, /allow off removes the limit (this session only).
  No limit for good: write "allowed_folders": ["*"] in mygemma_agent.json.

What the limit does:
  write_file, edit_file and read_file refuse any path outside the allowed folders. This is a hard rule, and /guard off does not change it. A link or junction inside an allowed folder that leads outside is refused too.
  cd and /cd refuse to leave the allowed folders. If you start outside them (the default start folder is where you ran the program), the program moves to the first allowed folder and tells you.
  The model sees the list in every state block, so it knows the rule.
  A command that names a path outside the allowed folders (C:\..., \\server\..., ..\...) asks for confirmation, even in auto mode.

What the limit does not do. It is not a sandbox. The command check reads the text of the command. A program the model runs can still open files anywhere, for example through %USERPROFILE%, through a path built inside a script, or when /guard is off. Commands are only as safe as the check plus your own answers in ask mode. For hard isolation use a separate Windows user or a virtual machine.

The program writes backups to logs\backups and logs next to agent.py, so those stay writable whatever you allow.


11. SETTINGS (mygemma_agent.json)

model              MyGemma         Ollama model name
host               http://localhost:11434
num_ctx            8192            context window sent to Ollama, tune sets it
keep_alive         30m             how long the model stays loaded
think              false           model thinking
temperature        0.3
max_reply_tokens   1024            hard cap on one reply
command_timeout    60              seconds per command
max_output_chars   2500            command output kept per result
compact_at         0.75            start compaction at this share of num_ctx
compact_to         0.50            aim for this share after trimming
keep_recent_messages  6            newest messages never summarized
keep_full_results  2               newest command results kept whole
chars_per_token    3.2             token estimate, lower is more careful
vram_gb            8.0             card size for tune
vram_headroom_gb   0.7             left free for Windows and the display
mode               ask             ask or auto
guard              true            risky-command check
max_steps          25              model calls per message, then it pauses (type "continue")
max_read_lines     120             most lines one read_file call returns
backup_files       true            copy a file to logs\backups before changing it
keep_assistant_chars  300          narration kept in the history next to a tool call
footer             pinned          pinned, line or off, see section 7C
screenshots       true            the screenshot tool (needs a vision model or the vision helper)
screenshot_width   1280            pictures are shrunk to this width
image_tokens       300             estimated context cost of one picture
review_before_done true            after a bigger build, make the model review its files before it finishes
allowed_folders    []              empty means Documents\MyAgent only, ["*"] means no limit, see section 10A
vision             {...}           the vision helper model that describes screenshots, see section 7B

Command line flags override the file for one run.


12. TROUBLESHOOTING

"no connection to Ollama". Start Ollama (tray icon) and try again. Check host in the settings.
"HTTP 404 model not found". Run "ollama list" and copy the exact name into the model setting or use --model.
The model writes JSON text instead of calling a tool. The program detects a JSON tool call in the reply and runs it. If the model only talks, look at "ollama show MyGemma" for tools under Capabilities (yours lists them).
Accents look wrong in command output. The program decodes with the Windows OEM code page. Programs printing another encoding show replacement marks. For those, run the command through PowerShell.
A command hangs. It waited for input, which is closed, so it exits by itself, or the timeout kills it. Ask the model to add silent flags such as /y or -y.
Replies feel slow after a while. Look at the status line. A long pause right after "[context compacted]" is the one-time prompt reload. Lower max_output_chars or raise num_ctx.
GPU share below 100 percent in /ctx. Lower num_ctx with /numctx, or run tune again.
Ollama says the model does not support tools. Rebuild the model from a base with the tools capability.
The model repeats itself or loops. Press Ctrl+C, type a direct correction, or use /clear. Turn thinking on if planning is the issue.
"Refused: ... is outside the allowed folders". The model tried to leave the folders from section 10A. Add the folder with /allow PATH if you want it, or tell the model to stay inside.
The model keeps trying echo. Each try is refused with a pointer to write_file. If it still does, say it directly: use write_file.
"[reply cut by max_reply_tokens]". The model started a block bigger than the reply limit. It is asked for a smaller one. If it happens often, raise max_reply_tokens to 1536.
Code in a file has the wrong indentation after an edit. The result said "matched ignoring indentation". Ask the model to read_file the area and fix it with edit_file.
Undo a file change. Copy the file from logs\backups (the name starts with the date and time).


13. WHAT TO CHECK FIRST ON YOUR PC

1. Tool calling with MyGemma. Ask: run dir /b and tell me the first file. You should see a "> run_cmd" block.
2. The tune table. Confirm the GPU column stays at 100 percent up to the saved size.
3. The optional KV cache settings. Gemma 4 with q8_0 is untested here.
4. Accents in output, if you use French folder names.
5. Plan updates. Give a task with three steps and watch the cyan plan change.
6. File blocks. Ask: write a Python file hello.py with a main function and three small helper functions, in blocks. You should see one overwrite and then append calls, and "python hello.py" should run.
7. Whether MyGemma follows the write_file instructions. If it writes one line per call, say: write 30 lines at a time.
8. Allowed folders. Start with --allow on a test folder and ask: read a file from my Desktop. You should see "Refused: ... outside the allowed folders".


14. HOW AGENTS LIKE THIS ARE BUILT

The pattern is simple. A loop sends the conversation and a list of tool descriptions to the model. If the reply holds tool calls, the program runs them, appends the results, and asks again. If the reply is plain text, the loop ends and you answer. A published small local coding agent (nexus) works this way: one hand-written loop, native function calling, one command tool, and a plan tool.

Planning tool. Agents expose a todo or plan tool. Studies and open projects agree on the details I copied: the call replaces the whole list, one item is in progress, and the current plan is shown again on every turn so compaction cannot drop it. A September 2026 study of coding-agent design found planning helps weaker models most.

Compaction. Common practice is to keep the system prompt, the task and the recent turns whole, replace old bulky tool output with short placeholders, and summarize only when needed. Nexus starts at 85 percent of its budget and aims for about 60 percent. Summaries lose detail and small models sometimes contradict decisions made before a summary, which is why this program keeps the plan and notes outside the summary and does the cheap trimming first.

Approvals. Agents separate "ask before each tool" from "run freely" and keep a deny list for destructive commands. This program has the same two modes and a text-based deny list.


15. EXTENDING

Add a tool in three places inside agent.py: a schema in TOOLS, a branch in Agent.dispatch, and a method returning a string. write_file, read_file and edit_file are the pattern to copy.
Each new tool adds roughly 100 to 150 tokens of description to every request, so add only what you use. Ideas that would pay off: a find_in_files(text, folder) tool, so the model stops using findstr, and a run_python(path) tool with its own timeout.


16. CHANGES IN THIS VERSION

1. The program no longer starts in the Windows folder. If you start it there without --cwd, it moves to your home folder.
2. Leaked template tokens such as <channel|> are removed from replies and thinking.
3. An edit_file call that repeats an edit already applied now says "nothing to do, already applied". Before, it said "old text not found", and the model thought the first edit had failed.
4. An empty reply makes the program ask the model to continue (twice at most).
5. .js files inside an allowed folder no longer ask for confirmation in auto mode.
6. With thinking on, the reply limit is doubled, so thinking does not eat the room for the tool call.
7. The model is kept in Documents\MyAgent by default. No flag needed.
8. When read_file output is copied with its line numbers ("12| code") into edit_file, the numbers are removed.
9. A failed edit_file now says "nothing was changed" and shows the real lines of the file, so the model can copy them. After two failures it is told to rewrite the file with write_file.
10. write_file with the same content as the file now says "no change" and asks nothing.
11. If the model says "I will ..." but calls no tool while plan steps are open, the program tells it to call the tool (3 times at most per message). Empty replies are handled the same way.
12. Error lines now name the tool that failed.
13. Definition of done. The instructions (rule 10) now say an app must save its data, allow add, edit and delete, handle empty input and errors, and have no placeholders. After a bigger build (2 or more files, or 40 or more lines written), the program makes the model re-read its files and check them against that list before it may finish. Turn this off with "review_before_done": false. The instructions grew by about 80 tokens.
14. Screenshot tool, see section 7B. Written without a Windows PC to run it on, so test it first with: python agent.py shot
15. Status footer, see section 7C. Written without a Windows console to run it on. Tested with a terminal emulator in Python. If it looks wrong, type /footer line.
16. Screenshots now start off unless Ollama lists vision for the model, and switch off by themselves if Ollama rejects a picture (before, that error stopped the task).
17. Vision helper. When the main model cannot see, a small vision model (qwen3.5:0.8b) describes each screenshot in text, see section 7B. The screenshot tool has a new question argument. Tests: python -m unittest test_agent -v (a fake Ollama server, no models needed).
