"""Step 2. Facts to a script that fails the way the reporter said, proven in a sandbox."""
import re

from . import judge, llm, runner
from .read import BODY_CHARS

ATTEMPTS = 3

# Runs in the sandbox before the first try, so the model does not have to guess names inside the package.
LOOK = """import importlib.metadata as m, re
d = m.distribution({package!r})
for e in d.entry_points:
    if e.group == "console_scripts":
        print("command:", e.name, "=", e.value)
files = sorted((f for f in d.files or [] if str(f).endswith(".py")), key=lambda f: "test" in str(f))
print("modules:", " ".join(sorted({{str(f).split("/")[0].removesuffix(".py") for f in files}})))
print("files:", " ".join(map(str, files[:60])))
left = 4000
for f in files:
    lines = f.locate().read_text("utf-8", "replace").splitlines()
    for i, line in enumerate(lines):
        if left > 0 and any(w in line for w in {words!r}):
            part = f"--- {{f}} line {{i + 1}}\\n" + "\\n".join(lines[max(0, i - 6):i + 3])
            print(part)
            left -= len(part)
"""


def look(state, run):
    """A run that lists the package's commands, files and the lines that mention the reported names."""
    message = (state["facts"].get("error_message") or {}).get("value", "")
    words = [w for w in re.findall(r"['\"`]([\w.]{4,})['\"`]", message)][:4]
    return run(state["python"], state["requirements"], state["issue"]["created_at"],
               LOOK.format(package=state["package"], words=words), optional=state["requirements"][1:])

SYSTEM = """You write a short Python script that reproduces a reported bug, to be run as `python repro.py`.

Rules:
- Exercise the reported package the way its user would, through its public functions or its command line entry point. Never call the failing internals of a dependency directly.
- If the report shows an error, let that error happen and stay uncaught. Never raise it yourself. Never use a broad `except`.
- If the report shows a wrong result, print the result the package gives, alone on its line. Never print the expected or wrong value as fixed text.
- The script has no network, no keyboard and no secrets. Use dummy values. Failures that need a real server cannot be reproduced, but errors raised before a request is sent can.
- Create any input file the script needs in the current folder.
- For a command line tool, set `sys.argv` and call its entry point in the same process, so the traceback is visible.
- On a healthy install without the bug the script must end with exit code 0, so give it everything it needs: valid input, set variables, existing files.
- Use the least code that reaches the problem. If the error comes from importing the package or starting its command, importing it or running the command with `--help` is enough.
- Do not check versions and do not explain the bug.

Reply with the script in one ```python block and nothing else."""


REPAIR = """

This script gave the reported error, as it should. But on a healthy install, where that error is gone, it then failed for another reason.
Rewrite it so that it still reaches the reported error the same way, but finishes with exit code 0 on a healthy install.
Read the traceback of the reported error from the top: it shows the least code needed to reach it. If the error comes while something is being imported or a command is starting up, only do that import through the reported package, never through a dependency, or run the command with `--help`, and drop the rest. Otherwise correct the mistake."""


def code_in(reply):
    found = re.search(r"```(?:python)?\s*\n(.*?)```", reply, re.S)
    return (found[1] if found else reply).strip() + "\n"


def task(state):
    wanted = {k: v["value"] for k, v in state["facts"].items() if isinstance(v, dict)}
    return (f"Package: {state['package']}\nInstalled with: {', '.join(state['requirements'])}, Python {state['python']}\n"
            f"Target, taken from the report: {wanted}\n\n"
            + llm.data("bug report", f"{state['issue']['title']}\n{state['issue']['body'][:BODY_CHARS]}"))


def repair(state, reported_log, healthy_log, usage, model=None, refused=""):
    """A corrected script, or None if the new one cannot be trusted."""
    user = f"{task(state)}{REPAIR}\n```python\n{state['script']}\n```\n{llm.data('log with the reported error', reported_log[-3000:])}\n{llm.data('log on a healthy install', healthy_log[-3000:])}"
    if refused:
        user += (f"\n\nThis rewrite was refused, because it no longer reached the error through {', '.join(state['modules'])}:\n"
                 f"```python\n{refused}\n```")
    code = code_in(llm.chat("script", SYSTEM, user, usage, model))
    return None if judge.script_problem(code, state["facts"]) else code


def write(state, usage, model=None, run=runner.run):
    """Up to three tries. Each retry sees what the last one did in the sandbox."""
    issue, facts = state["issue"], state["facts"]
    seen = look(state, run)
    if seen["status"] == "install_failed":
        return {"reproduced": False, "script": None, "attempts": [
            {"script": "", "run": seen, "why": "the environment could not be installed"}]}
    state["requirements"] = seen["requirements"]
    listed = re.search(r"^modules: (.+)$", seen["log"], re.M)
    modules = listed[1].split() if listed else [state["package"].replace("-", "_")]
    base = task(state) + "\n\n" + llm.data("inside the installed package", seen["log"])
    attempts = []
    for _ in range(ATTEMPTS):
        history = "".join(
            f"\n\nAttempt {i} did not reproduce it.\n```python\n{a['script']}\n```\nWhat happened: {a['why']}\n"
            + llm.data("sandbox log", a["run"]["log"][-3000:] if a["run"] else "not run")
            for i, a in enumerate(attempts, 1))
        code = code_in(llm.chat("script", SYSTEM, base + history, usage, model))
        attempt = {"script": code, "run": None, "why": judge.script_problem(code, facts)}
        attempts.append(attempt)
        if attempt["why"]:
            attempt["why"] = f"rejected before running, because {attempt['why']}"
            continue
        attempt["run"] = run(state["python"], state["requirements"], issue["created_at"], code)
        result = judge.outcome(attempt["run"], facts, modules)
        attempt["why"] = {"matches": "same error as reported", "passes": "the script finished without the reported problem",
                          "other_error": "it failed in a different way, or without going through the reported package", "run_failed": "it could not be installed or ran too long"}[result]
        if result == "matches":
            return {"reproduced": True, "script": code, "attempts": attempts, "requirements": state["requirements"], "modules": modules}
    return {"reproduced": False, "script": None, "attempts": attempts}
