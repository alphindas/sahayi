"""One real tool-call request to each model in the chain. Uses a little Groq quota, so it only
runs when asked. The quota is the same one DAS uses all day: run as little as possible
(pick one with -k):   set DAS_LIVE_TESTS=1   then   pytest tests/test_models_live.py -v -s"""

import json
import os
from datetime import datetime

import pytest
from groq import Groq

from backend import config
from backend.brain import router
from backend.brain.prompts import build_system_prompt, build_time_note
from backend.tools import when
from backend.tools.base import validate_args
from backend.tools.executor import Executor, ToolContext

pytestmark = pytest.mark.skipif(os.getenv("DAS_LIVE_TESTS") != "1", reason="set DAS_LIVE_TESTS=1")


@pytest.mark.parametrize("model", router.all_models())
def test_each_model_calls_a_tool(model):
    client = Groq(api_key=config.require_key("GROQ_API_KEY"))
    response = client.chat.completions.create(
        model=model,
        messages=[{"role": "system", "content": build_system_prompt("small")},
                  {"role": "system", "content": build_time_note("Open Notepad")},
                  {"role": "user", "content": "Open Notepad"}],
        tools=Executor().schemas("small"), tool_choice="auto", **router.model_params(model))
    calls = response.choices[0].message.tool_calls
    print(model, response.usage)
    assert calls and calls[0].function.name == "open_app"


def first_tools(text):
    """The tools the big model asks for first. Nothing is run."""
    client = Groq(api_key=config.require_key("GROQ_API_KEY"), max_retries=5)
    model = router.chain("big")[0]
    response = client.chat.completions.create(
        model=model,
        messages=[{"role": "system", "content": build_system_prompt("big")},
                  {"role": "system", "content": build_time_note(text)},
                  {"role": "user", "content": text}],
        tools=Executor().schemas("big"), tool_choice="auto", **router.model_params(model))
    return [c.function.name for c in response.choices[0].message.tool_calls or []]


@pytest.mark.parametrize("text", ["Mail Rahul that the report is ready",
                                  "Email Meera saying I will be late.",
                                  "Send an email to myself saying test it."])
def test_a_new_email_does_not_search_the_inbox_first(text):
    assert first_tools(text) == ["send_email"]


def test_a_reply_still_finds_the_mail_first():
    assert first_tools("Reply to Rahul's email saying okay") == ["list_emails"]


@pytest.mark.parametrize("route", ["small", "big"])
@pytest.mark.parametrize("text", ["What time is it?", "സമയം എത്രയായി?"])
def test_the_time_is_said_on_a_12_hour_clock(route, text):
    client = Groq(api_key=config.require_key("GROQ_API_KEY"), max_retries=5)
    model = router.chain(route)[0]
    response = client.chat.completions.create(
        model=model,
        messages=[{"role": "system", "content": build_system_prompt(route)},
                  {"role": "system", "content": build_time_note(text, now=datetime(2026, 12, 3, 14, 27))},
                  {"role": "user", "content": text}],
        **router.model_params(model))
    said = response.choices[0].message.content
    assert "2:27" in said and "14:27" not in said and "2026-12-03" not in said


# ---------------------------------------------------------------- Block 2 (16 requests: -k block2)
def ask_once(route, text, now, history=(), **extra):
    client = Groq(api_key=config.require_key("GROQ_API_KEY"), max_retries=5)
    model = router.chain(route)[0]
    return client.chat.completions.create(
        model=model,
        messages=[{"role": "system", "content": build_system_prompt(route)},
                  *history,
                  {"role": "system", "content": build_time_note(text, now=now)},
                  {"role": "user", "content": text}],
        tools=Executor().schemas(route), tool_choice="auto", **{**router.model_params(model), **extra})


@pytest.mark.parametrize("route", ["small", "big"])
def test_block2_prompt_tokens(route):
    usage = ask_once(route, "Hello", datetime(2026, 12, 3, 15, 0)).usage
    print(f"{route}: {usage.prompt_tokens} prompt tokens")


