"""read_screen: the text of ONE window, the one in front, and only when you ask.

How: first the text Windows offers to screen readers (UI Automation: exact, no picture). If
that gives very little (a picture, a scanned PDF, a game), Windows' own offline OCR on a picture
of that window only. OCR is English only. Nothing is saved to disk.

Privacy: password managers, sign-in and password windows, and anything with a password box are
refused, and so is text that looks like a security code. The tool is private (never in the
console or log) and its result is untrusted (a web page cannot give DAS orders).
"""

import asyncio
import ctypes
import re
import time
from concurrent.futures import ThreadPoolExecutor
from ctypes import wintypes

from backend import config
from backend.safety.otp import looks_like_security_code
from backend.tools import system
from backend.tools.base import Tool, ToolError

ENOUGH_CHARS = 200           # less than this from UI Automation: try OCR
UIA_SECONDS = 4.0
UIA_MAX_CONTROLS = 3000

BLOCKED_PROGRAMS = {"keepass.exe", "keepassxc.exe", "bitwarden.exe", "1password.exe", "lastpass.exe",
                    "dashlane.exe", "credentialuibroker.exe", "consent.exe", "logonui.exe",
                    "lockapp.exe", "sechealthui.exe"}
BLOCKED_TITLE = re.compile(
    r"\b(?:password|passwords|passphrase|sign[ -]?in|log[ -]?in|signin|login|otp|one[ -]time|pin|"
    r"verification code|windows security|credentials?|keepass|bitwarden|1password|lastpass)\b",
    re.IGNORECASE)
REFUSED = "That window may hold passwords or sign-in details, so Sahayi does not read it."
SECURITY_CODE = "It looks like a security code, so I won't read it aloud."


class Window:
    def __init__(self, hwnd, title, program):
        self.hwnd, self.title, self.program = hwnd, title, program


# ---------- which window ----------
def is_das(window):
    return window.title.strip() == "Sahayi" and window.program in ("electron.exe", "das.exe")


def is_real(hwnd):
    """A window you can see: not minimised, not a hidden Store app, not a floating tool or the desktop."""
    user32 = ctypes.WinDLL("user32")
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    if user32.IsIconic(hwnd) or user32.GetWindowLongW(hwnd, -20) & 0x80:        # WS_EX_TOOLWINDOW
        return False
    name = ctypes.create_unicode_buffer(100)
    user32.GetClassNameW(hwnd, name, 100)
    if name.value in ("Progman", "WorkerW", "Shell_TrayWnd"):
        return False
    cloaked = ctypes.c_int()
    ctypes.windll.dwmapi.DwmGetWindowAttribute(wintypes.HWND(hwnd), 14, ctypes.byref(cloaked), 4)
    return not cloaked.value


def foreground():
    user32 = ctypes.WinDLL("user32")
    user32.GetForegroundWindow.restype = wintypes.HWND
    return user32.GetForegroundWindow()


def pick_window():
    """The window in front. After the hotkey that is DAS, so then the next one behind it."""
    windows = [Window(*row) for row in system.list_windows()]       # front to back
    real = [w for w in windows if not is_das(w) and is_real(w.hwnd)]
    front = foreground()
    chosen = next((w for w in real if w.hwnd == front), None) or (real[0] if real else None)
    if chosen is None:
        raise ToolError("There is no window to read.")
    return chosen


def check_allowed(window):
    if window.program in BLOCKED_PROGRAMS or BLOCKED_TITLE.search(window.title):
        raise ToolError(REFUSED)


