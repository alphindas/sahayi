"""What is sent to the model from one turn to the next (Groq's prompt cache needs an unchanged
beginning), and what is said around a tool. A fake Groq client: nothing is sent anywhere."""

import json
import threading
from types import SimpleNamespace

import pytest

from backend import config, main
from backend.brain import router
from backend.brain.agent import HISTORY_KEEP, HISTORY_MESSAGES, Agent, _prefix_id
from backend.tools.base import Tool
from backend.tools.executor import Executor, ToolContext


def chunk(content=None, calls=None):
    return SimpleNamespace(choices=[SimpleNamespace(
        delta=SimpleNamespace(content=content, reasoning=None, tool_calls=calls))])


def call_piece(name, arguments="{}"):
    return SimpleNamespace(index=0, id="c1", function=SimpleNamespace(name=name, arguments=arguments))


class Stream(list):
    def close(self):
        pass


def make_agent(reply):
    """reply(number of the request) -> chunks. agent.sent: every request, as sent."""
    agent = Agent.__new__(Agent)
    agent.history, agent.sent, agent.limits = [], [], router.Limits()

    def create(**kwargs):
        agent.sent.append(json.loads(json.dumps(kwargs)))
        return Stream(reply(len(agent.sent)))
    agent.groq = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    return agent


def turn(agent, text, executor):
    agent.add_user(text)
    said = list(agent.stream_sentences(threading.Event(), executor=executor, ctx=ToolContext()))
    agent.add_assistant(" ".join(said))
    return said


def as_bytes(value):
    return json.dumps(value, ensure_ascii=False).encode()


def note_position(request):
    """Where the date-and-time note is: everything before it should be reusable."""
    return len(request["messages"]) - 2


@pytest.mark.parametrize("text", ["Set an alarm for 7.", "Mail Rahul that I am late"])      # both routes
def test_consecutive_turns_send_a_byte_identical_prefix(monkeypatch, text):
    monkeypatch.setattr(config, "DEV", False)
    agent = make_agent(lambda n: [chunk("Okay.")])      # not "done": that would be a claim without a tool
    for _ in range(HISTORY_MESSAGES // 2):
        turn(agent, text, Executor())
    for before, after in zip(agent.sent, agent.sent[1:]):
        for key in ("model", "tools", "tool_choice", "reasoning_effort"):
            assert as_bytes(before[key]) == as_bytes(after[key])
        keep = note_position(before)
        assert as_bytes(before["messages"][:keep]) == as_bytes(after["messages"][:keep])
        assert keep >= 1                                              # at least the system prompt


def test_inside_a_tool_turn_the_second_request_only_adds_to_the_first():
    tool = Tool(name="echo", group="t", risk="read", icon="pc", func=lambda: "ok", description="",
                parameters={"type": "object", "properties": {}}, describe=lambda a: "Echo")
    agent = make_agent(lambda n: [chunk(calls=[call_piece("echo")])] if n == 1 else [chunk("Done.")])
    turn(agent, "Mail Rahul that I am late", Executor([tool]))
    first, second = agent.sent
    assert as_bytes(second["tools"]) == as_bytes(first["tools"])
    assert as_bytes(second["messages"][:len(first["messages"])]) == as_bytes(first["messages"])


def test_a_full_history_is_cut_in_one_go_not_one_message_per_turn():
    agent = make_agent(lambda n: [chunk("Okay.")])
    for number in range(20):
        turn(agent, f"question {number}", None)
    starts = [r["messages"][1]["content"] if r["messages"][1]["role"] == "user" else "(note)"
              for r in agent.sent]
    changes = sum(a != b for a, b in zip(starts[1:], starts[2:]))
    assert 1 <= changes <= 5                         # not on every turn (there are 18 steps)
    for request in agent.sent:
        history = [m for m in request["messages"][1:] if m["role"] != "system"]
        assert history[0]["role"] == "user" and len(history) <= HISTORY_MESSAGES + 1
    assert HISTORY_KEEP < HISTORY_MESSAGES


def test_each_request_logs_a_prefix_id_that_stays_the_same(monkeypatch, capsys):
    monkeypatch.setattr(config, "DEV", False)
    agent = make_agent(lambda n: [chunk("Okay.")])
    turn(agent, "hello", Executor())
    turn(agent, "hello again", Executor())
    ids = [line.split("prefix ")[1] for line in capsys.readouterr().out.splitlines() if "prefix " in line]
    assert len(ids) == 2 and ids[0] == ids[1]


def test_another_model_gets_another_prefix_id():
    messages = [{"role": "system", "content": "You are DAS."}]
    small = _prefix_id("openai/gpt-oss-20b", messages, None)
    assert small == _prefix_id("openai/gpt-oss-20b", messages, None)
    assert small != _prefix_id("openai/gpt-oss-120b", messages, None)


# ---------------------------------------------------------------- one confirmation, not two
def timer_tool(group):
    return Tool(name="set_timer", group=group, risk="local", icon="pc", func=lambda: "Timer set.",
                description="", parameters={"type": "object", "properties": {}}, describe=lambda a: "Timer")


def small_turn(group):
    agent = make_agent(lambda n: [chunk("Setting a timer for 1 minute. "), chunk(calls=[call_piece("set_timer")])]
                       if n == 1 else [chunk("Timer set for 1 minute.")])
    return turn(agent, "Set a timer for 1 minute.", Executor([timer_tool(group)])), agent


@pytest.mark.parametrize("group", ["reminders", "pc", "notes", "system"])
def test_words_before_a_quick_tool_are_not_said(group):
    said, agent = small_turn(group)
    assert said == ["Timer set for 1 minute."]
    assert agent.sent[1]["messages"][-2]["content"] is None        # the model is not told it said it


def test_words_before_a_slow_tool_are_still_said():
    assert small_turn("web")[0] == ["Setting a timer for 1 minute.", "Timer set for 1 minute."]


# ---------------------------------------------------------------- a clean stop
def test_stopping_while_das_is_still_starting_leaves_no_traceback(monkeypatch, capsys):
    def interrupted():
        raise KeyboardInterrupt
    monkeypatch.setattr(main, "main", interrupted)
    main.run()                                           # returns: exit code 0
    out = capsys.readouterr()
    assert "Stopped." in out.out and "Traceback" not in out.out + out.err
