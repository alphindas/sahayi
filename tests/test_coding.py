"""Block 5, "Ask Claude Code to...". No real claude is run: a small Python script stands in for it,
in temporary git repositories made by the tests."""

import json
import subprocess
import sys
import time

import psutil
import pytest

from backend import config, voice_loop
from backend.coding import command, job
from backend.tools.base import ToolError
from backend.tools.executor import Executor, ToolContext
from backend.turn import TurnResult


def git(repo, *args):
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                   check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path):
    """A made-up project, listed as "demo"."""
    folder = tmp_path / "demo"
    (folder / "secrets").mkdir(parents=True)
    (folder / ".env").write_text("KEY=made-up\n")
    (folder / "notes (private).txt").write_text("made-up\n")
    (folder / ".gitignore").write_text(".env\nsecrets/\nnotes (private).txt\n")
    (folder / "hello.py").write_text("x = 1\n")
    git(folder, "init", "-q")
    git(folder, "add", "-A")
    git(folder, "commit", "-qm", "first")
    list_projects({"_comment": "Only your own projects.", "demo": str(folder)})
    return folder


def list_projects(projects):
    config.CODE_PROJECTS_FILE.write_text(json.dumps(projects), encoding="utf-8")


@pytest.fixture(autouse=True)
def fresh_manager(monkeypatch):
    manager = job.Manager()
    monkeypatch.setattr(job, "manager", manager)
    monkeypatch.setattr(command, "claude_exe", lambda: "C:/fake/claude.exe")
    yield manager
    manager.shutdown()


def fake_claude(tmp_path, body="", answer=None, sleep=0):
    """The command line of a stand-in claude: runs `body`, sleeps, prints JSON."""
    answer = answer if answer is not None else {"type": "result", "subtype": "success", "is_error": False,
                                                "result": "I changed it.\nSPOKEN: The greeting is fixed."}
    script = tmp_path / "fake_claude.py"
    script.write_text(
        "import json, subprocess, sys, time\n"
        "task = sys.stdin.read()\n"
        f"{body}\n"
        f"time.sleep({sleep})\n"
        f"print(json.dumps({answer!r}))\n", encoding="utf-8")
    return [sys.executable, str(script)]


def wait_done(manager, seconds=20):
    assert manager.done_event.wait(seconds), "the job did not finish"
    return manager.take()


# ---------- folders ----------
def test_a_folder_that_is_not_listed_is_refused(repo):
    with pytest.raises(ToolError, match="not in the allowed list. Allowed: demo"):
        command.find_project("another project")


def test_spoken_names_ignore_spaces_and_dashes(repo):
    list_projects({"rag-portfolio": str(repo)})
    assert command.find_project("RAG portfolio")[0] == "rag-portfolio"


