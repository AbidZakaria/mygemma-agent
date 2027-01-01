"""Thin ctypes layer over the Win32 calls Updraft needs: windows, focus, keys, mouse.

Everything here is plain user32/dwmapi, so there is no extra dependency and
no hidden delay (pyautogui adds a 0.1 s pause per call unless turned off).
"""
import ctypes
import ctypes.wintypes as wt
import time

user32 = ctypes.WinDLL("user32", use_last_error=True)
dwmapi = ctypes.WinDLL("dwmapi")
kernel32 = ctypes.WinDLL("kernel32")

try:  # physical pixels everywhere, so UIA rectangles and clicks agree
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    try:
        user32.SetProcessDPIAware()
    except Exception:
        pass

ULONG_PTR = ctypes.c_size_t


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wt.LONG), ("dy", wt.LONG), ("mouseData", wt.DWORD),
                ("dwFlags", wt.DWORD), ("time", wt.DWORD), ("dwExtraInfo", ULONG_PTR)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wt.WORD), ("wScan", wt.WORD), ("dwFlags", wt.DWORD),
                ("time", wt.DWORD), ("dwExtraInfo", ULONG_PTR)]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", wt.DWORD), ("wParamL", wt.WORD), ("wParamH", wt.WORD)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wt.DWORD), ("u", _INPUTUNION)]


INPUT_MOUSE, INPUT_KEYBOARD = 0, 1
KEYEVENTF_EXTENDEDKEY, KEYEVENTF_KEYUP, KEYEVENTF_UNICODE = 0x1, 0x2, 0x4
MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP = 0x2, 0x4
MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP = 0x8, 0x10
MOUSEEVENTF_WHEEL = 0x800

user32.SendInput.argtypes = [wt.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
user32.GetWindowTextLengthW.argtypes = [wt.HWND]
user32.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
user32.GetClassNameW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
user32.GetWindowLongPtrW.argtypes = [wt.HWND, ctypes.c_int]
user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
user32.SetWindowLongPtrW.argtypes = [wt.HWND, ctypes.c_int, ctypes.c_ssize_t]
user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
user32.GetForegroundWindow.restype = wt.HWND
user32.GetAncestor.argtypes = [wt.HWND, wt.UINT]
user32.GetAncestor.restype = wt.HWND
user32.GetParent.restype = wt.HWND
user32.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
dwmapi.DwmGetWindowAttribute.argtypes = [wt.HWND, wt.DWORD, ctypes.c_void_p, wt.DWORD]

VK = {
    "backspace": 0x08, "tab": 0x09, "enter": 0x0D, "return": 0x0D, "shift": 0x10, "ctrl": 0x11,
    "control": 0x11, "alt": 0x12, "pause": 0x13, "capslock": 0x14, "esc": 0x1B, "escape": 0x1B,
    "space": 0x20, "pageup": 0x21, "pgup": 0x21, "pagedown": 0x22, "pgdn": 0x22, "end": 0x23,
    "home": 0x24, "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28, "printscreen": 0x2C,
    "prtsc": 0x2C, "insert": 0x2D, "ins": 0x2D, "delete": 0x2E, "del": 0x2E, "win": 0x5B,
    "windows": 0x5B, "apps": 0x5D, "menu": 0x5D, "numlock": 0x90, "scrolllock": 0x91,
    "volumemute": 0xAD, "mute": 0xAD, "volumedown": 0xAE, "volumeup": 0xAF, "nexttrack": 0xB0,
    "prevtrack": 0xB1, "stop": 0xB2, "playpause": 0xB3, "play": 0xB3,
    ";": 0xBA, "=": 0xBB, ",": 0xBC, "-": 0xBD, ".": 0xBE, "/": 0xBF, "`": 0xC0,
    "[": 0xDB, "\\": 0xDC, "]": 0xDD, "'": 0xDE, "plus": 0xBB, "minus": 0xBD,
}
for _i in range(1, 25):
    VK["f%d" % _i] = 0x6F + _i
for _c in "abcdefghijklmnopqrstuvwxyz0123456789":
    VK[_c] = ord(_c.upper())
EXTENDED = {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E, 0x5B, 0x5D,
            0xAD, 0xAE, 0xAF, 0xB0, 0xB1, 0xB2, 0xB3, 0x2C}


def _send(inputs):
    arr = (INPUT * len(inputs))(*inputs)
    return user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT))


def _key(vk, up=False):
    flags = (KEYEVENTF_KEYUP if up else 0) | (KEYEVENTF_EXTENDEDKEY if vk in EXTENDED else 0)
    return INPUT(INPUT_KEYBOARD, _INPUTUNION(ki=KEYBDINPUT(vk, 0, flags, 0, 0)))


def parse_combo(combo):
    """'ctrl+shift+t' -> [0x11, 0x10, 0x54]. Raises ValueError on an unknown key."""
    parts = [p.strip().lower() for p in combo.replace(" ", "").split("+") if p.strip()]
    if not parts:
        raise ValueError("empty key")
    out = []
    for p in parts:
        if p not in VK:
            raise ValueError("unknown key %r" % p)
        out.append(VK[p])
    return out


def press(combo):
    """Hold the keys of a combo together, then release them in reverse order."""
    vks = parse_combo(combo)
    _send([_key(v) for v in vks] + [_key(v, True) for v in reversed(vks)])


