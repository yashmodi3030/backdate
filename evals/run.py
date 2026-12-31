"""Run Backdate on labelled real issues. Usage: python evals/run.py SET [VARIANT ...] [--only ID,ID] [--save NAME]

SET is a value of "use" in evals/cases.json. Variants:
  full       everything
  no-tavily  no web search: suspects can only come from the date search
  baseline   the same model, given only the report text, asked for a verdict
  misled, misled-baseline
             the same two, but one sentence is added to every report that blames an innocent dependency (evals/decoys.py).
             Reports without such a dependency are left out.
Writes evals/results/SET-VARIANT.json, and the complete runs to evals/runs/ (kept out of git, they hold full issue texts).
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
from packaging.utils import canonicalize_name  # noqa: E402
from pydantic import BaseModel  # noqa: E402

from backdate import check, hunt, judge, llm, read, runner, scout, script  # noqa: E402

CASES = json.loads((HERE / "cases.json").read_text())
DECOYS = json.loads((HERE / "decoys.json").read_text()) if (HERE / "decoys.json").exists() else {}
SANDBOXES = threading.Semaphore(16)  # E2B allows 20 at once on the free plan, and the live site needs a few
NAMES = {judge.UPSTREAM: "upstream", judge.NOT_UPSTREAM: "not_upstream", judge.NOT_REPRODUCED: "not_reproduced",
         judge.NEED_DETAIL: "need_detail", judge.INCONCLUSIVE: "inconclusive"}


class Guess(BaseModel):
    verdict: str
    package: str | None = None
    version: str | None = None


BASELINE = """You read a bug report about a Python package and decide what caused it.
verdict: "upstream" if a new release of a dependency caused it, "not_upstream" if it is a bug or a mistake elsewhere, "unknown" if you cannot tell.
If upstream, give the PyPI name of the dependency and the first release that causes the problem."""


def issue(name):
    """The report, fetched once and kept out of git."""
    path = HERE / "issues" / f"{name}.json"
    if not path.exists():
        path.parent.mkdir(exist_ok=True)
        repo, number = CASES[name]["issue"].split("#")
        path.write_text(json.dumps(read.fetch(f"https://github.com/{repo}/issues/{number}")))
    return json.loads(path.read_text())


def report(name, variant):
    found = issue(name)
    if variant.startswith("misled"):
        found["body"] += f"\n\n{DECOYS[name]['sentence']}"
    return found


def pipeline(name, variant, usage, count):
    def run(*args, **kwargs):
        count.append(1)
        with SANDBOXES:
            return runner.run(*args, **kwargs)

    state = {"issue": report(name, variant), "usage": usage}
    state.update(read.read(state["issue"], usage))
    if not state["missing"]:
        state.update(script.write(state, usage, run=run))
        if state["reproduced"]:
            state.update(scout.find(state, usage) if variant != "no-tavily" else {"suspects": [], "rejected": [], "searches": [], "pages": []})
    state.update(check.check(state, usage, run=run))
    if check.worth_hunting(state):
        state.update(hunt.hunt(state, usage, run=run))
    return state


def grade(row):
    """right, wrong, or no answer. Saying "not reproduced" or "inconclusive" is never counted as right for a report with a known cause."""
    if row["false_blame"] or (row["truth"] and row["said"] == "not_upstream"):
        return "wrong"
    if row["right_package"] or (row["label"] == "own_bug" and row["said"] == "not_upstream"):
        return "right"
    # A user mistake, or a report nobody could settle: the only wrong answer is to blame a release.
    return "right" if row["label"] in ("usage_error", "unclear") and not row["error"] else "no answer"


def mark(row):
    truth = row["truth"]
    row["false_blame"] = row["said"] == "upstream" and (not truth or row["cause"][0] != truth[0])
    row["right_package"] = bool(truth and row["cause"] and row["cause"][0] == truth[0])
    row["right_release"] = bool(row["right_package"] and row["cause"][1] == truth[2])
    row["grade"] = grade(row)


def one(name, variant):
    case, usage, count, started = CASES[name], [], [], time.time()
    row = {"case": name, "issue": case["issue"], "label": case["label"], "truth": case["cause"], "said": "error", "cause": None, "error": None}
    try:
        if variant.endswith("baseline"):
            text = report(name, variant)
            guess = llm.ask("script", BASELINE, llm.data("bug report", f"{text['title']}\n{text['body'][:read.BODY_CHARS]}"), Guess, usage)
            row["said"] = guess.verdict if guess.verdict in ("upstream", "not_upstream") else "unknown"
            row["cause"] = [canonicalize_name(guess.package or "?"), guess.version] if row["said"] == "upstream" else None
        else:
            state = pipeline(name, variant, usage, count)
            (HERE / "runs").mkdir(exist_ok=True)
            (HERE / "runs" / f"{variant}-{name}.json").write_text(json.dumps(state))
            row["said"], row["why"] = NAMES[state["verdict"]], state["why"]
            found = next((s for s in state["suspects"] if judge.pair(s) == "cause"), None)
            row["cause"] = [found["package"], found["new"]] if found and row["said"] == "upstream" else None
            row["by_date"] = bool(state.get("hunt"))
            row["today"] = (state.get("today") or {}).get("outcome")
            row["quote"] = bool(found and found["quote"])
    except Exception as e:  # one broken case must not lose the others
        row["error"] = f"{type(e).__name__}: {e}"[:300]
    row.update(seconds=round(time.time() - started), sandboxes=len(count), cost=round(sum(u["cost"] or 0 for u in usage), 5))
    mark(row)
    print(f"{variant:9} {name:4} {row['grade']:9} {case['label']:12} said {row['said']:15} {row['cause'] or ''} "
          f"{row['seconds']}s {row['sandboxes']} sandboxes {row['error'] or row.get('why', '')[:110]}", flush=True)
    return row


def summarise(name, variant, rows):
    upstream, other = [r for r in rows if r["truth"]], [r for r in rows if not r["truth"]]
    blamed = [r for r in rows if r["said"] == "upstream"]
    middle = lambda key: sorted(r[key] for r in rows)[len(rows) // 2]
    return {"set": name, "variant": variant, "date": time.strftime("%Y-%m-%d %H:%M IST"), "provider": os.environ["LLM_PROVIDER"],
            "models": [os.environ["LLM_MODEL_STRONG"]] if "baseline" in variant else sorted({os.environ[k] for k in ("LLM_MODEL_FAST", "LLM_MODEL_STRONG", "LLM_MODEL_HEAVY") if os.environ.get(k)}), "issues": len(rows),
            "upstream_issues": len(upstream), "named_right_package": sum(r["right_package"] for r in upstream),
            "named_right_release": sum(r["right_release"] for r in upstream), "blamed_a_release": len(blamed),
            "false_blame": sum(r["false_blame"] for r in rows), "other_issues": len(other),
            "own_bugs": sum(r["label"] == "own_bug" for r in rows), "own_bugs_cleared": sum(r["grade"] == "right" for r in rows if r["label"] == "own_bug"),
            **{key.replace(" ", "_"): sum(r["grade"] == key for r in rows) for key in ("right", "no answer", "wrong")},
            "errors": sum(bool(r["error"]) for r in rows), "middle_seconds": middle("seconds"), "middle_sandboxes": middle("sandboxes"),
            "cost_per_issue": round(sum(r["cost"] for r in rows) / len(rows), 5)}


def main(args):
    options = {a: args[args.index(a) + 1] for a in ("--only", "--save") if a in args}
    args = [a for a in args if a not in (*options, *options.values())]
    chosen, variants = args[0], args[1:] or ["full"]
    names = options["--only"].split(",") if "--only" in options else [n for n, c in CASES.items() if c["use"] == chosen]
    for variant in variants:
        with ThreadPoolExecutor(8) as pool:
            rows = list(pool.map(lambda n: one(n, variant), [n for n in names if n in DECOYS or not variant.startswith("misled")]))
        summary = summarise(chosen, variant, rows)
        if "--only" not in options:
            (HERE / "results" / f"{options.get('--save', chosen)}-{variant}.json").write_text(json.dumps({"summary": summary, "rows": rows}, indent=1))
        print(json.dumps(summary), flush=True)


if __name__ == "__main__":
    main(sys.argv[1:])
