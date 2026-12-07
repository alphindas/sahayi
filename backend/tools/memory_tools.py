"""remember / recall / forget. Memories are kept in backend/memory/store.py.

Rules held in code, not only in the prompt:
- DAS saves only when YOUR words for this request ask it to ("remember ..."). The model can
  never decide to save something by itself.
- Passwords, PINs, card and ID numbers and security codes are never stored.
- Deleting asks first, one memory at a time. "Forget everything" exists only in Settings.
Memories are private like notes: their text is never printed to the console or backend.log.
"""

import re

from backend import config
from backend.memory import sensitive, store
from backend.tools import when
from backend.tools.base import Tool, ToolError
from backend.tools.pick import plain_words

RECALL_NEWEST = 10
RECALL_CLOSEST = 5
CLEAR_WINNER = 0.02          # "forget X" by meaning: the best must beat the next by this much

# Asking what DAS remembers is not asking it to remember. ("Can you remember that ...?" is.)
_ASKING = re.compile(r"\b(?:do|did) you (?:still )?remember\b|\bwhat (?:do )?you remember\b", re.IGNORECASE)
# "note that" is not here: notes are separate (add_note).
_REMEMBER_ENGLISH = re.compile(r"\bremember\b|\bdon['’]?t forget\b|\bdo not forget\b|\bkeep (?:this |that )?in mind\b",
                               re.IGNORECASE)
# (ഓർമ്മിപ്പിക്ക, "remind me", does not match any of these.)
_REMEMBER_MALAYALAM = ("ഓർത്തുവെ", "ഓർത്തു വെ", "ഓർത്തുവയ്ക്ക", "ഓർത്തു വയ്ക്ക", "ഓർത്തോ", "ഓർക്കണം", "ഓർക്കൂ",
                       "ഓർമ്മിക്ക", "ഓർമ്മയിൽ", "ഓർമ്മ വെ", "ഓർമ്മവെ", "മറക്കരുത്")

_ALL_WORDS = ("everything", "all of it", "all of them", "all memories", "all my memories", "all", "എല്ലാം",
              "എല്ലാ ഓർമ്മകളും")
_LAST_WORDS = {"that", "it", "that one", "this", "this one", "the last one", "last one", "the last thing",
               "the last memory", "what i just said", "അത്", "അതു", "അത് മറന്നേക്ക്", "ഇത്"}

ONLY_IN_SETTINGS = ("Forgetting everything is only done on screen: Settings, Memory, Forget everything. "
                    "Nothing was deleted. Tell the user that.")


def wants_remember(text):
    plain = _ASKING.sub(" ", text or "")
    return bool(_REMEMBER_ENGLISH.search(plain)) or any(stem in plain for stem in _REMEMBER_MALAYALAM)


def _short(text):
    return text if len(text) <= 100 else text[:100] + "..."


def remember(text, ctx):
    text = " ".join(text.split())
    if not wants_remember(ctx.user_text):
        raise ToolError("The user did not ask you to remember anything, so nothing was saved.")
    if not text:
        raise ToolError("There is nothing to remember.")
    if sensitive.is_sensitive(text) or sensitive.is_sensitive(ctx.user_text):
        raise ToolError(f"Not saved. Tell the user: {sensitive.REFUSAL['en-IN']}")
    if len(text) > config.MEMORY_MAX_CHARS:
        raise ToolError("That is too long to remember. Ask for one short fact.")
    store.add(text, when.now().isoformat(timespec="seconds"))
    return f"Remembered: {text}"


def recall(about=""):
    about = " ".join(about.split())
    if not about or plain_words(about) in (["me"], ["myself"], ["എന്നെ"], ["എന്നെക്കുറിച്ച്"]):
        rows = store.all_memories()
        if not rows:
            return "Nothing is saved yet."
        shown = "\n".join(f"- {row['text']}" for row in rows[:RECALL_NEWEST])
        more = len(rows) - RECALL_NEWEST
        return shown + (f"\n(and {more} older ones)" if more > 0 else "")
    found = {row["id"]: row for row in store.word_matches(about)}
    for row, similarity in store.nearest(about, RECALL_CLOSEST):
        if similarity >= config.MEMORY_MIN_SIMILARITY:
            found.setdefault(row["id"], row)
    if not found:
        return f"Nothing saved about {about}."
    return "\n".join(f"- {row['text']}" for row in list(found.values())[:RECALL_CLOSEST])


def _several(rows):
    return ToolError("Several match, so nothing was deleted. Ask which one: "
                     + "; ".join(_short(row["text"]) for row in rows[:5]))


def _find(which):
    """The ONE memory the user means, or a ToolError."""
    rows = store.all_memories()                      # newest first
    if not rows:
        raise ToolError("Nothing is saved, so there is nothing to forget.")
    words = " ".join(plain_words(which))
    if words in {" ".join(plain_words(w)) for w in _LAST_WORDS}:
        return rows[0]
    matches = store.word_matches(which)
    if len(matches) == 1:
        return matches[0]
    if matches:
        raise _several(matches)
    close = [(row, s) for row, s in store.nearest(which, 3) if s >= config.MEMORY_MIN_SIMILARITY]
    if not close:
        raise ToolError("No saved memory matches that. Nothing was deleted.")
    if len(close) > 1 and close[0][1] - close[1][1] < CLEAR_WINNER:
        raise _several([row for row, _ in close])
    return close[0][0]


def prepare_forget(args):
    which = " ".join(plain_words(args["which"]))
    if which in {" ".join(plain_words(w)) for w in _ALL_WORDS} or which.startswith("everything"):
        raise ToolError(ONLY_IN_SETTINGS)
    row = _find(args["which"])
    return {"memory_id": row["id"], "what": row["text"]}


def forget(memory_id, what, ctx):
    store.delete(memory_id)
    ctx.forgot = True            # the voice loop then clears the chat history, which still says it
    return f"Forgotten for good: {_short(what)}"


TOOLS = [
    Tool(
        name="remember", group="memory", risk="local", icon="pc", func=remember, private=True,
        wants_ctx=True,
        description=("Save a lasting fact about the user, only when they say remember. text: one short "
                     "sentence. Not for things to do at a time (use set_reminder)."),
        parameters={"type": "object", "properties": {
            "text": {"type": "string", "maxLength": 600}}, "required": ["text"]},
        describe=lambda a: f"Remember this: {_short(a['text'])}",
    ),
    Tool(
        name="recall", group="memory", risk="read", icon="pc", func=recall, private=True,
        description=("List what Sahayi has remembered about the user. Call it for 'what do you know or remember "
                     "about me', in any language; never answer that from the system prompt. about: the subject; "
                     "leave it out for everything."),
        parameters={"type": "object", "properties": {"about": {"type": "string", "maxLength": 100}}},
        describe=lambda a: "Read your memories", untrusted_output=True, source=lambda a: "saved memories",
    ),
    Tool(
        name="forget", group="memory", risk="local", icon="pc", func=forget, private=True, wants_ctx=True,
        description="Delete one remembered fact. which: words from it, or 'that' for the latest.",
        parameters={"type": "object", "properties": {"which": {"type": "string", "maxLength": 100}},
                    "required": ["which"]},
        prepare=prepare_forget, must_ask=lambda a: True,
        describe=lambda a: f"Forget this: '{_short(a['what'])}'",
    ),
]
