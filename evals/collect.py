"""Collect issues whose error text belongs to one documented breaking release. Usage: python evals/collect.py > found.json

Mechanical on purpose: for each error below, take GitHub's search results in its own order and keep an issue if
  - it was opened after the release and is not in the culprit's own repository,
  - its repository's name is a package on PyPI that links back to the repository,
  - it contains the exact error text and a traceback that goes through the installed package,
  - it never mentions the version that did it, so the cause has to be worked out ("names" below).
At most PER_ERROR per error and one per repository. Needs the GitHub CLI, signed in.
"""
import json
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
from backdate import pypi  # noqa: E402

PER_ERROR = 3
OWN_BUGS = 14  # four were then left out by hand, before any run: RecBole#2201 and ultralytics#18184 involve another package, pytube#1690 and comics#20 a changed website
# (package, last good release, release that did it, error text)
ERRORS = [
    ("werkzeug", "2.3.8", "3.0.0", "cannot import name 'url_quote' from 'werkzeug.urls'"),
    ("httpx", "0.27.2", "0.28.0", "got an unexpected keyword argument 'proxies'"),
    ("markupsafe", "2.0.1", "2.1.0", "cannot import name 'soft_unicode' from 'markupsafe'"),
    ("jinja2", "3.0.3", "3.1.0", "cannot import name 'Markup' from 'jinja2'"),
    ("jinja2", "3.0.3", "3.1.0", "cannot import name 'contextfilter' from 'jinja2'"),
    ("numpy", "1.23.5", "1.24.0", "module 'numpy' has no attribute 'int'"),
    ("numpy", "1.23.5", "1.24.0", "module 'numpy' has no attribute 'bool'"),
    ("numpy", "1.26.4", "2.0.0", "`np.float_` was removed in the NumPy 2.0 release"),
    ("pandas", "1.5.3", "2.0.0", "'DataFrame' object has no attribute 'append'"),
    ("pandas", "1.5.3", "2.0.0", "'DataFrame' object has no attribute 'iteritems'"),
    ("networkx", "2.8.8", "3.0", "module 'networkx' has no attribute 'from_numpy_matrix'"),
    ("importlib-metadata", "4.13.0", "5.0.0", "'EntryPoints' object has no attribute 'get'"),
    ("urllib3", "1.26.20", "2.0.2", "cannot import name 'DEFAULT_CIPHERS' from 'urllib3.util.ssl_'"),
    ("scipy", "1.13.1", "1.14.0", "cannot import name 'simps' from 'scipy.integrate'"),
    ("setuptools", "81.0.0", "82.0.0", "No module named 'pkg_resources'"),
    ("protobuf", "3.20.3", "4.21.1", "Descriptors cannot not be created directly"),
    ("click", "8.0.4", "8.1.0", "cannot import name '_unicodefun' from 'click'"),
    ("marshmallow", "3.26.1", "4.0.0", "module 'marshmallow' has no attribute '__version_info__'"),
    ("packaging", "21.3", "22.0", "cannot import name 'LegacyVersion' from 'packaging.version'"),
    ("sqlalchemy", "1.4.54", "2.0.0", "'Engine' object has no attribute 'execute'"),
]


def through(name, body):
    """The traceback in the report has a line inside the installed package."""
    module = "[-_]".join(map(re.escape, re.split("[-_]", name)))
    return re.search(rf"site-packages/{module}/", body.lower().replace("\\", "/"))


def api(path, *fields):
    out = subprocess.run(["gh", "api", "-X", "GET", path, *(x for f in fields for x in ("-f", f))], capture_output=True, text=True)
    if out.returncode:
        print(out.stderr[:200], file=sys.stderr)
        return None
    return json.loads(out.stdout)


def search(query, page=1):
    time.sleep(2.2)  # 30 searches a minute
    return (api("search/issues", f"q={query}", "per_page=60", f"page={page}") or {"items": []})["items"]


def main():
    kept = []
    known = {c["issue"].split("#")[0].lower() for c in json.loads(Path(__file__).with_name("cases.json").read_text()).values()}
    for package, good, bad, text in ERRORS:
        released, taken = pypi.releases(package)[bad][:10], 0
        assert good in pypi.releases(package), (package, good)
        for item in search(f'"{text}" is:issue in:body created:>{released}'):
            repo, body = item["repository_url"].split("/repos/")[1], item["body"] or ""
            owner, name = repo.lower().split("/")
            whole = f"{item['title']}\n{body}".lower()
            short = ".".join(bad.split(".")[:2])
            names = re.search(rf"\b{re.escape(short)}\b", whole) or re.search(rf"{re.escape(package)}\W{{0,6}}v?{bad.split('.')[0]}\b", whole)
            if repo.lower() in known or name == package or names or "Traceback (most recent call last)" not in body or text.lower() not in whole:
                continue
            if package in owner or not pypi.releases(name) or not pypi.links_to(name, repo):
                continue
            if not through(name, body) or min(pypi.releases(name).values()) > item["created_at"]:
                continue
            known.add(repo.lower())
            kept.append({"issue": f"{repo}#{item['number']}", "label": "upstream", "cause": [package, good, bad], "error": text,
                         "opened": item["created_at"][:10], "title": item["title"]})
            taken += 1
            if taken == PER_ERROR:
                break
        print(f"{package} {bad}: {taken}", file=sys.stderr)
    kept += own_bugs(known)
    print(json.dumps(kept, indent=1))


def own_bugs(known):
    """Controls: closed bug reports whose fix changed the package's own code and no dependency file. A person then reads each fix."""
    kept = []
    for page in range(1, 5):
        for item in search('"Traceback (most recent call last)" "site-packages" in:body is:issue is:closed linked:pr label:bug language:python '
                           'created:2022-01-01..2025-12-31', page):
            repo, body = item["repository_url"].split("/repos/")[1], item["body"] or ""
            name = repo.lower().split("/")[1]
            if repo.lower() in known or not through(name, body) or not pypi.releases(name) or not pypi.links_to(name, repo):
                continue
            events = api(f"repos/{repo}/issues/{item['number']}/timeline", "per_page=100") or []
            fixes = [e["source"]["issue"] for e in events if e["event"] == "cross-referenced" and e["source"].get("issue", {}).get("pull_request", {}).get("merged_at")
                     and e["source"]["issue"]["repository_url"].endswith(repo)]
            fix = next((f for f in fixes if re.search(rf"(fix|clos|resolv)\w*:?\s+#{item['number']}\b", (f["body"] or "") + f["title"], re.I)), None)
            files = [f["filename"] for f in api(f"repos/{repo}/pulls/{fix['number']}/files", "per_page=100") or []] if fix else []
            if not any(f.endswith(".py") and "test" not in f for f in files) or any(re.search(r"requirements|setup\.(py|cfg)|pyproject|\.lock$", f) for f in files):
                continue
            known.add(repo.lower())
            kept.append({"issue": f"{repo}#{item['number']}", "label": "own_bug", "cause": None, "opened": item["created_at"][:10], "title": item["title"],
                         "fix": f"{repo}#{fix['number']}", "fix_title": fix["title"]})
            print("own bug:", kept[-1]["issue"], file=sys.stderr)
            if len(kept) == OWN_BUGS:
                return kept
    return kept


if __name__ == "__main__":
    main()