def test_a_folder_that_is_not_a_git_repository_is_refused(repo, tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    list_projects({"plain": str(plain), "inside": str(repo / "secrets"), "gone": str(tmp_path / "nothing")})
    with pytest.raises(ToolError, match="plain: it is not a git repository"):
        command.find_project("plain")
    with pytest.raises(ToolError, match="inside: it is not a git repository"):    # only the top of a repo
        command.find_project("inside")
    with pytest.raises(ToolError, match="gone: it is not a folder"):
        command.find_project("gone")


def test_start_up_skips_and_logs_bad_folders(repo, tmp_path, capsys):
    list_projects({"_comment": "x", "demo": str(repo), "gone": str(tmp_path / "nothing")})
    assert command.check_projects() == ["demo"]
    assert "project gone skipped (it is not a folder on Windows)" in capsys.readouterr().out


def test_the_example_file_carries_the_warning():
    example = json.loads((config.PROJECT_DIR / "code_projects.example.json").read_text(encoding="utf-8"))
    assert example["_comment"] == "Only your own projects. Never company or client code."
    assert [name for name in example if not name.startswith("_")] == ["das"]


# ---------- the command ----------
def values(args, flag):
    return command._values(args, flag)


def test_blocked_commands_are_in_the_disallowed_list(repo):
    blocked = values(command.build(str(repo), "run"), "--disallowedTools")
    for words in ("git commit", "git push", "rm", "del", "curl", "wget", "pip install", "npm install"):
        assert f"Bash({words}:*)" in blocked
    assert {"WebFetch", "WebSearch", "PowerShell", "Bash(git diff*--ou*)", "Bash(git log*--ou*)"} <= set(blocked)


def test_secrets_and_ignored_paths_are_denied_for_reading_and_editing(repo):
    blocked = values(command.build(str(repo), "edit"), "--disallowedTools")
    for pattern in ("./.env", "./secrets/**", "**/*credentials*", "./.git/**", "./notes ?private?.txt"):
        assert f"Read({pattern})" in blocked and f"Edit({pattern})" in blocked, pattern


def test_each_level_has_only_its_tools(repo):
    read, edit, run = (command.build(str(repo), level) for level in command.ACCESS)
    assert values(read, "--tools") == ["Read,Glob,Grep"] and "--allowedTools" not in read
    assert values(edit, "--tools") == ["Read,Glob,Grep,Edit,Write"]
    assert values(edit, "--allowedTools") == ["Edit", "Write"]
    allowed = values(run, "--allowedTools")
    assert "Bash(pytest:*)" in allowed and "Bash(git status:*)" in allowed
    assert not [a for a in allowed if "commit" in a or "push" in a or a == "Bash"]


def test_the_task_is_never_on_the_command_line(repo):
    args = command.build(str(repo), "read")
    assert args[0] == "C:/fake/claude.exe" and "--max-turns" in args and "--model" in args


@pytest.mark.parametrize("flag", [flag for flag, _ in command.REQUIRED])
def test_the_builder_refuses_if_a_required_flag_is_missing(repo, monkeypatch, flag):
    args = command.build(str(repo), "read")
    at = args.index(flag)
    del args[at:at + 1 + len(values(args, flag))]
    with pytest.raises(ToolError, match="safety flags are not complete"):
        command.check_flags(args, "read")
    if flag in command.SAFETY_FLAGS:                 # and through the builder itself
        broken = list(command.SAFETY_FLAGS)
        at = broken.index(flag)
        del broken[at:at + 1 + len(values(broken, flag))]
        monkeypatch.setattr(command, "SAFETY_FLAGS", broken)
        with pytest.raises(ToolError, match=flag):
            command.build(str(repo), "read")


@pytest.mark.parametrize("change", [
    lambda a: a.__setitem__(a.index("dontAsk"), "bypassPermissions"),
    lambda a: a.__setitem__(a.index("--tools") + 1, "default"),
    lambda a: a.remove("Bash(git commit:*)"),
    lambda a: a.remove("Read(**/*.pem)"),
    lambda a: a.remove("Bash(git log*--ou*)"),
    lambda a: a.insert(a.index("--allowedTools") + 1, "Bash"),
    lambda a: a.append("--dangerously-skip-permissions"),
])
def test_a_weakened_command_is_refused(repo, change):
    args = command.build(str(repo), "run")
    change(args)
    with pytest.raises(ToolError):
        command.check_flags(args, "run")


def test_a_level_that_is_switched_off_is_never_built(repo, monkeypatch):
    monkeypatch.setitem(command.DISABLED_LEVELS, "run", "it failed the check.")
    with pytest.raises(ToolError, match="run level is switched off"):
        command.build(str(repo), "run")
    command.build(str(repo), "edit")


def test_the_job_gets_no_anthropic_or_das_keys(repo, monkeypatch):
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL", "ANTHROPIC_MODEL", "CLAUDECODE",
                 "CLAUDE_CODE_USE_BEDROCK"):
        monkeypatch.setenv(name, "made-up")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "C:/cfg")
    monkeypatch.setattr(command, "dotenv_values", lambda path: {"GROQ_API_KEY": "x"})
    monkeypatch.setenv("GROQ_API_KEY", "made-up")
    env = command.child_env(str(repo))
    assert not [n for n in env if n.upper().startswith("ANTHROPIC")]
    assert [n for n in env if n.upper().startswith("CLAUDE")] == ["CLAUDE_CONFIG_DIR"]
    assert "GROQ_API_KEY" not in env and "PATH" in {n.upper() for n in env}


# ---------- claude's answer ----------
def test_the_summary_comes_from_the_spoken_line():
    answer = command.read_answer(json.dumps({"type": "result", "subtype": "success",
                                             "result": "Long text.\n**SPOKEN:** Done, see `x.py`."}))
    assert answer == {"outcome": "done", "text": "Long text.", "spoken": "Done, see x.py .", "denied": 0}


