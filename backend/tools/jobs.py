"""The job agent's voice tools. The work is in backend/jobs/.

"job 2" is item 2 of the last list shown. prepare_application always asks first, naming the
title and company, before anything goes to Groq. Nothing is ever sent or applied.
"""

from backend.jobs import find, resume, sources, tailor, tracker
from backend.tools.base import Tool, ToolError

SPOKEN = 3


def _short(text, limit=60):
    """Job text is outside text: printable characters only, and short."""
    text = " ".join("".join(c for c in str(text) if c.isprintable()).split())
    return text if len(text) <= limit else text[:limit].rstrip() + "..."


def find_jobs(ctx):
    resume.load()                                  # say what is missing before "looking now"
    ml = ctx.lang == "ml-IN"
    seconds = sources.expected_seconds()
    if ctx.speak:
        ctx.speak(f"ഇപ്പോൾ നോക്കുന്നു, ഏകദേശം {seconds} സെക്കൻഡ്." if ml else f"Looking now, about {seconds} seconds.")
    found = find.run()
    top = found["top"]
    if not top:
        said = ["പറ്റിയ പുതിയ ജോലി കണ്ടില്ല." if ml else "I found no new matching jobs."]
    else:
        said = [f"{found['matched']} ജോലികൾ കണ്ടു. മികച്ചവ:" if ml else
                f"I found {found['matched']} matching jobs. The best:"]
        said += [f"{number}: {_short(one['title'])}, {_short(one['company'], 30)}, {one['score']}."
                 for number, one in enumerate(top[:SPOKEN], start=1)]
    if found["failed"]:
        said.append(f"{', '.join(found['failed'])}: no answer.")
    if not ctx.speak:
        return find.screen_text(found)
    for sentence in said:
        ctx.speak(sentence)
    ctx.full_caption = find.screen_text(found)
    ctx.end_reply = True
    return "Sahayi told the user the jobs. Say nothing more."


def list_jobs(status="", ctx=None):
    rows = tracker.with_status(status)[:find.SHOWN]
    if not rows:
        return f"No {status + ' ' if status else ''}jobs are saved yet."
    tracker.show([row["id"] for row in rows])      # "job N" now means this list
    if ctx is not None:
        ctx.full_caption = "\n".join(find.line(n, row) for n, row in enumerate(rows, start=1))
    return "\n".join(f"{n}. {_short(row['title'])}, {_short(row['company'], 30)}, score {row['score']}, "
                     f"{row['status']}" for n, row in enumerate(rows, start=1))


def _chosen(number):
    row = tracker.shown_job(number)
    if row is None:
        raise ToolError(f"There is no job {number} in the last list. Ask to find or list jobs first.")
    return {"job_id": row["id"], "title": _short(row["title"]), "company": _short(row["company"], 40)}


def prepare_application(job_id, title, company):
    row = tracker.get(job_id)
    made = tailor.prepare(row)
    tracker.set_folder(job_id, made["folder"])
    try:
        import pyperclip
        pyperclip.copy(made["email"])
        clipboard = "The recruiter email is on the clipboard."
    except Exception:
        clipboard = "The email could not be copied to the clipboard."
    match = "" if made["match"] is None else f" Keyword match {made['match']} percent."
    missing = f" Not covered: {', '.join(made['missing'][:5])}." if made["missing"] else ""
    return (f"Ready to review in the folder jobs/{made['folder'].name}: resume, email and LinkedIn message for "
            f"{title} at {company}.{match}{missing} {clipboard} Nothing was sent or applied. "
            f"{made['changes']} changes are listed in report.txt.")


def update_job(job_id, title, company, status, lang="en-IN"):
    due = tracker.set_status(job_id, status, lang)
    reminder = f" A follow-up reminder is set for {due:%A, %d %B} at 10 AM." if due else ""
    return f"Marked {title} at {company} as {status}.{reminder}"


_NUMBER = {"type": "integer", "minimum": 1, "maximum": 50}

TOOLS = [
    Tool(
        name="find_jobs", group="jobs", risk="read", icon="jobs", func=find_jobs, wants_ctx=True,
        description="Search for new jobs that fit the user's resume. Sahayi says the result itself.",
        parameters={"type": "object", "properties": {}},
        describe=lambda a: "Search for jobs",
    ),
    Tool(
        name="list_jobs", group="jobs", risk="read", icon="jobs", func=list_jobs, wants_ctx=True,
        description="The saved jobs, numbered, best first. status: leave out for all.",
        parameters={"type": "object", "properties": {"status": {"type": "string", "enum": list(tracker.STATUSES)}}},
        describe=lambda a: "List saved jobs", untrusted_output=True, source=lambda a: "job postings",
    ),
    Tool(
        name="prepare_application", group="jobs", risk="local", icon="jobs", func=prepare_application,
        description=("Write the tailored resume, recruiter email and LinkedIn message for one job. job: its "
                     "number in the last list. Nothing is sent."),
        parameters={"type": "object", "properties": {"job": _NUMBER}, "required": ["job"]},
        prepare=lambda a: _chosen(a["job"]), must_ask=lambda a: True,
        describe=lambda a: f"Prepare an application for {a['title']} at {a['company']}",
    ),
    Tool(
        name="update_job", group="jobs", risk="local", icon="jobs", func=update_job, wants_lang=True,
        description="Record what happened with a job in the last list, for example applied or rejected.",
        parameters={"type": "object", "properties": {
            "job": _NUMBER, "status": {"type": "string", "enum": list(tracker.STATUSES)}},
            "required": ["job", "status"]},
        prepare=lambda a: {**_chosen(a["job"]), "status": a["status"]},
        describe=lambda a: f"Mark {a['title']} at {a['company']} as {a['status']}",
    ),
]
