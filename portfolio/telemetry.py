"""Best-effort worker reports. Each key has one writer, independent of market data."""
from contextlib import suppress
from time import time

from django.core.cache import caches


def report(name, state="Running", *, success=False, error=None):
    # Monitoring must never interrupt a worker, even if the cache is unavailable.
    with suppress(Exception):
        cache = caches["market_data"]
        key = "monitor:" + name
        data = cache.get(key) or {}
        now = time()
        if error:
            data.update(error=type(error).__name__, failed=now, failures=data.get("failures", 0) + 1)
        elif success:
            data.update(success=now, failures=0)
        data.update(beat=now, state=state)
        cache.set(key, data, 86400 * 7)
