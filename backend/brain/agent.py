"""The LLM part: stream the answer from Groq one sentence at a time, and run tools.

Which model answers is decided by backend/brain/router.py. This file does the talking to
Groq: building the messages, moving down the model chain on a rate limit, throwing away a
bad first reply from the small model, and counting tokens.
"""

import hashlib
import json

import groq
from groq import Groq

from backend import config
from backend.brain import groq_usage, router
from backend.brain.claims import CALL_THE_TOOL_NOTE, claims_without_tool
from backend.brain.live_state import without_old_answers
from backend.brain.prompts import build_system_prompt, build_time_note
from backend.brain.sentences import SentenceSplitter, ThinkFilter
from backend.errors import BUSY_TEXT, RATE_LIMIT_TEXT
from backend.memory import store

HISTORY_MESSAGES = 12                       # never send more history than this...
HISTORY_KEEP = 6                            # ...and when it is full, cut down to this in one go
# Tools that finish at once: whatever the model says BEFORE calling them is dropped, so you
# hear one confirmation, not two.
QUIET_GROUPS = ("pc", "reminders", "notes", "system", "calc", "windows", "media", "memory", "briefing")
OLD_REPLY_CHARS = 400                       # older replies of DAS are cut to this
MAX_ROUNDS = config.MAX_TOOL_CALLS + 3      # a safety net; the tool limit normally ends it first
SHORT_WAIT_SECONDS = 5                      # a per-minute limit this short is simply waited out

LIMIT_NOTE = (
    f"You reached the limit of {config.MAX_TOOL_CALLS} tool calls for this request, so you must "
    "stop using tools now. Tell the user briefly, in their language, that you stopped because of "
    "that limit, and say what was done so far."
)


