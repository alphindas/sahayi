"""read_screen, with fake windows and fake text. No real window is read."""

import json

import pytest

from backend.tools import screen
from backend.tools.base import ToolError
from backend.tools.executor import Executor, ToolContext


class Control:
    def __init__(self, name, kind="TextControl", password=False):
        self.Name, self.ControlTypeName, self.IsPassword = name, kind, password


LONG = "The monsoon reached Kerala early this year. " * 8


@pytest.fixture
def desk(monkeypatch):
    """windows: [(handle, title, program)] front to back; front: the foreground handle."""
    state = {"windows": [(1, "Monsoon news - Google Chrome", "chrome.exe")], "front": 1,
             "uia": LONG, "ocr": "", "read": []}
    monkeypatch.setattr(screen.system, "list_windows", lambda: state["windows"])
    monkeypatch.setattr(screen, "is_real", lambda hwnd: hwnd < 100)
    monkeypatch.setattr(screen, "foreground", lambda: state["front"])
    monkeypatch.setattr(screen, "uia_text", lambda w: state["read"].append(w.hwnd) or state["uia"])
    monkeypatch.setattr(screen, "window_picture", lambda w: "picture")
    monkeypatch.setattr(screen, "ocr_picture", lambda image: state["ocr"])
    return state


def read():
    ctx = ToolContext()
    sent = []
    ctx.send = sent.append
    return Executor().run_call("read_screen", "{}", ctx), ctx, sent


def test_reads_the_window_in_front_and_says_which(desk):
    out, ctx, sent = read()
    assert "monsoon reached Kerala" in out and "Read from the text" in out
    assert {"type": "tool_call", "name": "Read: Chrome — Monsoon news - Google Chrome", "ms": 0} in sent
    assert ctx.private and ctx.untrusted and "<<<DATA" in out


def test_after_the_hotkey_the_window_behind_das_is_read(desk):
    desk["windows"] = [(1, "Sahayi", "electron.exe"), (200, "tooltip", "x.exe"), (2, "Notes - Notepad", "notepad.exe"),
                       (3, "Other", "other.exe")]
    desk["front"] = 1
    read()
    assert desk["read"] == [2]


def test_the_foreground_window_wins_over_the_z_order(desk):
    desk["windows"] = [(5, "Always on top", "clock.exe"), (6, "Mine", "notepad.exe")]
    desk["front"] = 6
    read()
    assert desk["read"] == [6]


def test_no_window(desk):
    desk["windows"] = [(1, "Sahayi", "electron.exe")]
    assert read()[0].startswith("Error")


@pytest.mark.parametrize("title, program", [
    ("My vault", "keepassxc.exe"), ("Bitwarden", "bitwarden.exe"), ("Windows Security", "credentialuibroker.exe"),
    ("Sign in - Google Accounts", "chrome.exe"), ("Reset password | Bank", "msedge.exe"),
    ("Enter OTP", "chrome.exe"), ("Log in to Facebook", "chrome.exe"), ("Enter your PIN", "chrome.exe"),
])
def test_password_and_sign_in_windows_are_never_read(desk, title, program):
    desk["windows"] = [(1, title, program), (2, "Harmless", "notepad.exe")]
    out, _, _ = read()
    assert screen.REFUSED in out and desk["read"] == []         # and it does not move on to the next


def test_ordinary_titles_are_not_blocked():
    for title in ("Pinterest", "Optimise your day", "Spin class", "Logbook - Excel"):
        screen.check_allowed(screen.Window(1, title, "chrome.exe"))


def test_a_password_box_refuses_the_whole_window():
    with pytest.raises(ToolError, match="sign-in"):
        screen.collect([Control("Email"), Control("hunter2", "EditControl", password=True)])


def test_text_is_collected_once_and_cut(monkeypatch):
    monkeypatch.setattr(screen, "_text_pattern", lambda control: None)
    controls = [Control("Title"), Control("Title"), Control("OK", "ButtonControl"), Control("Body", "DocumentControl")]
    assert screen.collect(controls) == "Title\nBody"
    assert len(screen.collect([Control("a" * 50), Control("b" * 50)], limit=60)) == 60


def test_little_text_falls_back_to_ocr(desk):
    desk["uia"], desk["ocr"] = "Menu", "Invoice 1234 total 500 rupees"
    out, _, _ = read()
    assert "Invoice 1234" in out and "OCR, English only" in out


def test_ocr_is_not_used_when_there_is_enough_text(desk, monkeypatch):
    monkeypatch.setattr(screen, "window_picture", lambda w: pytest.fail("no picture needed"))
    read()


def test_nothing_readable(desk):
    desk["uia"] = ""
    assert "couldn't read any text" in read()[0]


def test_a_security_code_on_screen_is_not_read(desk):
    desk["uia"] = "Your verification code is 482913. Do not share it with anyone. " * 4
    out, _, _ = read()
    assert screen.SECURITY_CODE in out and "482913" not in out


def test_a_broken_ui_automation_still_tries_ocr(desk, monkeypatch):
    def broken(window):
        raise OSError("COM")

    monkeypatch.setattr(screen, "uia_text", broken)
    desk["ocr"] = "Seen in the picture"
    assert "Seen in the picture" in read()[0]


def test_nothing_of_the_screen_is_printed(desk, capsys):
    read()
    assert "monsoon" not in capsys.readouterr().out


def test_after_reading_the_screen_other_actions_ask(desk, windows):
    _, ctx, _ = read()
    asked = []
    ctx.ask_approval = lambda q, d=None: asked.append(q) or False
    Executor().run_call("open_site", json.dumps({"site": "google"}), ctx)
    assert len(asked) == 1
