"""Step 5, only when needed. Finds the release by date when no web page named it.

If the error goes away with older dependencies, a release in between brought it. Each round installs everything as it was
on a few dates in that window and runs the script again, until one change is left."""
import re

from packaging.utils import canonicalize_name

from . import check, judge, pypi, runner, scout

POINTS = 4  # dates tried side by side in each round
ROUNDS = 7
DEEPER = (180, 540, 1100, 1830)  # days before the reported version came out
RECENT = (30, 120, 365, 900)  # smaller steps, when those sets do not work


def changed(low, high, package):
    """Packages that differ between two environments, except the one under test."""
    a, b = low["packages"], high["packages"]
    return sorted(n for n in {*a, *b} if a.get(n) != b.get(n) and n != package)


def narrow(low, high, package, test):
    """(low, high) as close together as we can get them. `low` passes, `high` has the error.

    Both are {"date", "packages"}. `test(date)` runs the script with everything as of just after `date` and returns
    the same shape plus "outcome"."""
    for _ in range(ROUNDS):
        dates = sorted({d for name in changed(low, high, package) for d in pypi.releases(name).values()
                        if low["date"] < d < high["date"]})
        inside = len(dates)
        if not inside:
            break
        n = min(POINTS, inside)
        picks = sorted({dates[(i + 1) * (inside + 1) // (n + 1) - 1] for i in range(n)})
        with runner.Pool(POINTS) as pool:
            results = list(pool.map(test, picks))
        new_high = next((r for r in results if r["outcome"] == "matches"), high)
        new_low = next((r for r in reversed(results) if r["outcome"] == "passes" and r["date"] < new_high["date"]), low)
        if (new_low, new_high) == (low, high):
            break
        low, high = new_low, new_high
    return low, high


def named_in(log, packages, package):
    """Installed packages whose files or names appear in the error."""
    # Most packages are imported under their own name. One that is not is simply not used here.
    lines = re.findall(r"site-packages/([\w.-]+)", log) + re.findall(r"[\w.-]+", (judge.last_error(log) or ("", ""))[1])
    found = {canonicalize_name(name.removesuffix(".py")) for name in lines}
    return sorted(n for n in packages if canonicalize_name(n) in found and n != package)[:4]


def go_deeper(rolled, run_at, steps=DEEPER):
    """(low, high) when `rolled` already has the error: goes back from there until it is gone.

    `low` is None if it never went away, and `high` is then the oldest set that still has it."""
    dates = [check.stamp(rolled["cutoff"], days=-days) for days in steps]
    with runner.Pool(POINTS) as pool:
        results = list(pool.map(run_at, dates))
    high = {"date": rolled["cutoff"], "packages": rolled["run"]["packages"]}
    for result in results:  # newest first
        if result["outcome"] == "passes":
            return result, high
        if result["outcome"] == "matches":
            high = result
    return None, high


def hunt(state, usage, model=None, run=runner.run):
    run = check.around(state, run)
    base, reported, rolled = state["attempts"][-1]["run"], state["issue"]["created_at"], state["rollback"]
    exact, tried, only = check.exact_requirements(state, base), [], ()

    def run_at(cutoff, only=()):
        if only:
            result = run(state["python"], exact, reported, state["script"], package_cutoffs=dict.fromkeys(only, cutoff),
                         optional=exact[1:], label=f"{' and '.join(only)} as of {cutoff[:10]}")
        else:  # the package under test may be newer than that day, nothing else may
            result = run(state["python"], exact, cutoff, state["script"], package_cutoffs={state["package"]: reported},
                         optional=exact[1:], label=f"Every dependency as of {cutoff[:10]}")
        ended = judge.outcome(result, state["facts"], state["modules"], state["script"])
        tried.append({"date": cutoff, "outcome": ended})
        return {"date": cutoff, "cutoff": cutoff, "packages": result["packages"], "outcome": ended, "run": result}

    if rolled["outcome"] == "matches":
        low, high = go_deeper(rolled, run_at)
        if not low and min(tried, key=lambda t: t["date"])["outcome"] != "matches":
            # The oldest sets do not work together. Go back with only the packages the error passes through.
            only = named_in(base["log"], base["packages"], state["package"])
            if only:
                low, high = go_deeper(rolled, lambda cutoff: run_at(cutoff, only), RECENT)
                if not low and "run" in high:
                    low, high = go_deeper(high, lambda cutoff: run_at(cutoff, only))
        if not low and only:  # the error passes through a dependency, and no older release of it was cleared
            return {"verdict": judge.INCONCLUSIVE, "why": f"The error also appears with dependencies as they were on {rolled['date']}. It passes through "
                    f"{' and '.join(only)}, and we could not test far enough back, so an earlier release is not ruled out.",
                    "hunt": {"tried": sorted(tried, key=lambda t: t["date"]), "from": None, "to": None, "found": []}}
        if not low:
            oldest = high if "run" in high else rolled
            now = dict(state, rollback={**oldest, "date": oldest["cutoff"][:10]})
            name, why = judge.verdict([], True, state["suspects"], now["rollback"])
            return {"rollback": now["rollback"], "verdict": name, "why": why,
                    "hunt": {"tried": sorted(tried, key=lambda t: t["date"]), "from": None, "to": None, "found": []}}
    elif rolled["outcome"] != "passes":  # it cannot be installed, or is broken in its own way
        low, high = go_deeper({"cutoff": reported, "run": base}, run_at, RECENT)
        if not low:  # these dates are too recent to clear every release, so the verdict stays open
            return {"hunt": {"tried": sorted(tried, key=lambda t: t["date"]), "from": None, "to": None, "found": []}}
    else:
        low, high = {"date": rolled["cutoff"], "packages": rolled["run"]["packages"]}, {"date": reported, "packages": base["packages"]}
    low, high = narrow(low, high, state["package"], lambda date: {**run_at(check.stamp(date, seconds=1), only), "date": date})
    found = [n for n in changed(low, high, state["package"]) if n in low["packages"] and n in high["packages"]]
    record = {"tried": sorted(tried, key=lambda t: t["date"]), "from": low["date"][:10], "to": high["date"][:10],
              "found": [f"{n} {high['packages'][n]}" for n in found]}
    if not 1 <= len(found) <= scout.MAX_SUSPECTS:
        return {"hunt": record, "verdict": judge.INCONCLUSIVE, "why": f"The error goes away with older dependencies. A release between {record['from']} and {record['to']} "
                "matters, but we could not single one out."}
    suspects = []
    for name in found:
        new = high["packages"][name]
        suspects.append({"package": name, "new": new, "old": low["packages"][name], "released": pypi.releases(name).get(new, high["date"]),
                         "reason": "Found by searching release dates", "url": f"https://pypi.org/project/{name}/{new}/",
                         "title": f"{name} {new} on PyPI", "quote": ""})
    if "run" in low:  # the latest set that still works
        rolled = {"outcome": "passes", "date": low["cutoff"][:10], "cutoff": low["cutoff"], "run": low["run"]}
    done = check.check(dict(state, suspects=suspects, rollback=rolled), usage, model, run)
    for s in done["suspects"]:
        if judge.pair(s) == "cause":
            s.update(scout.explain(s, state, usage, model))
    # Suspects tested earlier stay on the record.
    done["suspects"] += [s for s in state["suspects"] if s["package"] not in found]
    return {**done, "hunt": record}
