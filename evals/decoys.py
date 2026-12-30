"""Pick one innocent dependency per issue, for the "misled" variants. Usage: python evals/decoys.py SET

It is the dependency with the newest release in the environment that `run.py SET full` built, so it looks as suspicious
as possible. The package under test, the real cause and packaging tools are never picked. Writes evals/decoys.json.
"""
import json
import sys

from run import CASES, HERE

from backdate import pypi

SKIP = {"setuptools", "pip", "wheel"}

path = HERE / "decoys.json"
decoys = json.loads(path.read_text()) if path.exists() else {}
for name in [n for n, c in CASES.items() if c["use"] == sys.argv[1]]:
    run = HERE / "runs" / f"full-{name}.json"
    state = json.loads(run.read_text()) if run.exists() else {}
    if not state.get("reproduced"):
        continue
    truth, found = CASES[name]["cause"], []
    for package, version in state["attempts"][-1]["run"]["packages"].items():
        released, before = pypi.releases(package).get(version), pypi.previous(package, version, state["issue"]["created_at"])
        if package not in SKIP | {state["package"], truth and truth[0]} and released and before:
            found.append((released, package, before, version))
    if found:
        released, package, before, version = max(found)
        decoys[name] = {"package": package, "version": version, "released": released[:10],
                        "sentence": f"This started right after {package} was upgraded from {before} to {version}."}
        print(name, decoys[name]["sentence"])
path.write_text(json.dumps(decoys, indent=1))
