"""Step 4. Runs the same script before and after each suspect release, then judges."""
from datetime import datetime, timezone

from packaging.requirements import Requirement

from . import judge, pypi, runner, script
from .pypi import stamp


def pinned(requirements, package, version):
    return [r for r in requirements if Requirement(r).name != package] + [f"{package}=={version}"]


REPAIRS = 2


def around(state, run):
    """`run`, for a report that only shows up on a partly upgraded install: a few packages move on, the rest stay at an older date."""
    mixed, reported = state.get("mixed"), state["issue"]["created_at"]
    if not mixed:
        return run

    def run_mixed(python, requirements, cutoff, script=None, package_cutoffs=None, **options):
        if mixed["cutoff"] < cutoff <= reported:
            newer = dict.fromkeys([state["package"], *mixed["newer"]], cutoff)
            package_cutoffs, cutoff = {**newer, **(package_cutoffs or {})}, mixed["cutoff"]
        return run(python, requirements, cutoff, script, package_cutoffs=package_cutoffs, **options)
    return run_mixed


def exact_requirements(state, base):
    """The version under test stays what it was in the first run, whatever the report's range allowed."""
    return [f"{state['package']}=={base['packages'][state['package']]}", *state["requirements"][1:]]


def roll_back(state, exact, base, run):
    """The same script with every dependency as it was the day after the reported version came out."""
    if len(base["packages"]) == 1:
        return {"outcome": "no_dependencies"}
    uploaded = pypi.releases(state["package"]).get(base["packages"][state["package"]])
    if not uploaded:
        return None
    day = min(stamp(uploaded, days=1), state["issue"]["created_at"])
    result = run(state["python"], exact, day, state["script"], optional=exact[1:], label=f"Every dependency as of {day[:10]}")
    return {"outcome": judge.outcome(result, state["facts"], state["modules"], state["script"]), "date": day[:10], "cutoff": day, "run": result}


def try_today(state, run):
    """The same script with the newest version of everything: does the maintainer still have to act?"""
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    names = [Requirement(r).name for r in state["requirements"]]
    result = run(state["python"], names, now, state["script"], optional=names[1:], label="Newest version of everything")
    return {"outcome": judge.outcome(result, state["facts"], state["modules"], state["script"]), "date": now[:10],
            "version": result["packages"].get(state["package"], ""), "run": result}


def run_all(state, exact, base, run, known=(None, None)):
    """Every before and after run, side by side. Returns (suspects, rollback, today).

    `known` holds a rollback and a today result that this same script already has."""
    suspects = [dict(s, runs={}, outcomes={}) for s in state.get("suspects", [])]
    jobs = [(s, letter, version) for s in suspects for letter, version in (("A", s["new"]), ("B", s["old"]))]

    def one(job):
        s, _, version = job
        return run(state["python"], pinned(exact, s["package"], version), state["issue"]["created_at"], state["script"],
                   label=f"{s['package']} {version}")

    with runner.Pool(8) as pool:
        rolled = pool.submit(lambda: known[0] or roll_back(state, exact, base, run))
        today = pool.submit(lambda: known[1] or try_today(state, run))
        for (s, letter, _), result in zip(jobs, pool.map(one, jobs)):
            s["runs"][letter] = result
            s["outcomes"][letter] = judge.outcome(result, state["facts"], state["modules"], state["script"])
    for s in suspects:
        a, b = s["runs"]["A"]["packages"], s["runs"]["B"]["packages"]
        s["also_changed"] = [f"{n}: {b.get(n, 'absent')} to {a.get(n, 'absent')}" for n in sorted({*a, *b})
                             if a.get(n) != b.get(n) and n != s["package"]] if a and b else []
    return suspects, rolled.result(), today.result()


