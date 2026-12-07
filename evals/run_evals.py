"""Tool-choice evals:  python -m evals.run_evals  [--runs 3]

For each command in evals/commands.jsonl, ask the real LLM which tool it would call first,
the same way DAS does: the router picks the model, prompt and tool bundle; a bad first reply
from the small model is escalated to the big one; a reply that claims an action but calls no
tool is asked again once (backend/brain/claims.py). "none" means the right answer is to just
talk. Escalations and such retries ("nudges") are counted. (No fallback to a third model here: if a model's limit does
not clear, that command is "not measured".)

IMPORTANT
- Tools are NEVER run. Only the model's first choice is looked at.
- A command may have "history": earlier {"role", "content"} messages, for "forget that".
- These are TEXT-level evals: the command is given as text. They say nothing about speech
  recognition. STT accuracy (especially Malayalam) is measured in Phase 9.
- Each command is run several times (default 3), because the model is not deterministic.
  The report gives the mean accuracy and the lowest / highest of the runs.

RATE LIMITS (Groq's free tier has a request / token quota)
- A DAILY limit stops the run at once and says how far it got. No other model is tried.
- On any other rate-limit error the run waits (as long as Groq's retry-after header says, if it
  sends one) and tries again. It also pauses a moment between calls.
- A call that is still rate limited is "not measured". It is NEVER counted as a miss.
- If more than 20% of the calls are not measured, the run is printed as INVALID RUN and
  nothing is saved, because the number would not mean anything.
- Results go to a new file with the time in its name. An existing file is never overwritten.
"""

import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path

from groq import Groq, RateLimitError

from backend import config, net
from backend.brain import groq_usage, router
from backend.brain.claims import CALL_THE_TOOL_NOTE, claims_without_tool
from backend.brain.prompts import build_system_prompt, build_time_note
from backend.tools.executor import Executor

EVALS_DIR = Path(__file__).resolve().parent

NOT_MEASURED = "not_measured"      # the call hit the rate limit; it says nothing about the model
PAUSE_SECONDS = 1.0                # between calls, to stay under the limit
MAX_RATE_RETRIES = 4               # waits for one call before giving up on it
SAID_CHARS = 120                   # how much of a wrong reply is kept with a miss
MAX_WAIT_SECONDS = 90              # a longer wait (for example "try again in 3 hours") is not worth it
INVALID_IF_MORE_THAN = 0.20        # share of not-measured calls that makes the whole run invalid
GIVE_UP_AFTER_IN_A_ROW = 3         # this many not-measured calls in a row: the quota is gone, stop

TOKENS = {}                        # route -> prompt tokens of its first call (schemas + prompt)


class DailyLimit(Exception):
    """A model's day is used up: nothing more can be measured with it today."""

    def __init__(self, model, wait):
        super().__init__(model)
        self.model, self.wait = model, wait


def load_commands(path=None):
    path = path or EVALS_DIR / "commands.jsonl"
    commands = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if line.strip():
            commands.append(json.loads(line))
    return commands


def retry_after_seconds(error):
    """How long Groq says to wait, from the retry-after header, or None."""
    try:
        return max(0.0, float(error.response.headers.get("retry-after")))
    except (AttributeError, TypeError, ValueError):
        return None


def ask(client, model, route, text, executor, sleep=time.sleep, history=(), follow_up=()):
    """One model, one command. Returns (answer_text, calls), or NOT_MEASURED / "error:<Name>".
    follow_up: messages after the question (the "call the tool" retry)."""
    rate_waits = 0
    other_failures = 0
    while True:
        try:
            response = client.chat.completions.create(
                model=model,
                # the same order as Agent._messages(): history, then the time note, then the question
                messages=[{"role": "system", "content": build_system_prompt(route)},
                          *history,
                          {"role": "system", "content": build_time_note(text)},
                          {"role": "user", "content": text},
                          *follow_up],
                tools=executor.schemas(route), tool_choice="auto", stream=False,
                **router.model_params(model),
            )
            usage = getattr(response, "usage", None)
            groq_usage.record(model, usage)        # evals share DAS's daily quota
            if usage is not None:
                TOKENS.setdefault(route, usage.prompt_tokens)
            message = response.choices[0].message
            calls = [{"name": c.function.name, "arguments": c.function.arguments}
                     for c in message.tool_calls or []]
            return message.content or "", calls
        except RateLimitError as e:
            kind, wait = router.classify_error(e)
            if kind == "daily":
                raise DailyLimit(model, wait) from e
            wait = retry_after_seconds(e)
            if wait is None:
                wait = min(5 * 2 ** rate_waits, MAX_WAIT_SECONDS)      # 5, 10, 20, 40 s
            rate_waits += 1
            if wait > MAX_WAIT_SECONDS or rate_waits > MAX_RATE_RETRIES:
                return NOT_MEASURED
            print(f"  rate limited: waiting {wait:.0f} s", flush=True)
            sleep(wait + 0.5)
        except Exception as e:             # a network blip: try again, then record the error
            if route == router.SMALL and router.is_bad_tool_call_error(e):
                return None                # DAS would escalate this
            other_failures += 1
            if other_failures >= 3:
                return f"error:{type(e).__name__}"
            sleep(2 * other_failures)


