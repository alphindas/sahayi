"""Gmail and Google Calendar tools.

Reading (list_emails, read_email, list_events) is risk "read" and its text is untrusted:
anyone can send you an email or a calendar invite, so the executor wraps it as DATA and
raises the turn's "untrusted" flag.
Sending an email and creating an event are risk "external": they ALWAYS ask first.

READ ALOUD: read_email with mode "aloud" does not give the mail to the LLM at all. Code
cleans it (mail_speech.py) and DAS speaks it, in parts. Mail that looks like it carries a
security code (safety/otp.py) is never read aloud, and its text never reaches the LLM.

PRIVACY
- Nothing from your mail or calendar is ever printed or logged here. Errors name only the
  kind of problem (and an HTTP status), never a subject, an address or a body.
- The tools are marked private=True, so the voice loop also keeps the turn's spoken text
  off the console.
- The text the tools return is sent to Groq (the LLM) so it can summarise it. That is a
  known trade-off, recorded in docs/DECISIONS.md.

The approval always shows the exact address. When replying, the address is taken from the
original mail (Reply-To if it has one, as a mail program does), never from the model, and a
warning is shown if Reply-To differs from From.
"""

import base64
import html
import json
import re
from datetime import date, datetime, time, timedelta
from email.message import EmailMessage
from email.utils import getaddresses, parseaddr
from zoneinfo import ZoneInfo

from googleapiclient.errors import HttpError

from backend import config
from backend.safety.otp import looks_like_security_code
from backend.tools import google_auth, mail_speech
from backend.tools.base import Tool, ToolError
from backend.tools.contacts import load_contacts

MAX_BODY_CHARS = 4000            # the longest email DAS will send (it is also shown in full)
MAX_SUBJECT_CHARS = 200
MAX_LIST = 10
_ID = re.compile(r"^[A-Za-z0-9_-]{6,64}$")
_ADDRESS = re.compile(r"^[^\s@<>,;\"']+@[^\s@<>,;\"']+\.[^\s@<>,;\"']+$")
_NEWLINE = re.compile(r"[\r\n]")
# What "send it to myself" can arrive as.
SELF_WORDS = {"me", "myself", "self", "my self", "my email", "my own email", "my mail", "my gmail",
              "എനിക്ക്", "എനിക്ക് തന്നെ", "എനിക്കു തന്നെ", "എനിക്കുതന്നെ", "ഞാൻ", "എന്റെ", "എന്റെ ഇമെയിൽ"}
HEADERS = ["From", "Reply-To", "Subject", "Date", "Message-ID", "References"]

CODE_LINE = {"en-IN": "It looks like a security code, so I won't read it aloud.",
             "ml-IN": "ഇത് ഒരു സെക്യൂരിറ്റി കോഡ് പോലെയുണ്ട്, അതുകൊണ്ട് ഞാൻ ഇത് ഉറക്കെ വായിക്കില്ല."}


# ---------- Google calls (the only place that talks to Google) ----------
def _gmail():
    return google_auth.gmail_service()


def _calendar():
    return google_auth.calendar_service()


def _call(request):
    """Run one Google request. Any failure becomes a short ToolError with no private text."""
    try:
        return request.execute()
    except HttpError as e:
        status = getattr(e.resp, "status", 0)
        if status in (401, 403):
            raise ToolError(f"Google refused access (HTTP {status}). The login may need to be "
                            f"redone: {google_auth.LOGIN_HINT}") from None
        if status == 404:
            raise ToolError("Google could not find that item.") from None
        if status == 429:
            raise ToolError("Google says too many requests. Try again in a minute.") from None
        raise ToolError(f"Google returned an error (HTTP {status}).") from None
    except TimeoutError:                 # TimeoutError is an OSError too, so it comes first
        raise ToolError("Google did not answer in time (network).") from None
    except OSError:
        raise ToolError("Could not reach Google.") from None


def _local_zone():
    return ZoneInfo(config.TIMEZONE)


# ---------- reading mail ----------
def _header(headers, name):
    for h in headers:
        if h.get("name", "").lower() == name.lower():
            return h.get("value", "")
    return ""


def _one_line(text, limit):
    return " ".join(html.unescape(text).split())[:limit]


