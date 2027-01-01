"""
Default WindowManager: pygetwindow for listing/finding/closing/focusing real
OS windows by title, and pyautogui for the Windows-key press that 'open app'
rides on top of.

Needs: pip install pygetwindow (imported lazily per-method, so a script that
only ever does `click win`/`open app` and never uses close/focus/list apps
doesn't need it installed at all).
"""
import pyautogui


class WindowsWindowManager:
    def open_start_menu(self) -> None:
        pyautogui.press("win")

    def list_titles(self):
        import pygetwindow as gw
        return [t for t in gw.getAllTitles() if t.strip()]

    def _find(self, name_substring: str):
        import pygetwindow as gw
        needle = name_substring.lower()
        return [w for w in gw.getAllWindows() if needle in w.title.lower()]

    def is_open(self, name_substring: str) -> bool:
        return len(self._find(name_substring)) > 0

    def close(self, name_substring: str) -> int:
        matches = self._find(name_substring)
        for w in matches:
            w.close()
        return len(matches)

    def focus(self, name_substring: str) -> bool:
        matches = self._find(name_substring)
        if not matches:
            return False
        w = matches[0]
        try:
            if w.isMinimized:
                w.restore()
        except Exception:
            pass  # not every platform's pygetwindow backend exposes isMinimized
        w.activate()
        return True
