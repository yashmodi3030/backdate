"""HTTP calls that try again when the connection fails or the other side is briefly unavailable."""
import time

import httpx

TRIES = 3


def call(method, url, **options):
    for left in range(TRIES - 1, -1, -1):
        try:
            reply = httpx.request(method, url, follow_redirects=True, **options)
            if reply.status_code not in (429, 500, 502, 503, 504) or not left:
                return reply
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.RemoteProtocolError):
            if not left:
                raise
        time.sleep(1.5 * (TRIES - left))
