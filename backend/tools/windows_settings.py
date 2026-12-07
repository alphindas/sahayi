"""Windows settings: Wi-Fi, Bluetooth, brightness, dark mode, do not disturb, lock and sleep.

How each one is done (none needs administrator rights):
  Wi-Fi, Bluetooth   WinRT Windows.Devices.Radios
  brightness         WMI, through PowerShell with a whole number that was checked first
  dark mode          the registry, then a message so open apps repaint
  do not disturb     Windows 11 has NO public way: DAS only opens the Settings page
  lock, sleep        user32 / powrprof

Turning Wi-Fi or Bluetooth OFF, locking and sleeping always ask first. DAS thinks online, so
"wifi on" is also understood without the LLM (is_wifi_on_request) and is in the tray menu.
"""

import asyncio
import ctypes
import os
import re
import subprocess
import threading
import winreg
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

import psutil

from backend import proc
from backend import alert_text
from backend.storage import everyday_db
from backend.tools import when
from backend.tools.base import Tool, ToolError

BRIGHTNESS_STEP = 10
SLEEP_DELAY_SECONDS = 6          # time to say so before the PC stops
ALARM_WARNING_HOURS = 24
RADIO_NAMES = {"wifi": "Wi-Fi", "bluetooth": "Bluetooth"}
_THEME_KEY = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"

_WIFI_OFF_LINE = {
    "en-IN": "Wi-Fi is off. To turn it back on, say the wake word and then 'Wi-Fi on', or use the tray menu.",
    "ml-IN": "വൈഫൈ ഓഫ് ആക്കി. തിരികെ ഓൺ ആക്കാൻ വേക്ക് വേഡ് പറഞ്ഞിട്ട് 'വൈഫൈ ഓൺ' എന്ന് പറയൂ, അല്ലെങ്കിൽ ട്രേ മെനു ഉപയോഗിക്കൂ.",
}
WIFI_ON_LINE = {"en-IN": "Wi-Fi is on.", "ml-IN": "വൈഫൈ ഓൺ ആക്കി."}
WIFI_ON_FAILED = {"en-IN": "I couldn't turn Wi-Fi on.", "ml-IN": "വൈഫൈ ഓൺ ആക്കാൻ കഴിഞ്ഞില്ല."}


# ---------- radios ----------
def _winrt(job):
    """Run one WinRT coroutine on its own thread, away from the COM settings of other libraries."""
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(lambda: asyncio.run(job())).result(timeout=15)


async def _find_radio(name):
    from winrt.windows.devices.radios import Radio, RadioKind
    kind = RadioKind.WI_FI if name == "wifi" else RadioKind.BLUETOOTH
    for radio in await Radio.get_radios_async():
        if radio.kind == kind:
            return radio
    return None


def radio_is_on(name):
    from winrt.windows.devices.radios import RadioState

    async def job():
        radio = await _find_radio(name)
        return None if radio is None else radio.state == RadioState.ON

    on = _winrt(job)
    if on is None:
        raise ToolError(f"This PC has no {RADIO_NAMES[name]} radio.")
    return on


def set_radio(name, on):
    from winrt.windows.devices.radios import RadioAccessStatus, RadioState

    async def job():
        radio = await _find_radio(name)
        if radio is None:
            return None
        return await radio.set_state_async(RadioState.ON if on else RadioState.OFF)

    status = _winrt(job)
    if status is None:
        raise ToolError(f"This PC has no {RADIO_NAMES[name]} radio.")
    if status != RadioAccessStatus.ALLOWED:
        raise ToolError(f"Windows did not allow Sahayi to change {RADIO_NAMES[name]}.")


def cable_is_connected():
    """An Ethernet cable keeps DAS online without Wi-Fi. ("vEthernet" adapters are virtual.)"""
    return any(name.lower().startswith("ethernet") and card.isup and card.speed > 0
               for name, card in psutil.net_if_stats().items())


