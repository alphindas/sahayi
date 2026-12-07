"""Model routing, escalation, fallback on rate limits, tokens, and cache-friendly requests."""

import json
import threading
from datetime import datetime
from types import SimpleNamespace

import groq
import httpx
import pytest

from backend import config
from backend.brain import agent as agent_module
from backend.brain import router
from backend.brain.agent import Agent
from backend.errors import BUSY_TEXT, RATE_LIMIT_TEXT
from backend.tools.base import Tool
from backend.tools.executor import Executor, ToolContext

SMALL, BIG, QWEN = config.MODEL_SMALL, config.MODEL_BIG, config.MODEL_FALLBACK


# ---------------------------------------------------------------- the route
@pytest.mark.parametrize("text", [
    "Hello, how are you?", "Open Notepad", "Turn the volume up", "Take a screenshot", "Open YouTube",
    "What's on my clipboard?", "ക്രോം തുറക്കൂ", "ഒരു തമാശ പറയൂ", "ശബ്ദം കുറയ്ക്കൂ"])
def test_simple_requests_go_to_the_small_model(text):
    assert router.pick_route(text)[0] == "small"


@pytest.mark.parametrize("text", [
    "Do I have any new emails?", "Check my mail", "What is on my calendar today?",
    "Am I free on Friday afternoon?", "Send a WhatsApp message to Rahul saying I'm late",
    "Search the news and then copy it to the clipboard", "Find AI jobs in Kochi",
    "എനിക്ക് പുതിയ ഇമെയിൽ വല്ലതും ഉണ്ടോ?", "നാളത്തെ എന്റെ ഷെഡ്യൂൾ എന്താണ്?",
    "രാഹുലിന് വാട്സ്ആപ്പിൽ ഒരു മെസ്സേജ് അയക്കൂ", "word " * 30])
def test_mail_calendar_messages_and_multi_step_go_to_the_big_model(text):
    assert router.pick_route(text)[0] == "big"


def test_chains_and_parameters():
    assert router.chain("small") == [SMALL, BIG, QWEN]          # Qwen last: weak Malayalam
    assert router.chain("big") == [BIG, SMALL, QWEN]
    assert router.model_params(SMALL)["reasoning_effort"] == "low"
    assert "reasoning_effort" not in router.model_params(QWEN)
    assert router.model_params(QWEN)["reasoning_format"] == "hidden"


# ---------------------------------------------------------------- bundles and the cache
def test_the_two_tool_bundles_are_fixed_and_the_basic_one_has_no_mail():
    executor = Executor()
    basic = json.dumps(executor.schemas("small"))
    assert basic == json.dumps(Executor().schemas("small"))            # byte-identical
    assert json.dumps(executor.schemas("big")) == json.dumps(Executor().schemas("big"))
    names = [s["function"]["name"] for s in executor.schemas("small")]
    assert "open_app" in names and names[-1] == "ask_bigger_model"
    assert not {"send_email", "list_events", "whatsapp_draft"} & set(names)
    full = [s["function"]["name"] for s in executor.schemas("big")]
    assert "send_email" in full and "ask_bigger_model" not in full


def test_everything_before_the_history_is_identical_at_different_times(monkeypatch):
    agent = Agent.__new__(Agent)
    agent.history = [{"role": "user", "content": "hi"}]
    notes = iter(["note one", "note two"])
    monkeypatch.setattr(agent_module, "build_time_note", lambda text, memories=(): next(notes))
    first, second = agent._messages("small"), agent._messages("small")
    assert first[0] == second[0] and first[1] != second[1]
    assert first[1]["content"] == "note one" and first[-1] == {"role": "user", "content": "hi"}


def test_history_is_trimmed():
    agent = Agent.__new__(Agent)
    agent.history = []
    for i in range(20):
        agent.add_user(f"q{i}")
        agent.add_assistant("x" * 1000)
    agent.add_user("last")
    messages = agent._messages("big")
    said = [m for m in messages if m["role"] != "system"]
    # a full history is cut to HISTORY_KEEP in one go, then it starts with a user message
    assert len(said) == agent_module.HISTORY_KEEP - 1 and said[0]["role"] == "user"
    old = [m for m in said if m["role"] == "assistant"]
    assert len(old[0]["content"]) == agent_module.OLD_REPLY_CHARS + 1
    assert len(old[-1]["content"]) == 1000                      # the newest reply is whole
    assert len(agent.history[1]["content"]) == 1000             # the stored history is not changed


