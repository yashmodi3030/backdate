"""Runs single issues again with the current code and puts them into a saved result. Usage: python evals/redo.py VARIANT SET:CASE ...

For a change that can only affect known issues, for example a script rule: the other saved runs would have gone the same way."""
import json
import sys
from concurrent.futures import ThreadPoolExecutor

from run import HERE, one, summarise

variant, chosen = sys.argv[1], [a.split(":") for a in sys.argv[2:]]
with ThreadPoolExecutor(5) as pool:
    new = dict(zip([case for _, case in chosen], pool.map(lambda c: one(c[1], variant), chosen)))
for name in {s for s, _ in chosen}:
    path = HERE / "results" / f"{name}-e2b-{variant}.json"
    rows = [new.get(r["case"], r) for r in json.loads(path.read_text())["rows"]]
    summary = {**summarise(name, variant, rows), "run_again": sorted(c for s, c in chosen if s == name)}
    path.write_text(json.dumps({"summary": summary, "rows": rows}, indent=1))
    print(json.dumps(summary))
