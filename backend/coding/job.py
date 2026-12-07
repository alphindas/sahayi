"""The one background coding job: start it, watch the time, cancel it, and report what changed.

The process is put in a Windows "job object" that kills the whole tree (claude, bash, pytest)
when it is closed, and Windows closes it if DAS dies. So no claude process is ever orphaned.

Nothing here prints your task or Claude's words: only project, level, seconds and counts.
"""

import ctypes
import hashlib
import subprocess
import tempfile
import threading
import time
from ctypes import wintypes
from datetime import datetime
from pathlib import Path

from backend import config
from backend.coding import command
from backend.tools.base import ToolError

SCREEN_CHARS = 6000
MAX_FILES_SHOWN = 30


# ---------- the Windows job object ----------
class _Basic(ctypes.Structure):
    _fields_ = [("PerProcessUserTimeLimit", ctypes.c_longlong), ("PerJobUserTimeLimit", ctypes.c_longlong),
                ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD)]


class _Extended(ctypes.Structure):
    _fields_ = [("Basic", _Basic), ("IoInfo", ctypes.c_ulonglong * 6), ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t)]


_KILL_ON_CLOSE = 0x2000
_EXTENDED_INFORMATION = 9


class ProcessTree:
    """Everything the started process starts. close() kills whatever is still running."""

    def __init__(self, process):
        self.process = process
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateJobObjectW.restype = wintypes.HANDLE
        kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        kernel.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        self._kernel = kernel
        self._lock = threading.Lock()
        info = _Extended()
        info.Basic.LimitFlags = _KILL_ON_CLOSE
        self._handle = kernel.CreateJobObjectW(None, None)
        ok = (self._handle
              and kernel.SetInformationJobObject(self._handle, _EXTENDED_INFORMATION, ctypes.byref(info),
                                                 ctypes.sizeof(info))
              and kernel.AssignProcessToJobObject(self._handle, int(process._handle)))
        if not ok and process.poll() is None:
            process.kill()
            raise ToolError("Windows would not let Sahayi control the process, so nothing was started.")

    def kill(self):
        with self._lock:
            if self._handle:
                self._kernel.TerminateJobObject(self._handle, 1)

    def close(self):
        with self._lock:
            if self._handle:
                self._kernel.CloseHandle(self._handle)
                self._handle = None


# ---------- what changed ----------
def snapshot(path):
    """{file: (git status, content hash)} of everything not as committed, and HEAD."""
    out = command.git(path, "status", "--porcelain", "-z", "--untracked-files=all") or ""
    entries = iter(e for e in out.split("\0") if e)
    files = {}
    for entry in entries:
        status, name = entry[:2], entry[3:]
        if status[0] in "RC":
            next(entries, None)                     # the old name of a rename
        try:
            digest = hashlib.sha1((Path(path) / name).read_bytes()).hexdigest()
        except OSError:
            digest = ""
        files[name] = (status.strip(), digest)
    return files, (command.git(path, "rev-parse", "HEAD") or "").strip()


def changes(before, after):
    """(["M  a.py", ...] changed during the job, how many were already changed and untouched)."""
    changed = [f"{status} {name}" for name, (status, digest) in after.items() if before.get(name) != (status, digest)]
    changed += [f"restored {name}" for name in before if name not in after]
    untouched = sum(1 for name, value in after.items() if before.get(name) == value)
    return sorted(changed), untouched


