"""Backdate web app. Each step is its own request; the browser carries the signed state between them."""
import hashlib
import hmac
import json
import logging
import os
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

load_dotenv(".env")
load_dotenv(".env.local")

from backdate import check, limits, llm, read, scout, script  # noqa: E402  (they need the environment)

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
log = logging.getLogger("backdate")


class Start(BaseModel):
    url: str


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


@app.exception_handler(read.UserError)
def user_error(_, error):
    return JSONResponse({"error": str(error)}, 400)


@app.exception_handler(llm.ModelError)
def model_error(_, error):
    log.error("model error: %s", error)
    return JSONResponse({"error": "The model did not give a usable answer. Try this step again."}, 502)


@app.exception_handler(Exception)
def any_error(_, error):
    log.error("unexpected error: %s", type(error).__name__, exc_info=error)
    return JSONResponse({"error": "Something failed on our side. Try this step again."}, 500)


@app.get("/")
def page():
    return FileResponse(Path(__file__).parent / "backdate" / "page.html")


@app.post("/api/read")
def step_read(start: Start, request: Request):
    issue = read.fetch(start.url)
    spend(request)
    state = {"issue": issue, "usage": []}
    state.update(read.read(issue, state["usage"]))
    state["next"] = "check" if state["missing"] else "script"
    return seal(state)


@app.post("/api/script")
def step_script(signed: Signed, request: Request):
    state = opened(signed, "script")
    spend(request)
    state.update(script.write(state, state["usage"]))
    state["next"] = "scout" if state["reproduced"] else "check"
    return seal(state)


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
    state.update(check.check(state, state["usage"]))
    state["next"] = "done"
    return seal(state)
