"""The same few sandbox calls runner.py needs, on E2B. Used when E2B_API_KEY is set."""
import os
import random
import shlex
import time
from contextlib import contextmanager
from types import SimpleNamespace

import httpcore
import httpx
from connectrpc.errors import ConnectError
from e2b import CommandExitException, RateLimitException, Sandbox, TimeoutException
from e2b.exceptions import SandboxNotFoundException, SandboxNotRunningException, SandboxUnreachableException, ServiceBusyException

EVERYTHING = "0.0.0.0/0"
TEMPLATE = "backdate"  # made by evals/make_e2b_template.py
# The sandbox is gone or out of reach. E2B files some of these under TimeoutException, but they say nothing about the script.
LOST = (SandboxNotFoundException, SandboxNotRunningException, SandboxUnreachableException, httpx.TransportError, httpcore.NetworkError, ConnectError)


@contextmanager
def reaching():
    """Turns every way of losing a sandbox into the one error runner.run() answers with a new sandbox."""
    try:
        yield
    except LOST as e:
        raise httpx.ReadError(f"sandbox lost: {type(e).__name__}") from e


class Box:
    def __init__(self, hosts, seconds=360):
        give_up = time.time() + 60
        while True:
            try:
                self.box = Sandbox.create(os.environ.get("E2B_TEMPLATE") or TEMPLATE, timeout=seconds,
                                          network={"allow_out": hosts, "deny_out": [EVERYTHING]})
                break
            except (RateLimitException, ServiceBusyException):  # too many at once on the free plan, so wait for a turn
                if time.time() > give_up:
                    raise
                time.sleep(2 + random.random() * 3)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        try:
            self.box.kill()
        except LOST:
            pass  # it is gone already, or its own time limit ends it

    def run(self, args, seconds, env=None):
        try:
            with reaching():
                done = self.box.commands.run(shlex.join(args), envs=env, timeout=seconds)
        except CommandExitException as e:
            done = e
        except TimeoutException:
            return SimpleNamespace(returncode=124, stdout=b"", stderr=b"Stopped, it ran too long.")
        return SimpleNamespace(returncode=done.exit_code, stdout=(done.stdout or "").encode(), stderr=(done.stderr or "").encode())

    def write(self, path, text):
        with reaching():
            self.box.files.write(path, text)

    def network_off(self):
        with reaching():
            self.box.update_network({"deny_out": [EVERYTHING]})
