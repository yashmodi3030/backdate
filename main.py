"""Backdate web app. Each step is its own request; the browser carries the signed state between them."""
import contextvars
import hashlib
import hmac
import json
import logging
import os
import queue
import threading
import time
import uuid
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

load_dotenv(".env")
load_dotenv(".env.local")

from e2b import SandboxException  # noqa: E402
from vercel.sandbox.sync import SandboxApiError  # noqa: E402

from backdate import check, hunt, judge, limits, llm, read, reply, runner, scout, script  # noqa: E402  (they need the environment)

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
log = logging.getLogger("backdate")
SAVED = Path("backdate/saved")

class Start(BaseModel):
    url: str = Field("", max_length=300)
    text: str = Field("", max_length=30000)  # a pasted report instead of a link
    date: str = Field("", max_length=10)
    known: read.Known | None = None


class Signed(BaseModel):
    state: str
    signature: str


class Edited(Signed):
    script: str = Field(max_length=10000)


def sign(state):
    return hmac.new(os.environ["SIGNING_KEY"].encode(), state.encode(), hashlib.sha256).hexdigest()


def seal(state):
    text = json.dumps(state)
    return {"state": text, "signature": sign(text)}


def opened(signed, step):
    """The state, only if we made it and it is ready for this step. Nobody can hand us their own script or runs."""
    if not hmac.compare_digest(sign(signed.state), signed.signature):
        raise read.UserError("This check was changed outside Backdate. Start again.")
    state = json.loads(signed.state)
    if state["next"] != step:
        raise read.UserError("That step does not come next. Start again.")
    return state


def spend(request):
    # Vercel sets this header itself, so a visitor cannot fake it.
    limits.spend(request.headers.get("x-vercel-forwarded-for") or (request.client.host if request.client else "unknown"))


def explain(error):
    """(message for the visitor, status code)"""
    if isinstance(error, read.UserError):
        return str(error), 400
    log.error("%s: %s", type(error).__name__, error, exc_info=error)
    if isinstance(error, llm.ModelError):
        return "The model did not give a usable answer. Try again.", 502
    if isinstance(error, (SandboxApiError, SandboxException)):
        return "The sandbox service is busy or has reached its limit. Try again in a minute, or open a saved example.", 503
    return "Something failed on our side. Try again.", 500


@app.exception_handler(read.UserError)
@app.exception_handler(Exception)
def any_error(_, error):
    message, status = explain(error)
    return JSONResponse({"error": message}, status)


@app.get("/")
def page():
    return FileResponse("backdate/page.html")


@app.get("/results")
def results_page():
    return FileResponse("backdate/results.html")


@app.get("/icon.svg")
def icon():
    return FileResponse("backdate/icon.svg")


@app.get("/style.css")
def style():
    return FileResponse("backdate/style.css")


@app.get("/api/results")
def results():
    """What `python evals/run.py` saved. Files with "-e2b-" are the current version, the others are earlier ones."""
    return [{**json.loads(p.read_text()), "current": "-e2b-" in p.name}
            for name in ("recent", "fresh", "test", "dev", "showcase") for p in sorted(Path("evals/results").glob(f"{name}-*.json"))]


@app.get("/api/saved")
def saved_list():
    """Complete earlier runs, so a visitor can look around without waiting."""
    keep = ("verdict", "finished")
    runs = {p.stem: json.loads(p.read_text()) for p in sorted(SAVED.glob("*.json"), key=lambda p: int(p.stem.split("-")[0]))}
    return [{"name": name, "issue": {k: s["issue"][k] for k in ("repo", "number", "title", "url")}, **{k: s[k] for k in keep}}
            for name, s in runs.items()]


@app.get("/api/saved/{name}")
def saved_run(name: str):
    if name not in {p.stem for p in SAVED.glob("*.json")}:
        raise read.UserError("There is no saved run with that name.")
    return FileResponse(SAVED / f"{name}.json")


