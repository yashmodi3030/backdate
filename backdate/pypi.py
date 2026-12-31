"""Facts from PyPI: which releases exist and when they were uploaded."""
import re
from datetime import datetime, timedelta
from functools import lru_cache

from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

from . import web


@lru_cache(maxsize=512)
def project(name):
    """(info, releases) as PyPI gives them, both empty if the package is unknown."""
    reply = web.call("GET", f"https://pypi.org/pypi/{canonicalize_name(name)}/json", timeout=15)
    if reply.status_code == 404:
        return {}, {}
    reply.raise_for_status()
    found = reply.json()
    return found["info"], found["releases"]


def links_to(name, repo):
    """Does the package's own PyPI page point at this GitHub repository?"""
    info = project(name)[0]
    urls = [info.get("home_page"), *(info.get("project_urls") or {}).values()]
    return any(re.search(rf"github\.com/{re.escape(repo)}(?:$|[/#?.])", u or "", re.I) for u in urls)


def releases(name):
    """{version: upload time} for stable releases that still have files. Empty if the package is unknown."""
    found = {}
    for version, files in project(name)[1].items():
        files = [f for f in files if not f["yanked"]]
        try:
            if files and not Version(version).is_prerelease:
                found[version] = min(f["upload_time_iso_8601"] for f in files)
        except InvalidVersion:
            pass
    return dict(sorted(found.items(), key=lambda item: Version(item[0])))


def exists(name, version):
    """Was this exact version ever uploaded, even if it was withdrawn later or is a pre-release?"""
    return bool(project(name)[1].get(version))


def previous(name, version, before):
    """The newest stable release below `version` that existed at the time `before`, or None."""
    older = [v for v, uploaded in releases(name).items() if Version(v) < Version(version) and uploaded <= before]
    return older[-1] if older else None


def stamp(date, **shift):
    return (datetime.fromisoformat(date) + timedelta(**shift)).strftime("%Y-%m-%dT%H:%M:%SZ")
