"""The voice tools for "Ask Claude Code to...". The safety rules are in backend/coding/.

- Only when YOUR words name Claude.
- "read" starts at once. "edit" and "run" always ask first, and the question says how many
  files are already uncommitted, because the job's changes will sit next to them.
- The job runs in the background; DAS tells you the result when it is idle.
"""

from backend.coding import command, job
from backend.tools.base import Tool, ToolError

# "cloud code" is how speech-to-text often writes "Claude Code".
_CLAUDE_WORDS = ("claude", "cloud code", "clod code", "ക്ലോഡ്", "ക്ലൗഡ് കോഡ്")
MAX_TASK_CHARS = 1500
ALLOWED_TEXT = {"read": "only read the files", "edit": "edit files",
                "run": "edit files and run git status, diff, log, ls, pytest and npm test"}


def _short(text, limit=120):
    return text if len(text) <= limit else text[:limit].rstrip() + "..."


def check_words(args, ctx):
    if not any(word in (ctx.user_text or "").casefold() for word in _CLAUDE_WORDS):
        raise ToolError("The user did not ask for Claude Code, so nothing was started.")
    return args


def prepare(args):
    task = " ".join(args["task"].split())
    if not task:
        raise ToolError("What should Claude Code do?")
    running = job.manager.running()
    if running:
        raise ToolError(f"A coding job on {running['project']} is already running, for "
                        f"{running['seconds'] / 60:.0f} minutes. Only one at a time. Tell the user.")
    access = args["access"]
    name, path = command.find_project(args["project"])
    command.build(path, access)                    # fail before asking, not after the yes
    uncommitted = 0 if access == "read" else len(job.snapshot(path)[0])
    return {"project": name, "path": path, "task": task, "access": access, "uncommitted": uncommitted}


def describe(a):
    text = f"ask Claude Code, in {a['project']}, to {_short(a['task'])}. It may {ALLOWED_TEXT[a['access']]}"
    if a["uncommitted"]:
        files = "file" if a["uncommitted"] == 1 else "files"
        text += f". {a['path']} has {a['uncommitted']} uncommitted {files}; continue"
    return text


def details(a):
    return "\n".join([
        f"Folder: {a['path']}", f"Task: {a['task']}", f"Allowed: {ALLOWED_TEXT[a['access']]}",
        "Blocked: commit, push, delete, network, installing, secrets and ignored files.",
        f"Uncommitted files now: {a['uncommitted']}",
        "Nothing will be committed: check the changes with git diff.",
        *(["Running tests runs the project's own code."] if a["access"] == "run" else [])])


def ask_claude_code(project, path, task, access, uncommitted, ctx):
    job.manager.start(project, path, task, access, ctx.lang, ctx.silent)
    return (f"Claude Code has started on {project} in the background. Sahayi will tell the user the result when it "
            "is done. Say only that it has started.")


def coding_job_status():
    running = job.manager.running()
    if running:
        minutes = int(running["seconds"] // 60)
        long = f"{minutes} minute{'' if minutes == 1 else 's'}" if minutes else f"{running['seconds']:.0f} seconds"
        return f"Not done yet: the coding job on {running['project']} has been running for {long}."
    if job.manager.done_event.is_set():
        return "The coding job is done. Sahayi will give the summary as soon as this conversation is over."
    last = job.manager.last
    if last:
        return (f"No coding job is running. The last one, on {last['project']}, ended as {last['outcome']}. "
                f"Files changed: {len(last['files'])}.")
    return "No coding job is running."


def cancel_coding_job(ctx):
    report = job.manager.cancel()
    if report is None:
        return "No coding job is running, so there was nothing to stop."
    ctx.full_caption = job.screen(report)
    return (f"The coding job on {report['project']} was stopped. Files changed so far: {len(report['files'])}. "
            "They are listed on screen and are not committed. Tell the user that.")


TOOLS = [
    Tool(
        name="ask_claude_code", group="code", risk="local", icon="code", func=ask_claude_code, wants_ctx=True,
        sends_out=True, clarify=check_words, prepare=prepare, must_ask=lambda a: a["access"] != "read",
        description=("Only when the user says Claude: run Claude Code in one of their projects, in the "
                     "background. project: its name. task: what to do, in their words. access: 'read' to look "
                     "or explain, 'edit' to change files, 'run' to also run tests."),
        parameters={"type": "object", "properties": {
            "project": {"type": "string", "maxLength": 60},
            "task": {"type": "string", "maxLength": MAX_TASK_CHARS},
            "access": {"type": "string", "enum": list(command.ACCESS)}},
            "required": ["project", "task", "access"]},
        describe=describe, details=details,
    ),
    Tool(
        name="coding_job_status", group="code", risk="read", icon="code", func=coding_job_status,
        description="Is the coding job done? Whether it is running and for how long.",
        parameters={"type": "object", "properties": {}},
        describe=lambda a: "Check the coding job",
    ),
    Tool(
        # risk "read" on purpose: stopping must never wait for a yes.
        name="cancel_coding_job", group="code", risk="read", icon="code", func=cancel_coding_job, wants_ctx=True,
        description="Stop the running coding job at once.",
        parameters={"type": "object", "properties": {}},
        describe=lambda a: "Stop the coding job",
    ),
]
