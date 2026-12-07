"""The morning briefing: "good morning", or after the first wake of the day from 8 to 12.

Everything is gathered and worded HERE, in code. Nothing goes to the LLM, so it costs no Groq
tokens and no mail subject or GitHub title can give anyone orders: they are only read out.
Of a mail, only the sender and the subject are used. Nothing from it is printed or logged.

Each source runs in its own thread with a few seconds to answer; a slow or broken one becomes
one sentence ("I couldn't reach your mail.").
"""

import json
import re
import threading
import time
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from backend import config
from backend.brain.prompts import spoken_time, spoken_time_malayalam
from backend.briefing import github
from backend.conversation import SOFT_WORDS
from backend.storage import everyday_db
from backend.tools import google_auth, mail_calendar, weather, when
from backend.tools.base import Tool, ToolError
from backend.tools.pick import plain_words

IMPORTANT_QUERY = "is:unread is:important newer_than:1d -category:promotions -category:social"
_JOB_SUBJECTS = ("interview", "application", "applied", "shortlisted", "offer", "recruiter", "assessment")

SHOWN_EVENTS = SHOWN_REMINDERS = SHOWN_MAILS = 3
SHOWN_JOBS = SHOWN_GITHUB = 2
SUBJECT_CHARS = 60
FAILED = "failed"                     # a source that did not answer
LOGIN_EXPIRED = "login expired"       # Google needs a new login (not a network problem)
REASON_CHARS = 80
HISTORY_NOTE = "(gave the morning briefing)"
WARN_TOKEN_DAYS = 7

_GOOD_MORNING = ("good morning", "gud morning", "ഗുഡ് മോർണിംഗ്", "ഗുഡ് മോണിംഗ്", "സുപ്രഭാതം", "suprabhatham",
                 "suprabhatam")
_URL = re.compile(r"(?:https?://|www\.)\S+")


def is_good_morning(text):
    """True only if that is all you said (apart from "Jarvis" and the like)."""
    words = [w for w in plain_words((text or "").replace("‌", "").replace("‍", ""))
             if w not in SOFT_WORDS]
    return " ".join(words) in _GOOD_MORNING


# ---------- when it was given (data/briefing_state.json) ----------
def _state():
    try:
        saved = json.loads(config.BRIEFING_STATE_FILE.read_text(encoding="utf-8"))
        return saved if isinstance(saved, dict) else {}
    except (OSError, ValueError):
        return {}


def _remember_state(**values):
    saved = {**_state(), **values}
    try:
        config.BRIEFING_STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        config.BRIEFING_STATE_FILE.write_text(json.dumps(saved), encoding="utf-8")
    except OSError as e:
        print(f"[DAS] Could not save the briefing state ({type(e).__name__}).")


def is_due(moment=None):
    """Should the first wake now be followed by the briefing?"""
    moment = moment or when.now()
    return (config.BRIEFING_AUTO
            and config.BRIEFING_FROM_HOUR <= moment.hour < config.BRIEFING_UNTIL_HOUR
            and _state().get("given") != moment.date().isoformat())


def mark_given(moment=None):
    _remember_state(given=(moment or when.now()).date().isoformat())


def github_notice(today=None):
    """A banner about the GitHub token, or "". No network."""
    saved = _state()
    run = "Run: python -m backend.briefing.github_login"
    if saved.get("github_expired"):
        return f"The GitHub token no longer works. {run}"
    try:
        left = (date.fromisoformat(saved["github_ends"]) - (today or date.today())).days
    except (KeyError, TypeError, ValueError):
        return ""
    return f"The GitHub token ends in {max(0, left)} days. {run}" if left <= WARN_TOKEN_DAYS else ""


# ---------- gathering ----------
def _clean(text):
    """Outside text, made fit to be read out: no links, no control characters, short."""
    text = _URL.sub("a link", "".join(c for c in text if c.isprintable()))
    text = " ".join(text.split()).strip(" .")
    return text if len(text) <= SUBJECT_CHARS else text[:SUBJECT_CHARS].rstrip() + "..."