def first_tool_choice(client, text, executor=None, sleep=time.sleep, info=None, history=()):
    """The name of the first tool DAS would call for this text, "none" if it just talks,
    NOT_MEASURED if the rate limit did not let the call through, or "error:<Name>".
    info: a dict that receives the route, model, escalation reason and the start of what was said."""
    executor = executor or Executor()
    info = {} if info is None else info
    route, _ = router.pick_route(text)
    info.update(route=route, escalated=None, nudged=False)
    follow_up = []
    while True:
        model = router.chain(route)[0]
        info["model"] = model
        reply = ask(client, model, route, text, executor, sleep, history, follow_up)
        if isinstance(reply, str):
            return reply
        problem = "badly formed tool call" if reply is None else (
            router.check_first_reply(*reply, executor) if route == router.SMALL else None)
        if problem is None:
            said, calls = reply
            if not info["nudged"] and claims_without_tool(said, calls, text):
                info["nudged"] = True               # as DAS does: ask once more, "call the tool"
                follow_up = [{"role": "assistant", "content": said},
                             {"role": "system", "content": CALL_THE_TOOL_NOTE}]
                sleep(PAUSE_SECONDS)
                continue
            info["said"] = said[:SAID_CHARS]
            return calls[0]["name"] if calls else "none"
        info["escalated"] = problem
        route = router.BIG
        follow_up = []                         # DAS builds the messages afresh for the big model
        sleep(PAUSE_SECONDS)


def only(commands, ids):
    """The commands with these ids ("3,7,23"), to run a few of them again."""
    wanted = {int(number) for number in ids.split(",")}
    unknown = wanted - {c["id"] for c in commands}
    if unknown:
        raise SystemExit(f"No command with id {sorted(unknown)}.")
    return [c for c in commands if c["id"] in wanted]


def summarize(commands, results, details=None):
    """results[run][command index] = chosen tool (or NOT_MEASURED). Accuracy counts only the
    calls that were measured. Returns the numbers for the report."""
    runs = len(results)
    per_run = []
    for r in range(runs):
        measured = [i for i in range(len(commands)) if results[r][i] != NOT_MEASURED]
        right = sum(results[r][i] == commands[i]["expected"] for i in measured)
        per_run.append(right / len(measured) if measured else None)
    scored = [a for a in per_run if a is not None]
    misses = []
    for i, c in enumerate(commands):
        got = [results[r][i] for r in range(runs)]
        if any(g != c["expected"] and g != NOT_MEASURED for g in got):
            said = [details[r][i].get("said", "") for r in range(runs)] if details else []
            misses.append({"id": c["id"], "text": c["text"], "expected": c["expected"], "got": got,
                           "said": said})
    calls = len(commands) * runs
    not_measured = sum(g == NOT_MEASURED for run in results for g in run)
    return {
        "commands": len(commands), "runs": runs, "calls": calls,
        "not_measured": not_measured, "not_measured_share": not_measured / calls if calls else 0.0,
        "accuracy_mean": sum(scored) / len(scored) if scored else None,
        "accuracy_min": min(scored) if scored else None,
        "accuracy_max": max(scored) if scored else None,
        "per_run": per_run, "misses": misses,
        "escalations": sum(bool(d.get("escalated")) for run in details or [] for d in run),
        "nudges": sum(bool(d.get("nudged")) for run in details or [] for d in run),
        "routing": [{"run": r + 1, "id": commands[i]["id"], **{k: v for k, v in d.items() if k != "said"}}
                    for r, run in enumerate(details or []) for i, d in enumerate(run) if d],
    }


def by_set(commands, results):
    """Accuracy for each group of commands, so new tools cannot hide a drop on the old ones.
    A command without "set" belongs to "old"."""
    groups = {}
    for name in dict.fromkeys(c.get("set", "old") for c in commands):
        keep = [i for i, c in enumerate(commands) if c.get("set", "old") == name]
        part = summarize([commands[i] for i in keep], [[run[i] for i in keep] for run in results])
        groups[name] = {key: part[key] for key in
                        ("commands", "not_measured", "accuracy_mean", "accuracy_min", "accuracy_max")}
    return groups


def is_invalid(report):
    return report["not_measured_share"] > INVALID_IF_MORE_THAN


def save_results(report, now=None):
    """Write to results-YYYY-MM-DD-HHMMSS.json. Never replaces a file: if the name is taken,
    a number is added."""
    now = now or datetime.now()
    stem = f"results-{now:%Y-%m-%d-%H%M%S}"
    models = {"small": config.MODEL_SMALL, "big": config.MODEL_BIG}
    text = json.dumps({"models": models, **report}, ensure_ascii=False, indent=2)
    for number in range(1, 100):
        path = EVALS_DIR / (f"{stem}.json" if number == 1 else f"{stem}-{number}.json")
        try:
            with open(path, "x", encoding="utf-8") as f:      # "x": fail if it exists
                f.write(text)
            return path
        except FileExistsError:
            continue
    raise RuntimeError("Could not find a free results file name.")