# ---------- UI Automation ----------
def collect(controls, seconds=UIA_SECONDS, limit=None):
    """controls: (control) in screen order. Returns their text. A password box refuses the window."""
    limit = limit or config.TOOL_RESULT_CHARS
    deadline = time.monotonic() + seconds
    lines, size, seen = [], 0, set()
    for count, control in enumerate(controls):
        if count >= UIA_MAX_CONTROLS or size >= limit or time.monotonic() > deadline:
            break
        if control.IsPassword:
            raise ToolError(REFUSED)
        kind = control.ControlTypeName
        text = ""
        if kind in ("DocumentControl", "EditControl"):
            pattern = _text_pattern(control)
            if pattern is not None:
                text = pattern.DocumentRange.GetText(limit)
        if not text and kind in ("TextControl", "HyperlinkControl", "ListItemControl",
                                 "DataItemControl", "HeaderControl", "DocumentControl"):
            text = control.Name
        text = (text or "").strip()
        if text and text not in seen:
            seen.add(text)
            lines.append(text)
            size += len(text) + 1
    return "\n".join(lines)[:limit]


def _text_pattern(control):
    import uiautomation as auto
    try:
        return control.GetPattern(auto.PatternId.TextPattern)
    except Exception:
        return None


def uia_text(window):
    import uiautomation as auto
    with auto.UIAutomationInitializerInThread():
        root = auto.ControlFromHandle(window.hwnd)
        if root is None:
            return ""
        return collect(control for control, _ in auto.WalkControl(root, includeTop=True, maxDepth=30))


# ---------- OCR ----------
def window_picture(window):
    """A picture of that window only, also when another window covers part of it."""
    from PIL import ImageGrab
    return ImageGrab.grab(window=window.hwnd)


def ocr_picture(image):
    """Windows' built-in OCR. Local, free, offline."""
    from winrt.windows.graphics.imaging import BitmapPixelFormat, SoftwareBitmap
    from winrt.windows.media.ocr import OcrEngine
    from winrt.windows.storage.streams import DataWriter

    engine = OcrEngine.try_create_from_user_profile_languages()
    if engine is None:
        return ""
    image = image.convert("RGBA")
    longest = max(image.size)
    if longest > OcrEngine.max_image_dimension:
        scale = OcrEngine.max_image_dimension / longest
        image = image.resize((int(image.width * scale), int(image.height * scale)))

    async def job():
        writer = DataWriter()
        writer.write_bytes(image.tobytes("raw", "BGRA"))
        bitmap = SoftwareBitmap.create_copy_from_buffer(
            writer.detach_buffer(), BitmapPixelFormat.BGRA8, image.width, image.height)
        result = await engine.recognize_async(bitmap)
        return "\n".join(line.text for line in result.lines)

    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(lambda: asyncio.run(job())).result(timeout=20)


# ---------- the tool ----------
def read_screen(ctx=None):
    window = pick_window()
    check_allowed(window)
    try:
        text = uia_text(window)
    except ToolError:
        raise
    except Exception:
        text = ""                          # some programs offer nothing: look at the picture
    how = "text"
    if len(text) < ENOUGH_CHARS:
        try:
            seen = ocr_picture(window_picture(window))
        except Exception:
            seen = ""
        if len(seen) > len(text):
            text, how = seen, "picture (OCR, English only)"
    if not text.strip():
        raise ToolError("I couldn't read any text in that window.")
    if looks_like_security_code(window.title, text):
        raise ToolError(SECURITY_CODE)
    app = window.program.removesuffix(".exe").title() or "Window"
    if ctx is not None:                    # so you see exactly what was read
        ctx.send({"type": "tool_call", "name": f"Read: {app} — {window.title[:60]}", "ms": 0})
    return f"Window: {app} — {window.title}\nRead from the {how}:\n{text[:config.TOOL_RESULT_CHARS]}"


TOOLS = [
    Tool(
        name="read_screen", group="screen", risk="read", icon="pc", func=read_screen, wants_ctx=True,
        description=("Read the text of the window in front, when the user asks about 'this', the page "
                     "or the screen."),
        parameters={"type": "object", "properties": {}},
        describe=lambda a: "Read the window in front",
        untrusted_output=True, private=True, source=lambda a: "screen",
    ),
]