def _events(moment):
    zone = ZoneInfo(config.TIMEZONE)
    start = datetime.combine(moment.date(), datetime.min.time(), tzinfo=zone)
    found = []
    for event in mail_calendar.events_between(start, start + timedelta(days=1)):
        begins = event.get("start", {}).get("dateTime")
        found.append((datetime.fromisoformat(begins).astimezone(zone) if begins else None,
                      _clean(event.get("summary") or "an event without a title")))
    return found


def job_query():
    parts = [f"from:{sender}" for sender in config.JOB_SENDERS] + [f"subject:{word}" for word in _JOB_SUBJECTS]
    return "is:unread newer_than:2d -category:promotions -category:social {" + " ".join(parts) + "}"


def _mail():
    """(job mails, important mails that are not job mails), each (how many, [(sender, subject)])."""
    job_ids, job_rows = mail_calendar.mail_headers(job_query(), read=SHOWN_JOBS)
    ids, rows = mail_calendar.mail_headers(IMPORTANT_QUERY, read=SHOWN_MAILS + SHOWN_JOBS)
    others = [(sender, subject) for number, sender, subject in rows if number not in job_ids]
    jobs = [(sender, subject) for _, sender, subject in job_rows]
    return ((len(job_ids), jobs), (len([i for i in ids if i not in job_ids]), others[:SHOWN_MAILS]))


def _github():
    token = github.read_token()
    if not token:
        return None                                   # not set up: say nothing
    try:
        items, ends = github.notifications(token)
    except github.GitHubError as e:
        if "expired" in str(e):
            _remember_state(github_expired=True)
        raise
    _remember_state(github_expired=False, github_ends=ends.isoformat() if ends else None)
    return items


def _reminders(moment):
    rows = [(when.from_iso(row["due_at"]), row) for row in everyday_db.alerts("pending")
            if row["kind"] in ("reminder", "alarm")]
    return sorted(((due, row["kind"], row["text"]) for due, row in rows
                   if due.date() == moment.date() and due >= moment), key=lambda item: item[0])


def short_reason(error):
    """The error type and a short reason, for the log. Never mail text, subjects or addresses:
    only our own error messages are quoted (they are written without private text)."""
    name = type(error).__name__
    if isinstance(error, (ToolError, github.GitHubError)):
        first = str(error).split(". ")[0].strip().rstrip(".")
        words = ["(address)" if "@" in word else word for word in first.split()]
        reason = " ".join(words)[:REASON_CHARS]
    elif isinstance(error, TimeoutError):
        reason = "timed out"
    elif isinstance(error, OSError):
        reason = "network error"
    else:
        reason = ""
    return f"{name}: {reason}" if reason else name


def gather(moment):
    """{source: what it found, None if it is not set up, FAILED or LOGIN_EXPIRED}"""
    sources = {"weather": weather.today_numbers, "events": lambda: _events(moment), "mail": _mail,
               "github": _github, "reminders": lambda: _reminders(moment)}
    results = {}
    left_out = set()             # still running at the deadline
    lock = threading.Lock()

    def run(name, work):
        started = time.monotonic()
        problem = None
        try:
            value = work()
        except google_auth.GoogleLoginExpired as e:
            value, problem = LOGIN_EXPIRED, short_reason(e)
        except Exception as e:
            value, problem = FAILED, short_reason(e)
        with lock:
            late = name in left_out
            if not late:
                results[name] = value
        if late:                 # printed long after the summary line, so say that it is late
            print(f"[DAS] Briefing: {name} finished late after {time.monotonic() - started:.1f} s: "
                  f"{problem or 'ok, but not used'}.")
        elif problem:
            print(f"[DAS] Briefing: {name} did not work ({problem}).")

    threads = [threading.Thread(target=run, args=item, name=f"briefing-{item[0]}", daemon=True)
               for item in sources.items()]
    for thread in threads:
        thread.start()
    deadline = time.monotonic() + config.BRIEFING_SOURCE_SECONDS
    for thread in threads:
        thread.join(max(0.0, deadline - time.monotonic()))
    with lock:
        for name in sources:
            if name not in results:
                left_out.add(name)
                print(f"[DAS] Briefing: {name} gave no answer in {config.BRIEFING_SOURCE_SECONDS:g} s (left out).")
        return {name: results.get(name, FAILED) for name in sources}