def collect(client, commands, runs, executor=None, pause=PAUSE_SECONDS, sleep=time.sleep, details=None):
    """Ask the model for every command, `runs` times. Stops early when the quota looks used up.
    Returns results (a full grid; calls never made are NOT_MEASURED) and whether it stopped early.
    A daily limit stops at once."""
    executor = executor or Executor()
    results = [[NOT_MEASURED] * len(commands) for _ in range(runs)]
    if details is not None:
        details[:] = [[{} for _ in commands] for _ in range(runs)]
    in_a_row = 0
    for run in range(runs):
        print(f"run {run + 1}/{runs} ...", flush=True)
        for i, c in enumerate(commands):
            info = {}
            try:
                choice = first_tool_choice(client, c["text"], executor, sleep=sleep, info=info,
                                           history=c.get("history", ()))
            except DailyLimit as limit:
                # so the dashboard shows "used up", and a restarted DAS skips this model
                router.Limits(config.GROQ_LIMITS_FILE).mark_used_up(limit.model, limit.wait)
                done = sum(g != NOT_MEASURED for row in results for g in row)
                reset = "" if limit.wait is None else f" Groq says to retry in {limit.wait / 60:.0f} minutes."
                print(f"DAILY LIMIT of {limit.model}: stopped at command #{c['id']} of run {run + 1}, "
                      f"after {done} of {runs * len(commands)} calls.{reset}")
                return results, True
            if details is not None:
                details[run][i] = info
            results[run][i] = choice
            in_a_row = in_a_row + 1 if choice == NOT_MEASURED else 0
            if in_a_row >= GIVE_UP_AFTER_IN_A_ROW:
                print("The rate limit does not clear. Stopping: the quota looks used up.")
                return results, True
            sleep(pause)
    return results, False


def main():
    sys.stdout.reconfigure(encoding="utf-8")      # Malayalam in the report (the Windows console is cp1252)
    parser = argparse.ArgumentParser()
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--ids", help="only these commands, for example 3,7,23")
    args = parser.parse_args()

    net.install(config.PREFER_IPV4)       # or the first call can spend 10 s on dead IPv6
    commands = load_commands()
    if args.ids:
        commands = only(commands, args.ids)
    client = Groq(api_key=config.require_key("GROQ_API_KEY"), max_retries=0)
    details = []
    results, stopped_early = collect(client, commands, args.runs, details=details)

    report = summarize(commands, results, details)
    report["by_set"] = by_set(commands, results)
    report["first_call_prompt_tokens"] = dict(TOKENS)
    if stopped_early:                  # say what was measured before it stopped
        measured = sum(g != NOT_MEASURED for run in results for g in run)
        print(f"measured {measured} of {report['calls']} calls; {len(report['misses'])} commands missed:")
        for miss in report["misses"]:
            print(f"  MISS #{miss['id']} {miss['text']!r}: expected {miss['expected']}, got {miss['got']}")
    if stopped_early or is_invalid(report):
        share = report["not_measured_share"]
        print(f"\nINVALID RUN: {report['not_measured']} of {report['calls']} calls ({share:.0%}) were "
              f"not measured because of the rate limit (more than {INVALID_IF_MORE_THAN:.0%} makes a "
              "run meaningless). Results were NOT saved. Run it again after the quota resets.")
        sys.exit(1)

    mean, low, high = report["accuracy_mean"], report["accuracy_min"], report["accuracy_max"]
    print(f"\ntool choice: mean {mean:.0%}  (min {low:.0%}, max {high:.0%})  "
          f"over {report['runs']} runs of {report['commands']} commands")
    for name, part in report["by_set"].items():
        score = "not measured" if part["accuracy_mean"] is None else f"{part['accuracy_mean']:.0%}"
        print(f"  {name} commands ({part['commands']}): {score}")
    if report["not_measured"]:
        print(f"{report['not_measured']} of {report['calls']} calls were rate limited and are "
              "NOT MEASURED (not counted as misses).")
    for route, tokens in TOKENS.items():
        print(f"prompt tokens of the first {route} call: {tokens}")
    print(f"escalations from the small to the big model: {report['escalations']}")
    for row in report["routing"]:
        if row.get("escalated"):
            print(f"  ESCALATED #{row['id']} (run {row['run']}): {row['escalated']}")
    print(f"'call the tool' retries (a reply claimed an action without a tool): {report['nudges']}")
    for miss in report["misses"]:
        print(f"  MISS #{miss['id']} {miss['text']!r}: expected {miss['expected']}, got {miss['got']}, said {miss['said']}")
    print("Text-level eval: tools were not run and speech recognition is not tested (that is Phase 9).")
    print(f"saved {save_results(report).name}")


if __name__ == "__main__":
    main()
