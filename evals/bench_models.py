"""Compare models on the two model-heavy steps. Usage: python evals/bench_models.py script|read MODEL [MODEL ...]

Uses 8 issues that are kept out of the final results, twice each, and writes evals/results/bench-STEP-MODEL.json.
Every script gets the same facts, read once by the default model, so only the script writer differs.
"""
import json
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE.parent))
from dotenv import load_dotenv  # noqa: E402

load_dotenv(HERE.parent / ".env")
load_dotenv(HERE.parent / ".env.local")
from backdate import check, judge, pypi, read, runner, script  # noqa: E402

CASES = {k: v for k, v in json.loads((HERE / "cases.json").read_text()).items() if v["use"] == "choose models"}
REPEATS = 2
SANDBOXES = threading.Semaphore(9)  # the free plan allows 10 at once


def limited(*args, **kwargs):
    with SANDBOXES:
        return runner.run(*args, **kwargs)


def issue(name):
    """The report, fetched once and kept out of git."""
    path = HERE / "issues" / f"{name}.json"
    if not path.exists():
        repo, number = CASES[name]["issue"].split("#")
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(read.fetch(f"https://github.com/{repo}/issues/{number}")))
    return json.loads(path.read_text())


def shared_facts(name):
    path = HERE / "issues" / f"{name}.facts.json"
    if not path.exists():
        path.write_text(json.dumps(read.read(issue(name), [])))
    return json.loads(path.read_text())


def write_one(name, model):
    usage, state = [], {"issue": issue(name), **shared_facts(name)}
    row = {"case": name, "step": "script", "reproduced": False, "solved": False, "error": None}
    try:
        state.update(script.write(state, usage, model, limited))
        row["reproduced"] = row["solved"] = state["reproduced"]
        row["attempts"] = [a["why"] for a in state["attempts"]]
        if state["reproduced"] and CASES[name]["cause"]:
            package, old, new = CASES[name]["cause"]
            state["suspects"] = [{"package": package, "old": old, "new": new, "released": pypi.releases(package)[new]}]
            done = check.check(state, usage, model, limited)
            row["solved"], row["outcomes"] = done["verdict"] == judge.UPSTREAM, done["suspects"][0]["outcomes"]
            row["repaired"] = done["repaired"]
    except Exception as e:  # one broken case must not lose the others
        row["error"] = f"{type(e).__name__}: {e}"
    return {**row, "usage": usage}


def read_one(name, model):
    usage, row = [], {"case": name, "step": "read", "solved": False, "error": None}
    try:
        got = read.read(issue(name), usage, model)
        row.update(dropped=got["dropped"], requirements=got["requirements"],
                   facts={k: v["value"] for k, v in got["facts"].items() if isinstance(v, dict)})
        want = shared_facts(name)["facts"]
        same = lambda key: judge.normalise((got["facts"][key] or {}).get("value", "")) == judge.normalise((want[key] or {}).get("value", ""))
        row["solved"] = got["package"] == CASES[name]["package"] and (same("error_message") if want["error_message"] else bool(got["facts"]["wrong_output"]))
    except Exception as e:  # one broken case must not lose the others
        row["error"] = f"{type(e).__name__}: {e}"
    return {**row, "usage": usage}


def summarise(model, step, rows):
    calls = [u for r in rows for u in r["usage"]]
    seconds = sorted(u["seconds"] for u in calls) or [0]
    cost = sum(u["cost"] or 0 for u in calls)
    solved = sum(r["solved"] for r in rows)
    return {
        "provider": os.environ["LLM_PROVIDER"], "model": model, "step": step, "date": time.strftime("%Y-%m-%d %H:%M"),
        "solved": solved, "of": len(rows), "reproduced": sum(r.get("reproduced", False) for r in rows),
        "same_when_repeated": sum(rows[i]["solved"] == rows[i + 1]["solved"] for i in range(0, len(rows), REPEATS)),
        "cost": round(cost, 4), "cost_per_solved": round(cost / solved, 4) if solved else None,
        "calls": len(calls), "p50_seconds": seconds[len(seconds) // 2], "p95_seconds": seconds[int(len(seconds) * .95)],
        "facts_dropped_for_bad_quotes": sum(len(r.get("dropped", [])) for r in rows), "errors": sum(bool(r["error"]) for r in rows)}


def main(step, models):
    work = read_one if step == "read" else write_one
    names = [n for n in CASES for _ in range(REPEATS)]
    # Models take turns, so a slow moment at the provider hits all of them alike.
    jobs = [(name, i, model) for i, name in enumerate(names) for model in models]
    with ThreadPoolExecutor(12) as pool:
        done = list(pool.map(lambda job: work(job[0], job[2]), jobs))
    for model in models:
        rows = [row for row, job in zip(done, jobs) if job[2] == model]
        summary = summarise(model, step, rows)
        out = HERE / "results" / f"bench-{step}-{model.split('/')[-1]}.json"
        out.parent.mkdir(exist_ok=True)
        out.write_text(json.dumps({"summary": summary, "rows": rows}, indent=1))
        print(json.dumps(summary), flush=True)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2:])