# ---------- wording ----------
_CONDITIONS_ML = ((0, "തെളിഞ്ഞ ആകാശം"), (2, "ഭാഗികമായി മേഘാവൃതം"), (3, "മേഘാവൃതം"), (48, "മൂടൽമഞ്ഞ്"),
                  (57, "ചാറ്റൽമഴ"), (67, "മഴ"), (77, "മഞ്ഞ്"), (82, "ഇടവിട്ട മഴ"), (86, "മഞ്ഞുവീഴ്ച"),
                  (99, "ഇടിമിന്നലോടെ മഴ"))
_FAILED_NAMES = {"en-IN": {"weather": "the weather", "events": "your calendar", "mail": "your mail",
                           "github": "GitHub", "reminders": "your reminders"},
                 "ml-IN": {"weather": "കാലാവസ്ഥ", "events": "കലണ്ടർ", "mail": "മെയിൽ", "github": "GitHub",
                           "reminders": "ഓർമ്മപ്പെടുത്തലുകൾ"}}


def _plural(n, word):
    return f"{n} {word}{'' if n == 1 else 's'}"


def _failed(name, ml):
    if ml:
        return f"{_FAILED_NAMES['ml-IN'][name]} എനിക്ക് കിട്ടിയില്ല."
    return f"I couldn't reach {_FAILED_NAMES['en-IN'][name]}."


def _login_expired(ml):
    if ml:
        return "ഗൂഗിൾ സൈൻ-ഇൻ കാലഹരണപ്പെട്ടു, ദയവായി വീണ്ടും ലോഗിൻ ചെയ്യൂ."
    return "Google sign-in expired, please re-login."


def _mails(rows, ml):
    code = "ഒരു സെക്യൂരിറ്റി കോഡ്" if ml else "a security code"
    return [f"{_clean(sender)}: {code if subject is None else _clean(subject) or '-'}."
            for sender, subject in rows]


def sections(found, moment, ml):
    """[(opening sentence, [one sentence per item], [extra lines only for the screen])]"""
    say_time = spoken_time_malayalam if ml else spoken_time
    parts = [(f"സുപ്രഭാതം. ഇന്ന് {moment.day}/{moment.month}." if ml
              else f"Good morning. It's {moment:%A}, {moment.day} {moment:%B}.", [], [])]

    sky = found["weather"]
    if sky == FAILED:
        parts.append((_failed("weather", ml), [], []))
    elif ml:
        words = next((w for limit, w in _CONDITIONS_ML if sky["code"] <= limit), "")
        parts.append((f"ഇപ്പോൾ {sky['now']} ഡിഗ്രി, {words}. കൂടിയ ചൂട് {sky['high']}, മഴയ്ക്ക് "
                      f"{sky['rain']} ശതമാനം സാധ്യത.", [], []))
    else:
        parts.append((f"{sky['place']}: {sky['now']} degrees, {weather.condition(sky['code'])}, up to "
                      f"{sky['high']}, rain chance {sky['rain']} percent.", [], []))

    events = found["events"]
    if LOGIN_EXPIRED in (events, found["mail"]):      # once, even if both Google sources hit it
        parts.append((_login_expired(ml), [], []))
    if events == LOGIN_EXPIRED:
        pass
    elif events == FAILED:
        parts.append((_failed("events", ml), [], []))
    elif not events:
        parts.append(("ഇന്ന് കലണ്ടറിൽ ഒന്നുമില്ല." if ml else "No events today.", [], []))
    else:
        items = [f"{say_time(at) if at else ('ദിവസം മുഴുവൻ' if ml else 'All day')}, {title}."
                 for at, title in events]
        lead = f"ഇന്ന് {len(events)} പരിപാടി." if ml else f"{_plural(len(events), 'event')} today."
        parts.append((lead, items[:SHOWN_EVENTS], items[SHOWN_EVENTS:]))

    reminders = found["reminders"]
    if reminders == FAILED:
        parts.append((_failed("reminders", ml), [], []))
    elif reminders:
        alarm = "അലാറം" if ml else "an alarm"
        items = [f"{say_time(due)}, {_clean(text) if kind == 'reminder' and text else alarm}."
                 for due, kind, text in reminders]
        lead = f"ഇന്ന് {len(items)} ഓർമ്മപ്പെടുത്തൽ." if ml else f"{_plural(len(items), 'reminder')} today."
        parts.append((lead, items[:SHOWN_REMINDERS], items[SHOWN_REMINDERS:]))

    mail = found["mail"]
    if mail == LOGIN_EXPIRED:
        pass
    elif mail == FAILED:
        parts.append((_failed("mail", ml), [], []))
    else:
        (job_count, jobs), (count, important) = mail
        if not count:
            parts.append(("പുതിയ പ്രധാന മെയിൽ ഇല്ല." if ml else "No important new mail.", [], []))
        else:
            lead = f"{count} പ്രധാന മെയിൽ." if ml else f"{_plural(count, 'important mail')}."
            parts.append((lead, _mails(important, ml), []))
        if job_count:
            lead = f"ജോലിയുമായി ബന്ധപ്പെട്ട {job_count} മെയിൽ." if ml else f"{_plural(job_count, 'job mail')}."
            parts.append((lead, _mails(jobs, ml), []))

    news = found["github"]
    if news == FAILED:
        parts.append((_failed("github", ml), [], []))
    elif news:
        lead = f"GitHub-ൽ {len(news)} അറിയിപ്പ്." if ml else f"{_plural(len(news), 'GitHub notification')}."
        parts.append((lead, [f"{item['repo']}: {item['reason']}." for item in news[:SHOWN_GITHUB]],
                      # titles are outside text: on screen only
                      [f"{item['repo']}: {item['title']}." for item in news[:10]]))
    return parts