def list_emails(query="", max_results=5):
    gmail = _gmail()
    found = _call(gmail.users().messages().list(userId="me", q=query, maxResults=max_results))
    ids = [m["id"] for m in found.get("messages", [])]
    if not ids:
        return "(no emails found)"
    lines = []
    for number, message_id in enumerate(ids, start=1):
        m = _call(gmail.users().messages().get(userId="me", id=message_id, format="metadata",
                                               metadataHeaders=["From", "Subject", "Date"]))
        headers = m.get("payload", {}).get("headers", [])
        subject = _one_line(_header(headers, "Subject"), 150)
        snippet = _one_line(m.get("snippet", ""), 200)
        if looks_like_security_code(subject, snippet):
            subject, snippet = "(a security code email)", "(hidden: it looks like a security code)"
        lines.append(f"{number}. id={message_id} | From: {_one_line(_header(headers, 'From'), 120)} | "
                     f"Date: {_one_line(_header(headers, 'Date'), 40)} | "
                     f"Subject: {subject}\n"
                     f"   {snippet}")
    return "\n".join(lines)


def mail_headers(query, found_up_to=MAX_LIST, read=3):
    """For the morning briefing: (how many mails match, [(id, sender, subject)] of the first few).
    Only headers are asked for, never a body. A security-code subject comes back as None."""
    gmail = _gmail()
    found = _call(gmail.users().messages().list(userId="me", q=query, maxResults=found_up_to))
    ids = [m["id"] for m in found.get("messages", [])]
    rows = []
    for message_id in ids[:read]:
        m = _call(gmail.users().messages().get(userId="me", id=message_id, format="metadata",
                                               metadataHeaders=["From", "Subject"]))
        headers = m.get("payload", {}).get("headers", [])
        name, address = parseaddr(_header(headers, "From"))
        subject = _one_line(_header(headers, "Subject"), 150)
        if looks_like_security_code(subject, _one_line(m.get("snippet", ""), 200)):
            subject = None
        rows.append((message_id, _one_line(name or address, 60), subject))
    return ids, rows


def _decode(data):
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8", errors="replace")


def extract_body(payload):
    """Plain text of a Gmail message payload, and the names of its attachments.
    Prefers text/plain; falls back to the HTML turned into text."""
    plain, html_parts, attachments = [], [], []

    def walk(part):
        name = part.get("filename")
        if name:
            attachments.append(name)
            return
        mime = part.get("mimeType", "")
        data = part.get("body", {}).get("data")
        if data and mime == "text/plain":
            plain.append(_decode(data))
        elif data and mime == "text/html":
            html_parts.append(_decode(data))
        for child in part.get("parts", []) or []:
            walk(child)

    walk(payload)
    if plain:
        text = "\n".join(plain)
    elif html_parts:
        from backend.tools.web import page_to_text
        text = page_to_text("\n".join(html_parts))
    else:
        text = ""
    return text.strip(), attachments


def read_email(email_id, mode="summary", ctx=None):
    if not _ID.match(email_id):
        raise ToolError("That is not a valid email id. Use an id from list_emails.")
    m = _call(_gmail().users().messages().get(userId="me", id=email_id, format="full"))
    payload = m.get("payload", {})
    headers = payload.get("headers", [])
    body, attachments = extract_body(payload)
    secret = looks_like_security_code(_header(headers, "Subject"), body)
    if mode == "aloud":
        return _read_aloud(headers, body, attachments, secret, ctx)
    if secret:
        return (f"From: {_header(headers, 'From')}\n\nThis email looks like it contains a security "
                "code, so Sahayi does not read it aloud. Its subject and text are withheld.")
    lines = [f"From: {_header(headers, 'From')}"]
    if _header(headers, "Reply-To"):
        lines.append(f"Reply-To: {_header(headers, 'Reply-To')}")
    lines += [f"To: {_header(headers, 'To')}", f"Date: {_header(headers, 'Date')}",
              f"Subject: {_header(headers, 'Subject')}"]
    if attachments:
        lines.append(f"Attachments (not opened): {', '.join(attachments[:5])}")
    lines += ["", body or "(no readable text)"]
    return "\n".join(lines)


