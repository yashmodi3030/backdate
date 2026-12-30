"""Step 1. GitHub issue link to facts, each backed by the reporter's own words."""
import os
import re

import httpx
from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import canonicalize_name
from pydantic import BaseModel

from . import llm, pypi

LINK = re.compile(r"https://github\.com/([\w.-]+)/([\w.-]+)/issues/(\d+)/?(?:[?#].*)?")
BODY_CHARS = 20000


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


def fetch(url):
    match = LINK.fullmatch(url.strip())
    if not match:
        raise UserError("That is not a GitHub issue link. It should look like https://github.com/owner/repo/issues/123")
    owner, repo, number = match.groups()
    headers = {"Accept": "application/vnd.github+json"}
    if os.environ.get("GITHUB_TOKEN"):
        headers["Authorization"] = f"Bearer {os.environ['GITHUB_TOKEN']}"
    reply = httpx.get(f"https://api.github.com/repos/{owner}/{repo}/issues/{number}", headers=headers, timeout=15,
                      follow_redirects=True)
    if reply.status_code in (404, 410):
        raise UserError("GitHub has no public issue at that link.")
    if reply.status_code in (403, 429):
        raise UserError("GitHub is limiting our requests right now. Try again in a few minutes.")
    reply.raise_for_status()
    issue = reply.json()
    if "pull_request" in issue:
        raise UserError("That link is a pull request, not an issue.")
    # Comments are never read: they often contain the answer.
    return {"repo": f"{owner}/{repo}", "number": int(number), "title": issue["title"],
            "body": issue["body"] or "", "created_at": issue["created_at"], "url": issue["html_url"]}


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


def read(issue, usage, model=None):
    source = f"{issue['title']}\n{issue['body'][:BODY_CHARS]}"
    user = f"Repository: {issue['repo']}\nReported: {issue['created_at']}\n\n{llm.data('bug report', source)}"
    facts, dropped = verify(llm.ask("read", SYSTEM, user, Facts, usage, model), source)

    # The repository name is evidence too, so it can stand in for a quote.
    name = issue["repo"].split("/")[1]
    package = next((canonicalize_name(n) for n in (facts.package and facts.package.value, name)
                    if n and re.fullmatch(r"[\w.-]+", n) and pypi.releases(n)), None)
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
        "python": facts.python_version.value if facts.python_version else default_python(issue["created_at"]),
        "assumed": [text for text, known in (
            ("package version: the newest on the report date", pinned),
            ("Python version", facts.python_version)) if not known],
    }
