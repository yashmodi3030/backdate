"""Step 1. GitHub issue link to facts, each backed by the reporter's own words."""
import os
import re
from datetime import datetime, timedelta, timezone

from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import canonicalize_name
from pydantic import BaseModel, Field

from . import llm, pypi, web

LINK = re.compile(r"https://github\.com/([\w.-]+)/([\w.-]+)/issues/(\d+)/?(?:[?#].*)?")
BODY_CHARS = 20000
OLDEST_PYTHON = 8  # the oldest one uv can still download


class UserError(Exception):
    """A problem the visitor can understand and act on."""


class Fact(BaseModel):
    value: str
    quote: str


class Facts(BaseModel):
    package: Fact | None = None
    package_version: Fact | None = None
    python_version: Fact | None = None
    error_type: Fact | None = None
    error_message: Fact | None = None
    wrong_output: Fact | None = None
    other_packages: list[Fact] = []


SYSTEM = """You read a bug report about a Python package and pull out facts. Do not guess and do not diagnose.
Every fact has a `value` and a `quote`. The quote must be copied character for character from the report, on one line, and must contain the evidence for the value. If the report does not say it, use null.

- package: the PyPI name of the package the report was filed against, not the dependency that is blamed.
- package_version: a PEP 440 specifier for that package, such as "==1.4.2", or "<11.0.0" if the report only gives a range.
- python_version: major.minor only, such as "3.11".
- error_type: the exception class of the main failure, such as "TypeError".
- error_message: the text after the exception class, exactly as printed, without the class name.
- wrong_output: only if the report shows no exception text at all, because the bug is a wrong result: the wrong value exactly as the reporter saw it, on one line. Pick the simplest single example.
- other_packages: other packages that were installed when the bug happened, as PEP 508 requirements. Leave out packages mentioned only as an aside. Leave out versions they only tried as a fix, and leave out standard library modules."""


class GitHubBusy(UserError):
    """GitHub answered that we asked too often."""


def fetch(url):
    match = LINK.fullmatch(url.strip())
    if not match:
        raise UserError("That is not a GitHub issue link. It should look like https://github.com/owner/repo/issues/123")
    owner, repo, number = match.groups()
    headers = {"Accept": "application/vnd.github+json"}
    if os.environ.get("GITHUB_TOKEN"):
        headers["Authorization"] = f"Bearer {os.environ['GITHUB_TOKEN']}"
    reply = web.call("GET", f"https://api.github.com/repos/{owner}/{repo}/issues/{number}", headers=headers, timeout=15)
    if reply.status_code in (404, 410):
        raise UserError("GitHub has no public issue at that link.")
    if reply.status_code in (403, 429):
        raise GitHubBusy("GitHub is limiting our requests right now. Try again in a few minutes.")
    reply.raise_for_status()
    issue = reply.json()
    if "pull_request" in issue:
        raise UserError("That link is a pull request, not an issue.")
    # Comments are never read: they often contain the answer.
    return {"repo": f"{owner}/{repo}", "number": int(number), "title": issue["title"],
            "body": issue["body"] or "", "created_at": issue["created_at"], "url": issue["html_url"]}


def pasted(text, date):
    """The same shape as a fetched issue, for a report that is not on GitHub. `date` is when it was written, YYYY-MM-DD."""
    try:
        written = datetime.fromisoformat(date).replace(hour=23, minute=59, tzinfo=timezone.utc)
    except ValueError:
        raise UserError("Give the date of the report as YYYY-MM-DD.")
    now = datetime.now(timezone.utc)
    if not datetime(2015, 1, 1, tzinfo=timezone.utc) < written < now + timedelta(days=2):
        raise UserError("The date of the report must be between 2015 and today.")
    if len(text.strip()) < 40:
        raise UserError("Paste the whole report, including the error message.")
    return {"repo": "", "number": None, "title": text.strip().splitlines()[0][:120], "body": text.strip(),
            "created_at": min(written, now).strftime("%Y-%m-%dT%H:%M:%SZ"), "url": ""}


def squash(text):
    return re.sub(r"\s+", " ", text).strip()


def quoted(fact, source):
    return bool(fact and squash(fact.quote) and squash(fact.quote) in squash(source))


def verify(facts, source):
    """Drop every fact whose quote is not in the report word for word. Returns (facts, dropped names)."""
    dropped = []
    for name in ("package", "package_version", "python_version", "error_type", "error_message", "wrong_output"):
        fact = getattr(facts, name)
        ok = quoted(fact, source)
        if ok and name in ("error_type", "error_message", "wrong_output"):
            ok = squash(fact.value) in squash(source)
        if ok and name == "python_version":
            ok = bool(re.fullmatch(r"3\.\d+", fact.value))
        if fact and not ok:
            dropped.append(name)
            setattr(facts, name, None)
    kept = [f for f in facts.other_packages if quoted(f, source)]
    dropped += ["other_packages"] * (len(facts.other_packages) - len(kept))
    facts.other_packages = kept
    return facts, dropped


def requirement(text):
    """A plain `name` or `name==1.2` requirement, or None. URLs and extras from strangers are refused."""
    try:
        parsed = Requirement(text)
    except InvalidRequirement:
        return None
    return None if parsed.url or parsed.marker else f"{canonicalize_name(parsed.name)}{parsed.specifier}"


