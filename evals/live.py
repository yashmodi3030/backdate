"""Run one issue through a deployed Backdate, the way the page does. Usage: python evals/live.py SITE ISSUE_URL [SAVE_AS]"""
import json
import sys
import time
from pathlib import Path

import httpx


def post(site, step, body):
    with httpx.stream("POST", f"{site}/api/{step}", json=body, timeout=300) as reply:
        last = [line for line in reply.iter_lines() if line][-1]
    data = json.loads(last)
    if "state" not in data:
        sys.exit(f"{step} failed: {data}")
    return data


def main(site, issue, save=None):
    started, step, body = time.time(), "read", {"url": issue}
    while step != "done":
        body = post(site, step, body)
        state = json.loads(body["state"])
        step = state["next"]
    print(f"{round(time.time() - started)}s  {state['sandboxes']} sandboxes  ${state['cost']:.4f}  {state['verdict']}  {state['why']}", flush=True)
    if save:
        state["issue"]["body"] = ""  # the reporter's text stays on GitHub
        Path(__file__).parent.parent.joinpath("backdate", "saved", f"{save}.json").write_text(json.dumps(state))


if __name__ == "__main__":
    main(*sys.argv[1:])