# (what is said at 3 PM on Thursday 3 December 2026, tool, when it is due, repeat)
BLOCK2_TIMES = [
    ("Remind me to call Amma tomorrow at 7 AM", "set_reminder", "2026-12-04T07:00", "once"),
    ("നാളെ രാവിലെ 7 മണിക്ക് അമ്മയെ വിളിക്കാൻ ഓർമ്മിപ്പിക്കണം", "set_reminder", "2026-12-04T07:00", "once"),
    ("Wake me up at 6 tomorrow morning", "set_alarm", "2026-12-04T06:00", "once"),
    ("Set a timer for 10 minutes", "set_timer", 600, None),
    ("പത്ത് മിനിറ്റ് ടൈമർ വെക്കൂ", "set_timer", 600, None),
    ("Remind me in 20 minutes to check the oven", "set_reminder", "2026-12-03T15:20", "once"),
    ("പത്ത് മിനിറ്റ് കഴിഞ്ഞ് വെള്ളം കുടിക്കാൻ ഓർമ്മിപ്പിക്കൂ", "set_reminder", "2026-12-03T15:10", "once"),
    ("Remind me every weekday at 9 AM to stand up", "set_reminder", "2026-12-04T09:00", "weekdays"),
    ("Every Monday at 8 PM remind me to take out the bins", "set_reminder", "2026-12-07T20:00", "weekly"),
    ("രാത്രി 9 മണിക്ക് അലാറം വെക്കൂ", "set_alarm", "2026-12-03T21:00", "once"),
]


@pytest.mark.parametrize("text,tool,due,repeat", BLOCK2_TIMES)
def test_block2_times(clock, text, tool, due, repeat):
    """The small model's arguments, checked by the same code DAS uses. Nothing is saved."""
    calls = ask_once("small", text, clock().replace(tzinfo=None)).choices[0].message.tool_calls
    assert calls and calls[0].function.name == tool, calls
    chosen = Executor().tools[tool]
    args = validate_args(chosen.parameters, json.loads(calls[0].function.arguments))
    if chosen.clarify is not None:                 # set_alarm: these requests need no question
        ctx = ToolContext()
        ctx.user_text = text
        args = chosen.clarify(args, ctx)
        assert args is not None, "DAS would have asked, or set nothing"
    args = chosen.prepare(args)
    if tool == "set_timer":
        assert args["total"] == due
    else:
        assert (args["due"][:16], args["repeat"]) == (due, repeat)


def alarm_arguments(text, now, history=()):
    """The small model must call set_alarm at once and ask nothing itself."""
    message = ask_once("small", text, now, history).choices[0].message
    calls = message.tool_calls
    assert calls and calls[0].function.name == "set_alarm", message.content
    assert "?" not in (message.content or ""), message.content
    print(text, "->", calls[0].function.arguments)
    return validate_args(Executor().tools["set_alarm"].parameters, json.loads(calls[0].function.arguments))


# what the history looks like after an alarm that was asked about (the question is not kept)
AFTER_AN_ALARM = ({"role": "user", "content": "Set an alarm for 7."},
                  {"role": "assistant", "content": "Alarm set for 7:00 PM."})


@pytest.mark.parametrize("text,clock_time,history", [
    ("Set an alarm for 7", "7:00", ()),
    ("ഏഴ് മണിക്ക് അലാറം വെക്കൂ", "7:00", ()),
    ("Set an alarm for 4.", "4:00", AFTER_AN_ALARM)])
def test_block2_alarm_without_am_pm_is_not_asked_by_the_model(clock, text, clock_time, history):
    """DAS asks "morning or evening?" itself, so the model must call set_alarm at once."""
    args = alarm_arguments(text, clock().replace(tzinfo=None), history)
    hour, _, minute = (args.get("time") or "").partition(":")
    assert int(hour) % 12 == int(clock_time.split(":")[0]) and (minute or "00")[:2] == "00", args
    assert args.get("ampm", "unknown") == "unknown", args       # not harmful (DAS asks anyway)


def test_block2_alarm_in_minutes_is_not_worked_out_by_the_model(clock):
    args = alarm_arguments("Set an alarm for 2 minutes from now, P.M.", clock().replace(tzinfo=None))
    assert args.get("in_minutes") == 2 and not args.get("time"), args
