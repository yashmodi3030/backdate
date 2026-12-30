"""Step 3. Tavily and PyPI to at most three upstream releases worth testing."""
import logging
import os
import re
from concurrent.futures import ThreadPoolExecutor

import httpx
from packaging.utils import canonicalize_name
from pydantic import BaseModel

from . import llm, pypi, web
from .judge import last_error
from .read import squash

log = logging.getLogger("backdate")

MAX_SUSPECTS = 3
MAX_SEARCHES = 3


class Suspect(BaseModel):
    package: str
    version: str
    reason: str
    url: str
    quote: str


class Suspects(BaseModel):
    suspects: list[Suspect] = []


class Lead(BaseModel):
    package: str
    search: str


class Leads(BaseModel):
    leads: list[Lead] = []


LEADS = """A Python script fails. You get its log, the packages installed with their upload dates, and web search results.
Name up to two installed packages whose own release may have caused this failure, by removing or changing something the failing code relies on. For each, write one short web search that would find that package's release notes for the change: package name, the removed or changed name, and the word changelog.
Never name the package under test. If the failure looks like a mistake inside the package under test, return no leads."""

FINAL = """A Python script fails. You get its log, the packages installed with their upload dates, recent releases, and web search results.
Return up to three upstream releases that may have caused this failure, most likely first.

- package: an installed package from the list, never the package under test.
- version: the first release that contains the breaking change. It must be in the release list. If a page says something was removed in 2.1, the version is 2.1.0.
- reason: one short sentence.
- url and quote: the search result that supports it, and a sentence copied character for character from that result's text.

Only return a release if a search result supports it. An empty list is a good answer when the failure is a mistake inside the package under test."""


def words(text):
    """Text without markup or spacing, so a quote matches however the page was formatted."""
    return re.sub(r"[\W_]+", " ", text).strip().lower()


def search(query, avoid):
    reply = web.call("POST", "https://api.tavily.com/search", timeout=30,
                     headers={"Authorization": f"Bearer {os.environ['TAVILY_API_KEY']}"},
                       json={"query": query[:390], "max_results": 6, "search_depth": "advanced", "chunks_per_source": 3})
    reply.raise_for_status()
    # The report's own repository could simply contain the answer, so it is left out.
    return [{"url": r["url"], "title": r["title"], "text": r["content"]} for r in reply.json()["results"]
            if not avoid or avoid.lower() not in r["url"].lower()]


def confirm(suspect, state, installed, pages):
    """(suspect, None) only if PyPI and a page we really received both back it, else (None, reason)."""
    name, reported = canonicalize_name(suspect.package), state["issue"]["created_at"]
    if name == state["package"] or name not in installed:
        return None, "not an upstream package in this environment"
    known = pypi.releases(name)
    if suspect.version not in known:
        return None, "no such stable release on PyPI"
    if known[suspect.version] > reported:
        return None, "released after the report"
    page = next((p for p in pages if p["url"] == suspect.url), None)
    if not page or len(words(suspect.quote)) < 12 or words(suspect.quote) not in words(page["text"]):
        return None, "its quote is not on a page we found"
    old = pypi.previous(name, suspect.version, reported)
    if not old:
        return None, "there is no earlier release to compare with"
    return {"package": name, "new": suspect.version, "old": old, "released": known[suspect.version],
            "reason": suspect.reason, "url": page["url"], "title": page["title"], "quote": squash(suspect.quote)}, None


class Note(BaseModel):
    url: str = ""
    quote: str = ""


EXPLAIN = """Runs have shown that one release of a package brings an error. You get the error and web search results.
Find the sentence in the results that announces the change behind it, in that package's own release notes, documentation or issues.
Copy it character for character into `quote`, with its page in `url`. If no result says it, leave both empty."""


def explain(suspect, state, usage, model=None):
    """{url, title, quote} from a page that explains an already proven release, or {} if none does."""
    try:
        return explained(suspect, state, usage, model)
    except (httpx.HTTPError, llm.ModelError) as e:  # the release is proven either way
        log.warning("no explanation for %s: %s", suspect["package"], e)
        return {}


