"""'Claimed but didn't act': a reply that says it did something, with no tool call, is asked
again once with "call the tool". Eval 7 Dec, #7: "ശബ്ദം കുറയ്ക്കൂ" -> "ശബ്ദം കുറയ്ക്കുന്നു." and
no tool. No real model is called here."""

import threading

import pytest

from backend.brain.claims import CALL_THE_TOOL_NOTE, claims_action, claims_without_tool
from backend.tools.executor import ToolContext
from evals import run_evals
from tests.test_evals import FakeClient
from tests.test_router import BIG, SMALL, call, chunk, make_agent, make_executor


# ---------------------------------------------------------------- the word check
@pytest.mark.parametrize("reply", [
    # English
    "Lowering the volume.",
    "Sure, opening Notepad.",
    "Setting a timer for five minutes.",
    "I'm turning the volume down now.",
    "I'll open Chrome for you.",
    "Let me check the weather.",
    "I've muted the sound.",
    "The volume has been lowered.",
    "The volume is now at 30 percent.",
    "Volume lowered.",
    "Screenshot taken.",
    "Done.",
    "OK. Taking a screenshot.",
    # Malayalam
    "ശബ്ദം കുറയ്ക്കുന്നു.",                 # the 7 Dec miss
    "ശബ്ദം കുറയ്ക്കുകയാണ്.",
    "അലാറം വെക്കുന്നു.",
    "ടൈമർ സെറ്റ് ചെയ്യുന്നു.",
    "ക്രോം തുറക്കുന്നു.",
    "വൈഫൈ ഓഫാക്കുന്നു.",
    "ശബ്ദം കുറച്ചു.",
    "നോട്ട്പാഡ് തുറന്നു.",
    "സ്ക്രീൻഷോട്ട് എടുത്തു.",
    "ശരി, പാട്ട് പ്ലേ ചെയ്തു.",
])
def test_a_reply_that_claims_an_action_is_caught(reply):
    assert claims_action(reply)


@pytest.mark.parametrize("reply", [
    # English: answers, questions, refusals
    "Hello! How can I help?",
    "200 cents.",
    "Paris is the capital of France.",
    "Sure.",
    "Shall I open Notepad?",
    "Which app should I open?",
    "I can't change the volume right now.",
    "I didn't send it.",
    "The Eiffel Tower was opened in 1889 for the World's Fair in Paris.",
    "It's sunny and 28 degrees in Kochi.",
    "",
    # Malayalam: answers, questions, refusals
    "നമസ്കാരം! എന്ത് സഹായം വേണം?",
    "ഇന്ന് വെള്ളിയാഴ്ചയാണ്.",
    "ക്രോം തുറക്കട്ടെ?",
    "ശബ്ദം കുറയ്ക്കാൻ കഴിയില്ല.",
    "എനിക്ക് അത് ചെയ്യാൻ പറ്റില്ല.",
    "ശബ്ദം കുറച്ചില്ല.",
])
def test_answers_questions_and_refusals_are_not_claims(reply):
    assert not claims_action(reply)


def test_a_tool_call_or_a_translation_is_never_a_false_claim():
    calls = [{"name": "volume", "arguments": "{}"}]
    assert not claims_without_tool("Lowering the volume.", calls, "turn it down")
    assert not claims_without_tool("Opening the door.", [], "Translate വാതിൽ തുറക്കുന്നു to English")
    assert not claims_without_tool("ഞാൻ വാതിൽ തുറക്കുന്നു.", [], "How do you say I am opening the door in Malayalam?")
    assert claims_without_tool("ശബ്ദം കുറയ്ക്കുന്നു.", [], "ശബ്ദം കുറയ്ക്കൂ")


# ---------------------------------------------------------------- the agent asks again, once
def run(agent, log):
    return list(agent.stream_sentences(threading.Event(), executor=make_executor(log), ctx=ToolContext()))