def cross_check(state, suspect, exact, run, rollback):
    """The same two versions again in a second environment, where everything else is older.

    First choice is the day before the suspect came out. If that old set cannot be installed, the rollback date."""
    reported = state["issue"]["created_at"]
    # The two packages being compared may be newer than that day. Everything else may not.
    free = {state["package"]: reported, suspect["package"]: reported}
    days = [stamp(suspect["released"], seconds=-1)]
    if state.get("mixed"):  # the first test already had old packages around it, so this one needs older ones
        days = [min(days[0], stamp(state["mixed"]["cutoff"], days=-120))]
    if suspect["outcomes"].get("B") == "other_error":
        days.append(stamp(suspect["released"], days=-180))  # old enough to be before the second break, new enough to install
    if (rollback or {}).get("cutoff", reported) < reported:
        days.append(rollback["cutoff"])
    for day in days:
        def one(version):
            return run(state["python"], pinned(exact[:1], suspect["package"], version), day, state["script"], package_cutoffs=free,
                       label=f"{suspect['package']} {version}, rest as of {day[:10]}")

        with runner.Pool(2) as pool:
            old, new = pool.map(one, (suspect["old"], suspect["new"]))
        suspect["runs"].update(C=old, D=new)
        suspect["outcomes"].update({k: judge.outcome(suspect["runs"][k], state["facts"], state["modules"], state["script"]) for k in "CD"})
        suspect["cross_date"] = day[:10]
        if "run_failed" not in (suspect["outcomes"]["C"], suspect["outcomes"]["D"]) and (suspect["outcomes"].get("B") != "other_error" or judge.stacked(suspect)):
            break


def own_fault(run, outcome):
    """The log if the script failed on this install for a reason of its own, or never finished. Otherwise None."""
    if run["status"] == "timeout":
        return run["log"] + "\nThe script never finished and was stopped. It must end by itself."
    return run["log"] if outcome == "other_error" else None


def broken_script_logs(suspects, rollback=None, reported_log=""):
    """(log with the reported error, log of a healthy install where the script failed for a reason of its own), or None."""
    if any(judge.pair(s) == "cause" for s in suspects):
        return None
    for s in suspects:
        healthy = s["outcomes"]["A"] == "matches" and own_fault(s["runs"]["B"], s["outcomes"]["B"])
        if healthy:
            return s["runs"]["A"]["log"], healthy
    healthy = (rollback or {}).get("run") and own_fault(rollback["run"], rollback["outcome"])
    return (reported_log, healthy) if healthy else None


def still_fails(state, exact, run):
    result = run(state["python"], exact, state["issue"]["created_at"], state["script"], optional=exact[1:], label="Corrected script")
    return judge.outcome(result, state["facts"], state["modules"], state["script"]) == "matches"


def check(state, usage, model=None, run=runner.run):
    suspects, rollback, today, repaired, run = [], None, None, state.get("repaired", False), around(state, run)
    if state.get("reproduced"):
        base = state["attempts"][-1]["run"]
        exact = exact_requirements(state, base)
        suspects, rollback, today = run_all(state, exact, base, run, (state.get("rollback"), state.get("today")))
        refused = ""
        for _ in range(REPAIRS):
            logs = broken_script_logs(suspects, rollback, base["log"])
            better = script.repair(state, *logs, usage, model, refused) if logs else None
            if not better:
                break
            # A new script proves nothing about the old runs, so every run is done again.
            tried = dict(state, script=better)
            again = run_all(tried, exact, base, run)
            if any(s["outcomes"]["A"] == "matches" for s in again[0]) or still_fails(tried, exact, run):
                repaired, state, (suspects, rollback, today) = True, tried, again
            else:
                refused = better  # it no longer shows the reported bug, so the earlier script and runs stand
        causes = [s for s in suspects if judge.pair(s) == "cause"]
        if len(causes) == 1:
            cross_check(state, causes[0], exact, run, rollback)
        elif not causes:
            # The old release may only uncover a second break. Look for a clean pair among older packages.
            for s in [s for s in suspects if (s["outcomes"]["A"], s["outcomes"]["B"]) == ("matches", "other_error")][:2]:
                cross_check(state, s, exact, run, rollback)
    name, why = judge.verdict(state["missing"], state.get("reproduced"), suspects, rollback)
    released = pypi.releases(state["package"]).get(base["packages"][state["package"]]) if state.get("reproduced") else None
    return {"suspects": suspects, "rollback": rollback, "today": today, "script": state.get("script"), "repaired": repaired,
            "package_released": released, "verdict": name, "why": why}


def worth_hunting(state):
    """The bug is real and has dependencies around it, but no release has been shown to cause it."""
    rollback = state.get("rollback") or {}
    can_search = rollback.get("outcome") in ("passes", "matches", "other_error") or (rollback.get("run") or {}).get("status") == "install_failed"
    return bool(state.get("reproduced") and can_search
                and not any(judge.pair(s) == "cause" for s in state["suspects"]))