# ---------------------------------------------------------------- a fake Groq
def chunk(content=None, calls=None, usage=None):
    delta = SimpleNamespace(content=content, reasoning=None, tool_calls=calls)
    return SimpleNamespace(choices=[SimpleNamespace(delta=delta)], x_groq=None, usage=usage)


def call(name, arguments="{}", index=0):
    return SimpleNamespace(index=index, id=f"c{index}", function=SimpleNamespace(name=name, arguments=arguments))


def usage_chunk(prompt, cached, completion):
    usage = SimpleNamespace(prompt_tokens=prompt, completion_tokens=completion,
                            prompt_tokens_details=SimpleNamespace(cached_tokens=cached))
    return SimpleNamespace(choices=[], x_groq=SimpleNamespace(usage=usage), usage=None)


class Stream(list):
    def close(self):
        pass


def api_error(status, message="x", retry_after=None):
    headers = {"retry-after": str(retry_after)} if retry_after is not None else {}
    response = httpx.Response(status, headers=headers, request=httpx.Request("POST", "http://x"))
    cls = {429: groq.RateLimitError, 400: groq.BadRequestError}.get(status, groq.APIStatusError)
    return cls(message, response=response, body=None)


def daily(retry_after=3600):
    return api_error(429, "Rate limit reached on tokens per day (TPD)", retry_after)


def make_agent(script, question, limits=None):
    """script(model, number) returns a list of chunks, or an Exception to raise."""
    agent = Agent.__new__(Agent)
    agent.history = [{"role": "user", "content": question}]
    agent.limits = limits or router.Limits()
    agent.requests = []

    def create(**kwargs):
        agent.requests.append(kwargs)
        answer = script(kwargs["model"], len(agent.requests))
        if isinstance(answer, Exception):
            raise answer
        return answer if isinstance(answer, Stream) else Stream(answer)
    agent.groq = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    return agent


def tool(name, group, log, risk="read", **params):
    return Tool(name=name, group=group, risk=risk, icon="pc", description=name,
                func=lambda **kw: log.append(name) or "done",
                parameters={"type": "object", "properties": {k: {"type": v} for k, v in params.items()},
                            "required": list(params)},
                describe=lambda a: name)


def make_executor(log):
    return Executor([tool("open_app", "pc", log, app="string"), tool("volume", "pc", log),
                     tool("list_emails", "mail", log)])


def run(agent, log):
    return list(agent.stream_sentences(threading.Event(), executor=make_executor(log), ctx=ToolContext()))


# ---------------------------------------------------------------- escalation
@pytest.mark.parametrize("first, reason", [
    ([chunk("Sure. "), chunk(calls=[call("volume", index=i) for i in range(3)])], "asked for 3 tool calls"),
    ([chunk(calls=[call("fly_to_moon")])], "called a tool that does not exist"),
    ([chunk(calls=[call("open_app", '{"wrong": 1}')])], "bad arguments for open_app"),
    ([chunk(calls=[call("open_app", "not json")])], "bad arguments for open_app"),
    ([chunk(calls=[call("list_emails")])], "needs the tool list_emails"),
    ([chunk(calls=[call("ask_bigger_model", '{"reason": "mail"}')])], "asked for the bigger model"),
    ([], "empty or garbled answer"),
    ([chunk('<function=open_app{"app": "x"}</function>')], "empty or garbled answer"),
    (api_error(400, "tool_use_failed: Failed to call a function"), "badly formed tool call"),
])
def test_a_bad_first_reply_is_thrown_away_before_anything_runs(first, reason, capsys):
    log = []
    agent = make_agent(lambda model, n: first if n == 1 else [chunk("From the big one.")], "hello")
    out = run(agent, log)
    assert out == ["From the big one."]                   # nothing of the first reply was said
    assert log == []                                       # and nothing of it was run
    assert [r["model"] for r in agent.requests] == [SMALL, BIG]
    assert agent.last_turn["escalated"] == reason and reason in capsys.readouterr().out
    names = [s["function"]["name"] for s in agent.requests[1]["tools"]]
    assert "list_emails" in names and "ask_bigger_model" not in names


def test_after_a_tool_has_run_there_is_no_escalation():
    log = []
    agent = make_agent(lambda model, n: [chunk(calls=[call("volume")])] if n == 1 else [], "louder")
    assert run(agent, log) == []                           # an empty second reply is NOT retried
    assert log == ["volume"] and [r["model"] for r in agent.requests] == [SMALL, SMALL]


