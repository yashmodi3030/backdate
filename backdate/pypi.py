"""Facts from PyPI: which releases exist and when they were uploaded."""
from functools import lru_cache

import httpx
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version


@lru_cache(maxsize=512)
def releases(name):
    """{version: upload time} for stable releases that still have files. Empty if the package is unknown."""
    reply = httpx.get(f"https://pypi.org/pypi/{canonicalize_name(name)}/json", timeout=15, follow_redirects=True)
    if reply.status_code == 404:
        return {}
    reply.raise_for_status()
    found = {}
    for version, files in reply.json()["releases"].items():
        files = [f for f in files if not f["yanked"]]
        try:
            if files and not Version(version).is_prerelease:
                found[version] = min(f["upload_time_iso_8601"] for f in files)
        except InvalidVersion:
            pass
    return dict(sorted(found.items(), key=lambda item: Version(item[0])))


def previous(name, version, before):
    """The newest stable release below `version` that existed at the time `before`, or None."""
    older = [v for v, uploaded in releases(name).items() if Version(v) < Version(version) and uploaded <= before]
    return older[-1] if older else None
