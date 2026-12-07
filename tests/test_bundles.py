"""The two tool bundles must be byte-identical every time, or Groq's prompt cache misses.

The hashes are pinned on purpose: if you change a tool's name, description, parameters or
order, this test fails. That is fine; update the hash, knowing the next turn misses the cache.
"""

import hashlib
import json

import pytest

from backend import config
from backend.tools.executor import Executor

EVERYDAY = ["set_timer", "set_reminder", "set_alarm", "list_reminders", "cancel_reminder", "stopwatch",
            "add_note", "list_notes", "complete_todo", "delete_note", "weather", "close_app", "system_info"]

PINNED = {"small": "ab3bf0db2ec03455", "big": "a73732ff33ea70aa"}


def as_bytes(route):
    return json.dumps(Executor().schemas(route), ensure_ascii=False, separators=(",", ":")).encode()


@pytest.fixture(autouse=True)
def not_dev(monkeypatch):
    monkeypatch.setattr(config, "DEV", False)


@pytest.mark.parametrize("route", ["small", "big"])
def test_byte_identical_and_pinned(route):
    assert as_bytes(route) == as_bytes(route)
    assert hashlib.sha256(as_bytes(route)).hexdigest()[:16] == PINNED[route]


@pytest.mark.parametrize("route", ["small", "big"])
def test_everyday_tools_are_in_both_bundles(route):
    names = [s["function"]["name"] for s in Executor().schemas(route)]
    assert set(EVERYDAY) <= set(names) and len(names) == len(set(names))


def test_sizes_stay_near_the_estimate():
    # About 5 characters per token for these schemas (measured on the old bundles:
    # 3,198 chars = 633 tokens, 5,764 chars = 1,131). Real counts come from the live check.
    assert len(as_bytes("small").decode()) < 11600     # Block 3: remember, recall, forget, briefing
    assert len(as_bytes("big").decode()) < 16500     # Block 4: four job tools. Block 5: three Claude Code tools