def _radio(name, action, ctx):
    label = RADIO_NAMES[name]
    if action == "status":
        return f"{label} is {'on' if radio_is_on(name) else 'off'}."
    if action not in ("on", "off"):
        raise ToolError(f"{label} can only be turned on or off.")
    set_radio(name, action == "on")
    if name == "wifi" and action == "off" and not cable_is_connected() and ctx is not None and ctx.speak:
        # The next request to the model would fail: DAS says the last word itself.
        ctx.speak(_WIFI_OFF_LINE["ml-IN" if ctx.lang == "ml-IN" else "en-IN"])
        ctx.end_reply = True
    return f"{label} is now {action}."


# "wifi on" must work with no internet, so no LLM: the whole request has to be one of these.
_WIFI_ON_ENGLISH = {"wifi on", "turn on wifi", "turn wifi on", "turn on the wifi", "turn the wifi on",
                    "switch on wifi", "switch wifi on", "switch on the wifi", "enable wifi",
                    "wifi on please", "turn on wifi please"}
_WIFI_ON_MALAYALAM = {"വൈഫൈ ഓൺ", "വൈഫൈ ഓൺ ആക്കൂ", "വൈഫൈ ഓൺ ആക്കുക", "വൈഫൈ ഓൺ ചെയ്യൂ", "വൈ ഫൈ ഓൺ"}


def is_wifi_on_request(text):
    plain = re.sub(r"wi[\s\-‑]?fi", "wifi", (text or "").lower())
    plain = " ".join(re.sub(r"[.,!?]", " ", plain).split())
    return plain in _WIFI_ON_ENGLISH or plain in _WIFI_ON_MALAYALAM


# ---------- brightness ----------
def _powershell(script):
    done = proc.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], timeout=20)
    done.stdout = done.stdout.decode(errors="replace")
    done.stderr = done.stderr.decode(errors="replace")
    return done


_NO_BRIGHTNESS = ("This screen's brightness cannot be changed from software (an external monitor, "
                  "for example).")


def get_brightness():
    result = _powershell("(Get-CimInstance -Namespace root/wmi -ClassName WmiMonitorBrightness)"
                         ".CurrentBrightness")
    first = result.stdout.split()
    if result.returncode != 0 or not first or not first[0].isdigit():
        raise ToolError(_NO_BRIGHTNESS)
    return int(first[0])


def put_brightness(percent):
    percent = max(0, min(100, int(percent)))          # only a whole number ever reaches the script
    result = _powershell(
        "Get-CimInstance -Namespace root/wmi -ClassName WmiMonitorBrightnessMethods | "
        f"Invoke-CimMethod -MethodName WmiSetBrightness -Arguments @{{Timeout=1; Brightness={percent}}}")
    if result.returncode != 0 or result.stderr.strip():
        raise ToolError(_NO_BRIGHTNESS)
    return percent


def _brightness(action, percent):
    if action == "status":
        return f"Brightness is {get_brightness()} percent."
    if action == "set":
        if percent is None:
            raise ToolError("Give the percent to set, 0 to 100.")
        return f"Brightness set to {put_brightness(percent)} percent."
    if action in ("up", "down"):
        step = BRIGHTNESS_STEP if action == "up" else -BRIGHTNESS_STEP
        return f"Brightness set to {put_brightness(get_brightness() + step)} percent."
    raise ToolError("For brightness use set, up, down or status.")


# ---------- dark mode ----------
def dark_mode_is_on():
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _THEME_KEY) as key:
        return winreg.QueryValueEx(key, "AppsUseLightTheme")[0] == 0


def put_dark_mode(on):
    light = 0 if on else 1
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _THEME_KEY, 0, winreg.KEY_SET_VALUE) as key:
        for name in ("AppsUseLightTheme", "SystemUsesLightTheme"):
            winreg.SetValueEx(key, name, 0, winreg.REG_DWORD, light)
    # WM_SETTINGCHANGE to every window, without waiting for hung ones.
    result = ctypes.c_size_t()
    ctypes.windll.user32.SendMessageTimeoutW(0xFFFF, 0x001A, 0, "ImmersiveColorSet", 0x0002, 200,
                                             ctypes.byref(result))


