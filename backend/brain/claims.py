"""Does a reply SAY that DAS is doing (or did) something? Catches "claimed but didn't act".

Eval of 7 Dec, command 7: "ശബ്ദം കുറയ്ക്കൂ" (turn the volume down) was answered with
"ശബ്ദം കുറയ്ക്കുന്നു." ("lowering the volume"), but no tool was called, so nothing happened.
The small model's first reply is checked before it is spoken (router.check_first_reply), but
that check only looked for empty or garbled text, so a fluent false claim went through.

When a reply with NO tool call claims an action, the agent asks the model once more and
tells it to call the tool (backend/brain/agent.py).

Plain word lists, checked one sentence at a time. A question ("Shall I open it?") or a
sentence that says it can't ("I can't open that", "...കഴിയില്ല") is not a claim.
"""

import re

from backend.brain.prompts import is_translation

# Said to the model once, after a reply that claims an action but called no tool.
CALL_THE_TOOL_NOTE = (
    "Your last reply says you are doing or did something, but you called no tool, so nothing "
    "happened. If the user asked for an action, call the tool for it now. If they did not, give "
    "your answer again."
)

# ---------------------------------------------------------------- English
_DOING = (r"lowering|raising|turning|setting|opening|closing|muting|unmuting|increasing|decreasing|"
          r"reducing|adjusting|changing|switching|taking|playing|pausing|resuming|skipping|stopping|"
          r"starting|launching|locking|copying|adding|saving|creating|deleting|removing|sending|"
          r"searching|checking|looking up|enabling|disabling")
_DO = (r"lower|raise|turn|set|open|close|mute|unmute|increase|decrease|reduce|adjust|change|switch|"
       r"take|play|pause|resume|skip|stop|start|launch|lock|copy|add|save|create|delete|remove|send|"
       r"search|check|look up|enable|disable")
_DONE = (r"lowered|raised|turned|set|opened|closed|muted|unmuted|increased|decreased|reduced|adjusted|"
         r"changed|switched|taken|took|played|paused|resumed|skipped|stopped|started|launched|locked|"
         r"copied|added|saved|created|deleted|removed|sent|enabled|disabled|done")

_ENGLISH_CLAIMS = [
    # "Lowering the volume." / "Sure, opening Notepad."
    re.compile(rf"^(?:(?:ok(?:ay)?|sure|alright|right)[,!]?\s+)?(?:{_DOING})\b"),
    # "I'm lowering it" / "I'll open it" / "Let me check" / "I've muted it"
    re.compile(rf"\bi(?:'m| am)\s+(?:now\s+)?(?:{_DOING})\b"),
    re.compile(rf"\bi(?:'ll| will)\s+(?:now\s+)?(?:{_DO})\b"),
    re.compile(rf"\blet me\s+(?:{_DO})\b"),
    re.compile(rf"\bi(?:'ve| have)\s+(?:now\s+|just\s+)?(?:{_DONE})\b"),
    # "The volume has been lowered." / "The volume is now at 30 percent."
    re.compile(rf"\b(?:has|have) been\s+(?:{_DONE})\b"),
    re.compile(rf"\b(?:is|are) now\s+(?:{_DONE}|open|on|off|at|up|down)\b"),
]
SHORT_SENTENCE_WORDS = 5          # "Volume lowered." "Screenshot taken." "Done." "Timer set for 5 minutes."
_SHORT_DONE = re.compile(rf"\b(?:{_DONE})\b")
_ENGLISH_NOT = re.compile(r"\b(?:can't|cannot|can not|couldn't|could not|unable|won't|didn't|did not|"
                          r"don't|do not|not)\b")

# ---------------------------------------------------------------- Malayalam
# Malayalam endings are glued to the word, so these are matched anywhere in the sentence.
# Present ("is lowering"): an action stem + ന്നു or കയാണ്, e.g. കുറയ്ക്കു + ന്നു.
_MALAYALAM_STEMS = (
    "കുറയ്ക്കു", "കുറക്കു",      # lower, reduce
    "കൂട്ടു",                    # raise
    "വെക്കു", "വയ്ക്കു",          # set, put
    "തുറക്കു",                   # open
    "അടയ്ക്കു", "അടക്കു",        # close
    "എടുക്കു",                   # take (a screenshot)
    "ചെയ്യു",                    # do (സെറ്റ് ചെയ്യുന്നു, പ്ലേ ചെയ്യുന്നു, മ്യൂട്ട് ചെയ്യുന്നു)
    "ാക്കു", "ആക്കു",            # make, turn (ഓഫാക്കുന്നു, ഓണാക്കുന്നു)
    "ചേർക്കു",                   # add
    "നിർത്തു",                   # stop
    "മാറ്റു",                    # change
    "അയക്കു", "അയയ്ക്കു",        # send
    "തിരയു",                     # search
)
_MALAYALAM_DOING = tuple(stem + ending for stem in _MALAYALAM_STEMS for ending in ("ന്നു", "കയാണ്"))
# Past ("lowered", "opened"...).
_MALAYALAM_DONE = (
    "കുറച്ചു", "കുറച്ചി", "കൂട്ടി", "വെച്ചു", "വച്ചു", "വെച്ചി", "തുറന്നു", "അടച്ചു",
    "എടുത്തു", "എടുത്തി", "ചെയ്തു", "ചെയ്തി", "ാക്കി", "ആക്കി", "ചേർത്തു", "നിർത്തി",
    "മാറ്റി", "അയച്ചു",
)
_MALAYALAM_NOT = ("ില്ല", "ഇല്ല")            # കഴിയില്ല, പറ്റില്ല, ചെയ്തില്ല: "can't", "didn't"

_SENTENCES = re.compile(r"[^.!?।\n]+[.!?।]?")


def _sentence_claims(sentence):
    is_question = sentence.endswith("?")
    words = sentence.rstrip(".!?। ").strip()
    if is_question or not words:
        return False
    lowered = words.casefold().replace("’", "'")
    if any(mark in lowered for mark in _MALAYALAM_NOT) or _ENGLISH_NOT.search(lowered):
        return False
    if any(word in lowered for word in _MALAYALAM_DOING + _MALAYALAM_DONE):
        return True
    if any(pattern.search(lowered) for pattern in _ENGLISH_CLAIMS):
        return True
    return len(lowered.split()) <= SHORT_SENTENCE_WORDS and bool(_SHORT_DONE.search(lowered))


def claims_action(text):
    """True if any sentence of the reply says an action is happening or has happened."""
    return any(_sentence_claims(s.strip()) for s in _SENTENCES.findall(text or ""))


def claims_without_tool(text, calls, question):
    """No tool was called, but the reply says it is doing something. A translation may say
    "Opening the door." on purpose, so translations are never checked."""
    return not calls and claims_action(text) and not is_translation(question)