def _read_aloud(headers, body, attachments, secret, ctx):
    """DAS says the mail itself. The LLM only hears that it was done."""
    if ctx is None or ctx.read_aloud is None:
        raise ToolError("Reading aloud is not available here.")
    ctx.end_reply = True                      # DAS has said all there is to say
    if secret:
        ctx.speak(CODE_LINE.get(ctx.lang, CODE_LINE["en-IN"]))
        return "NOT read aloud: it looks like a security code. The user has been told. Add nothing."
    name, address = parseaddr(_header(headers, "From"))
    subject = _one_line(_header(headers, "Subject"), MAX_SUBJECT_CHARS) or "none"
    intro = f"From {_one_line(name or address, 80) or 'an unknown sender'}. Subject: {subject.rstrip('.')}."
    if attachments:
        intro += " It has an attachment." if len(attachments) == 1 else f" It has {len(attachments)} attachments."
    words = ctx.read_aloud(mail_speech.parts_to_read(intro, body))
    return f"Read aloud to the user ({words} words). Do not repeat or summarise it."


# ---------- sending mail ----------
def own_address():
    """The user's own address, from the Google account DAS is logged in to."""
    profile = _call(_gmail().users().getProfile(userId="me"))
    address = str(profile.get("emailAddress", "")).strip()
    if not _ADDRESS.match(address):
        raise ToolError("Google did not give the user's own email address.")
    return address


def resolve_recipient(to):
    """"me", or a contact NAME from secrets/contacts.json, as the exact address.

    An address typed by the model is never accepted: it would have been built from what
    speech-to-text heard ("alphinbas at gmail"), or copied from an email or web page."""
    to = to.strip()
    if _NEWLINE.search(to):
        raise ToolError("That recipient is not valid.")
    name = " ".join(to.casefold().split())
    if name in SELF_WORDS:
        return own_address()
    if "@" in to:
        raise ToolError("Email addresses are never taken from speech. Give a saved contact's NAME, or "
                        "'me' for the user themself. A new address has to be added by the user as "
                        "\"email\" under that name in secrets/contacts.json. Do not ask them to say it.")
    entry = load_contacts().get(name)
    if entry is None:
        raise ToolError("There is no contact with that name. The user can add it, with an \"email\", "
                        "in secrets/contacts.json. Do not ask them to say the address.")
    if not entry["email"]:
        raise ToolError("That contact is saved but has no email address. The user can add \"email\" to "
                        "it in secrets/contacts.json. Do not ask them to say the address.")
    return entry["email"]


def _single_address(header_value):
    """The first plain address in a From / Reply-To header, and how many there were."""
    found = [a for _, a in getaddresses([header_value]) if a]
    return (found[0] if found else ""), len(found)


def prepare_send(args):
    """Checks everything and works out the real recipient BEFORE the approval question."""
    body = args["body"].strip()
    if not body:
        raise ToolError("The email body is empty.")
    if len(body) > MAX_BODY_CHARS:
        raise ToolError(f"The email is too long (the limit is {MAX_BODY_CHARS} characters).")
    final = {"body": body, "subject": args.get("subject", "").strip(),
             "reply_to_id": args.get("reply_to_id", "").strip(),
             "thread_id": "", "in_reply_to": "", "references": "", "from_address": "", "warning": ""}

    if final["reply_to_id"]:
        # Replying: the recipient comes from the ORIGINAL mail, not from the model.
        if not _ID.match(final["reply_to_id"]):
            raise ToolError("That is not a valid email id. Use an id from list_emails.")
        original = _call(_gmail().users().messages().get(
            userId="me", id=final["reply_to_id"], format="metadata", metadataHeaders=HEADERS))
        headers = original.get("payload", {}).get("headers", [])
        from_address, _ = _single_address(_header(headers, "From"))
        reply_header = _header(headers, "Reply-To")
        reply_address, reply_count = _single_address(reply_header)
        address = reply_address or from_address
        if not _ADDRESS.match(address):
            raise ToolError("The original email has no address to reply to.")
        final["from_address"] = from_address
        if reply_address and reply_address.casefold() != from_address.casefold():
            final["warning"] = (f"The email came from {from_address}, but its Reply-To header says "
                                f"{reply_address}. The reply will go to {reply_address}.")
        if reply_count > 1:
            final["warning"] = (final["warning"] + " (Reply-To lists more than one address; "
                                "only the first is used.)").strip()
        final["to"] = address
        original_subject = _header(headers, "Subject")
        if not final["subject"]:
            final["subject"] = original_subject if original_subject.casefold().startswith("re:") \
                else f"Re: {original_subject}"
        message_id = _header(headers, "Message-ID")
        final["thread_id"] = original.get("threadId", "")
        final["in_reply_to"] = message_id
        final["references"] = (_header(headers, "References") + " " + message_id).strip()
    else:
        if not args.get("to"):
            raise ToolError("Who should the email go to? A contact name, or 'me', is needed.")
        final["to"] = resolve_recipient(args["to"])

    if not final["subject"]:
        raise ToolError("The email needs a subject.")
    if _NEWLINE.search(final["subject"]) or len(final["subject"]) > MAX_SUBJECT_CHARS:
        raise ToolError("That subject is not valid.")
    return final