def explained(suspect, state, usage, model):
    kind, message = last_error(state["attempts"][-1]["run"]["log"]) or ("", "")
    pages = search(squash(f"{suspect['package']} {suspect['new']} changelog {re.sub(r'/[^ ]+', '', message)[:150]}"), state["issue"]["repo"])
    found = "\n\n".join(f"URL: {p['url']}\nTitle: {p['title']}\n{p['text']}" for p in pages)
    note = llm.ask("scout", EXPLAIN, f"Release: {suspect['package']} {suspect['new']}\n{llm.data('error', f'{kind}: {message[:500]}')}\n"
                   f"{llm.data('search results', found)}", Note, usage, model)
    page = next((p for p in pages if p["url"] == note.url), None)
    if not page or len(words(note.quote)) < 12 or words(note.quote) not in words(page["text"]):
        return {}
    return {"url": page["url"], "title": page["title"], "quote": squash(note.quote)}


def find(state, usage, model=None):
    try:
        return found(state, usage, model)
    except httpx.HTTPError as e:  # without web search, the release dates are searched instead
        log.error("web search failed: %s", e)
        return {"suspects": [], "rejected": [], "searches": [], "pages": [], "search_failed": True}


def found(state, usage, model):
    issue, run = state["issue"], state["attempts"][-1]["run"]
    installed = {canonicalize_name(n): v for n, v in run["packages"].items()}
    with ThreadPoolExecutor(16) as pool:
        known = dict(zip(installed, pool.map(pypi.releases, installed)))
    listing = []
    for name, version in installed.items():
        recent = [f"{v} ({d[:10]})" for v, d in known[name].items() if d <= issue["created_at"]][-40:]
        listing.append(f"{name} {version} installed. Releases: {', '.join(recent)}")
    kind, message = last_error(run["log"]) or ("", "")
    if kind:
        query = f"python {kind}: {message[:300]}"
    else:
        query = f"python {state['package']} {issue['title']}"
    query = squash(re.sub(r"\(?/[^\s'\"()]+\)?", "", query))
    queries, pages = [query], search(query, issue["repo"])

    def context(with_releases):
        packages = "\n".join(listing) if with_releases else "\n".join(
            f"{n} {v} (uploaded {known[n].get(v, '?')[:10]})" for n, v in installed.items())
        found = "\n\n".join(f"URL: {p['url']}\nTitle: {p['title']}\n{p['text']}" for p in pages)
        return (f"Package under test: {state['package']}\nReported: {issue['created_at'][:10]}\n\nInstalled packages:\n{packages}\n\n"
                f"{llm.data('script log', run['log'][-3000:])}\n\n{llm.data('search results', found)}")

    leads = llm.ask("scout", LEADS, context(False), Leads, usage, model).leads
    leads = [l for l in leads if canonicalize_name(l.package) in installed and canonicalize_name(l.package) != state["package"]]
    for lead in leads[:MAX_SEARCHES - 1]:
        queries.append(lead.search)
        pages += [p for p in search(lead.search, issue["repo"]) if p["url"] not in {q["url"] for q in pages}]
    suspects, rejected = [], []
    correction = ""
    # A second try only when everything named was refused, for example because a quote was not word for word.
    for _ in range(2 if leads else 0):
        for suspect in llm.ask("scout", FINAL, context(True) + correction, Suspects, usage, model).suspects:
            kept, why = confirm(suspect, state, installed, pages)
            if why:
                rejected.append({"package": suspect.package, "version": suspect.version, "why": why, "quote": suspect.quote})
            elif kept["package"] not in {s["package"] for s in suspects}:
                suspects.append(kept)
        if suspects or not rejected:
            break
        correction = "\n\nYour last answer was refused: " + "; ".join(f"{r['package']} {r['version']}: {r['why']}" for r in rejected)
    return {"suspects": suspects[:MAX_SUSPECTS], "rejected": rejected, "searches": queries, "pages": [{"url": p["url"], "title": p["title"]} for p in pages]}
