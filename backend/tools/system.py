"""Battery and system figures, and closing an app.

close_app is POLITE ONLY: it sends the window the same message as its X button (WM_CLOSE),
so an app with unsaved work can ask you first. There is no force-kill here, on purpose.
"""

import ctypes
import time
from ctypes import wintypes

import psutil

from backend.tools import when
from backend.tools.base import Tool, ToolError
from backend.tools.pc import APP_LABELS, APPS

WM_CLOSE = 0x0010
CLOSE_WAIT_SECONDS = 2.0
MAX_BATTERY_SECONDS = 48 * 3600     # anything longer means Windows does not know

# How each allowed app's windows are recognised: by the program that owns them...
_PROCESS = {"notepad": "notepad.exe", "chrome": "chrome.exe", "vscode": "code.exe"}
# ...except Store apps, whose window belongs to a shared Windows program: by the title.
_STORE_TITLE = {"calculator": "calculator", "settings": "settings"}
_STORE_HOST = "applicationframehost.exe"


# ---------- information ----------
def system_info(what="all"):
    battery = psutil.sensors_battery()
    if battery is None:
        power = "This PC reports no battery."
    else:
        power = (f"Battery {round(battery.percent)} percent, "
                 + ("plugged in" if battery.power_plugged else "on battery"))
        # "Unknown" arrives as a negative number, or on some PCs as 4294967295.
        if not battery.power_plugged and 0 < battery.secsleft < MAX_BATTERY_SECONDS:
            power += f", about {when.spoken_duration(battery.secsleft // 60 * 60)} left"
        power += "."
    if what == "battery":
        return power
    memory = psutil.virtual_memory()
    disk = psutil.disk_usage("C:\\")
    uptime = time.time() - psutil.boot_time()
    return (f"{power} CPU {round(psutil.cpu_percent(interval=0.3))} percent. Memory "
            f"{round(memory.percent)} percent used of {memory.total / 2**30:.0f} GB. Drive C: "
            f"{disk.free / 2**30:.0f} GB free of {disk.total / 2**30:.0f} GB. Running for "
            f"{when.spoken_duration(uptime // 60 * 60)}.")


# ---------- windows ----------
def _user32():
    user32 = ctypes.WinDLL("user32")       # our own copy, so these argument types stay local
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    return user32


def list_windows():
    """Visible top-level windows with a title: [(handle, title, program name in lower case)]."""
    user32 = _user32()
    found = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(hwnd, _):
        if user32.IsWindowVisible(hwnd):
            title = ctypes.create_unicode_buffer(256)
            user32.GetWindowTextW(hwnd, title, 256)
            if title.value:
                pid = wintypes.DWORD()
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                try:
                    program = psutil.Process(pid.value).name().lower()
                except (psutil.Error, ValueError):
                    program = ""
                found.append((hwnd, title.value, program))
        return True

    user32.EnumWindows(each, 0)
    return found


def ask_to_close(hwnd):
    _user32().PostMessageW(hwnd, WM_CLOSE, 0, 0)


def app_windows(app):
    if app in _STORE_TITLE:
        return [hwnd for hwnd, title, program in list_windows()
                if program == _STORE_HOST and title.casefold() == _STORE_TITLE[app]]
    return [hwnd for hwnd, _, program in list_windows() if program == _PROCESS[app]]


def close_app(app):
    label = APP_LABELS[app]
    if app == "explorer":
        raise ToolError("Sahayi does not close File Explorer, because that would take the taskbar with it.")
    windows = app_windows(app)
    if not windows:
        return f"{label} has no open window."
    for hwnd in windows:
        ask_to_close(hwnd)
    deadline = time.monotonic() + CLOSE_WAIT_SECONDS
    while app_windows(app):
        if time.monotonic() > deadline:
            return (f"I asked {label} to close, but a window is still open. It may be asking whether "
                    "to save your work. Nothing was forced.")
        time.sleep(0.2)
    return f"Closed {label}."


TOOLS = [
    Tool(
        name="close_app", group="system", risk="local", icon="pc", func=close_app,
        description="Close a desktop app politely (it can ask to save first). Same apps as open_app.",
        parameters={"type": "object", "properties": {
            "app": {"type": "string", "enum": list(APPS)}}, "required": ["app"]},
        describe=lambda a: f"Close {APP_LABELS[a['app']]}",
    ),
    Tool(
        name="system_info", group="system", risk="read", icon="pc", func=system_info,
        description="Battery level and charging (what 'battery'), or also CPU, memory, disk and uptime.",
        parameters={"type": "object", "properties": {
            "what": {"type": "string", "enum": ["battery", "all"]}}},
        describe=lambda a: "Check the PC",
    ),
]
