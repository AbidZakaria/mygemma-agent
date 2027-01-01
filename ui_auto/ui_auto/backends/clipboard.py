"""
Default ClipboardReader/ClipboardWriter: pyperclip. Needs: pip install pyperclip.

One class implements both read() and write() - there's no reason to split
reading and writing the same system clipboard across two backend objects,
so the engine's single self.clipboard handles 'x = clipboard' and 'copy x
to clipboard' alike.
"""


class PyperclipReader:
    def read(self) -> str:
        import pyperclip
        return pyperclip.paste() or ""

    def write(self, text: str) -> None:
        import pyperclip
        pyperclip.copy(text)