def default_python(created_at):
    """A Python that was well established when the report was written."""
    year = int(created_at[:4])
    return "3.9" if year < 2023 else "3.11" if year < 2026 else "3.12"


def find_package(repo, guess, quoted_fact):
    """The PyPI name. Best evidence is a PyPI page that links to this repository, then the reporter's words, then the repository name."""
    name = repo.split("/")[-1]
    options = [guess, name, re.sub(r"^(python|py)[-_.]|[-_.](python|py)$", "", name, flags=re.I)]
    options = [canonicalize_name(n) for n in options if re.fullmatch(r"[\w.-]+", n) and pypi.releases(n)]
    linked = [n for n in options if repo and pypi.links_to(n, repo)]
    if linked:
        return linked[0]
    if quoted_fact and canonicalize_name(guess) in options:
        return canonicalize_name(guess)
    return canonicalize_name(name) if canonicalize_name(name) in options else None


class Known(BaseModel):
    """What the visitor adds or corrects by hand."""
    package: str = Field("", max_length=100)
    package_version: str = Field("", max_length=60)
    python_version: str = Field("", max_length=10)
    error: str = Field("", max_length=1000)


def add_known(facts, known):
    """The visitor's own words replace what the model read. They are marked, so nobody mistakes them for the report."""
    def put(name, value):
        setattr(facts, name, Fact(value=value, quote=""))

    if known.package:
        if not re.fullmatch(r"[\w.-]+", known.package) or not pypi.releases(known.package):
            raise UserError(f"PyPI has no package called {known.package}.")
        put("package", canonicalize_name(known.package))
    if known.package_version:
        version = known.package_version.strip().lstrip("v=")
        name = facts.package.value if facts.package else ""
        if not re.fullmatch(r"[\w.+!-]+", version) or (name and version not in pypi.releases(name)):
            raise UserError(f"{name or 'That package'} has no stable release {version} on PyPI.")
        put("package_version", f"=={version}")
    if known.python_version:
        if not re.fullmatch(r"3\.([89]|1[0-4])", known.python_version):
            raise UserError("Give the Python version as 3.8 to 3.14.")
        put("python_version", known.python_version)
    if known.error:
        last = known.error.strip().splitlines()[-1].strip()
        kind = re.match(r"([A-Za-z_][\w.]*(?:Error|Exception|Warning|Exit|Interrupt|Iteration))\s*(?::\s*(.*))?$", last)
        facts.error_type = facts.error_message = facts.wrong_output = None
        if kind:
            put("error_type", kind[1].rsplit(".", 1)[-1])
        if not kind or kind[2]:
            put("error_message", kind[2] if kind else last)


def read(issue, usage, model=None, known=None):
    source = f"{issue['title']}\n{issue['body'][:BODY_CHARS]}"
    user = f"Repository: {issue['repo']}\nReported: {issue['created_at']}\n\n{llm.data('bug report', source)}"
    raw = llm.ask("read", SYSTEM, user, Facts, usage, model)
    guess = raw.package.value if raw.package else ""
    facts, dropped = verify(raw, source)
    if not (model or known and known.error or facts.error_type or facts.error_message or facts.wrong_output):
        # Without the error there is nothing to test, so another model reads the report before we give up.
        second, _ = verify(llm.ask("read", SYSTEM, user, Facts, usage, os.environ["LLM_MODEL_STRONG"]), source)
        facts.error_type, facts.error_message, facts.wrong_output = second.error_type, second.error_message, second.wrong_output
    if known:
        add_known(facts, known)
    package = facts.package.value if known and known.package else find_package(issue["repo"], guess, facts.package)
    notes, exact = [], facts.package_version and re.fullmatch(r"==\s*([\w.+!-]+)", facts.package_version.value)
    if package and exact and not pypi.exists(package, exact[1]):
        # Projects get renamed. The version tells which of the names in the report was really installed.
        named = [guess, *(re.split(r"[^\w.-]", f.value)[0] for f in facts.other_packages)]
        other = next((canonicalize_name(n) for n in named if re.fullmatch(r"[\w.-]+", n) and pypi.exists(n, exact[1])), None)
        if other:
            notes.append(f"{other}, because {package} has no release {exact[1]}")
            package = other
        else:
            notes.append(f"the newest {package} on the report date, because {exact[1]} is not on PyPI")
            facts.package_version = None
    python = facts.python_version.value if facts.python_version else default_python(issue["created_at"])
    if int(python.split(".")[1]) < OLDEST_PYTHON:
        notes.append(f"Python 3.{OLDEST_PYTHON}, because {python} can no longer be installed")
        python = f"3.{OLDEST_PYTHON}"
    missing = []
    if not package:
        missing.append("the name of the package on PyPI")
    if not (facts.error_type or facts.error_message or facts.wrong_output):
        missing.append("the exact error message, or the wrong output")
    pinned = requirement(package + facts.package_version.value) if package and facts.package_version else None
    others = [r for r in (requirement(f.value) for f in facts.other_packages) if r]
    others = [r for r in others if Requirement(r).name != package and pypi.releases(Requirement(r).name)]
    return {
        "facts": facts.model_dump(), "dropped": dropped, "missing": missing, "package": package,
        "requirements": [pinned or package, *others] if package else [],
        "python": python,
        "assumed": [text for text, known in (
            ("package version: the newest on the report date", pinned or notes),
            ("Python version", facts.python_version)) if not known] + notes,
    }
