"""Candidates for a set of recent breaks, from releases a model is unlikely to have learned about. Usage: python evals/collect_recent.py > recent.json

Closed issues opened since SINCE, with a traceback through the installed package (the same rules as collect.py), whose closing pull request
caps or raises a dependency. It lists that change and the pull request's words. A person then settles the package and release from them.
"""
import json
import re
import sys

from collect import api, search, through

from backdate import pypi

SINCE = "2026-07-01"
ERRORS = ["ImportError: cannot import name", "ModuleNotFoundError: No module named", "got an unexpected keyword argument", "has no attribute",
          "missing 1 required positional argument", "TypeError", "AttributeError", "ValueError", "RuntimeError"]
seen, kept = set(), []
for error in ERRORS:
    for page in (1, 2):
        for item in search(f'"{error}" "site-packages" in:body is:issue is:closed linked:pr created:>{SINCE}', page):
            repo, body = item["repository_url"].split("/repos/")[1], item["body"] or ""
            name = repo.lower().split("/")[1]
            if item["html_url"] in seen or "Traceback (most recent call last)" not in body or not through(name, body):
                continue
            seen.add(item["html_url"])
            if not pypi.releases(name) or not pypi.links_to(name, repo):
                continue
            events = api(f"repos/{repo}/issues/{item['number']}/timeline", "per_page=100") or []
            for fix in [e["source"]["issue"] for e in events if e["event"] == "cross-referenced" and e["source"].get("issue", {}).get("pull_request", {}).get("merged_at")
                        and e["source"]["issue"]["repository_url"].endswith(repo)]:
                words = f"{fix['title']}\n{fix['body'] or ''}"
                if not re.search(rf"#{item['number']}\b|issues/{item['number']}\b", words):
                    continue
                files = api(f"repos/{repo}/pulls/{fix['number']}/files", "per_page=100") or []
                pins = [line for f in files if re.search(r"requirements|setup\.(py|cfg)$|pyproject\.toml$", f["filename"])
                        for line in (f.get("patch") or "").splitlines() if re.match(r"[+-]", line) and re.search(r"[<>=~!]=?\s*\d", line)]
                kept.append({"issue": f"{repo}#{item['number']}", "opened": item["created_at"][:10], "title": item["title"], "fix": f"{repo}#{fix['number']}",
                             "fix_title": fix["title"], "pins": pins[:12], "words": (fix["body"] or "")[:700]})
                print(kept[-1]["issue"], pins[:2], file=sys.stderr)
                break
print(json.dumps(kept, indent=1))