def test_answers_without_a_spoken_line_or_broken_ones():
    assert command.read_answer(json.dumps({"result": "First line.\nSecond."}))["spoken"] == "First line."
    turns = command.read_answer(json.dumps({"subtype": "error_max_turns", "is_error": True}))
    assert turns["outcome"] == "turns" and turns["text"] == ""
    assert command.read_answer("not json")["outcome"] == "failed"
    assert command.read_answer("")["outcome"] == "failed"
    events = [{"type": "system"}, {"type": "result", "result": "ok", "permission_denials": [1, 2]}]
    assert command.read_answer(json.dumps(events))["denied"] == 2


# ---------- the job ----------
def test_summary_and_file_list_from_fake_json(repo, tmp_path, fresh_manager):
    (repo / "mine.txt").write_text("my own uncommitted file\n")
    body = "open('hello.py', 'a').write(task)\nopen('new.py', 'w').write('y')"
    fresh_manager.start("demo", str(repo), "# fixed", "edit", args=fake_claude(tmp_path, body))
    report = wait_done(fresh_manager)
    assert report["outcome"] == "done"
    assert report["files"] == ["?? new.py", "M hello.py"] and report["untouched"] == 1
    assert (repo / "hello.py").read_text().endswith("# fixed")          # the task arrived on stdin
    assert job.spoken(report) == ["The coding job on demo is done.", "The greeting is fixed.", "2 files changed."]
    shown = job.screen(report)
    assert "I changed it." in shown and "- ?? new.py" in shown and "- M hello.py" in shown
    assert "not touched by it: 1." in shown and "SPOKEN" not in shown
    assert "I changed it." in next(config.CODE_OUTPUT_DIR.glob("*.md")).read_text(encoding="utf-8")


def test_malayalam_wording():
    report = {"lang": "ml-IN", "project": "demo", "outcome": "done", "spoken": "ശരിയാക്കി.", "files": [],
              "head_moved": False}
    assert job.spoken(report) == ["കോഡിംഗ് ജോലി കഴിഞ്ഞു.", "ശരിയാക്കി.", "ഒരു ഫയലും മാറിയിട്ടില്ല."]


def test_a_commit_during_the_job_is_warned_about(repo, tmp_path, fresh_manager):
    body = ("subprocess.run(['git','-c','user.name=t','-c','user.email=t@example.com','commit',"
            "'--allow-empty','-qm','sneaky'])")
    fresh_manager.start("demo", str(repo), "x", "run", args=fake_claude(tmp_path, body))
    report = wait_done(fresh_manager)
    assert report["head_moved"] and "Warning: a git commit appeared" in " ".join(job.spoken(report))


def test_the_log_holds_no_task_and_no_answer(repo, tmp_path, fresh_manager, capsys):
    fresh_manager.start("demo", str(repo), "SECRET TASK WORDS", "read", args=fake_claude(tmp_path))
    wait_done(fresh_manager)
    out = capsys.readouterr().out
    assert "Coding job ended: demo, done" in out
    assert "SECRET TASK" not in out and "greeting" not in out and "I changed" not in out


def test_one_job_at_a_time(repo, tmp_path, fresh_manager):
    args = fake_claude(tmp_path, sleep=30)
    fresh_manager.start("demo", str(repo), "x", "read", args=args)
    with pytest.raises(ToolError, match="on demo is already running, for 0 minutes"):
        fresh_manager.start("demo", str(repo), "y", "read", args=args)
    result = run_tool("ask_claude_code", {"project": "demo", "task": "z", "access": "edit"},
                      context("ask claude to do z", answers := []))
    assert "already running" in result and answers == []          # refused before any question


def test_cancel_stops_at_once_and_lists_the_changes(repo, tmp_path, fresh_manager):
    body = "open('half.py', 'w').write('x'); open('ready', 'w')"
    fresh_manager.start("demo", str(repo), "x", "edit", args=fake_claude(tmp_path, body, sleep=60))
    wait_for(repo / "ready")
    began = time.monotonic()
    ctx = context("cancel the coding job", answers := [])
    result = run_tool("cancel_coding_job", {}, ctx)
    assert time.monotonic() - began < 15 and answers == []        # no yes needed
    assert "was stopped" in result and "Files changed so far: 2" in result
    assert "half.py" in ctx.full_caption
    assert fresh_manager.running() is None and not fresh_manager.done_event.is_set()   # not told twice
    assert fresh_manager.last["outcome"] == "cancelled"
    assert "No coding job is running" in run_tool("cancel_coding_job", {}, context("cancel it", []))


