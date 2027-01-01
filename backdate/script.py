"""Step 2. Facts to a script that fails the way the reporter said, proven in a sandbox."""
import ast
import doctest
import json
import logging
import os
import re
import textwrap

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

from . import judge, llm, pypi, runner
from .read import BODY_CHARS

log = logging.getLogger("backdate")

ROUNDS = 3
LOOKING = "Looking inside the package"

# Runs in the sandbox before the first try, so the model does not have to guess names inside the package.
# It also tries the simplest scripts there are: import the package, import the module from the report, show the command's help.
LOOK = """import importlib.metadata as m, json, re, subprocess, sys
# Python 3.8 does not treat pdfminer.six and pdfminer-six as the same name, so compare them here.
plain = lambda n: re.sub("[-_.]+", "-", n or "").lower()
d = next(x for x in m.distributions() if plain(x.metadata["Name"]) == plain({package!r}))
commands = [e for e in d.entry_points if e.group == "console_scripts"]
for e in commands:
    print("command:", e.name, "=", e.value)
files = sorted((f for f in d.files or [] if str(f).endswith(".py")), key=lambda f: "test" in str(f))
name = lambda path: re.sub("[.]py$", "", path)  # this must also run on Python 3.8
modules = sorted({{name(str(f).split("/")[0]) for f in files}})
print("modules:", " ".join(modules))
print("files:", " ".join(map(str, files[:60])))
left = 4000
for f in files:
    lines = f.locate().read_text("utf-8", "replace").splitlines()
    for i, line in enumerate(lines):
        if left > 0 and any(w in line for w in {words!r}):
            part = f"--- {{f}} line {{i + 1}}\\n" + "\\n".join(lines[max(0, i - 6):i + 3])
            print(part)
            left -= len(part)
simple = []
for path in {paths!r}:
    if path in map(str, files):
        simple.append("import " + re.sub("/__init__$", "", name(path)).replace("/", "."))
simple += ["import " + x for x in modules if x.isidentifier() and x not in ("tests", "test", "docs", "examples", "setup")][:3]
for e in commands[:2]:
    module, call = e.value.split("[")[0].replace(" ", "").split(":")
    top = call.split(".")[0]
    simple.append(f"import sys\\nfrom {{module}} import {{top}}\\n\\nsys.argv = [{{e.name!r}}, '--help']\\n{{call}}()")
tried = []
for code in dict.fromkeys(simple):
    try:
        ended = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, timeout=12, stdin=subprocess.DEVNULL)
        tried.append(dict(script=code + "\\n", exit_code=ended.returncode, log=(ended.stdout + ended.stderr).decode("utf-8", "replace")[-6000:]))
    except subprocess.TimeoutExpired:
        pass
print({mark!r} + json.dumps(tried))
"""
MARK = "simple scripts: "


def look(state, run):
    """A run that lists the package's commands, files and the lines that mention the reported names, and tries simple scripts."""
    message = (state["facts"].get("error_message") or {}).get("value", "")
    words = [w for w in re.findall(r"['\"`]([\w.]{4,})['\"`]", message)][:4]
    paths = [p.replace("\\", "/") for p in re.findall(r"site-packages[/\\]([\w./\\-]+\.py)", state["issue"]["body"])]
    return run(state["python"], state["requirements"], state["issue"]["created_at"],
               LOOK.format(package=state["package"], words=words, paths=list(dict.fromkeys(paths))[-6:], mark=MARK),
               optional=state["requirements"][1:], label=LOOKING, log_chars=60000)


