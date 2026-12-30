"""Backdate web app. Each step is its own request; the browser carries the signed state between them."""
import hashlib
import hmac
import json
import logging
import os
import queue
import threading
import uuid
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel

load_dotenv(".env")
load_dotenv(".env.local")

from vercel.sandbox.sync import SandboxApiError  # noqa: E402

from backdate import check, hunt, judge, limits, llm, read, reply, runner, scout, script  # noqa: E402  (they need the environment)

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
log = logging.getLogger("backdate")



class Start(BaseModel):
    url: str
    known: read.Known | None = None


class Signed(BaseModel):
    state: str
    signature: str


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
    if isinstance(error, SandboxApiError):
        return "The sandbox service is busy or has reached its limit. Try again in a minute, or open a saved example.", 503
    return "Something failed on our side. Try again.", 500


@app.exception_handler(read.UserError)
@app.exception_handler(Exception)
def any_error(_, error):
    message, status = explain(error)
    return JSONResponse({"error": message}, status)


@app.get("/")
def page():
    return FileResponse(Path(__file__).parent / "backdate" / "page.html")


class Watcher:
    """Turns a step into a stream of lines: one per sandbox run as it starts and ends, then the sealed state."""

    def __init__(self, state):
        self.state, self.lines = state, queue.Queue()

    def run(self, *args, label="", **kwargs):
        number = uuid.uuid4().hex[:8]
        self.lines.put({"run": number, "label": label})
        result = runner.run(*args, **kwargs)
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
        threading.Thread(target=self.work, args=(step,), daemon=True).start()
        while (line := self.lines.get()) is not None:
            yield json.dumps(line) + "\n"


def watched(state, step):
    return StreamingResponse(Watcher(state).stream(step), media_type="application/x-ndjson", headers={"X-Accel-Buffering": "no"})


@app.post("/api/read")
def step_read(start: Start, request: Request):
    issue = read.fetch(start.url)
    spend(request)
    state = {"issue": issue, "usage": []}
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


@app.post("/api/check")
def step_check(signed: Signed, request: Request):
    state = opened(signed, "check")
    spend(request)

    def step(watcher):
        state.update(check.check(state, state["usage"], run=watcher.run))
        state["next"] = "hunt" if check.worth_hunting(state) else "done"
        state["reply"] = reply.draft(state)
    return watched(state, step)


@app.post("/api/hunt")
def step_hunt(signed: Signed, request: Request):
    state = opened(signed, "hunt")
    spend(request)

    def step(watcher):
        state.update(hunt.hunt(state, state["usage"], run=watcher.run))
        state["next"] = "done"
        state["reply"] = reply.draft(state)
    return watched(state, step)
