"""Collect the showcase set: crashes while a package is being imported. Usage: python evals/collect_showcase.py > found.json

This set is EASIER ON PURPOSE and is never mixed with the other results. It shows the kind of report Backdate is best at.
The rule was fixed before any run: for each documented breaking release below, take GitHub's results in its own order and keep an issue if
  - it was opened after the release and is not in the culprit's own repository,
  - its repository's name is a package on PyPI that links back to the repository, and is in no other set,
  - it contains the exact error text and a traceback that goes through the installed package,
  - the crash happened while importing (the last line of the traceback is at the top level of a module).
At most PER_ERROR per error and one per repository. Every issue kept here is run once and reported, right or not.
"""
import json
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from collect import search, through
from backdate import pypi

PER_ERROR = 2
ERRORS = [
    ("markupsafe", "2.0.1", "2.1.0", "cannot import name 'soft_unicode' from 'markupsafe'"),
    ("jinja2", "3.0.3", "3.1.0", "cannot import name 'Markup' from 'jinja2'"),
    ("jinja2", "3.0.3", "3.1.0", "cannot import name 'escape' from 'jinja2'"),
    ("jinja2", "3.0.3", "3.1.0", "cannot import name 'contextfilter' from 'jinja2'"),
    ("jinja2", "3.0.3", "3.1.0", "cannot import name 'environmentfilter' from 'jinja2'"),
    ("jinja2", "3.0.3", "3.1.0", "cannot import name 'evalcontextfilter' from 'jinja2'"),
    ("itsdangerous", "2.0.1", "2.1.0", "cannot import name 'json' from 'itsdangerous'"),
    ("werkzeug", "2.0.3", "2.1.0", "cannot import name 'safe_str_cmp' from 'werkzeug.security'"),
    ("werkzeug", "2.0.3", "2.1.0", "cannot import name 'BaseResponse' from 'werkzeug.wrappers'"),
    ("werkzeug", "2.3.8", "3.0.0", "cannot import name 'url_quote' from 'werkzeug.urls'"),
    ("werkzeug", "2.3.8", "3.0.0", "cannot import name 'url_encode' from 'werkzeug.urls'"),
    ("werkzeug", "2.3.8", "3.0.0", "cannot import name 'url_decode' from 'werkzeug.urls'"),
    ("flask", "2.3.3", "3.0.0", "cannot import name 'Markup' from 'flask'"),
    ("flask", "2.3.3", "3.0.0", "cannot import name 'escape' from 'flask'"),
    ("urllib3", "1.26.20", "2.0.2", "cannot import name 'DEFAULT_CIPHERS' from 'urllib3.util.ssl_'"),
    ("packaging", "21.3", "22.0", "cannot import name 'LegacyVersion' from 'packaging.version'"),
    ("scipy", "1.13.1", "1.14.0", "cannot import name 'simps' from 'scipy.integrate'"),
    ("scipy", "1.13.1", "1.14.0", "cannot import name 'trapz' from 'scipy.integrate'"),
    ("scipy", "1.12.0", "1.13.0", "cannot import name 'tril' from 'scipy.linalg'"),
    ("scipy", "1.12.0", "1.13.0", "cannot import name 'triu' from 'scipy.linalg'"),
    ("huggingface-hub", "0.25.2", "0.26.0", "cannot import name 'cached_download' from 'huggingface_hub'"),
    ("click", "8.0.4", "8.1.0", "cannot import name '_unicodefun' from 'click'"),
    ("setuptools", "81.0.0", "82.0.0", "No module named 'pkg_resources'"),
    ("numpy", "1.23.5", "1.24.0", "module 'numpy' has no attribute 'int'"),
    ("numpy", "1.23.5", "1.24.0", "module 'numpy' has no attribute 'float'"),
    ("numpy", "1.23.5", "1.24.0", "module 'numpy' has no attribute 'bool'"),
    ("numpy", "1.26.4", "2.0.0", "`np.float_` was removed in the NumPy 2.0 release"),
    ("marshmallow", "3.26.1", "4.0.0", "module 'marshmallow' has no attribute '__version_info__'"),
]


def while_importing(body):
    frames = re.findall(r'File "[^"\n]+", line \d+, in (\S+)', body[body.rfind("Traceback (most recent call last)"):])
    return bool(frames) and frames[-1] == "<module>"


def main():
    here = Path(__file__)
    known = {c["issue"].split("#")[0].lower() for c in json.loads(here.with_name("cases.json").read_text()).values()}
    with ThreadPoolExecutor(3) as pool:
        found = list(pool.map(lambda e: search(f'"{e[3]}" is:issue in:body created:>{pypi.releases(e[0])[e[2]][:10]}'), ERRORS))
    kept = []
    for (package, good, bad, text), items in zip(ERRORS, found):
        assert good in pypi.releases(package), (package, good)
        taken = 0
        for item in items:
            repo, body = item["repository_url"].split("/repos/")[1], item["body"] or ""
            owner, name = repo.lower().split("/")
            if (repo.lower() in known or name == package or package in owner or "Traceback (most recent call last)" not in body
                    or text.lower() not in body.lower() or not through(name, body) or not while_importing(body)):
                continue
            if not pypi.releases(name) or not pypi.links_to(name, repo) or min(pypi.releases(name).values()) > item["created_at"]:
                continue
            known.add(repo.lower())
            kept.append({"issue": f"{repo}#{item['number']}", "cause": [package, good, bad], "use": "showcase", "label": "upstream"})
            taken += 1
            if taken == PER_ERROR:
                break
        print(f"{package} {bad} {text[:45]}: {taken} of {len(items)}", file=sys.stderr)
    print(json.dumps(kept, indent=1))


if __name__ == "__main__":
    main()
