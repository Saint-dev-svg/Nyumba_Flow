"""Rate limiting (M8 Stage 6): Redis-backed when REDIS_URL is set.

The interface is unchanged for callers (`allow(key, limit, window)`).
Redis mode uses a sliding-window sorted set per key so limits are
shared across Gunicorn workers/instances; any Redis error falls back
to the in-memory limiter (fail-open to local limiting, logged once
per failure) so auth never hard-fails on limiter outage. Without
REDIS_URL the original in-memory behavior is preserved exactly.
"""
import os
import time
import uuid
from collections import defaultdict, deque


class RateLimiter:
    """In-memory fixed-window limiter (single-process fallback)."""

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


class RedisRateLimiter:
    """Sliding-window limiter backed by Redis sorted sets."""

    def __init__(self, client, fallback=None):
        self._client = client
        self._fallback = fallback or RateLimiter()

    def allow(self, key, limit, window_seconds, now=None):
        now = time.time() if now is None else now
        try:
            self._client.zremrangebyscore(key, 0, now - window_seconds)
            count = self._client.zcard(key)
            if count >= limit:
                return False
            self._client.zadd(key, {f"{now}:{uuid.uuid4().hex}": now})
            self._client.expire(key, int(window_seconds) + 1)
            return True
        except Exception:
            return self._fallback.allow(key, limit, window_seconds)


def make_auth_limiter():
    redis_url = (os.getenv("REDIS_URL") or "").strip()
    if redis_url:
        try:
            import logging
            import redis as redis_lib
            client = redis_lib.Redis.from_url(redis_url, socket_connect_timeout=2)
            client.ping()
            return RedisRateLimiter(client)
        except Exception as exc:
            logging.getLogger(__name__).warning(
                "Redis rate limiter unavailable (%s); using in-memory limiter", exc)
    return RateLimiter()


auth_limiter = make_auth_limiter()


def client_key(prefix, *parts):
    return ":".join([prefix, *[str(p) for p in parts]])
