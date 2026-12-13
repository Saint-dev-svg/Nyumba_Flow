"""Tiny in-memory fixed-window rate limiter (no external deps).

Suitable for a single-process deployment; swap for Redis-backed
limiting when running multiple backend instances.
"""
import time
from collections import defaultdict, deque


class RateLimiter:
    def __init__(self):
        self._hits = defaultdict(deque)

    def allow(self, key, limit, window_seconds, now=None):
        now = time.monotonic() if now is None else now
        bucket = self._hits[key]
        cutoff = now - window_seconds
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()
        if len(bucket) >= limit:
            return False
        bucket.append(now)
        return True

    def reset(self):
        self._hits.clear()


auth_limiter = RateLimiter()


def client_key(prefix, *parts):
    return ":".join([prefix, *[str(p) for p in parts]])