SYSTEM = """You write a short Python script that reproduces a reported bug, to be run as `python repro.py`.

Rules:
- Exercise the reported package the way its user would, through its public functions or its command line entry point. Never call the failing internals of a dependency directly.
- If the report shows an error, let that error happen and stay uncaught. Never raise it yourself. Never use a broad `except`.
- If the report shows a wrong result, print the result the package gives, alone on its line. Never print the expected or wrong value as fixed text.
- The script has no network, no keyboard and no secrets. Use dummy values. Failures that need a real server cannot be reproduced, but errors raised before a request is sent can.
- Create any input file the script needs in the current folder. Modules cannot be imported from that folder. If a system module that has nothing to do with the bug is missing, put a stand-in into `sys.modules` before the import.
- Never remove, replace or imitate any part of the reported package or of a library the error names. If the installed versions do not show the bug, write the plain script anyway.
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


REPORTER = "the reporter, copied from the report"


def reporters_own(body):
    """Python scripts the reporter pasted, unchanged except that prompts are removed and a pasted test is called. At most three."""
    found = []
    for block in re.findall(r"^[ \t]*```[^\n]*\n(.*?)^[ \t]*```", body.replace("\r\n", "\n") + "\n", re.S | re.M):
        block = textwrap.dedent(block)
        try:
            if ">>> " in block:
                block = "".join(e.source for e in doctest.DocTestParser().get_examples(block))
            tree = ast.parse(block)
        except (SyntaxError, ValueError):
            continue
        # An import alone is mostly a quote from the package's code, not a script.
        if not any(isinstance(n, (ast.Import, ast.ImportFrom)) for n in ast.walk(tree)) or not any(isinstance(n, ast.Call) for n in ast.walk(tree)):
            continue
        tests = [n.name for n in tree.body if isinstance(n, ast.FunctionDef) and n.name.startswith("test") and not n.args.args and not n.decorator_list]
        found.append(block.strip() + "\n" + "".join(f"\n{name}()\n" for name in tests))
    return list(dict.fromkeys(found))[:3]


NOT_THROUGH = "the reported error came up, but the reported package had no part in it"
WHY = {"matches": "same error as reported", "passes": "the script finished without the reported problem",
       "other_error": "it failed in a different way",
       "run_failed": "it could not be installed or ran too long"}


def simplest(tried, facts, modules):
    """The first simple script that already gives the reported error, or None. Wrong results need a real script."""
    if not (facts.get("error_type") or facts.get("error_message")):
        return None
    return next((t["script"] for t in tried if judge.outcome({**t, "status": "ran"}, facts, modules, t["script"]) == "matches"), None)


OLDER = (180, 540, 1080)  # days before the report


def partly_upgraded(state, attempts, packages, run):
    """Many reports come from a machine where one package was upgraded and the rest stayed old. Among packages as of the report
    date such a bug is already fixed elsewhere, so the scripts that ran without a problem are tried among older ones."""
    facts, reported = state["facts"], state["issue"]["created_at"]
    if not (facts.get("error_type") or facts.get("error_message")):
        return None
    # Only scripts that really use the package. A stand-in for a module would hide the difference between old and new.
    healthy = sorted({a["script"] for a in attempts if a["why"] == WHY["passes"] and "sys.modules" not in a["script"]
                      and re.search(rf"\b({'|'.join(map(re.escape, state['modules']))})\b", a["script"])}, key=len)
    words = {canonicalize_name(w) for w in re.findall(r"[\w-]+", (facts.get("error_message") or {}).get("value") or "")}
    others = {canonicalize_name(n): v for n, v in packages.items() if n != state["package"]}
    named = sorted(n for n in others if n in words)
    asked = [canonicalize_name(Requirement(r).name) for r in state["requirements"][1:]]
    newer = named or asked
    if not healthy or not newer:
        return None
    requirements = [*state["requirements"], *(f"{n}=={others[n]}" for n in named if n not in asked)]
    jobs = [(pypi.stamp(reported, days=-days), code) for days in OLDER for code in dict.fromkeys((healthy[0], healthy[-1]))]

    def one(job):
        cutoff, code = job
        return run(state["python"], requirements, cutoff, code, package_cutoffs=dict.fromkeys([state["package"], *newer], reported),
                   label=f"{' and '.join(newer)} as reported, the rest as of {cutoff[:10]}")

    with runner.Pool(6) as pool:
        for (cutoff, code), result in zip(jobs, list(pool.map(one, jobs))):  # the latest date first
            if judge.outcome(result, facts, state["modules"], code) == "matches":
                attempts.append({"script": code, "by": "", "run": result, "why": WHY["matches"]})
                return {"reproduced": True, "script": code, "attempts": attempts, "requirements": requirements, "modules": state["modules"],
                        "mixed": {"cutoff": cutoff, "newer": newer}}
    return None


def write(state, usage, model=None, run=runner.run):
    """Up to three rounds. In each, two or three models write a script side by side and see what every earlier one did."""
    issue, facts = state["issue"], state["facts"]
    seen = look(state, run)
    if seen["status"] in ("install_failed", "lost"):
        return {"reproduced": False, "script": None, "attempts": [
            {"script": "", "run": seen, "why": "the environment could not be installed"}]}
    state["requirements"] = seen["requirements"]
    if seen["exit_code"]:
        log.error("looking inside %s failed: %s", state["package"], seen["log"][-500:])
    inside, _, tried = seen["log"].partition(MARK)
    listed = re.search(r"^modules: (.+)$", inside, re.M)
    state["modules"] = modules = listed[1].split() if listed else [state["package"].replace("-", "_")]
    try:
        tried = json.loads(tried.splitlines()[0]) if tried else []
    except ValueError:
        tried = []
    base = task(state) + "\n\n" + llm.data("inside the installed package", inside[-8000:])
    attempts = []

    def test(code, writer):
        attempt = {"script": code, "by": writer, "run": None, "why": judge.script_problem(code, facts)}
        if attempt["why"]:
            attempt["why"] = f"rejected before running, because {attempt['why']}"
        else:
            attempt["run"] = run(state["python"], state["requirements"], issue["created_at"], code, label="The reporter's own script" if writer == REPORTER else f"Script by {writer.split('/')[-1]}")
            ended = judge.outcome(attempt["run"], facts, modules, code)
            attempt["why"] = WHY[ended]
            if ended == "other_error" and judge.outcome(attempt["run"], facts, [""], code) == "matches":
                attempt["why"] = NOT_THROUGH
        return attempt

    def ask_and_test(writer, history):
        try:
            return test(code_in(llm.chat("script", SYSTEM, base + history, usage, writer, 0.7 if history else 0)), writer)
        except llm.ModelError as e:
            return {"script": "", "by": writer, "run": None, "why": f"no script, because {e}"}

    def result():
        works = [a for a in attempts if a["why"] == WHY["matches"]]
        if not works:
            return None
        best = min(works, key=lambda a: len(a["script"]))
        attempts.sort(key=lambda a: a is best)  # the one we go on with is last
        return {"reproduced": True, "script": best["script"], "attempts": attempts, "requirements": state["requirements"], "modules": modules}

    easy = simplest(tried, facts, modules)
    if easy:
        attempts.append(test(easy, "code, without a model"))
    else:
        with runner.Pool(3) as pool:
            attempts += pool.map(lambda code: test(code, REPORTER), reporters_own(issue["body"][:BODY_CHARS]))
    writers = [model] if model else list(dict.fromkeys([os.environ["LLM_MODEL_FAST"], os.environ["LLM_MODEL_STRONG"]]))
    heavy = os.environ.get("LLM_MODEL_HEAVY")
    for number in range(ROUNDS):
        if result():
            break
        if number == 1 and heavy and not model:
            writers.append(heavy)  # slower and dearer, so only for reports the other two could not crack at once
        history = "".join(
            f"\n\nAttempt {i} did not reproduce it.\n```python\n{a['script']}\n```\nWhat happened: {a['why']}\n"
            + llm.data("sandbox log", a["run"]["log"][-3000:] if a["run"] else "not run")
            for i, a in enumerate(attempts, 1))
        with runner.Pool(3) as pool:
            attempts += pool.map(lambda w: ask_and_test(w, history), writers)
    return result() or partly_upgraded(state, attempts, seen["packages"], run) or {"reproduced": False, "script": None, "attempts": attempts}