class Watcher:
    """Turns a step into a stream of lines: one per sandbox run as it starts and ends, then the sealed state."""

    def __init__(self, state):
        self.state, self.lines = state, queue.Queue()
        self.context = contextvars.copy_context()

    def run(self, *args, label="", **kwargs):
        number = uuid.uuid4().hex[:8]
        self.lines.put({"run": number, "label": label})
        result = runner.run(*args, label=label, **kwargs)
        self.state["sandboxes"] += 1
        ended = "done"
        if result["exit_code"] is not None and label != script.LOOKING:
            ended = judge.outcome(result, self.state["facts"], self.state.get("modules") or [])
        elif result["status"] != "ran":
            ended = "run_failed"
        self.lines.put({"run": number, "ended": ended, "seconds": result["seconds"]})
        return result

    def work(self, step):
        try:
            step(self)
            self.lines.put(seal(self.state))
        except Exception as error:  # the answer has already started, so an error has to travel inside it
            self.lines.put({"error": explain(error)[0]})
        self.lines.put(None)

    def stream(self, step):
        # The sandbox credentials belong to the request, so the thread needs the request's context.
        threading.Thread(target=self.context.run, args=(self.work, step), daemon=True).start()
        while (line := self.lines.get()) is not None:
            yield json.dumps(line) + "\n"


def watched(state, step):
    return StreamingResponse(Watcher(state).stream(step), media_type="application/x-ndjson", headers={"X-Accel-Buffering": "no"})


@app.post("/api/read")
def step_read(start: Start, request: Request):
    issue = read.pasted(start.text, start.date) if start.text else limits.fetch_issue(start.url)
    spend(request)
    state = {"issue": issue, "usage": [], "started": time.time(), "sandboxes": 0}
    state.update(read.read(issue, state["usage"], known=start.known))
    state["next"] = "check" if state["missing"] else "script"
    return seal(state)


@app.post("/api/script")
def step_script(signed: Signed, request: Request):
    state = opened(signed, "script")
    spend(request)

    def step(watcher):
        state.update(script.write(state, state["usage"], run=watcher.run))
        state["next"] = "scout" if state["reproduced"] else "check"
    return watched(state, step)


@app.post("/api/scout")
def step_scout(signed: Signed, request: Request):
    state = opened(signed, "scout")
    spend(request)
    state.update(scout.find(state, state["usage"]))
    state["next"] = "check"
    return seal(state)


def finish(state, following):
    state.update(next=following, reply=reply.draft(state), seconds=round(time.time() - state["started"]),
                 cost=sum(u["cost"] or 0 for u in state["usage"]), finished=time.strftime("%Y-%m-%d", time.gmtime()))


@app.post("/api/edit")
def step_edit(edited: Edited, request: Request):
    """The maintainer's own script takes the place of ours. It has to show the reported error first."""
    state = opened(edited, "done")
    if state["missing"] or not state.get("modules"):
        raise read.UserError("There is no environment to run a script in. Start again with the missing details.")
    problem = judge.script_problem(edited.script, state["facts"])
    if problem:
        raise read.UserError(f"This script cannot be used as a test, because {problem}.")
    spend(request)

    def step(watcher):
        result = watcher.run(state["python"], state["requirements"], state["issue"]["created_at"], edited.script,
                             optional=state["requirements"][1:], label="Your script")
        ended = judge.outcome(result, state["facts"], state["modules"], edited.script)
        if ended != "matches":
            last = judge.last_error(result["log"])
            raise read.UserError("Your script did not give the reported error. " + (f"It ended with {last[0]}: {last[1][:200]}" if last else "It finished without an error." if ended == "passes" else "It could not be run."))
        for old in ("rollback", "today", "hunt", "repaired"):
            state.pop(old, None)
        state["attempts"].append({"script": edited.script, "by": "you", "run": result, "why": script.WHY["matches"]})
        state.update(script=edited.script, reproduced=True, edited=True, started=time.time())
        # Suspects found earlier are tested again. Suspects found by date belong to the old runs.
        state["suspects"] = [s for s in state.get("suspects", []) if s["quote"]]
        state["next"] = "check" if state["suspects"] else "scout"
    return watched(state, step)


@app.post("/api/check")
def step_check(signed: Signed, request: Request):
    state = opened(signed, "check")
    spend(request)

    def step(watcher):
        state.update(check.check(state, state["usage"], run=watcher.run))
        finish(state, "hunt" if check.worth_hunting(state) else "done")
    return watched(state, step)


@app.post("/api/hunt")
def step_hunt(signed: Signed, request: Request):
    state = opened(signed, "hunt")
    spend(request)

    def step(watcher):
        state.update(hunt.hunt(state, state["usage"], run=watcher.run))
        finish(state, "done")
    return watched(state, step)