@pytest.mark.parametrize("question, claim, after", [
    ("ശബ്ദം കുറയ്ക്കൂ", "ശബ്ദം കുറയ്ക്കുന്നു.", "ശബ്ദം കുറച്ചു."),
    ("Turn the volume down", "Lowering the volume.", "Volume lowered."),
])
def test_a_false_claim_is_never_said_and_the_tool_runs_after_one_retry(question, claim, after, capsys):
    log = []
    rounds = [[chunk(claim)], [chunk(calls=[call("volume")])], [chunk(after)]]
    agent = make_agent(lambda model, n: rounds[n - 1], question)
    out = run(agent, log)
    assert out == [after]                        # the claim was held back and never spoken
    assert log == ["volume"]                     # and this time the tool really ran
    assert [r["model"] for r in agent.requests] == [SMALL, SMALL, SMALL]   # same model, not escalated
    retry = agent.requests[1]["messages"]
    assert retry[-2] == {"role": "assistant", "content": claim}
    assert retry[-1] == {"role": "system", "content": CALL_THE_TOOL_NOTE}
    assert agent.last_turn["nudged"] is True and agent.last_turn["escalated"] is None
    assert "claims an action but called no tool" in capsys.readouterr().out


def test_the_retry_happens_only_once():
    log = []
    agent = make_agent(lambda model, n: [chunk("ശബ്ദം കുറയ്ക്കുന്നു.")], "ശബ്ദം കുറയ്ക്കൂ")
    assert run(agent, log) == ["ശബ്ദം കുറയ്ക്കുന്നു."]     # the second answer is let through
    assert len(agent.requests) == 2 and log == []


def test_an_ordinary_answer_is_not_asked_again():
    agent = make_agent(lambda model, n: [chunk("Paris is the capital of France.")], "Capital of France?")
    assert run(agent, []) == ["Paris is the capital of France."]
    assert len(agent.requests) == 1 and agent.last_turn["nudged"] is False


def test_on_the_big_route_the_claim_was_already_said_but_the_action_still_happens():
    """The big model's reply is not held back, so the words are out; the retry adds the action."""
    log = []
    rounds = [[chunk("Checking your mail.")], [chunk(calls=[call("list_emails")])], [chunk("No new mail.")]]
    agent = make_agent(lambda model, n: rounds[n - 1], "check my mail")
    assert run(agent, log) == ["Checking your mail.", "No new mail."]
    assert log == ["list_emails"] and [r["model"] for r in agent.requests] == [BIG, BIG, BIG]


def test_after_a_tool_has_run_the_confirmation_is_not_checked():
    log = []
    rounds = [[chunk(calls=[call("volume")])], [chunk("Volume lowered.")]]
    agent = make_agent(lambda model, n: rounds[n - 1], "turn it down")
    assert run(agent, log) == ["Volume lowered."] and len(agent.requests) == 2


def test_without_tools_there_is_nothing_to_retry():
    agent = make_agent(lambda model, n: [chunk("Opening Notepad.")], "open notepad")
    assert list(agent.stream_sentences(threading.Event())) == ["Opening Notepad."]
    assert len(agent.requests) == 1


# ---------------------------------------------------------------- the evals do the same
class ClaimingClient(FakeClient):
    """Says `claim` whenever it calls no tool."""

    def __init__(self, script, claim):
        super().__init__(script)
        self.claim, self.sent = claim, []

    def create(self, **kwargs):
        self.sent.append(kwargs["messages"])
        response = super().create(**kwargs)
        message = response.choices[0].message
        if message.tool_calls is None:
            message.content = self.claim
        return response


def test_the_eval_asks_again_once_like_das():
    client = ClaimingClient(["none", "screenshot"], "സ്ക്രീൻഷോട്ട് എടുക്കുന്നു.")
    info = {}
    command = "സ്ക്രീൻഷോട്ട് എടുക്കൂ"
    assert run_evals.first_tool_choice(client, command, sleep=lambda s: None, info=info) == "screenshot"
    assert info["escalated"] is None
    assert info["nudged"] is True and client.calls == 2
    assert client.sent[1][-1] == {"role": "system", "content": CALL_THE_TOOL_NOTE}
    report = run_evals.summarize([{"id": 10, "text": "a", "expected": "screenshot"}], [["screenshot"]], [[info]])
    assert report["nudges"] == 1


def test_the_eval_still_counts_a_miss_if_the_retry_also_only_talks():
    client = ClaimingClient(["none", "none"], "Lowering the volume.")
    info = {}
    assert run_evals.first_tool_choice(client, "Turn the volume down", sleep=lambda s: None, info=info) == "none"
    assert client.calls == 2 and info["said"] == "Lowering the volume."