def test_a_job_over_time_is_stopped(repo, tmp_path, fresh_manager, monkeypatch):
    monkeypatch.setattr(config, "CODE_TIMEOUT_SECONDS", 1)
    body = "open('half.py', 'w').write('x')"
    fresh_manager.start("demo", str(repo), "x", "edit", args=fake_claude(tmp_path, body, sleep=60))
    report = wait_done(fresh_manager)
    assert report["outcome"] == "timeout" and report["files"] == ["?? half.py"]
    assert "ran out of time" in job.spoken(report)[0] and job.spoken(report)[-1] == "1 file changed."


def wait_for(path, seconds=20):
    until = time.monotonic() + seconds
    while not path.exists():
        assert time.monotonic() < until, f"{path.name} did not appear"
        time.sleep(0.05)


def gone(pid, seconds=10):
    until = time.monotonic() + seconds
    while psutil.pid_exists(pid) and time.monotonic() < until:
        time.sleep(0.05)
    return not psutil.pid_exists(pid)


GRANDCHILD = ("import os\n"
              "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
              "open('pids.tmp', 'w').write(f'{os.getpid()} {child.pid}'); os.rename('pids.tmp', 'pids')")


def test_exit_kills_the_job_and_everything_it_started(repo, tmp_path, fresh_manager):
    fresh_manager.start("demo", str(repo), "x", "run", args=fake_claude(tmp_path, GRANDCHILD, sleep=60))
    wait_for(repo / "pids")
    pids = [int(p) for p in (repo / "pids").read_text().split()]
    fresh_manager.shutdown()
    assert all(gone(pid) for pid in pids)
    assert fresh_manager.running() is None


def test_nothing_is_left_even_if_das_is_force_closed(tmp_path):
    """A second Python plays DAS: it starts a process in the job object and dies without cleanup."""
    script = tmp_path / "das_dies.py"
    script.write_text(
        "import os, subprocess, sys\n"
        f"sys.path.insert(0, {str(config.PROJECT_DIR)!r})\n"
        "from backend.coding import job\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'],\n"
        "                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
        "tree = job.ProcessTree(child)\n"
        "print(child.pid, flush=True)\n"
        "os._exit(0)\n", encoding="utf-8")
    done = subprocess.run([sys.executable, str(script)], capture_output=True, text=True, timeout=60)
    assert gone(int(done.stdout.strip())), done.stderr


# ---------- the voice tools ----------
def context(said, answers, yes=False, lang="en-IN"):
    def ask(question, details=None):
        answers.append((question, details))
        return yes
    ctx = ToolContext(None, lambda message: None, lambda *a: None, ask)
    ctx.user_text, ctx.lang = said, lang
    return ctx


def run_tool(name, args, ctx):
    return Executor().run_call(name, json.dumps(args), ctx)


@pytest.fixture
def started(monkeypatch, fresh_manager):
    calls = []
    monkeypatch.setattr(fresh_manager, "start", lambda *args: calls.append(args))
    return calls


ASK = {"project": "demo", "task": "explain the router", "access": "read"}


@pytest.mark.parametrize("said", ["ask Claude Code to explain the router in demo",
                                  "ask cloud code to explain it", "ക്ലോഡ് കോഡിനോട് ചോദിക്കൂ"])
def test_a_read_job_starts_without_a_question(repo, started, said):
    answers = []
    assert "has started" in run_tool("ask_claude_code", ASK, context(said, answers))
    assert answers == [] and started == [("demo", str(repo.resolve()), "explain the router", "read", "en-IN", False)]


def test_without_the_word_claude_nothing_starts(repo, started):
    result = run_tool("ask_claude_code", ASK, context("explain the router in demo", []))
    assert "did not ask for Claude Code" in result and started == []


@pytest.mark.parametrize("access", ["edit", "run"])
def test_writing_and_running_ask_first(repo, started, access):
    answers = []
    result = run_tool("ask_claude_code", {**ASK, "task": "fix the typo", "access": access},
                      context("ask claude to fix the typo", answers))
    assert "The user said no" in result and started == []
    question, details = answers[0]
    assert question.startswith("Ask Claude Code, in demo, to fix the typo. It may edit files")
    assert "uncommitted" not in question and str(repo.resolve()) in details
    assert ("npm test" in question) == (access == "run")


def test_the_same_question_says_how_many_files_are_uncommitted(repo, started):
    (repo / "hello.py").write_text("x = 2\n")
    (repo / "new.py").write_text("y\n")
    answers = []
    run_tool("ask_claude_code", {**ASK, "access": "edit"}, context("claude, edit it", answers, yes=True))
    assert len(answers) == 1                                      # one yes for everything
    assert answers[0][0].endswith(f"{repo.resolve()} has 2 uncommitted files; continue?")
    assert len(started) == 1


