"""Runs one script in one throwaway sandbox. Every environment gets its own, so runs cannot affect each other."""
import contextvars
import logging
import os
import random
import re
import time
from concurrent.futures import ThreadPoolExecutor

import httpx
import httpx2
from packaging.requirements import Requirement
from vercel.sandbox import sync as sandbox
from vercel.sandbox.sync import NetworkPolicy, SandboxApiError, SandboxResources, SnapshotSource

log = logging.getLogger("backdate")

# PyPI for packages, the rest only to download older Python versions.
INSTALL_HOSTS = [
    "pypi.org",
    "files.pythonhosted.org",
    "github.com",
    "release-assets.githubusercontent.com",
    "releases.astral.sh",
]
# Old C code that today's compiler would refuse.
BUILD_ENV = {"CFLAGS": "-std=gnu17 -Wno-error=implicit-function-declaration -Wno-error=implicit-int -Wno-error=int-conversion -Wno-error=incompatible-pointer-types"}
RUN_SECONDS = 60
LOG_CHARS = 12000
# Wide, plain tracebacks: some command line tools draw boxes that cut messages in half.
SCRIPT_ENV = {"COLUMNS": "1000", "NO_COLOR": "1", "TERM": "dumb", "TYPER_STANDARD_TRACEBACK": "1", "_TYPER_STANDARD_TRACEBACK": "1"}


class Pool(ThreadPoolExecutor):
    """Threads that keep the request's context. On Vercel the sandbox credentials live there."""

    def submit(self, fn, /, *args, **kwargs):
        return super().submit(contextvars.copy_context().run, fn, *args, **kwargs)


class VercelBox:
    """The few calls run_once needs, on Vercel Sandbox."""

    def __init__(self, hosts):
        self.box = create(NetworkPolicy.custom({host: () for host in hosts}))

    def __enter__(self):
        self.box.__enter__()
        return self

    def __exit__(self, *error):
        return self.box.__exit__(*error)

    def run(self, args, seconds, env=None):
        return self.box.run_command(args[0], list(args[1:]), capture_output=True, kill_after=seconds, env=env)

    def write(self, path, text):
        self.box.fs.write_text(path, text)

    def network_off(self):
        self.box.update(network_policy=NetworkPolicy.deny_all())


def open_box():
    if os.environ.get("E2B_API_KEY"):
        from .e2b_box import Box
        return Box(INSTALL_HOSTS)
    return VercelBox(INSTALL_HOSTS)


def create(policy):
    """A new Vercel sandbox. The free plan starts only so many a minute, so wait for a turn."""
    give_up, saved = time.time() + 60, os.environ.get("SANDBOX_SNAPSHOT")
    source = SnapshotSource(snapshot_id=saved) if saved else None
    while True:
        try:
            return sandbox.create_sandbox(execution_time_limit=240, persistent=False, network_policy=policy, source=source,
                                          resources=SandboxResources(vcpus=1))
        except SandboxApiError as e:
            if source and e.status_code in (400, 404, 410):  # the saved image is gone, so go on without a compiler
                log.error("sandbox image %s cannot be used: %s", saved, e)
                source = None
                continue
            if e.status_code != 429 or time.time() > give_up:
                raise
            time.sleep(2 + random.random() * 3)


def install_args(requirements, cutoff, package_cutoffs=None):
    args = ["pip", "install", "--python", "env", "--exclude-newer", cutoff]
    for name, date in (package_cutoffs or {}).items():
        args += ["--exclude-newer-package", f"{name}={date}"]
    return args + ["--", *requirements]


def text(result):
    """What the script printed, without colours, screens full of blank lines and rulers as wide as the terminal."""
    out = ((result.stdout or b"") + (result.stderr or b"")).decode("utf-8", "replace")
    out = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", out)
    return re.sub(r"([=!_\-\u2500])\1{80,}", lambda m: m[1] * 10, re.sub(r"\n[\s\n]*\n\n", "\n\n", out))


def run(*args, **options):
    """`run_once`, a second time in a new sandbox if the first was lost. Lost twice, it is a run without a result, never evidence."""
    for _ in range(2):
        try:
            return run_once(*args, **options)
        except (httpx.TransportError, httpx2.TransportError) as e:
            log.warning("sandbox lost: %s", e)
    python, requirements, cutoff = args[:3]
    return {"python": python, "requirements": list(requirements), "cutoff": cutoff, "package_cutoffs": options.get("package_cutoffs") or {},
            "status": "lost", "exit_code": None, "log": "The connection to the sandbox was lost twice.", "packages": {}, "seconds": 0}


def run_once(python, requirements, cutoff, script=None, package_cutoffs=None, optional=(), label="", log_chars=LOG_CHARS):
    """Install packages as they stood at `cutoff`, switch the network off, then run the script.

    status: "install_failed" | "timeout" | "lost" | "ran". Only "ran" can count as evidence.
    `optional` requirements lose their version, or are dropped, one by one, if the full set cannot be installed together.
    `label` is only for whoever is watching.
    """
    started = time.time()
    record = {"python": python, "requirements": list(requirements), "cutoff": cutoff,
              "package_cutoffs": package_cutoffs or {}, "status": "install_failed",
              "exit_code": None, "log": "", "packages": {}}
    with open_box() as box:
        def cmd(*args, seconds=RUN_SECONDS, env=None):
            return box.run(args, seconds, env)

        def install(wanted, *extra):
            args = install_args(wanted, cutoff, package_cutoffs)
            return cmd("uv", *args[:2], *extra, *args[2:], seconds=90)

        def build(wanted):
            """Some old packages have no prebuilt files. Building them runs their code, but only in here."""
            return cmd("uv", *install_args(wanted, cutoff, package_cutoffs), seconds=120, env=BUILD_ENV)

        result = cmd("uv", "venv", "--seed", "--exclude-newer", cutoff, "--python", python, "env", seconds=90)
        if result.returncode == 0:
            result = install(requirements, "--only-binary", ":all:")
            if result.returncode != 0:
                result = build(requirements)
            if result.returncode != 0 and optional:
                kept = [r for r in requirements if r not in optional]
                for extra in optional:
                    # The exact version may not exist yet at this date. Another version is closer to the report than none.
                    for wanted in dict.fromkeys([extra, Requirement(extra).name]):
                        if install([*kept, wanted], "--dry-run").returncode == 0:
                            kept.append(wanted)
                            break
                record["requirements"] = kept
                result = build(kept)
        if result.returncode != 0:
            record["log"] = text(result)[-LOG_CHARS:]
            record["seconds"] = round(time.time() - started, 1)
            return record
        frozen = cmd("uv", "pip", "freeze", "--python", "env").stdout.decode()
        installed = dict(line.split("==", 1) for line in frozen.split() if "==" in line)
        # Every new environment has these two, so they say nothing about the bug.
        record["packages"] = {n: v for n, v in installed.items() if n not in ("pip", "wheel")}
        record["status"] = "ran"
        if script is not None:
            box.write("repro.py", script)
            box.network_off()
            t = time.time()
            result = cmd("env/bin/python", "-I", "repro.py", env=SCRIPT_ENV)
            record["exit_code"] = result.returncode
            record["log"] = text(result)[-log_chars:]
            if time.time() - t >= RUN_SECONDS - 1:
                record["status"] = "timeout"
    record["seconds"] = round(time.time() - started, 1)
    return record