# ---------- the job ----------
class Manager:
    def __init__(self):
        self.done_event = threading.Event()         # a finished job waits to be told
        self._lock = threading.Lock()
        self._job = None                            # the running job
        self._finished = None                       # its report, until DAS has said it
        self.last = None                            # the latest report, for "is it done?"

    def running(self):
        """{"project", "access", "seconds"} or None."""
        with self._lock:
            job = self._job
        if job is None:
            return None
        return {"project": job["project"], "access": job["access"], "seconds": time.monotonic() - job["started"]}

    def start(self, project, path, task, access, lang="en-IN", silent=False, args=None):
        """args: the command to run (tests give their own). Raises ToolError."""
        with self._lock:
            if self._job is not None:
                raise ToolError(f"A coding job on {self._job['project']} is already running, for "
                                f"{(time.monotonic() - self._job['started']) / 60:.0f} minutes. One at a time.")
            args = args or command.build(path, access, lang)
            job = {"project": project, "path": path, "access": access, "lang": lang, "silent": silent,
                   "started": time.monotonic(), "before": snapshot(path), "cancelled": False}
            job["out"] = tempfile.TemporaryFile()
            with tempfile.TemporaryFile() as given:
                given.write(task.encode("utf-8"))
                given.seek(0)
                try:                                # files, not pipes: nothing can hang on a full pipe
                    job["process"] = subprocess.Popen(
                        args, cwd=path, stdin=given, stdout=job["out"], stderr=subprocess.DEVNULL,
                        env=command.child_env(path), creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                except OSError as e:
                    job["out"].close()
                    raise ToolError(f"Claude Code could not be started ({type(e).__name__}).") from None
            job["tree"] = ProcessTree(job["process"])
            job["thread"] = threading.Thread(target=self._watch, args=(job,), name="coding-job", daemon=True)
            self._job = job
            job["thread"].start()
        print(f"[DAS] Coding job started: {project}, level {access}.")

    def _watch(self, job):
        timed_out = False
        try:
            job["process"].wait(timeout=config.CODE_TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired:
            timed_out = True
        job["tree"].kill()                          # also anything it left running
        try:
            job["process"].wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass
        job["tree"].close()
        try:
            report = self._report(job, timed_out)
        except Exception as e:                      # a report must always come
            print(f"[DAS] Coding job report failed ({type(e).__name__}).")
            report = {"project": job["project"], "access": job["access"], "lang": job["lang"],
                      "silent": job["silent"], "outcome": "failed", "seconds": 0, "text": "", "spoken": "",
                      "denied": 0, "files": [], "untouched": 0, "head_moved": False}
        job["report"] = report
        report["ended"] = time.time()               # the dashboard says "12 min ago"
        with self._lock:
            self._job = None
            self.last = report
            if not job["cancelled"]:                # a cancelled job is told by whoever cancelled it
                self._finished = report
                self.done_event.set()

    def _report(self, job, timed_out):
        job["out"].seek(0)
        answer = command.read_answer(job["out"].read().decode("utf-8", "replace"))
        job["out"].close()
        after = snapshot(job["path"])
        files, untouched = changes(job["before"][0], after[0])
        if job["cancelled"]:
            answer["outcome"] = "cancelled"
        elif timed_out:
            answer["outcome"] = "timeout"
        seconds = time.monotonic() - job["started"]
        print(f"[DAS] Coding job ended: {job['project']}, {answer['outcome']}, {seconds:.0f} s, "
              f"{len(files)} files changed.")
        report = {**answer, "project": job["project"], "access": job["access"], "lang": job["lang"],
                  "silent": job["silent"], "seconds": seconds, "files": files, "untouched": untouched,
                  "head_moved": job["before"][1] != after[1]}
        save(report)
        return report

    def take(self):
        """The finished report to tell, once."""
        with self._lock:
            report, self._finished = self._finished, None
            self.done_event.clear()
        return report

    def cancel(self):
        """Stop the running job at once. Returns its report, or None if none is running."""
        with self._lock:
            job = self._job
            if job is None:
                return None
            job["cancelled"] = True
        job["tree"].kill()
        job["thread"].join(30)
        return job.get("report")

    def shutdown(self):
        """DAS is closing."""
        if self.cancel() is not None:
            print("[DAS] The coding job was stopped because Sahayi is closing.")


manager = Manager()


# ---------- wording ----------
def _files(n, ml):
    if ml:
        return f"{n} ഫയൽ മാറി." if n else "ഒരു ഫയലും മാറിയിട്ടില്ല."
    return f"{n} file{'' if n == 1 else 's'} changed." if n else "No files changed."


def spoken(report):
    """The sentences DAS says."""
    ml = report["lang"] == "ml-IN"
    project, outcome = report["project"], report["outcome"]
    minutes = round(config.CODE_TIMEOUT_SECONDS / 60)
    lead = {
        "done": ("കോഡിംഗ് ജോലി കഴിഞ്ഞു." if ml else f"The coding job on {project} is done."),
        "turns": ("കോഡിംഗ് ജോലി അതിന്റെ പരിധിയിൽ എത്തി നിന്നു." if ml else
                  f"The coding job on {project} stopped at its turn limit."),
        "timeout": (f"കോഡിംഗ് ജോലിയുടെ {minutes} മിനിറ്റ് സമയം തീർന്നു." if ml else
                    f"The coding job on {project} ran out of time after {minutes} minutes."),
        "cancelled": ("കോഡിംഗ് ജോലി നിർത്തി." if ml else f"I stopped the coding job on {project}."),
        "failed": ("കോഡിംഗ് ജോലി നടന്നില്ല." if ml else f"The coding job on {project} did not work."),
    }[outcome]
    said = [lead]
    if outcome in ("done", "turns") and report["spoken"]:
        said.append(report["spoken"])
    said.append(_files(len(report["files"]), ml))
    if report["head_moved"]:
        said.append("ശ്രദ്ധിക്കൂ: ഈ സമയത്ത് ഒരു git commit ഉണ്ടായി." if ml else
                    "Warning: a git commit appeared during the job.")
    return said


def screen(report):
    """What the side panel shows."""
    parts = [" ".join(spoken(report))]
    if report["text"]:
        text = report["text"]
        parts.append(text if len(text) <= SCREEN_CHARS else text[:SCREEN_CHARS] + "\n[cut: see data/code/]")
    if report["files"]:
        parts.append("Changed files (not committed, check with git diff):")
        parts += [f"- {line}" for line in report["files"][:MAX_FILES_SHOWN]]
        if len(report["files"]) > MAX_FILES_SHOWN:
            parts.append(f"- and {len(report['files']) - MAX_FILES_SHOWN} more")
    if report["untouched"]:
        parts.append(f"(Already changed before the job and not touched by it: {report['untouched']}.)")
    if report["denied"]:
        parts.append(f"({report['denied']} actions were refused by the safety rules.)")
    return "\n".join(parts)


def save(report):
    """The whole answer in data/code/ (gitignored)."""
    try:
        config.CODE_OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
        name = f"{datetime.now():%Y-%m-%d-%H%M%S}-{report['project']}.md"
        (config.CODE_OUTPUT_DIR / name).write_text(screen(report), encoding="utf-8")
    except OSError as e:
        print(f"[DAS] Could not save the coding answer ({type(e).__name__}).")