def type_text(text, chunk=40, gap=0.01):
    """Type any Unicode text (French, Arabic, emoji) with KEYEVENTF_UNICODE.
    Newlines become Enter and tabs become Tab. Sent in chunks, because some
    apps drop input when thousands of events arrive in one go."""
    events = []
    for ch in text.replace("\r\n", "\n"):
        if ch == "\n":
            events += [_key(0x0D), _key(0x0D, True)]
            continue
        if ch == "\t":
            events += [_key(0x09), _key(0x09, True)]
            continue
        data = ch.encode("utf-16-le")
        for i in range(0, len(data), 2):
            code = int.from_bytes(data[i:i + 2], "little")
            events.append(INPUT(INPUT_KEYBOARD, _INPUTUNION(ki=KEYBDINPUT(0, code, KEYEVENTF_UNICODE, 0, 0))))
            events.append(INPUT(INPUT_KEYBOARD, _INPUTUNION(ki=KEYBDINPUT(0, code, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP, 0, 0))))
    for i in range(0, len(events), chunk * 2):
        _send(events[i:i + chunk * 2])
        time.sleep(gap)


def cursor_pos():
    p = wt.POINT()
    user32.GetCursorPos(ctypes.byref(p))
    return p.x, p.y


def click(x, y, button="left", double=False):
    user32.SetCursorPos(int(x), int(y))
    time.sleep(0.03)
    down, up = ((MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP) if button == "right"
                else (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP))
    ev = [INPUT(INPUT_MOUSE, _INPUTUNION(mi=MOUSEINPUT(0, 0, 0, down, 0, 0))),
          INPUT(INPUT_MOUSE, _INPUTUNION(mi=MOUSEINPUT(0, 0, 0, up, 0, 0)))]
    _send(ev * (2 if double else 1))


def wheel(x, y, notches):
    """Positive notches scroll up, negative scroll down."""
    user32.SetCursorPos(int(x), int(y))
    time.sleep(0.02)
    _send([INPUT(INPUT_MOUSE, _INPUTUNION(mi=MOUSEINPUT(0, 0, ctypes.c_uint32(120 * notches).value,
                                                          MOUSEEVENTF_WHEEL, 0, 0)))])


# ---------------------------------------------------------------- windows
def foreground():
    return user32.GetForegroundWindow() or 0


def title(hwnd):
    n = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value


def class_name(hwnd):
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buf, 256)
    return buf.value


def pid_of(hwnd):
    pid = wt.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def process_name(pid):
    h = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(512)
        size = wt.DWORD(512)
        if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return buf.value.rsplit("\\", 1)[-1]
        return ""
    finally:
        kernel32.CloseHandle(h)


def rect(hwnd):
    r = wt.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(r))
    return r.left, r.top, r.right, r.bottom


def is_cloaked(hwnd):
    val = ctypes.c_int(0)
    dwmapi.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(val), ctypes.sizeof(val))
    return val.value != 0


def top_level(hwnd):
    return user32.GetAncestor(hwnd, 2) or hwnd  # GA_ROOT


SHELL_CLASSES = {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"}


def app_windows(skip_pid=None):
    """Visible, titled, uncloaked top-level windows, front to back."""
    out = []

    @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def each(hwnd, _):
        if not user32.IsWindowVisible(hwnd) or is_cloaked(hwnd):
            return True
        if user32.GetWindowLongPtrW(hwnd, -20) & 0x80:  # WS_EX_TOOLWINDOW
            return True
        t = title(hwnd)
        if not t or class_name(hwnd) in SHELL_CLASSES:
            return True
        if skip_pid and pid_of(hwnd) == skip_pid:
            return True
        out.append(hwnd)
        return True

    user32.EnumWindows(each, 0)
    return out


def popups(pid, main=None, limit=3):
    """Open menus, dropdowns and context menus: popup windows of the same process
    (plus any standard Win32 menu, class #32768), front to back."""
    out = []

    @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def each(hwnd, _):
        if len(out) >= limit or hwnd == main or not user32.IsWindowVisible(hwnd) or is_cloaked(hwnd):
            return True
        cls = class_name(hwnd)
        if cls in ("SysShadow", "tooltips_class32", "IME", "MSCTFIME UI"):
            return True
        style = user32.GetWindowLongPtrW(hwnd, -16) & 0xFFFFFFFF
        if cls == "#32768" or (pid_of(hwnd) == pid and style & 0x80000000 and not title(hwnd)):
            l, t, r, b = rect(hwnd)
            if r - l > 20 and b - t > 20:
                out.append(hwnd)
        return True

    user32.EnumWindows(each, 0)
    return out


def focus(hwnd):
    """Bring a window to the front. Windows refuses SetForegroundWindow from a
    background process unless it received the last input, so tap Alt first,
    which is the usual workaround."""
    if not hwnd:
        return False
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    if foreground() == hwnd:
        return True
    _send([_key(0x12), _key(0x12, True)])
    user32.SetForegroundWindow(hwnd)
    for _ in range(20):
        if foreground() == hwnd:
            return True
        time.sleep(0.02)
    return foreground() == hwnd


def close(hwnd):
    user32.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE


def show(hwnd, cmd):
    """cmd: 'min', 'max', 'restore'."""
    user32.ShowWindow(hwnd, {"min": 6, "max": 3, "restore": 9}[cmd])


def set_exstyle(hwnd, add=0, remove=0):
    style = user32.GetWindowLongPtrW(hwnd, -20)
    user32.SetWindowLongPtrW(hwnd, -20, (style | add) & ~remove)


def hide_from_capture(hwnd):
    """Leave this window out of screenshots (Windows 10 2004 and later)."""
    try:
        user32.SetWindowDisplayAffinity(hwnd, 0x11)
    except Exception:
        pass
