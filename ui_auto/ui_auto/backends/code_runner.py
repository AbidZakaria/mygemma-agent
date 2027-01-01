"""
Default CodeRunner: runs code as a standalone Python subprocess - isolated
from this process (a crash, hang, or infinite loop in the executed code
can't take down the engine or the IDE), with stdout/stderr captured and
reported back through the script's log instead of popping open a separate
terminal window.

This is a genuinely dangerous primitive if you feed it untrusted clipboard
content - it runs whatever Python code sits between your markers, with no
sandboxing beyond ordinary process isolation. Only use 'execute ... with
start/end' on clipboard content you trust and have actually read.
"""
import subprocess
import sys


class SubprocessPythonRunner:
    def run(self, code: str, timeout: float = 60.0):
        try:
            result = subprocess.run(
                [sys.executable, "-c", code],
                capture_output=True, text=True, timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            return "", f"execution timed out after {timeout}s", -1
        return result.stdout, result.stderr, result.returncode
