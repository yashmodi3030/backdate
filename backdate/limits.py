"""Keeps a public demo from being drained: a daily limit per visitor and one for everybody."""
import hashlib
import os
from datetime import datetime, timezone

from vercel.cache import get_cache

from .read import UserError

# One issue is four or five steps.
PER_VISITOR = int(os.environ.get("STEPS_PER_VISITOR", 100))
PER_DAY = int(os.environ.get("STEPS_PER_DAY", 500))


def spend(visitor):
    """Count one step. Raises UserError when a limit is reached."""
    # shortcut: read-then-write counts can miss simultaneous requests and the cache is per region;
    # use a real store if this ever runs beyond a demo.
    cache = get_cache(namespace="limits")
    day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    who = hashlib.sha256(f"{os.environ['SIGNING_KEY']}{visitor}".encode()).hexdigest()[:16]
    for key, most, message in ((f"{day}:{who}", PER_VISITOR, "You have used today's checks. The limit resets at 00:00 UTC."),
                               (f"{day}:all", PER_DAY, "This demo has used today's checks. The limit resets at 00:00 UTC.")):
        used = cache.get(key) or 0
        if used >= most:
            raise UserError(message)
        cache.set(key, used + 1, {"ttl": 86400})