def test_a_good_first_reply_is_kept_and_tokens_are_added_up():
    log = []
    rounds = [[chunk("Turning it up. "), chunk(calls=[call("volume")]), usage_chunk(900, 0, 30)],
              [chunk("Done."), usage_chunk(950, 800, 5)]]
    agent = make_agent(lambda model, n: rounds[n - 1], "volume up")
    assert run(agent, log) == ["Done."]          # words before a quick PC tool are dropped
    stats = agent.last_turn
    assert (stats["model"], stats["escalated"]) == (SMALL, None)
    assert (stats["prompt_tokens"], stats["cached_tokens"], stats["completion_tokens"]) == (1850, 800, 35)


# ---------------------------------------------------------------- a tool-call turn on every model
@pytest.mark.parametrize("model", [SMALL, BIG, QWEN])
def test_a_tool_call_turn_works_on_each_model(model):
    """The other two models are marked used up. gpt-oss streams a call in pieces; others can send
    it whole, here with "null" for a tool that takes no arguments."""
    limits = router.Limits()
    for other in {SMALL, BIG, QWEN} - {model}:
        limits.mark_used_up(other, 999)
    if model == QWEN:
        first = [chunk(calls=[call("volume", "null")])]
    else:
        first = [chunk(calls=[call("vol", "{")]), chunk(calls=[SimpleNamespace(
            index=0, id=None, function=SimpleNamespace(name="ume", arguments="}"))])]
    log = []
    agent = make_agent(lambda m, n: first if n == 1 else [chunk("Done.")], "louder", limits)
    assert run(agent, log) == ["Done."] and log == ["volume"]
    for request in agent.requests:
        assert request["model"] == model
        assert ("reasoning_effort" in request) == ("gpt-oss" in model)
    result = agent.requests[1]["messages"][-1]
    assert result == {"role": "tool", "tool_call_id": "c0", "content": "done"}


# ---------------------------------------------------------------- rate limits
def test_a_daily_limit_moves_down_the_chain_and_is_remembered(tmp_path):
    limits = router.Limits(tmp_path / "limits.json")
    agent = make_agent(lambda m, n: daily() if m == SMALL else [chunk("Hi.")], "hello", limits)
    assert run(agent, []) == ["Hi."]
    assert [r["model"] for r in agent.requests] == [SMALL, BIG] and agent.last_turn["model"] == BIG
    again = router.Limits(tmp_path / "limits.json")                      # after a restart
    assert again.available("small") == [BIG, QWEN]
    assert [r["status"] for r in again.status() if r["model"] == SMALL][0].startswith("used up until")


def test_a_mark_ends_when_its_time_has_passed():
    now = [1000.0]
    limits = router.Limits(clock=lambda: now[0])
    limits.mark_used_up(SMALL, 60)
    assert SMALL not in limits.available("small")
    now[0] += 61
    assert limits.available("small")[0] == SMALL


def test_a_limit_after_a_tool_ran_moves_on_without_running_it_again():
    log = []

    def script(model, n):
        if n == 1:
            return [chunk(calls=[call("volume")])]
        return daily() if model == SMALL else [chunk("Done.")]
    agent = make_agent(script, "louder")
    assert run(agent, log) == ["Done."] and log == ["volume"]
    assert agent.requests[-1]["model"] == BIG and agent.last_turn["models"] == [SMALL, BIG]


def test_a_short_per_minute_limit_is_waited_out_on_the_same_model():
    answers = iter([api_error(429, "tokens per minute (TPM)", 0), [chunk("Hi.")]])
    agent = make_agent(lambda m, n: next(answers), "hello")
    assert run(agent, []) == ["Hi."]
    assert [r["model"] for r in agent.requests] == [SMALL, SMALL]


def test_all_used_up_says_so_and_the_banner_shows_the_reset_time():
    agent = make_agent(lambda m, n: daily(7200), "hello")
    assert run(agent, []) == [RATE_LIMIT_TEXT]
    assert len(agent.requests) == 3
    assert "starts to reset at" in agent.limits.notice()


def test_only_per_minute_limits_are_not_called_todays_limit():
    agent = make_agent(lambda m, n: api_error(429, "tokens per minute (TPM)", 60), "hello")
    assert run(agent, []) == [BUSY_TEXT] and agent.limits.notice() is None


def test_a_rejected_key_is_not_retried_on_other_models():
    agent = make_agent(lambda m, n: api_error(401), "hello")
    with pytest.raises(groq.APIStatusError):
        run(agent, [])
    assert len(agent.requests) == 1