def build_message(to, subject, body, in_reply_to="", references="", **_unused):
    message = EmailMessage()
    message["To"] = to
    message["Subject"] = subject
    if in_reply_to:
        message["In-Reply-To"] = _NEWLINE.sub(" ", in_reply_to)
        message["References"] = _NEWLINE.sub(" ", references)
    message.set_content(body)          # UTF-8, so Malayalam works
    return message


def send_email(to, subject, body, thread_id="", **headers):
    message = build_message(to, subject, body, **headers)
    raw = base64.urlsafe_b64encode(message.as_bytes()).decode("ascii")
    request_body = {"raw": raw}
    if thread_id:
        request_body["threadId"] = thread_id
    _call(_gmail().users().messages().send(userId="me", body=request_body))
    return "The email was sent."


def describe_send(a):
    words = len(a["body"].split())
    kind = "a reply" if a["reply_to_id"] else "an email"
    text = f"send {kind} to {a['to']}, subject {a['subject']!r}, {words} words"
    if a["warning"]:
        text += (f". Careful: the sender's own address is {a['from_address']}, "
                 f"but their Reply-To address is {a['to']}")
    return text


def details_send(a):
    lines = []
    if a["warning"]:
        lines.append("⚠ " + a["warning"])
        lines.append("")
    lines += [f"To: {a['to']}", f"Subject: {a['subject']}", "", a["body"]]
    return "\n".join(lines)


# ---------- calendar ----------
def _parse_local(text, zone):
    """'2026-12-03T15:00' (or with a UTC offset) -> a datetime with the right timezone."""
    try:
        moment = datetime.fromisoformat(text.strip())
    except ValueError:
        raise ToolError("The time must look like 2026-12-03T15:00 (local time).") from None
    if moment.tzinfo is None:
        return moment.replace(tzinfo=zone)
    return moment.astimezone(zone)


def prepare_event(args):
    zone = _local_zone()
    title = args["title"].strip()
    if not title or _NEWLINE.search(title):
        raise ToolError("The event needs a one-line title.")
    start = _parse_local(args["start"], zone)
    end = _parse_local(args["end"], zone) if args.get("end") else start + timedelta(hours=1)
    if end <= start:
        raise ToolError("The event must end after it starts.")
    return {"title": title, "start": start.isoformat(), "end": end.isoformat()}


def _clock_time(moment):
    """3:00 PM. These sentences are read aloud, so no 24-hour times."""
    return f"{moment.hour % 12 or 12}:{moment.minute:02d} {'AM' if moment.hour < 12 else 'PM'}"


def _nice_time(iso):
    moment = datetime.fromisoformat(iso)
    return f"{moment:%a %d %b} {_clock_time(moment)}"


def create_event(title, start, end):
    zone = config.TIMEZONE
    body = {"summary": title,
            "start": {"dateTime": start, "timeZone": zone},
            "end": {"dateTime": end, "timeZone": zone}}      # no attendees: nobody is emailed (D7)
    _call(_calendar().events().insert(calendarId="primary", body=body))
    return "The event was created."


def describe_event(a):
    return f"create the event {a['title']!r} on {_nice_time(a['start'])} until {_clock_time(datetime.fromisoformat(a['end']))}"


def details_event(a):
    return f"Title: {a['title']}\nStarts: {_nice_time(a['start'])}\nEnds: {_nice_time(a['end'])}\nCalendar: primary"


def events_between(begin, finish):
    """The primary calendar's events, as Google gives them, in order of start."""
    result = _call(_calendar().events().list(
        calendarId="primary", timeMin=begin.isoformat(), timeMax=finish.isoformat(),
        singleEvents=True, orderBy="startTime", maxResults=25))
    return result.get("items", [])