class Briefing:
    def __init__(self, sentences, full_text, counts):
        self.sentences = sentences          # what is said
        self.full_text = full_text          # shown too, if something was left out of the speech
        self.counts = counts                # for the log: no words of yours


def fit(parts, lang):
    """Keep the speech under the budget by dropping items (from the longest, latest section)."""
    spoken = [list(items) for _, items, _ in parts]

    def length():
        return sum(len(lead) + 1 for lead, _, _ in parts) + sum(len(s) + 1 for items in spoken for s in items)

    dropped = 0
    while length() > config.BRIEFING_MAX_CHARS - (40 if dropped else 0):
        longest = max(reversed(spoken), key=len)
        if not longest:
            break
        longest.pop()
        dropped += 1
    sentences = []
    for (lead, _, _), items in zip(parts, spoken):
        sentences += [lead, *items]
    hidden = dropped + sum(len(extra) for _, _, extra in parts)
    if hidden:
        sentences.append("ബാക്കി സ്ക്രീനിലുണ്ട്." if lang == "ml-IN" else "There is more on screen.")
    full = " ".join(" ".join([lead, *items, *extra]) for lead, items, extra in parts) if hidden else ""
    return sentences, full


def build(lang="en-IN", moment=None):
    moment = moment or when.now()
    found = gather(moment)
    sentences, full = fit(sections(found, moment, lang == "ml-IN"), lang)
    counts = ", ".join(f"{name} {value if value in (FAILED, LOGIN_EXPIRED) else 'off' if value is None else 'ok'}"
                       for name, value in found.items())
    return Briefing(sentences, full, counts)


# ---------- "what does my day look like" ----------
def briefing_tool(ctx):
    """DAS says it itself: the model is only told that it was given."""
    made = build(ctx.lang)
    for sentence in made.sentences:
        ctx.speak(sentence)
    ctx.full_caption = made.full_text
    ctx.end_reply = True
    mark_given()
    print(f"[DAS] Briefing: {made.counts}.")
    return "Sahayi gave the briefing. Say nothing more."


TOOLS = [
    Tool(
        name="briefing", group="briefing", risk="read", icon="calendar", func=briefing_tool, private=True,
        wants_ctx=True,
        description=("The day's briefing (events, reminders, mail, GitHub, weather), spoken by Sahayi itself. "
                     "For 'what does my day look like'."),
        parameters={"type": "object", "properties": {}},
        describe=lambda a: "Give the daily briefing",
    ),
]
