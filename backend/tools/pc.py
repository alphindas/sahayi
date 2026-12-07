"""Tools that control this PC: apps, sites, volume, screenshot, clipboard, files."""

import ctypes
import os
import time
import webbrowser
from datetime import datetime
from pathlib import Path

from backend import config
from backend.audio import system_volume
from backend.tools import find_file
from backend.tools.base import Tool, ToolError

# ---------- apps: a fixed allow-list ----------
# key -> (what to launch, names people use, including Malayalam). The model picks the key.
APPS = {
    "notepad": ("notepad.exe", "Notepad, നോട്ട്പാഡ്"),
    "calculator": ("calc.exe", "Calculator, കാൽക്കുലേറ്റർ"),
    "explorer": ("explorer.exe", "File Explorer, Files, ഫയൽ എക്സ്പ്ലോറർ"),
    "chrome": ("chrome.exe", "Chrome, browser, ക്രോം"),
    "vscode": ("vscode", "VS Code, Visual Studio Code, വി എസ് കോഡ്"),
    "settings": ("ms-settings:", "Settings, സെറ്റിംഗ്സ്"),
}
APP_LABELS = {"notepad": "Notepad", "calculator": "Calculator", "explorer": "File Explorer",
              "chrome": "Chrome", "vscode": "VS Code", "settings": "Settings"}