class Agent:
    limits = None       # which models have used up their day (router.Limits)
    last_turn = None    # route, model and token counts of the latest turn, for the logs
    history_start = 0   # the first message of the history that is still sent
    _memories = ()      # remembered facts close to the current question

    def __init__(self, limits=None):
        # max_retries=0: the SDK would otherwise sit and retry a rate limit by itself.
        # We want to move to the next model instead.
        self.groq = Groq(api_key=config.require_key("GROQ_API_KEY"), max_retries=0)
        self.limits = limits or router.Limits(config.GROQ_LIMITS_FILE)
        self.history = []   # user and assistant messages only; the system prompt is added fresh each turn

    def add_user(self, text):
        self.history.append({"role": "user", "content": text})

    def add_assistant(self, text):
        """Store what DAS really said out loud. If it was cut off, the caller adds "…".
        Tool calls and tool results are NOT stored: they only live inside one turn."""
        if text:
            self.history.append({"role": "assistant", "content": text})

    def _recent(self):
        """The history to send. Its first message stays the same for several turns: dropping
        one old message every turn would change the request's beginning every time, and
        Groq's prompt cache only reuses an unchanged beginning."""
        if self.history_start > len(self.history):
            self.history_start = 0                       # the history was cleared
        if len(self.history) - self.history_start > HISTORY_MESSAGES:
            start = len(self.history) - HISTORY_KEEP
            while start < len(self.history) - 1 and self.history[start]["role"] != "user":
                start += 1
            self.history_start = start
        return self.history[self.history_start:]

    def _messages(self, route):
        """Fixed system prompt, short history, then the date and time, then the question.
        The part that changes comes last, so the part before it can be cached."""
        # old answers about how things are now are left out when you ask again
        recent = without_old_answers(self._recent())
        trimmed = []
        for number, message in enumerate(recent):
            text = message["content"]
            old_reply = message["role"] == "assistant" and number < len(recent) - 2
            if old_reply and len(text) > OLD_REPLY_CHARS:
                message = {**message, "content": text[:OLD_REPLY_CHARS] + "…"}
            trimmed.append(message)
        question = next((m["content"] for m in reversed(recent) if m["role"] == "user"), "")
        note = {"role": "system", "content": build_time_note(question, memories=self._memories)}
        if trimmed and trimmed[-1]["role"] == "user":
            trimmed.insert(len(trimmed) - 1, note)
        else:
            trimmed.append(note)
        return [{"role": "system", "content": build_system_prompt(route)}] + trimmed

    def stream_sentences(self, cancel, on_token=None, on_first_answer_token=None,
                         executor=None, ctx=None):
        """Ask the LLM and yield each finished sentence as soon as it exists.

        cancel: a threading.Event. When set, we stop reading and close the connection.
        on_token: called for every streamed piece (answer or reasoning) so the UI can show a rate.
        on_first_answer_token: called once, when the model first sends something other than
            reasoning: a word of the answer, or the start of a tool call. Only the first request
            counts, so tool and approval time never end up in "llm_first_token".
        executor, ctx: run tool calls the model asks for (see backend/tools/executor.py).

        Only `delta.content` is the answer. gpt-oss also streams its private thinking in
        `delta.reasoning`. That is counted as activity but never spoken, shown or stored.
        """
        question = next((m["content"] for m in reversed(self.history) if m["role"] == "user"), "")
        route, why = router.pick_route(question)
        if self.limits is None:
            self.limits = router.Limits()
        stats = self.last_turn = {"route": route, "route_reason": why, "model": None, "models": [], "escalated": None,
                                  "nudged": False, "prompt_tokens": 0, "cached_tokens": 0, "completion_tokens": 0}
        self._memories = store.relevant(question) if question else []
        if self._memories and ctx is not None:
            ctx.used_memory = True                      # keep this turn's words off the console
        messages = self._messages(route)
        seen_first = [False]

        def first_token():
            if not seen_first[0]:
                seen_first[0] = True
                if on_first_answer_token:
                    on_first_answer_token()

        use_tools = executor is not None and ctx is not None
        rounds = 0
        retried = False             # a refused tool call is asked again at most once
        nudged = False              # a reply that claims an action without a tool: asked again once
        while rounds < MAX_ROUNDS:
            # The small model's FIRST reply is held back and checked before anything is
            # said or run. Nothing has happened yet, so it can safely be thrown away.
            hold = route == router.SMALL and use_tools and rounds == 0
            schemas = executor.schemas(route) if use_tools else None
            problem, text, calls = None, "", []
            claimed = False         # the reply says it did something, but called no tool
            before = (stats["prompt_tokens"], stats["cached_tokens"], stats["completion_tokens"])
            try:
                stream = self._open_stream(route, messages, schemas, cancel, stats)
                if stream is None:
                    if not cancel.is_set():
                        first_token()
                        yield BUSY_TEXT if self.limits.available(route) else RATE_LIMIT_TEXT
                    return
                reader = self._read(stream, cancel, on_token, first_token, stats)
                if hold:
                    held, (text, calls) = _drain(reader)
                    if cancel.is_set():
                        return
                    problem = router.check_first_reply(text, calls, executor)
                    claimed = problem is None and not nudged and claims_without_tool(text, calls, question)
                    if problem is None and not claimed:
                        if calls and all(executor.tools[c["name"]].group in QUIET_GROUPS for c in calls):
                            held, text = [], ""      # "Setting a timer." + "Timer set." -> only the second
                        yield from held
                else:
                    text, calls = yield from reader     # already said: a retry can only add the action
                    claimed = use_tools and rounds == 0 and not nudged and claims_without_tool(
                        text, calls, question)
            except groq.APIError as e:
                # Groq itself refuses a reply whose tool call does not fit the schema.
                # rounds == 0 means no tool has run yet, so asking again repeats no action.
                if not router.is_bad_tool_call_error(e) or rounds > 0:
                    raise
                if hold:
                    problem = "badly formed tool call"
                elif retried:
                    raise
                else:
                    retried = True
                    if cancel.is_set():
                        return
                    print("[DAS] Groq refused a tool call before any tool ran; asking once more.")
                    continue

            if stats["prompt_tokens"] > before[0]:      # one line per request, to see cache misses
                print(f"[DAS] tokens: prompt {stats['prompt_tokens'] - before[0]}, "
                      f"cached {stats['cached_tokens'] - before[1]}")
                groq_usage.add(stats["model"], stats["prompt_tokens"] - before[0],
                               stats["cached_tokens"] - before[1],
                               stats["completion_tokens"] - before[2])

            if claimed and not cancel.is_set():
                # "Lowering the volume." with no tool call: nothing happened. On the small route
                # the reply was held back, so nothing was said; ask again, once.
                nudged = stats["nudged"] = True
                print("[DAS] the reply claims an action but called no tool; asking once more.")
                messages.append({"role": "assistant", "content": text})
                messages.append({"role": "system", "content": CALL_THE_TOOL_NOTE})
                continue

            if problem:
                print(f"[DAS] router: escalated to the big model: {problem}")
                stats["escalated"] = problem
                route = router.BIG
                messages = self._messages(route)
                continue                      # ask again; no tool has run

            if cancel.is_set() or not calls or not use_tools:
                return

            rounds += 1
            messages.append({
                "role": "assistant",
                "content": text or None,
                "tool_calls": [
                    {"id": c["id"], "type": "function",
                     "function": {"name": c["name"], "arguments": c["arguments"]}}
                    for c in calls
                ],
            })
            for call in calls:
                if cancel.is_set():
                    return
                result = executor.run_call(call["name"], call["arguments"], ctx, cancel)
                messages.append({"role": "tool", "tool_call_id": call["id"], "content": result})

            if ctx.end_reply and len(calls) == 1:
                return          # DAS already said it ("I didn't set the alarm."): no LLM needed

            if ctx.limit_hit:
                # No more tools: one last answer that says we stopped, and why.
                messages.append({"role": "system", "content": LIMIT_NOTE})
                use_tools = False

    def _open_stream(self, route, messages, schemas, cancel, stats):
        """Start a streamed request on the first model of the route that will take it.
        Returns the stream, or None if no model can (or the user interrupted).

        After a tool has run this may still move to another model: the conversation so far
        (including the tool results) is sent along, so nothing is run again."""
        for model in self.limits.available(route):
            waited = retried = False
            while True:
                if cancel.is_set():
                    return None
                kwargs = router.model_params(model)
                if schemas:
                    kwargs.update(tools=schemas, tool_choice="auto")
                try:
                    stream = self.groq.chat.completions.create(
                        model=model, messages=list(messages), stream=True, **kwargs)
                except groq.APIConnectionError:
                    if retried:
                        raise
                    retried = True
                    continue
                except groq.APIStatusError as e:
                    kind, wait = router.classify_error(e)
                    if kind == "other":
                        raise
                    if kind == "daily":
                        self.limits.mark_used_up(model, wait)
                    elif kind == "minute" and not waited and wait is not None and wait <= SHORT_WAIT_SECONDS:
                        waited = True
                        cancel.wait(wait + 0.2)
                        continue
                    print(f"[DAS] router: {model} not available (error {e.status_code}, {kind}); "
                          "trying the next model.")
                    break
                stats["model"] = model                      # the latest one asked
                if model not in stats["models"]:
                    stats["models"].append(model)
                print(f"[DAS] model: {model} ({route} route, prefix {_prefix_id(model, messages, schemas)})")
                return stream
        return None

    def _read(self, stream, cancel, on_token, first_token, stats):
        """One streamed LLM answer. Yields sentences; returns (answer_text, tool_calls)."""
        splitter = SentenceSplitter()
        thoughts = ThinkFilter()
        said = []
        pieces = {}                       # tool call index -> {"id", "name", "arguments"}
        try:
            for chunk in stream:
                if cancel.is_set():
                    return "".join(said), []
                _count_tokens(chunk, stats)
                if not chunk.choices:
                    continue
                if on_token:
                    on_token()
                delta = chunk.choices[0].delta
                for part in getattr(delta, "tool_calls", None) or []:
                    first_token()     # the model started to answer, with a tool call instead of words
                    slot = pieces.setdefault(part.index, {"id": "", "name": "", "arguments": ""})
                    slot["id"] = getattr(part, "id", None) or slot["id"]
                    function = getattr(part, "function", None)
                    if function is not None:
                        slot["name"] += getattr(function, "name", None) or ""
                        slot["arguments"] += getattr(function, "arguments", None) or ""
                text = thoughts.feed(delta.content or "")
                if not text:
                    continue
                first_token()
                said.append(text)
                for sentence in splitter.feed(text):
                    yield sentence
            tail = thoughts.flush()
            said.append(tail)
            for sentence in splitter.feed(tail):
                yield sentence
            rest = splitter.flush()
            if rest and not cancel.is_set():
                yield rest
        finally:
            stream.close()
        calls = [pieces[i] for i in sorted(pieces) if pieces[i]["name"]]
        for number, call in enumerate(calls):
            call["id"] = call["id"] or f"call_{number}"
        return "".join(said), calls


def _prefix_id(model, messages, schemas):
    """A short fingerprint of what should be the same on every turn (model, system prompt and
    tools). Groq caches per model, so a fallback to another model shows as a new fingerprint.
    Same fingerprint but "cached 0" means the miss was not caused by our request."""
    fixed = json.dumps([model, messages[0]["content"], schemas], ensure_ascii=False)
    return hashlib.sha256(fixed.encode()).hexdigest()[:8]


def _drain(generator):
    """Run a generator to its end. Returns (everything it yielded, what it returned)."""
    items = []
    while True:
        try:
            items.append(next(generator))
        except StopIteration as stop:
            return items, stop.value


def _count_tokens(chunk, stats):
    """Add up token use. Groq puts it on the last chunk, in x_groq.usage."""
    usage = getattr(chunk, "usage", None) or getattr(getattr(chunk, "x_groq", None), "usage", None)
    if usage is None:
        return
    stats["prompt_tokens"] += getattr(usage, "prompt_tokens", 0) or 0
    stats["completion_tokens"] += getattr(usage, "completion_tokens", 0) or 0
    details = getattr(usage, "prompt_tokens_details", None)
    stats["cached_tokens"] += getattr(details, "cached_tokens", 0) or 0