def _dark_mode(action):
    if action == "status":
        return f"Dark mode is {'on' if dark_mode_is_on() else 'off'}."
    if action not in ("on", "off"):
        raise ToolError("Dark mode can only be turned on or off.")
    try:
        put_dark_mode(action == "on")
    except OSError as e:
        raise ToolError(f"Could not change dark mode ({type(e).__name__}).") from None
    return f"Dark mode is now {action}."


# ---------- the two tools ----------
def windows_setting(setting, action, percent=None, ctx=None):
    try:
        if setting in RADIO_NAMES:
            return _radio(setting, action, ctx)
        if setting == "brightness":
            return _brightness(action, percent)
        if setting == "dark_mode":
            return _dark_mode(action)
    except (TimeoutError, subprocess.TimeoutExpired):
        raise ToolError("Windows did not answer in time.") from None
    os.startfile("ms-settings:notifications")
    return ("Windows 11 does not let an app switch Do Not Disturb, so nothing was changed. I opened "
            "the Notifications settings; it can be switched on there.")


def lock_pc():
    if not ctypes.windll.user32.LockWorkStation():
        raise ToolError("Windows could not lock the PC.")


def sleep_pc():
    ctypes.windll.powrprof.SetSuspendState(0, 0, 0)


def power(action):
    if action == "lock":
        lock_pc()
        return "The PC is locked."
    timer = threading.Timer(SLEEP_DELAY_SECONDS, sleep_pc)
    timer.daemon = True
    timer.start()
    return f"The PC goes to sleep in {SLEEP_DELAY_SECONDS} seconds."


# ---------- what the approval question says ----------
def next_alert_soon(now=None):
    """The first alarm, timer or reminder of the next day, or None."""
    now = now or datetime.now().astimezone()
    soon = [(when.from_iso(row["due_at"]), row) for row in everyday_db.alerts("pending")]
    soon = [pair for pair in soon if pair[0] <= now + timedelta(hours=ALARM_WARNING_HOURS)]
    return min(soon, key=lambda pair: pair[0])[1] if soon else None


def describe_setting(args):
    setting, action = args["setting"], args["action"]
    if setting == "wifi" and action == "off":
        if cable_is_connected():
            return "The network cable is connected, so I will keep working. Turn Wi-Fi off"
        return "I think online, so without Wi-Fi I can't understand most requests. Turn Wi-Fi off"
    if setting == "bluetooth" and action == "off":
        return "A Bluetooth headset or speaker would disconnect. Turn Bluetooth off"
    return f"Change {setting.replace('_', ' ')}: {action}"


def describe_power(args):
    if args["action"] == "lock":
        return "Lock the PC"
    try:
        alert = next_alert_soon()
    except Exception:
        alert = None
    if alert is None:
        return "Put the PC to sleep"
    return f"I can't ring while the PC sleeps, and you have: {alert_text.short_line(alert)}. Put the PC to sleep"


TOOLS = [
    Tool(
        name="windows_setting", group="windows", risk="local", icon="pc", func=windows_setting,
        wants_ctx=True,
        description=("Windows setting: wifi, bluetooth, dark_mode (on, off, status), brightness (set "
                     "with percent, up, down, status), do_not_disturb (opens Settings)."),
        parameters={"type": "object", "properties": {
            "setting": {"type": "string",
                        "enum": ["wifi", "bluetooth", "brightness", "dark_mode", "do_not_disturb"]},
            "action": {"type": "string", "enum": ["on", "off", "status", "set", "up", "down"]},
            "percent": {"type": "integer", "minimum": 0, "maximum": 100}},
            "required": ["setting", "action"]},
        describe=describe_setting,
        must_ask=lambda a: a["setting"] in RADIO_NAMES and a["action"] == "off",
    ),
    Tool(
        name="power", group="windows", risk="local", icon="pc", func=power,
        description="Lock the PC or put it to sleep.",
        parameters={"type": "object", "properties": {
            "action": {"type": "string", "enum": ["lock", "sleep"]}}, "required": ["action"]},
        describe=describe_power,
        must_ask=lambda a: True,
    ),
]