# ---------------------------------------------------------------- private thinking
@pytest.mark.parametrize("pieces", [
    ["<think>SECRET plan.</think>Hello there."],
    ["<th", "ink>SECR", "ET plan.</thi", "nk>Hello ", "there."],
    list("<think>SECRET.</think>Hello there."),
    ["Hello there.", "<think>SECRET, never closed."],
])
def test_think_blocks_are_never_spoken_or_kept(pieces):
    agent = make_agent(lambda m, n: [chunk(p) for p in pieces], "hello")
    out = run(agent, [])
    assert out == ["Hello there."] and "SECRET" not in " ".join(out)


def test_a_reply_that_is_only_thinking_counts_as_empty():
    agent = make_agent(lambda m, n: [chunk("<think>hmm</think>")] if n == 1 else [chunk("Hi.")], "hello")
    assert run(agent, []) == ["Hi."] and agent.last_turn["escalated"] == "empty or garbled answer"


def test_ordinary_angle_brackets_survive():
    agent = make_agent(lambda m, n: [chunk("2 < 3 is true "), chunk("and a <")], "hello")
    assert " ".join(run(agent, [])) == "2 < 3 is true and a <"


@pytest.mark.parametrize("arguments", ['{"": ""}', '{"": {}}', '{"x": null}'])
def test_invented_arguments_for_a_tool_that_takes_none_are_ignored(arguments):
    log = []
    rounds = [[chunk(calls=[call("volume", arguments)])], [chunk("Done.")]]
    agent = make_agent(lambda m, n: rounds[n - 1], "louder")
    assert run(agent, log) == ["Done."] and log == ["volume"]
    assert agent.last_turn["escalated"] is None


def test_a_tool_that_takes_arguments_is_still_strict():
    executor = make_executor([])
    for arguments in ('{"app": "x", "extra": 1}', '{"": "x"}'):
        reply = [{"name": "open_app", "arguments": arguments}]
        assert router.check_first_reply("", reply, executor) == "bad arguments for open_app"
    good = [{"name": "open_app", "arguments": '{"app": "x", "": ""}'}]
    assert router.check_first_reply("", good, executor) is None


# ---------------------------------------------------------------- retry once on a refused tool call
REFUSED = "Tool call validation failed: parameters for tool create_event did not match schema"


class RefusedMidStream(Stream):
    """Groq streams some text, then refuses the tool call at the end."""
    def __iter__(self):
        yield from list.__iter__(self)
        raise groq.APIError(REFUSED, httpx.Request("POST", "http://x"), body=None)


@pytest.mark.parametrize("failure", ["at the request", "in the stream"])
def test_a_refused_tool_call_is_asked_again_once(failure, capsys):
    log = []
    first = api_error(400, REFUSED) if failure == "at the request" else RefusedMidStream()
    agent = make_agent(lambda model, n: first if n == 1 else [chunk("Your inbox is empty.")], "check my mail")
    assert run(agent, log) == ["Your inbox is empty."]
    assert [r["model"] for r in agent.requests] == [BIG, BIG] and log == []
    assert "asking once more" in capsys.readouterr().out


def test_a_second_refusal_is_not_retried_again():
    agent = make_agent(lambda model, n: api_error(400, REFUSED), "check my mail")
    with pytest.raises(groq.BadRequestError):
        run(agent, [])
    assert len(agent.requests) == 2


def test_a_refusal_after_a_tool_ran_is_never_retried():
    log = []
    agent = make_agent(lambda model, n: [chunk(calls=[call("list_emails")])] if n == 1
                       else api_error(400, REFUSED), "check my mail")
    with pytest.raises(groq.BadRequestError):
        run(agent, log)
    assert log == ["list_emails"] and len(agent.requests) == 2          # run once, not asked again


def test_other_errors_are_not_retried():
    agent = make_agent(lambda model, n: api_error(400, "something else is wrong"), "check my mail")
    with pytest.raises(groq.BadRequestError):
        run(agent, [])
    assert len(agent.requests) == 1


def test_after_escalating_the_big_model_still_gets_its_one_retry():
    answers = {1: api_error(400, REFUSED), 2: api_error(400, REFUSED)}
    agent = make_agent(lambda model, n: answers.get(n, [chunk("Fine.")]), "hello")
    assert run(agent, []) == ["Fine."]
    assert [r["model"] for r in agent.requests] == [SMALL, BIG, BIG]