def _vscode_path():
    local = os.environ.get("LOCALAPPDATA", "")
    candidates = [Path(local) / "Programs" / "Microsoft VS Code" / "Code.exe",
                  Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Microsoft VS Code" / "Code.exe"]
    for path in candidates:
        if path.exists():
            return str(path)
    raise ToolError("VS Code was not found on this PC.")


def open_app(app):
    target = APPS[app][0]          # validate_args already made sure `app` is a key
    try:
        os.startfile(_vscode_path() if target == "vscode" else target)
    except OSError as e:
        raise ToolError(f"Could not open {APP_LABELS[app]}: {e}") from None
    return f"Opened {APP_LABELS[app]}."


# ---------- sites: a fixed allow-list, never a URL from the model ----------
SITES = {
    "google": "https://www.google.com",
    "youtube": "https://www.youtube.com",
    "facebook": "https://www.facebook.com",
    "instagram": "https://www.instagram.com",
    "gmail": "https://mail.google.com",
    "mail": "https://mail.google.com",
    "whatsapp": "https://web.whatsapp.com",
}


def launch_in_browser(url):
    """Open an address in the default browser. webbrowser.open returns False when the launch
    failed; then nothing opened, and we must not say it did. (If it returns True, Windows
    accepted the request. Whether the page then loads is up to the browser.)"""
    try:
        launched = webbrowser.open(url)
    except Exception:
        launched = False
    if not launched:
        raise ToolError("Could not start the browser. Nothing was opened.")


def open_site(site):
    launch_in_browser(SITES[site])    # the address comes only from the table above
    return f"Opened {site} in the browser."


# ---------- volume ----------
VK_VOLUME_MUTE, VK_VOLUME_DOWN, VK_VOLUME_UP = 0xAD, 0xAE, 0xAF
KEYEVENTF_KEYUP = 0x0002


def _press(vk, times):
    for _ in range(times):
        ctypes.windll.user32.keybd_event(vk, 0, 0, 0)
        ctypes.windll.user32.keybd_event(vk, 0, KEYEVENTF_KEYUP, 0)
        time.sleep(0.01)


def volume(action, steps=5, percent=None):
    """up / down: each step is about 2% of the volume. set: exactly `percent`."""
    if action == "set":
        if percent is None:
            raise ToolError("Give the percent to set, 0 to 100.")
        try:
            system_volume.put(percent, muted=False if percent > 0 else None)
        except Exception as e:
            raise ToolError(f"Could not set the volume ({type(e).__name__}).") from None
        return f"Volume set to {percent} percent."
    if action == "mute":
        _press(VK_VOLUME_MUTE, 1)
        return "Toggled mute."
    _press(VK_VOLUME_UP if action == "up" else VK_VOLUME_DOWN, steps)
    return f"Volume {action} by about {steps * 2} percent."


# ---------- screenshot ----------
def screenshot():
    from PIL import ImageGrab
    folder = Path.home() / "Pictures" / "DAS"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"screenshot-{datetime.now():%Y%m%d-%H%M%S}.png"
    ImageGrab.grab(all_screens=True).save(path)
    return f"Saved a screenshot to {path}."


# ---------- clipboard ----------
def read_clipboard():
    import pyperclip
    text = pyperclip.paste()
    return text if text else "(the clipboard is empty)"


def write_clipboard(text):
    import pyperclip
    pyperclip.copy(text)
    return "Copied to the clipboard."


# ---------- files and folders ----------
# Program and script files are never opened, whatever the folder.
BLOCKED_EXTENSIONS = {
    ".exe", ".bat", ".cmd", ".ps1", ".vbs", ".vbe", ".js", ".jse", ".wsf", ".msi", ".lnk",
    ".scr", ".py", ".pyw", ".hta", ".cpl", ".reg", ".jar", ".com", ".msc", ".appref-ms",
    # also refused (not on the original list): more things Windows will run or install
    ".url", ".pif", ".application", ".msp", ".dll", ".sys", ".gadget",
}
FOLDER_NAMES = {"documents", "downloads", "desktop", "pictures", "music", "videos"}


def allowed_roots():
    roots = []
    for folder in config.ALLOWED_FOLDERS:
        try:
            roots.append(Path(folder).resolve())
        except OSError:
            continue
    return roots


def check_path(raw):
    """Return the real path if DAS may open it, else raise ToolError.

    The REAL path is checked: ".." parts, symlinks and junctions are resolved first, so
    a path cannot escape the allowed folders. Shortcuts (.lnk) are refused outright."""
    raw = raw.strip().strip('"')
    if not raw:
        raise ToolError("No path given.")
    if raw.casefold() in FOLDER_NAMES:
        raw = str(Path.home() / raw)
    if ":" in raw[2:] or raw.startswith("\\\\"):
        raise ToolError("That kind of path is not allowed.")    # streams (file:name) and network paths
    path = Path(os.path.expandvars(raw)).expanduser()
    if not path.is_absolute():
        raise ToolError("Give a full path, or one of: Documents, Downloads, Desktop, Pictures, Music, Videos.")
    try:
        real = path.resolve(strict=True)
    except (OSError, RuntimeError):
        raise ToolError("That path does not exist.") from None
    if not any(real == root or root in real.parents for root in allowed_roots()):
        raise ToolError("That location is outside the folders Sahayi may open.")
    if real.is_file() and real.suffix.lower() in BLOCKED_EXTENSIONS:
        raise ToolError(f"Sahayi never opens {real.suffix} files (programs and scripts).")
    return real


def open_path(path):
    real = check_path(path)
    os.startfile(real)
    return f"Opened {real}."


# ---------- registration ----------
def _app_names():
    return "; ".join(f"{key} ({names})" for key, (_, names) in APPS.items())


TOOLS = [
    Tool(
        name="open_app", group="pc", risk="local", icon="pc", func=open_app,
        description="Open a desktop app. Allowed apps: " + _app_names() + ".",
        parameters={"type": "object", "properties": {
            "app": {"type": "string", "enum": list(APPS), "description": "which app"}},
            "required": ["app"]},
        describe=lambda a: f"Open {APP_LABELS[a['app']]}",
    ),
    Tool(
        name="open_site", group="pc", risk="local", icon="browser", func=open_site,
        description=("Open one of these websites in the default browser: google (ഗൂഗിൾ), youtube "
                     "(യൂട്യൂബ്), facebook (ഫേസ്ബുക്ക്), instagram (ഇൻസ്റ്റാഗ്രാം), gmail or mail (Gmail, "
                     "മെയിൽ), whatsapp (WhatsApp Web, വാട്സ്ആപ്പ്). Only these sites. This cannot open any other address."),
        parameters={"type": "object", "properties": {
            "site": {"type": "string", "enum": list(SITES), "description": "which site"}},
            "required": ["site"]},
        describe=lambda a: f"Open {a['site']} in the browser",
    ),
    Tool(
        name="volume", group="pc", risk="local", icon="pc", func=volume,
        description=("Change the speaker volume: up, down, toggle mute, or set an exact percent "
                     "(action 'set' with percent). steps: 1-10, each about 2 percent (default 5)."),
        parameters={"type": "object", "properties": {
            "action": {"type": "string", "enum": ["up", "down", "mute", "set"]},
            "steps": {"type": "integer", "minimum": 1, "maximum": 10},
            "percent": {"type": "integer", "minimum": 0, "maximum": 100}},
            "required": ["action"]},
        describe=lambda a: "Mute or unmute the sound" if a["action"] == "mute"
        else f"Set the volume to {a.get('percent')} percent" if a["action"] == "set"
        else f"Turn the volume {a['action']}",
    ),
    Tool(
        name="screenshot", group="pc", risk="local", icon="pc", func=screenshot,
        description="Take a screenshot of all screens and save it in Pictures/DAS. Returns the file path.",
        parameters={"type": "object", "properties": {}},
        describe=lambda a: "Take a screenshot",
    ),
    Tool(
        name="read_clipboard", group="pc", risk="read", icon="pc", func=read_clipboard,
        description="Read the text currently on the clipboard.",
        parameters={"type": "object", "properties": {}},
        describe=lambda a: "Read the clipboard",
        untrusted_output=True, source=lambda a: "clipboard",
    ),
    Tool(
        name="write_clipboard", group="pc", risk="local", icon="pc", func=write_clipboard,
        description="Put text on the clipboard, replacing what is there.",
        parameters={"type": "object", "properties": {
            "text": {"type": "string", "maxLength": 5000}}, "required": ["text"]},
        describe=lambda a: "Put this on the clipboard: " + (a["text"][:80] + ("..." if len(a["text"]) > 80 else "")),
    ),
    Tool(
        name="open_path", group="pc", risk="local", icon="pc", func=open_path,
        description=("Open a file or folder with its normal program. Only inside the user's folders. "
                     "path: a full path, or Documents, Downloads, Desktop, Pictures, Music, Videos. "
                     "Programs and scripts are refused."),
        parameters={"type": "object", "properties": {
            "path": {"type": "string", "maxLength": 500}}, "required": ["path"]},
        describe=lambda a: f"Open {a['path']}",
        # "open the second one": a file name from the last search becomes its full path
        prepare=lambda a: {"path": find_file.recall(a["path"]) or a["path"]},
    ),
]
