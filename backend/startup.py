"""What the loading screen shows while DAS starts: one line per real startup step.

A step is "pending", "running", "ok", "warn" (something optional is not right) or "failed".
Every change sends the WHOLE list, so a UI that connects half way simply shows it:

    {"type": "startup", "percent": 62, "done": false,
     "steps": [{"id": "wake", "label": "Wake word model", "essential": true,
                "status": "ok", "reason": null}, ...]}

done = every essential step is ok and nothing is still waiting or running. An optional step
that failed does not stop DAS from starting.

Reasons are our own short sentences plus the kind of error. Never the error's text: it can
hold file paths and your user name.

Nothing here makes DAS wait: the three checks below run on their own threads.
"""

import socket
import ssl
import threading
import time
from contextlib import contextmanager

import psutil

from backend.memory import embed
from backend.tools import google_auth

# (id, label, essential), in the order they are shown.
STEPS = (
    ("core", "Starting Sahayi core", True),
    ("network", "Network", False),
    ("wake", "Wake word model", True),
    ("speech", "Speech (mic, speaker, VAD)", True),
    ("memory", "Memory model", False),
    ("google", "Google login", False),
    ("groq", "Groq reachable", False),
    ("tools", "Tools ready", True),
)
FINISHED = ("ok", "warn", "failed")
GROQ_HOST = "api.groq.com"
DNS_SECONDS = 3
CONNECT_SECONDS = 4
MEMORY_SECONDS = 20          # after this, DAS is ready anyway and the model keeps loading


class StartupReport:
    def __init__(self, send=lambda message: None, clock=time.monotonic):
        self._send = send
        self._clock = clock
        self._began = clock()
        self._lock = threading.RLock()
        self._steps = {step: {"id": step, "label": label, "essential": essential,
                              "status": "pending", "reason": None}
                       for step, label, essential in STEPS}

    # ---------- changing a step ----------
    def begin(self, step):
        self._set(step, "running", None)

    def ok(self, step, note=None):
        self._set(step, "ok", note)

    def warn(self, step, reason):
        self._set(step, "warn", reason)

    def fail(self, step, reason):
        self._set(step, "failed", reason)

    @contextmanager
    def step(self, step, what_failed):
        """Around the code of an essential step: if it raises, show the step red, then let
        the error go on (DAS stops, and the app starts it again). The caller says ok()."""
        if self._steps[step]["status"] != "running":
            self.begin(step)
        try:
            yield
        except Exception as e:
            self.fail(step, f"{what_failed} ({type(e).__name__})")
            raise

    def warn_if_running(self, step, reason):
        with self._lock:
            if self._steps[step]["status"] == "running":
                self.warn(step, reason)

    def _set(self, step, status, reason):
        with self._lock:
            row = self._steps[step]
            if (row["status"], row["reason"]) == (status, reason):
                return
            row["status"], row["reason"] = status, reason
            if status in FINISHED:      # the same moment is in logs/backend.log, to compare
                extra = f" ({reason})" if reason else ""
                print(f"[DAS] startup: {step} {status}{extra} at {self._clock() - self._began:.1f} s")
            self._send(self.message())

    # ---------- reading ----------
    def message(self):
        with self._lock:
            steps = [dict(row) for row in self._steps.values()]
        finished = sum(row["status"] in FINISHED for row in steps)
        done = all(row["status"] == "ok" if row["essential"] else row["status"] in FINISHED
                   for row in steps)
        return {"type": "startup", "percent": round(100 * finished / len(steps)),
                "done": done, "steps": steps}


# ---------- the three checks (no API request, no tokens, no quota) ----------

def _adapter_is_up():
    return any(card.isup and "loopback" not in name.lower()
               for name, card in psutil.net_if_stats().items())


def _name_resolves(host, seconds):
    """getaddrinfo has no time limit of its own, so it gets a thread we stop waiting for."""
    found = []

    def look():
        try:
            socket.getaddrinfo(host, 443)
            found.append(True)
        except OSError:
            pass

    thread = threading.Thread(target=look, name="dns-check", daemon=True)
    thread.start()
    thread.join(seconds)
    return bool(found)


def _tls_connects(host, seconds):
    """Open a secure connection and close it again. Nothing is asked of Groq."""
    context = ssl.create_default_context()
    with socket.create_connection((host, 443), timeout=seconds) as plain:
        with context.wrap_socket(plain, server_hostname=host):
            return True


def check_network(report):
    if _adapter_is_up() and _name_resolves(GROQ_HOST, DNS_SECONDS):
        report.ok("network")
    else:
        report.warn("network", "Offline: local voice only")


def check_groq(report):
    try:
        _tls_connects(GROQ_HOST, CONNECT_SECONDS)
    except OSError as e:
        report.warn("groq", f"Can't reach Groq; answers fail until online ({type(e).__name__})")
    else:
        report.ok("groq")


def check_google(report):
    """Looks only at what is stored on this PC."""
    if not google_auth.is_connected():
        report.warn("google", "Not connected: no mail or calendar")
        return
    notice = google_auth.login_notice()
    if notice:
        age = google_auth.login_age_days()
        report.warn("google", "Login has probably ended" if age >= 7 else "Login ends soon")
    else:
        report.ok("google")


def run_checks(report):
    """Start the network, Groq and Google checks side by side."""
    for step, check in (("network", check_network), ("groq", check_groq), ("google", check_google)):
        report.begin(step)

        def work(step=step, check=check):
            try:
                check(report)
            except Exception as e:
                report.warn(step, f"Could not check ({type(e).__name__})")

        threading.Thread(target=work, name=f"startup-{step}", daemon=True).start()


def load_memory_model(report, then):
    """Load the memory search model in the background, and say how it went."""
    if not embed.is_installed():
        report.warn("memory", "Basic search (model not downloaded)")
        return
    report.begin("memory")

    def loaded():
        report.ok("memory")
        then()

    embed.load_in_background(
        then=loaded, failed=lambda: report.warn("memory", "Basic search (model did not load)"))
    timer = threading.Timer(MEMORY_SECONDS, report.warn_if_running,
                            ("memory", "Still loading in the background"))
    timer.daemon = True
    timer.start()