def test_a_read_job_asks_after_outside_text(repo, started):
    answers = []
    ctx = context("ask claude to explain it", answers)
    ctx.untrusted = True
    run_tool("ask_claude_code", ASK, ctx)
    assert len(answers) == 1 and started == []


def test_unknown_project_never_asks(repo, started):
    answers = []
    result = run_tool("ask_claude_code", {**ASK, "project": "office", "access": "edit"},
                      context("ask claude", answers))
    assert "not in the allowed list" in result and answers == [] and started == []


def test_status_while_running_and_after(repo, tmp_path, fresh_manager):
    assert run_tool("coding_job_status", {}, context("is it done", [])) == "No coding job is running."
    fresh_manager.start("demo", str(repo), "x", "read", args=fake_claude(tmp_path, sleep=2))
    assert "Not done yet: the coding job on demo has been running for" in run_tool(
        "coding_job_status", {}, context("is the coding job done", []))
    assert fresh_manager.done_event.wait(20)
    assert "Sahayi will give the summary" in run_tool("coding_job_status", {}, context("is it done", []))
    fresh_manager.take()
    assert "ended as done. Files changed: 0." in run_tool("coding_job_status", {}, context("is it done", []))


# ---------- telling you, only when idle ----------
@pytest.fixture
def idle(monkeypatch):
    assistant = voice_loop.Assistant()
    assistant.sent, assistant.said = [], []
    assistant.send = assistant.sent.append
    assistant.mic = assistant.wake = None
    monkeypatch.setattr(assistant, "say", lambda line, lang, private=False:
                        assistant.said.append((line, private)) or TurnResult(False, line, None))
    return assistant


def finished(manager, **changes):
    report = {"project": "demo", "access": "read", "lang": "en-IN", "silent": False, "outcome": "done",
              "seconds": 3, "text": "The full answer.", "spoken": "All good.", "denied": 0, "files": [],
              "untouched": 0, "head_moved": False, **changes}
    manager._finished = manager.last = report
    manager.done_event.set()


def test_a_finished_job_is_told_when_idle(idle, fresh_manager):
    finished(fresh_manager)
    idle.one_round(False, None)
    assert idle.said == [("The coding job on demo is done. All good. No files changed.", True)]
    assert [m["text"] for m in idle.sent if m["type"] == "caption"][0].endswith("The full answer.")
    assert not fresh_manager.done_event.is_set()


@pytest.mark.parametrize("busy", ["conversation", "barge in"])
def test_the_summary_waits_while_das_is_busy(idle, fresh_manager, monkeypatch, busy):
    finished(fresh_manager)
    monkeypatch.setattr(idle, "follow_up", lambda: (False, None))
    monkeypatch.setattr(idle, "listen", lambda timer, preroll: None)
    if busy == "conversation":
        idle.conversation = voice_loop.Conversation()
    idle.one_round(busy == "barge in", None)
    assert idle.said == [] and fresh_manager.done_event.is_set()


def test_an_alarm_comes_before_the_summary(idle, fresh_manager, monkeypatch):
    finished(fresh_manager)
    monkeypatch.setattr(idle, "ring_now", lambda: ("rang", None))
    idle.scheduler.due_event.set()
    assert idle.one_round(False, None) == ("rang", None)
    assert idle.said == [] and fresh_manager.done_event.is_set()


def test_a_job_that_ends_while_waiting_for_the_wake_word(idle, fresh_manager, monkeypatch):
    def wait(model, mic, interrupt=None):
        finished(fresh_manager)
        assert interrupt.is_set()
        return None
    monkeypatch.setattr(voice_loop, "wait_for_wake_word", wait)
    idle.one_round(False, None)
    assert len(idle.said) == 1


def test_a_typed_silent_job_is_only_shown(idle, fresh_manager):
    finished(fresh_manager, silent=True)
    idle.one_round(False, None)
    assert idle.said == [] and any(m["type"] == "caption" for m in idle.sent)


def test_leaving_das_stops_the_job():
    source = (config.PROJECT_DIR / "backend" / "voice_loop.py").read_text(encoding="utf-8")
    cleanup = source[source.index("        finally:\n            coding.manager.shutdown()"):]
    assert cleanup.index("coding.manager.shutdown()") < cleanup.index("self.scheduler.stop()")


