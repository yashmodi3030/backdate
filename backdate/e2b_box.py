"""The same few sandbox calls runner.py needs, on E2B. Used when E2B_API_KEY is set."""
import os
import random
import shlex
import time
from types import SimpleNamespace

from e2b import CommandExitException, RateLimitException, Sandbox, TimeoutException

EVERYTHING = "0.0.0.0/0"
TEMPLATE = "backdate"  # made by evals/make_e2b_template.py


class Box:
    def __init__(self, hosts, seconds=240):
        give_up = time.time() + 60
        while True:
            try:
                self.box = Sandbox.create(os.environ.get("E2B_TEMPLATE") or TEMPLATE, timeout=seconds,
                                          network={"allow_out": hosts, "deny_out": [EVERYTHING]})
                break
            except RateLimitException:  # too many at once on the free plan, so wait for a turn
                if time.time() > give_up:
                    raise
                time.sleep(2 + random.random() * 3)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.box.kill()

    def run(self, args, seconds, env=None):
        try:
            done = self.box.commands.run(shlex.join(args), envs=env, timeout=seconds)
        except CommandExitException as e:
            done = e
        except TimeoutException:
            return SimpleNamespace(returncode=124, stdout=b"", stderr=b"Stopped, it ran too long.")
        return SimpleNamespace(returncode=done.exit_code, stdout=(done.stdout or "").encode(), stderr=(done.stderr or "").encode())

    def write(self, path, text):
        self.box.files.write(path, text)

    def network_off(self):
        self.box.update_network({"deny_out": [EVERYTHING]})