def list_events(start_date="", days=1):
    zone = _local_zone()
    try:
        first = date.fromisoformat(start_date) if start_date else datetime.now(zone).date()
    except ValueError:
        raise ToolError("The date must look like 2026-12-03.") from None
    begin = datetime.combine(first, time.min, tzinfo=zone)
    lines = []
    for event in events_between(begin, begin + timedelta(days=days)):
        start = event.get("start", {})
        end = event.get("end", {})
        if "dateTime" in start:
            when = (f"{datetime.fromisoformat(start['dateTime']).astimezone(zone):%a %d %b %H:%M}"
                    f"-{datetime.fromisoformat(end['dateTime']).astimezone(zone):%H:%M}")
        else:
            when = f"{start.get('date', '?')} (all day)"
        where = f" @ {_one_line(event['location'], 80)}" if event.get("location") else ""
        lines.append(f"{when}: {_one_line(event.get('summary', '(no title)'), 120)}{where}")
    return "\n".join(lines) or "(no events)"


# ---------- the tool list ----------
TOOLS = [
    Tool(
        name="list_emails", group="mail", risk="read", icon="mail", func=list_emails, private=True,
        description=("Search the user's Gmail. Gives id, sender, date, subject and a snippet for each "
                     "match. Gmail search words work: is:unread, newer_than:1d, from:name, "
                     "subject:word. Empty query = latest mail. Do NOT use it to find someone's address before "
                     "sending a new email: send_email only needs their name."),
        parameters={"type": "object", "properties": {
            "query": {"type": "string", "maxLength": 200},
            "max_results": {"type": "integer", "minimum": 1, "maximum": MAX_LIST}}},
        describe=lambda a: "Search the user's email",
        untrusted_output=True, source=lambda a: "email",
    ),
    Tool(
        name="read_email", group="mail", risk="read", icon="mail", func=read_email, private=True,
        wants_ctx=True,
        description=("Read one email in full. The id comes from list_emails. mode 'aloud' when the user "
                     "wants it read to them word for word: Sahayi then speaks it itself."),
        parameters={"type": "object", "properties": {
            "email_id": {"type": "string", "maxLength": 64},
            "mode": {"type": "string", "enum": ["summary", "aloud"]}}, "required": ["email_id"]},
        describe=lambda a: "Read an email",
        untrusted_output=True, source=lambda a: "email",
    ),
    Tool(
        name="send_email", group="mail", risk="external", icon="mail", func=send_email, private=True,
        description=("Send an email from the user's Gmail. The user must approve it. To reply to a "
                     "mail, give reply_to_id (from list_emails) and leave 'to' out: the address comes "
                     "from the original mail. For a new mail give 'to' and a subject, and call this at once without "
                     "searching the inbox first. 'to' is a saved contact's "
                     "NAME in English letters, or 'me' for the user themself; never an email address: "
                     "Sahayi looks it up. Write the subject and body yourself, in the user's voice."),
        parameters={"type": "object", "properties": {
            "to": {"type": "string", "maxLength": 200},
            "subject": {"type": "string", "maxLength": MAX_SUBJECT_CHARS},
            "body": {"type": "string", "maxLength": MAX_BODY_CHARS},
            "reply_to_id": {"type": "string", "maxLength": 64}}, "required": ["body"]},
        prepare=prepare_send, describe=describe_send, details=details_send,
    ),
    Tool(
        name="list_events", group="calendar", risk="read", icon="calendar", func=list_events, private=True,
        description=("List events on the user's main Google Calendar. start_date is YYYY-MM-DD "
                     "(empty = today); days is how many days to show."),
        parameters={"type": "object", "properties": {
            "start_date": {"type": "string", "maxLength": 10},
            "days": {"type": "integer", "minimum": 1, "maximum": 14}}},
        describe=lambda a: "Look at the user's calendar",
        untrusted_output=True, source=lambda a: "calendar",
    ),
    Tool(
        name="create_event", group="calendar", risk="external", icon="calendar", func=create_event,
        private=True,
        description=("Create an event on the user's main Google Calendar (no guests are invited). The "
                     "user must approve it. start and end are local time like 2026-12-03T15:00; "
                     "end is optional: leave it out or give null for a one-hour event."),
        parameters={"type": "object", "properties": {
            "title": {"type": "string", "maxLength": 200},
            "start": {"type": "string", "maxLength": 40},
            # null is allowed: the model sometimes sends "end": null, and Groq refused the
            # whole reply when the schema said "string" only. prepare_event adds one hour.
            "end": {"type": ["string", "null"], "maxLength": 40}}, "required": ["title", "start"]},
        prepare=prepare_event, describe=describe_event, details=details_event,
    ),
]
