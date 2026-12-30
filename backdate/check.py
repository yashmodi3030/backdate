"""Step 4. Runs the same script before and after each suspect release, then judges."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

from packaging.requirements import Requirement

from . import judge, pypi, runner, script


def pinned(requirements, package, version):
    return [r for r in requirements if Requirement(r).name != package] + [f"{package}=={version}"]


def roll_back(state, exact, base, run):
    """The same script with every dependency as it was the day after the reported version came out."""
    if len(base["packages"]) == 1:
        return {"outcome": "no_dependencies"}
    uploaded = pypi.releases(state["package"]).get(base["packages"][state["package"]])
    if not uploaded:
        return None
    day = (datetime.fromisoformat(uploaded) + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    day = min(day, state["issue"]["created_at"])
    result = run(state["python"], exact, day, state["script"], optional=exact[1:])
    return {"outcome": judge.outcome(result, state["facts"], state["modules"]), "date": day[:10], "run": result}


REPAIRS = 2


def run_all(state, exact, base, run):
    """Every before and after run, side by side. Returns (suspects, rollback)."""
    suspects = [dict(s, runs={}, outcomes={}) for s in state.get("suspects", [])]
    jobs = [(s, letter, version) for s in suspects for letter, version in (("A", s["new"]), ("B", s["old"]))]

    def one(job):
        s, _, version = job
        return run(state["python"], pinned(exact, s["package"], version), state["issue"]["created_at"], state["script"])

    with ThreadPoolExecutor(8) as pool:
        rolled = pool.submit(roll_back, state, exact, base, run)
        for (s, letter, _), result in zip(jobs, pool.map(one, jobs)):
            s["runs"][letter] = result
            s["outcomes"][letter] = judge.outcome(result, state["facts"], state["modules"])
    for s in suspects:
        a, b = s["runs"]["A"]["packages"], s["runs"]["B"]["packages"]
        s["also_changed"] = [f"{n}: {b.get(n, 'absent')} to {a.get(n, 'absent')}" for n in sorted({*a, *b})
                             if a.get(n) != b.get(n) and n != s["package"]] if a and b else []
    return suspects, rolled.result()


def broken_script_logs(suspects):
    """(log with the reported error, log of a healthy install where the script failed for a reason of its own), or None."""
    if any(judge.pair(s) == "cause" for s in suspects):
        return None
    return next(((s["runs"]["A"]["log"], s["runs"]["B"]["log"]) for s in suspects
                 if s["outcomes"]["A"] == "matches" and s["outcomes"]["B"] == "other_error"), None)


def check(state, usage, model=None, run=runner.run):
    suspects, rollback, repaired = [], None, False
    if state.get("reproduced"):
        base = state["attempts"][-1]["run"]
        # The version under test stays what it was in the first run, whatever the report's range allowed.
        exact = [f"{state['package']}=={base['packages'][state['package']]}", *state["requirements"][1:]]
        suspects, rollback = run_all(state, exact, base, run)
        refused = ""
        for _ in range(REPAIRS):
            logs = broken_script_logs(suspects)
            better = script.repair(state, *logs, usage, model, refused) if logs else None
            if not better:
                break
            # A new script proves nothing about the old runs, so every run is done again.
            tried = dict(state, script=better)
            new_suspects, new_rollback = run_all(tried, exact, base, run)
            if any(s["outcomes"]["A"] == "matches" for s in new_suspects):
                repaired, state, suspects, rollback = True, tried, new_suspects, new_rollback
            else:
                refused = better  # it no longer shows the reported bug, so the earlier script and runs stand
    name, why = judge.verdict(state["missing"], state.get("reproduced"), suspects, rollback)
    return {"suspects": suspects, "rollback": rollback, "script": state.get("script"), "repaired": repaired,
            "verdict": name, "why": why}
